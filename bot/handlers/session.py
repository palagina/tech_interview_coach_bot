import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.chat_action import ChatActionSender

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.handlers.formatting import format_feedback, format_summary
from bot.handlers.states import InterviewStates
from bot.logging_config import get_logger
from bot.services.feedback import analyse_answer, generate_example_answer
from bot.services.question_engine import generate_questions
from bot.services.quota import get_quota, has_questions_available
from bot.services.stt import transcribe
from bot.services.tts import synthesize_voice

log = get_logger(__name__)
settings = get_settings()
router = Router()

# Maximum answer attempts allowed per question. Retries do not consume quota.
MAX_ATTEMPTS = 3

# Anti-spam for empty / inaudible voice messages. Voice notes shorter than this
# are treated as empty without spending a Whisper call. After this many
# consecutive empties the user is put on a short cooldown to stop flooding.
MIN_VOICE_SECONDS = 1
EMPTY_MAX = 3
EMPTY_COOLDOWN_SECONDS = 15


@router.message(CommandStart())
async def cmd_start(
    message: Message, state: FSMContext, command: CommandObject, bot: Bot
) -> None:
    from sqlalchemy import select as sa_select

    from bot.db.models import Session as SessionModel

    # Website deep-links: t.me/<bot>?start=pro_monthly / pro_yearly jump the
    # user straight to a Dodo checkout with their Telegram id attached so the
    # webhook can match the payment back to their account.
    payload = (command.args or "").strip()
    if payload in ("pro_monthly", "pro_yearly"):
        from bot.handlers.subscription import send_plan_checkout

        plan = "monthly" if payload == "pro_monthly" else "yearly"
        await send_plan_checkout(
            message,
            telegram_id=message.from_user.id,
            full_name=message.from_user.full_name,
            plan=plan,
            username=message.from_user.username,
        )
        return

    if payload == "pro_welcome":
        await message.answer(
            "🎉 <b>Pro activated!</b>\n\n"
            "You now have <b>100 questions per month</b>. "
            "Send /next to pick up where you left off, or "
            "/start to begin a new session.",
            parse_mode="HTML",
        )
        return

    # Resume an interview already in progress instead of wiping it. Users often
    # press /start expecting to pick up where they left off.
    current_state = await state.get_state()
    data = await state.get_data()
    if data.get("session_id") and current_state in (
        InterviewStates.awaiting_answer.state,
        InterviewStates.awaiting_next.state,
    ):
        await message.answer(
            "▶️ <b>Resuming your interview.</b>\n"
            "Send /newrole to start a different position instead."
        )
        if current_state == InterviewStates.awaiting_answer.state:
            await _send_current_question(message, state, bot)
        else:
            await message.answer("Send /next for your next question. 👉")
        return

    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        # Log new_user event on their very first session ever
        total_sessions = (
            await db.execute(
                sa_select(SessionModel).where(SessionModel.user_id == user.id)
            )
        ).scalars().all()
        if len(total_sessions) == 0:
            await repo.log_event(db, "new_user", user_id=user.id)

    await state.clear()
    await state.set_state(InterviewStates.waiting_position)
    quota = await get_quota(user)
    if quota.is_subscribed:
        plan_line = "⭐ <b>Your plan: Pro</b> — 100 questions/month"
    elif quota.welcome_remaining > 0:
        plan_line = (
            f"🎁 <b>Your plan: Free</b> — "
            f"{quota.welcome_remaining} welcome question"
            f"{'s' if quota.welcome_remaining != 1 else ''} + 3/week after"
        )
    else:
        n, lim = quota.period_remaining, quota.period_limit
        plan_line = f"🆓 <b>Your plan: Free</b> — {n}/{lim} questions this week"
    await message.answer(
        "👋 <b>Welcome to your interview coach!</b>\n\n"
        "I'll ask you interview questions as voice messages. You reply by voice, "
        "and I'll give you feedback on your answers and English.\n\n"
        f"{plan_line}\n\n"
        "<b>What position are you preparing for?</b>\n"
        "e.g. <i>Senior Python Backend Engineer</i>"
    )


@router.message(Command("quota"))
async def cmd_quota(message: Message) -> None:
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
    quota = await get_quota(user)
    kb = None
    if not quota.is_subscribed:
        from bot.handlers.subscription import plan_picker_keyboard
        kb = plan_picker_keyboard()
    await message.answer(quota.summary(), reply_markup=kb)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    support_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text="🌐 Visit website",
                url="https://techinterviewcoach.net/",
            )],
            [InlineKeyboardButton(
                text="🐞 Send feedback / report a bug",
                callback_data="support:feedback",
            )],
        ]
    )
    await message.answer(
        "<b>How it works</b>\n"
        "1. /start a new session\n"
        "2. Tell me the position (and optionally paste the vacancy)\n"
        "3. Listen to each question 🎙 and reply with a voice message\n"
        "4. Get instant feedback\n\n"
        "<b>Commands</b>\n"
        "/start — new session\n"
        "/next — go to the next question\n"
        "/retry — re-answer the current question (up to 3 attempts)\n"
        "/skip — skip vacancy or current question\n"
        "/newrole — switch to a different position\n"
        "/stats — progress chart and trend\n"
        "/subscribe — upgrade to Pro (100 questions/month)\n"
        "/feedback — send feedback or report a bug\n\n"
        "🌐 <b>Website:</b> https://techinterviewcoach.net/",
        reply_markup=support_kb,
    )


@router.message(InterviewStates.waiting_position, F.text)
async def receive_position(message: Message, state: FSMContext) -> None:
    position = message.text.strip()
    await state.update_data(position=position)
    await state.set_state(InterviewStates.waiting_vacancy)
    await message.answer(
        "Got it. If you have the <b>vacancy description</b>, paste it now so I can "
        "tailor the questions.\n\nOtherwise send /skip."
    )


@router.message(InterviewStates.waiting_vacancy, Command("skip"))
async def skip_vacancy(message: Message, state: FSMContext, bot: Bot) -> None:
    await _begin_session(message, state, bot, vacancy=None)


@router.message(InterviewStates.waiting_vacancy, F.text)
async def receive_vacancy(message: Message, state: FSMContext, bot: Bot) -> None:
    await _begin_session(message, state, bot, vacancy=message.text.strip())


def _paywall_text(quota) -> str:
    """Standard message shown when a user has no questions left."""
    return (
        "⛔ <b>You've used all your available questions.</b>\n\n"
        + quota.summary()
        + "\n\n⭐ <b>Upgrade to Pro</b> for 100 questions/month — tap a plan below."
    )


async def _begin_session(
    message: Message, state: FSMContext, bot: Bot, vacancy: str | None
) -> None:
    data = await state.get_data()
    position = data["position"]

    # Enforce the paywall *before* spending time and OpenAI calls generating
    # questions. A user with no quota gets parked in the paywalled state.
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )

    if not await has_questions_available(user):
        quota = await get_quota(user)
        async with async_session_factory() as db:
            await repo.increment_paywall_hit(db, user.id)
            await repo.log_event(db, "paywall_hit", user_id=user.id)
        await state.update_data(position=position, vacancy=vacancy)
        from bot.handlers.subscription import plan_picker_keyboard

        await message.answer(_paywall_text(quota), reply_markup=plan_picker_keyboard())
        await state.set_state(InterviewStates.paywalled)
        return

    await message.answer("🧠 Preparing your questions… this takes a few seconds.")

    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        already_asked = await repo.get_asked_question_texts(db, user.id, position)

    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        questions = await generate_questions(position, vacancy, exclude=already_asked)

    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        session = await repo.create_session(db, user.id, position, vacancy)
        rows = await repo.add_questions(db, session.id, questions)
        question_ids = [r.id for r in rows]

    await state.update_data(
        session_id=session.id,
        position=position,
        question_ids=question_ids,
        current_index=0,
        scores=[],
        categories={},
    )
    await state.set_state(InterviewStates.awaiting_answer)
    await message.answer(
        "Ready! Listen to each question and reply by voice. 🎙"
    )
    await _send_current_question(message, state, bot)


async def _append_new_batch(message: Message, state: FSMContext, bot: Bot) -> list[int]:
    """Generate the next batch of questions and append them to the current
    session, invisibly to the user. Returns the extended question_ids list."""
    data = await state.get_data()
    position = data["position"]
    vacancy = data.get("vacancy")
    session_id = data["session_id"]

    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        already_asked = await repo.get_asked_question_texts(db, user.id, position)

    async with ChatActionSender.record_voice(bot=bot, chat_id=message.chat.id):
        questions = await generate_questions(position, vacancy, exclude=already_asked)

    async with async_session_factory() as db:
        rows = await repo.add_questions(db, session_id, questions)
        new_ids = [r.id for r in rows]

    question_ids = data["question_ids"] + new_ids
    await state.update_data(question_ids=question_ids)
    return question_ids


async def _deliver_question_audio(
    message: Message,
    bot: Bot,
    question,
    question_id: int,
    caption: str,
) -> None:
    """Send the question as a Telegram voice message.

    Telegram Premium users can restrict who is allowed to send them voice
    messages. When that privacy setting is enabled, the API rejects sendVoice
    with VOICE_MESSAGES_FORBIDDEN, so the user never receives the question. In
    that case we fall back to a regular audio file, which is not affected by the
    voice-message privacy setting.
    """
    cached_file_id = question.audio_file_id
    async with ChatActionSender.record_voice(bot=bot, chat_id=message.chat.id):
        try:
            if cached_file_id:
                await message.answer_voice(cached_file_id, caption=caption)
            else:
                audio = await synthesize_voice(question.text)
                sent = await message.answer_voice(
                    BufferedInputFile(audio, filename="question.ogg"), caption=caption
                )
                if sent.voice:
                    async with async_session_factory() as db:
                        await repo.set_question_audio(db, question_id, sent.voice.file_id)
        except TelegramBadRequest as exc:
            if "VOICE_MESSAGES_FORBIDDEN" not in str(exc):
                raise
            log.info("voice_forbidden_audio_fallback", question_id=question_id)
            audio = await synthesize_voice(question.text)
            await message.answer_audio(
                BufferedInputFile(audio, filename="question.ogg"), caption=caption
            )


async def _send_current_question(
    message: Message, state: FSMContext, bot: Bot, check_quota: bool = True
) -> None:
    data = await state.get_data()
    index = data["current_index"]
    question_ids = data["question_ids"]

    # --- Quota check (skipped on retries — the question is already paid for) ---
    balance_line = ""
    if check_quota:
        async with async_session_factory() as db:
            user = await repo.get_or_create_user(
                db, message.from_user.id,
                username=message.from_user.username,
                first_name=message.from_user.first_name,
            )

        quota = await get_quota(user)
        if quota.available <= 0:
            async with async_session_factory() as db:
                await repo.increment_paywall_hit(db, user.id)
                await repo.log_event(db, "paywall_hit", user_id=user.id)
                await repo.end_session(db, data["session_id"])
            # Wrap up what they did this run before the paywall.
            scores = data.get("scores", [])
            if scores:
                await message.answer(
                    format_summary(
                        data["position"], scores, data.get("categories", {})
                    )
                )
            from bot.handlers.subscription import plan_picker_keyboard

            await message.answer(
                _paywall_text(quota), reply_markup=plan_picker_keyboard()
            )
            await state.set_state(InterviewStates.paywalled)
            return

        # Show the running balance right on the question so users always know
        # how many questions they have left, without a separate command.
        if quota.welcome_remaining > 0:
            n = quota.welcome_remaining
            balance_line = f"\n🎁 {n} free question{'s' if n != 1 else ''} left"
        else:
            n = quota.period_remaining
            reset_suffix = ""
            if quota.period_resets_at and n < quota.period_limit:
                reset_suffix = (
                    " · resets "
                    + quota.period_resets_at.strftime("%-d %b %H:%M UTC")
                )
            balance_line = (
                f"\n🎟 {n} question{'s' if n != 1 else ''} left this "
                f"{quota.period_label}{reset_suffix}"
            )

    # Top up the batch invisibly once the user reaches the end of the prepared
    # questions, so the flow feels continuous.
    if index >= len(question_ids):
        question_ids = await _append_new_batch(message, state, bot)

    question_id = question_ids[index]

    async with async_session_factory() as db:
        question = await repo.get_question(db, question_id)

    caption = f"🎙 <b>Question {index + 1}</b>{balance_line}"

    await _deliver_question_audio(message, bot, question, question_id, caption)

    await message.answer("Reply with a voice message when you're ready. 🎤")


@router.message(InterviewStates.awaiting_answer, Command("skip"))
async def skip_question(message: Message, state: FSMContext, bot: Bot) -> None:
    await message.answer("Skipping this one. ⏭")
    await _advance(message, state, bot)


@router.message(InterviewStates.awaiting_answer, F.voice)
async def receive_answer(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()

    # --- Anti-spam: honour any active cooldown before doing any work ---------
    now = time.time()
    cooldown_until = data.get("empty_cooldown_until", 0)
    if now < cooldown_until:
        wait = int(cooldown_until - now) + 1
        await message.answer(
            f"⏳ Let's slow down. Please wait {wait}s, then record a proper answer. 🎤"
        )
        return

    if message.voice.duration > settings.max_answer_seconds:
        await message.answer(
            f"That's a bit long (max {settings.max_answer_seconds}s). "
            "Please answer more concisely."
        )
        return

    index = data["current_index"]
    question_ids = data["question_ids"]
    question_id = question_ids[index]

    # Very short clips are almost always silence/mis-taps — skip the STT call.
    too_short = message.voice.duration < MIN_VOICE_SECONDS

    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        if too_short:
            transcript = ""
        else:
            file = await bot.get_file(message.voice.file_id)
            buffer = await bot.download_file(file.file_path)
            audio_bytes = buffer.read()
            transcript = await transcribe(audio_bytes)

    # --- Empty / inaudible answer: do NOT evaluate, ask to retry -------------
    if not transcript.strip():
        empty_attempts = data.get("empty_attempts", 0) + 1
        if empty_attempts >= EMPTY_MAX:
            await state.update_data(
                empty_attempts=0,
                empty_cooldown_until=now + EMPTY_COOLDOWN_SECONDS,
            )
            await message.answer(
                "🔇 Still nothing audible. Check your microphone and speak clearly. "
                f"Please try again in {EMPTY_COOLDOWN_SECONDS}s. 🎤"
            )
        else:
            await state.update_data(empty_attempts=empty_attempts)
            await message.answer(
                "🔇 I couldn't hear an answer in that recording. "
                "Please record it again. 🎤"
            )
        return

    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        async with async_session_factory() as db:
            question = await repo.get_question(db, question_id)
            feedback = await analyse_answer(
                position=data["position"],
                question=question.text,
                category=question.category,
                difficulty=question.difficulty,
                transcript=transcript,
            )
            score = int(feedback.get("score", 0))
            await repo.save_answer(db, question_id, transcript, feedback, score)
            category = question.category

    # Track attempts + running stats in FSM. A retry re-answers the same
    # question (same index), so overwrite the previous score instead of adding
    # a new one — keeps the session average and quota accounting correct.
    prev_index = data.get("answered_index")
    is_retry = prev_index == index
    attempts = (data.get("attempts", 0) + 1) if is_retry else 1

    scores = data.get("scores", [])
    categories = data.get("categories", {})
    cat_list = categories.setdefault(category, [])
    if is_retry and scores:
        scores[-1] = score
        if cat_list:
            cat_list[-1] = score
        else:
            cat_list.append(score)
    else:
        scores.append(score)
        cat_list.append(score)
    await state.update_data(
        scores=scores,
        categories=categories,
        answered_index=index,
        attempts=attempts,
        empty_attempts=0,
        empty_cooldown_until=0,
    )

    from html import escape as _html_escape
    heard = _html_escape(transcript[:400]) or "(nothing recognised)"
    await message.answer(f"📝 <i>Heard:</i> {heard}")
    example_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text="💡 Show example answer",
                callback_data=f"example:{question_id}",
            )]
        ]
    )
    await message.answer(format_feedback(feedback, index + 1), reply_markup=example_kb)

    # Don't auto-advance. Offer a retry (up to MAX_ATTEMPTS) or moving on to a
    # seamless next question. Totals are hidden so the flow feels continuous.
    await state.set_state(InterviewStates.awaiting_next)

    await _send_attempt_prompt(message, attempts)


async def _send_attempt_prompt(message: Message, attempts: int) -> None:
    """Remind the user of their retry/next options after an answer."""
    if attempts >= MAX_ATTEMPTS:
        await message.answer(
            f"That was attempt {attempts}/{MAX_ATTEMPTS}. "
            "▶️ /next to continue."
        )
    else:
        tries_left = MAX_ATTEMPTS - attempts
        await message.answer(
            f"Attempt {attempts}/{MAX_ATTEMPTS}. "
            f"🔁 /retry to answer again ({tries_left} left), "
            "▶️ /next to continue."
        )


@router.message(InterviewStates.awaiting_next, Command("retry"))
async def cmd_retry_question(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    attempts = data.get("attempts", 0)
    if attempts >= MAX_ATTEMPTS:
        await message.answer(
            f"You've used all {MAX_ATTEMPTS} attempts for this question. "
            "▶️ Send /next to continue."
        )
        return
    await state.set_state(InterviewStates.awaiting_answer)
    await message.answer(
        f"Attempt {attempts + 1}/{MAX_ATTEMPTS} — reply with a new voice message. 🔁"
    )
    await _send_current_question(message, state, bot, check_quota=False)


@router.message(InterviewStates.awaiting_next, Command("next"))
async def cmd_next_question(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    next_index = data["current_index"] + 1
    await state.update_data(current_index=next_index)
    await state.set_state(InterviewStates.awaiting_answer)
    # _send_current_question tops up the batch invisibly and enforces the paywall.
    await _send_current_question(message, state, bot)


@router.message(InterviewStates.awaiting_next, F.text)
async def awaiting_next_text(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("attempts", 0) >= MAX_ATTEMPTS:
        await message.answer("Send /next to continue.")
    else:
        await message.answer(
            "Send /retry to answer again, or /next to continue."
        )


async def _resume_from_paywall(message: Message, state: FSMContext, bot: Bot) -> None:
    """Re-check quota after a paywall and continue if the user can now proceed.

    A user parked in the ``paywalled`` state may have been upgraded to Pro or
    granted bonus questions from the admin panel. On their next action we
    re-check the quota and, if questions are available again, start a fresh
    batch for the same position so they continue seamlessly.
    """
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )

    if not await has_questions_available(user):
        quota = await get_quota(user)
        await message.answer(
            "You don't have any questions available yet.\n\n"
            + quota.summary()
            + "\n\nUpgrade with /subscribe, then send /next."
        )
        return

    await message.answer("✅ You're all set — let's continue! 🎙")
    await _begin_session(message, state, bot, vacancy=None)


@router.message(InterviewStates.paywalled, Command("next"))
async def cmd_paywall_continue(message: Message, state: FSMContext, bot: Bot) -> None:
    await _resume_from_paywall(message, state, bot)


@router.message(InterviewStates.paywalled, F.voice)
async def paywall_voice(message: Message, state: FSMContext, bot: Bot) -> None:
    await _resume_from_paywall(message, state, bot)


@router.message(InterviewStates.paywalled, F.text & ~F.text.startswith("/"))
async def paywall_text(message: Message, state: FSMContext, bot: Bot) -> None:
    await _resume_from_paywall(message, state, bot)


@router.callback_query(F.data.startswith("example:"))
async def cb_example_answer(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    question_id = int(callback.data.split(":", 1)[1])
    async with async_session_factory() as db:
        question = await repo.get_question(db, question_id)
    data = await state.get_data()
    async with ChatActionSender.typing(bot=bot, chat_id=callback.message.chat.id):
        example = await generate_example_answer(
            position=data.get("position", ""),
            question=question.text,
            category=question.category,
            difficulty=question.difficulty,
        )
    await callback.message.answer(f"💡 <b>Example answer:</b>\n\n{example}")

    # Re-show the retry/next options so the user still knows how to proceed,
    # but only while they're actually parked awaiting the next question.
    if await state.get_state() == InterviewStates.awaiting_next.state:
        await _send_attempt_prompt(callback.message, data.get("attempts", 0))


@router.callback_query(F.data == "more_questions")
async def cb_more_questions(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    data = await state.get_data()
    position = data["position"]
    vacancy = data.get("vacancy")
    message = callback.message
    user_tg_id = callback.from_user.id
    _username = callback.from_user.username
    _first_name = callback.from_user.first_name

    await message.answer("🧠 Generating new questions… this takes a few seconds.")

    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, user_tg_id, username=_username, first_name=_first_name
        )
        already_asked = await repo.get_asked_question_texts(db, user.id, position)

    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        questions = await generate_questions(position, vacancy, exclude=already_asked)

    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, user_tg_id, username=_username, first_name=_first_name
        )
        session = await repo.create_session(db, user.id, position, vacancy)
        rows = await repo.add_questions(db, session.id, questions)
        question_ids = [r.id for r in rows]

    await state.update_data(
        session_id=session.id,
        question_ids=question_ids,
        current_index=0,
    )
    await state.set_state(InterviewStates.awaiting_answer)
    await message.answer(f"Ready! {len(question_ids)} more questions on <b>{position}</b>. 🎙")
    await _send_current_question(message, state, bot)


@router.callback_query(F.data == "change_role")
async def cb_change_role(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    await state.clear()
    await state.set_state(InterviewStates.waiting_position)
    await callback.message.answer("What position would you like to practice for now?")


@router.message(Command("newrole"))
async def cmd_newrole(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(InterviewStates.waiting_position)
    await message.answer("What position would you like to practice for?")


async def _advance(message: Message, state: FSMContext, bot: Bot) -> None:
    """Used only by /skip — jumps straight to the next question."""
    data = await state.get_data()
    index = data["current_index"] + 1
    await state.update_data(current_index=index)
    await state.set_state(InterviewStates.awaiting_answer)
    await message.answer("Moving on! 🎙")
    # _send_current_question tops up the batch invisibly and enforces the paywall.
    await _send_current_question(message, state, bot)


async def _finish_session(message: Message, state: FSMContext, bot: Bot | None = None) -> None:
    data = await state.get_data()
    async with async_session_factory() as db:
        await repo.end_session(db, data["session_id"])
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        _scores = data.get("scores", [1])
        _score_avg = round(sum(_scores) / max(len(_scores), 1), 1)
        await repo.log_event(db, "session_completed", user_id=user.id,
                             payload={"session_id": data["session_id"],
                                      "score_avg": _score_avg})

    await message.answer(
        format_summary(data["position"], data.get("scores", []), data.get("categories", {}))
    )

    # Offer to continue with more questions or change role
    await state.update_data(scores=[], categories={})
    await state.set_state(InterviewStates.awaiting_next)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="More questions ➕", callback_data="more_questions")],
            [InlineKeyboardButton(text="Change role 🔄", callback_data="change_role")],
        ]
    )
    await message.answer("What would you like to do next?", reply_markup=keyboard)


@router.message(InterviewStates.awaiting_answer, ~F.text.startswith("/"))
async def expect_voice(message: Message) -> None:
    await message.answer(
        "Please reply with a <b>voice message</b> 🎤 (or /skip)."
    )
