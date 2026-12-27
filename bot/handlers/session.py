import html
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
from bot.services.quota import WELCOME_POOL, QuotaStatus, get_quota
from bot.services.stt import transcribe
from bot.services.tts import synthesize_voice

log = get_logger(__name__)
settings = get_settings()
router = Router()

# Maximum answer attempts allowed per question. Retries do not consume quota.
MAX_ATTEMPTS = 3

# Anti-spam for empty / inaudible voice messages. Voice notes shorter than this
# are treated as empty without spending a transcription call. After this many
# consecutive empties the user is put on a short cooldown to stop flooding.
MIN_VOICE_SECONDS = 1
EMPTY_MAX = 3
EMPTY_COOLDOWN_SECONDS = 15

# One-tap roles on /start: (slug, button label, position label used for
# question generation). Typing a position / job description stays available
# via "Type my own" or by just sending a text message.
ROLE_BUTTONS = [
    ("frontend", "Frontend", "Frontend Engineer"),
    ("backend", "Backend", "Backend Engineer"),
    ("fullstack", "Full-stack", "Full-stack Engineer"),
    ("data", "Data Engineer", "Data Engineer"),
    ("qa", "QA", "QA Engineer"),
    ("devops", "DevOps", "DevOps Engineer"),
    ("pm", "Product Manager", "Product Manager"),
]
ROLE_POSITIONS = {slug: position for slug, _label, position in ROLE_BUTTONS}

# Typed fallback for the first question only (see receive_typed_answer).
MIN_TYPED_ANSWER_CHARS = 10
MAX_TYPED_ANSWER_CHARS = 2000


def role_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text=label, callback_data=f"role:{slug}")
            for slug, label, _position in ROLE_BUTTONS[i : i + 2]
        ]
        for i in range(0, len(ROLE_BUTTONS), 2)
    ]
    rows.append(
        [InlineKeyboardButton(text="✍️ Type my own", callback_data="role:custom")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def session_size_for(quota: QuotaStatus, pro_questions_per_session: int) -> int:
    """Questions in one finishable session.

    Pro sessions use the configured size. Free sessions are capped at the
    welcome pool and at what the user can actually answer, so a first
    session is 5 questions and a returning weekly user gets a 3-question
    session — always completable before the paywall.
    """
    if quota.is_subscribed:
        return pro_questions_per_session
    return min(WELCOME_POOL, quota.available)


def clean_typed_answer(current_index: int, text: str | None) -> str | None:
    """Return the typed first answer, or None if the fallback doesn't apply.

    Only question 1 may be typed; later questions require voice. Very short
    texts are nudges/mis-taps, not answers.
    """
    if current_index != 0 or not text:
        return None
    cleaned = text.strip()[:MAX_TYPED_ANSWER_CHARS]
    if len(cleaned) < MIN_TYPED_ANSWER_CHARS:
        return None
    return cleaned


def _actor(message: Message, actor=None):
    """(telegram_id, username, first_name) for quota/DB lookups.

    Callback messages are sent by the bot, so handlers reached from a button
    must pass callback.from_user explicitly; message handlers use the sender.
    """
    user = actor if actor is not None else message.from_user
    return user.id, user.username, user.first_name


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

    # Any non-empty /start payload only ever comes from a link we control
    # (website buttons, ads), so log it to track click-throughs by source.
    if payload:
        async with async_session_factory() as db:
            referred_user = await repo.get_or_create_user(
                db, message.from_user.id,
                username=message.from_user.username,
                first_name=message.from_user.first_name,
            )
            await repo.log_event(
                db, "website_start", user_id=referred_user.id, payload={"source": payload}
            )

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
        "Your first session is <b>5 questions, about 10 minutes</b> — "
        "and the first one is easy.\n\n"
        f"{plan_line}\n\n"
        "<b>What position are you preparing for?</b> Tap a role to start "
        "right away, or type your own — job title plus, if you have it, the "
        "job description, all in one message.\n\n"
        "e.g. <i>Senior Python Backend Engineer — we use FastAPI, Postgres, "
        "AWS, looking for someone with 5+ years experience...</i>",
        reply_markup=role_keyboard(),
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
        "2. Tell me the position — job title plus any extra details or the "
        "job description, all in one message\n"
        "3. Listen to each question 🎙 and reply with a voice message\n"
        "4. Get instant feedback, then /next to keep going\n\n"
        "<b>Commands</b>\n"
        "/start — start a new session\n"
        "/next — continue with the next question\n"
        "/retry — re-answer the current question (up to 3 attempts)\n"
        "/skip — skip the current question\n"
        "/stats — progress chart and trend\n"
        "/subscribe — upgrade to Pro (100 questions/month)\n"
        "/feedback — send feedback or report a bug\n\n"
        "🌐 <b>Website:</b> https://techinterviewcoach.net/",
        reply_markup=support_kb,
    )


@router.message(InterviewStates.waiting_position, F.text)
async def receive_position(message: Message, state: FSMContext, bot: Bot) -> None:
    # Job title and any extra info (job description, requirements, etc.) all
    # come in as one message now — the full text is kept verbatim as the
    # position label and reused as the vacancy context for question tailoring.
    position = message.text.strip()
    await state.update_data(position=position)
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        # Never log the free-text position itself — only how it was given.
        await repo.log_event(
            db, "position_submitted", user_id=user.id, payload={"method": "text"}
        )
    await _begin_session(message, state, bot, vacancy=position)


@router.callback_query(F.data.startswith("role:"))
async def cb_role(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    slug = callback.data.split(":", 1)[1]
    if slug == "custom":
        await callback.message.edit_reply_markup(reply_markup=None)
        await state.set_state(InterviewStates.waiting_position)
        await callback.message.answer(
            "<b>What position are you preparing for?</b>\n"
            "Include the job title and, if you have it, the job description or "
            "any other details — all in one message."
        )
        return
    position = ROLE_POSITIONS.get(slug)
    if position is None:
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await state.update_data(position=position, vacancy=position)
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, callback.from_user.id,
            username=callback.from_user.username,
            first_name=callback.from_user.first_name,
        )
        await repo.log_event(
            db, "position_submitted", user_id=user.id,
            payload={"method": "button", "role": slug},
        )
    await _begin_session(
        callback.message, state, bot, vacancy=position, actor=callback.from_user
    )


def _paywall_text(quota) -> str:
    """Standard message shown when a user has no questions left."""
    return (
        "⛔ <b>You've used all your available questions.</b>\n\n"
        + quota.summary()
        + "\n\n⭐ <b>Upgrade to Pro</b> for 100 questions/month — tap a plan below."
    )


async def _begin_session(
    message: Message, state: FSMContext, bot: Bot, vacancy: str | None, actor=None
) -> None:
    data = await state.get_data()
    position = data["position"]
    tg_id, username, first_name = _actor(message, actor)

    # Enforce the paywall *before* spending time and OpenAI calls generating
    # questions. A user with no quota gets parked in the paywalled state.
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, tg_id, username=username, first_name=first_name
        )
    quota = await get_quota(user)

    if quota.available <= 0:
        async with async_session_factory() as db:
            await repo.increment_paywall_hit(db, user.id)
            await repo.log_event(db, "paywall_hit", user_id=user.id)
        await state.update_data(position=position, vacancy=vacancy)
        from bot.handlers.subscription import plan_picker_keyboard

        await message.answer(_paywall_text(quota), reply_markup=plan_picker_keyboard())
        await state.set_state(InterviewStates.paywalled)
        return

    session_size = session_size_for(quota, settings.questions_per_session)
    await message.answer("🧠 Preparing your questions… this takes a few seconds.")

    async with async_session_factory() as db:
        already_asked = await repo.get_asked_question_texts(db, user.id, position)

    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        questions = await generate_questions(
            position, vacancy, exclude=already_asked, n=session_size
        )

    async with async_session_factory() as db:
        session = await repo.create_session(db, user.id, position, vacancy)
        rows = await repo.add_questions(db, session.id, questions)
        question_ids = [r.id for r in rows]
        await repo.log_event(
            db, "session_started", user_id=user.id,
            payload={"session_size": session_size, "is_pro": quota.is_subscribed},
        )

    await state.update_data(
        session_id=session.id,
        position=position,
        vacancy=vacancy,
        question_ids=question_ids,
        session_size=session_size,
        current_index=0,
        scores=[],
        categories={},
        answered_index=None,
        attempts=0,
    )
    await state.set_state(InterviewStates.awaiting_answer)
    await message.answer(
        f"Ready! {session_size} question{'s' if session_size != 1 else ''} — "
        "listen to each one and reply by voice. 🎙"
    )
    await _send_current_question(message, state, bot, actor=actor)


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
                log.error(
                    "voice_question_failed_text_fallback",
                    question_id=question_id,
                    error=str(exc),
                )
                await _send_question_text(message, question, caption)
                return
            log.info("voice_forbidden_audio_fallback", question_id=question_id)
            try:
                audio = await synthesize_voice(question.text)
                await message.answer_audio(
                    BufferedInputFile(audio, filename="question.ogg"), caption=caption
                )
            except Exception as audio_exc:  # noqa: BLE001 - never break session
                log.error(
                    "audio_question_failed_text_fallback",
                    question_id=question_id,
                    error=str(audio_exc),
                )
                await _send_question_text(message, question, caption)
        except Exception as exc:  # noqa: BLE001 - TTS/send must not break session
            log.error(
                "voice_question_failed_text_fallback",
                question_id=question_id,
                error=str(exc),
            )
            await _send_question_text(message, question, caption)


async def _send_question_text(message: Message, question, caption: str) -> None:
    """Text fallback when voice delivery fails for any reason."""
    await message.answer(f"{caption}\n\n{html.escape(question.text)}")


async def _send_current_question(
    message: Message, state: FSMContext, bot: Bot,
    check_quota: bool = True, actor=None,
) -> None:
    data = await state.get_data()
    index = data["current_index"]
    question_ids = data["question_ids"]
    session_size = data.get("session_size") or len(question_ids)

    # Sessions are finishable: past the last question we wrap up with a
    # summary instead of appending another batch. (len(question_ids) can be
    # smaller than session_size if question generation fell back.)
    if index >= min(session_size, len(question_ids)):
        await _finish_session(message, state, bot, actor=actor)
        return

    # --- Quota check (skipped on retries — the question is already paid for) ---
    balance_line = ""
    if check_quota:
        tg_id, username, first_name = _actor(message, actor)
        async with async_session_factory() as db:
            user = await repo.get_or_create_user(
                db, tg_id, username=username, first_name=first_name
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

    question_id = question_ids[index]

    async with async_session_factory() as db:
        question = await repo.get_question(db, question_id)

    caption = f"🎙 <b>Question {index + 1}/{session_size}</b>{balance_line}"

    await _deliver_question_audio(message, bot, question, question_id, caption)

    if index == 0:
        await message.answer(
            "Reply with a voice message when you're ready 🎤 — or type your "
            "first answer if you can't talk right now."
        )
    else:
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

    await _process_answer(message, state, bot, transcript, typed=False)


@router.message(InterviewStates.awaiting_answer, F.text & ~F.text.startswith("/"))
async def receive_typed_answer(message: Message, state: FSMContext, bot: Bot) -> None:
    """Text fallback for question 1 only — voice stays the product, but the
    first feedback experience shouldn't require speaking aloud."""
    data = await state.get_data()
    index = data.get("current_index", 0)
    if index != 0:
        await message.answer(
            "Please reply with a <b>voice message</b> 🎤 (or /skip)."
        )
        return
    answer = clean_typed_answer(index, message.text)
    if answer is None:
        await message.answer(
            "Give me a sentence or two 🎤 — or reply with a voice message "
            "when you're ready."
        )
        return
    await _process_answer(message, state, bot, answer, typed=True)


async def _process_answer(
    message: Message, state: FSMContext, bot: Bot, transcript: str, typed: bool
) -> None:
    data = await state.get_data()
    index = data["current_index"]
    question_id = data["question_ids"][index]

    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        async with async_session_factory() as db:
            user = await repo.get_or_create_user(
                db, message.from_user.id,
                username=message.from_user.username,
                first_name=message.from_user.first_name,
            )
            total_before = await repo.count_total_answers(db, user.id)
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
            if total_before == 0:
                await repo.log_event(
                    db, "first_answer", user_id=user.id, payload={"typed": typed}
                )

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
    label = "Your answer" if typed else "Heard"
    await message.answer(f"📝 <i>{label}:</i> {heard}")
    example_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text="💡 Show example answer",
                callback_data=f"example:{question_id}",
            )]
        ]
    )
    feedback_text = format_feedback(feedback, index + 1)
    if typed:
        feedback_text += (
            "\n\n⌨️ That was typed — reply by voice next time and I'll also "
            "score your English clarity."
        )
    await message.answer(feedback_text, reply_markup=example_kb)

    # Don't auto-advance. Offer a retry (up to MAX_ATTEMPTS) or moving on to
    # the next question (or the session summary after the last one).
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
    session_size = data.get("session_size") or len(data.get("question_ids", []))
    if data["current_index"] >= session_size:
        # Session already finished — point at the buttons instead of
        # re-finishing and logging a duplicate summary.
        await message.answer(
            "That session is complete 🏁 — tap <b>More questions</b> above, "
            "or /start a new one."
        )
        return
    next_index = data["current_index"] + 1
    await state.update_data(current_index=next_index)
    if next_index >= session_size:
        await _finish_session(message, state, bot)
        return
    await state.set_state(InterviewStates.awaiting_answer)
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

    quota = await get_quota(user)
    if quota.available <= 0:
        await message.answer(
            "You don't have any questions available yet.\n\n"
            + quota.summary()
            + "\n\nUpgrade with /subscribe, then send /next."
        )
        return

    data = await state.get_data()
    await message.answer("✅ You're all set — let's continue! 🎙")
    await _begin_session(message, state, bot, vacancy=data.get("vacancy"))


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

    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, callback.from_user.id,
            username=callback.from_user.username,
            first_name=callback.from_user.first_name,
        )
    quota = await get_quota(user)
    if quota.available <= 0:
        async with async_session_factory() as db:
            await repo.increment_paywall_hit(db, user.id)
            await repo.log_event(db, "paywall_hit", user_id=user.id)
        from bot.handlers.subscription import plan_picker_keyboard

        await message.answer(_paywall_text(quota), reply_markup=plan_picker_keyboard())
        await state.set_state(InterviewStates.paywalled)
        return

    session_size = session_size_for(quota, settings.questions_per_session)
    await message.answer("🧠 Generating new questions… this takes a few seconds.")

    async with async_session_factory() as db:
        already_asked = await repo.get_asked_question_texts(db, user.id, position)

    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        questions = await generate_questions(
            position, vacancy, exclude=already_asked, n=session_size
        )

    async with async_session_factory() as db:
        session = await repo.create_session(db, user.id, position, vacancy)
        rows = await repo.add_questions(db, session.id, questions)
        question_ids = [r.id for r in rows]
        await repo.log_event(
            db, "session_started", user_id=user.id,
            payload={"session_size": session_size, "is_pro": quota.is_subscribed},
        )

    await state.update_data(
        session_id=session.id,
        question_ids=question_ids,
        session_size=session_size,
        current_index=0,
        scores=[],
        categories={},
        answered_index=None,
        attempts=0,
    )
    await state.set_state(InterviewStates.awaiting_answer)
    await message.answer(
        f"Ready! {session_size} more question{'s' if session_size != 1 else ''} "
        f"on <b>{position}</b>. 🎙"
    )
    await _send_current_question(message, state, bot, actor=callback.from_user)


@router.callback_query(F.data == "change_role")
async def cb_change_role(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    await state.clear()
    await state.set_state(InterviewStates.waiting_position)
    await callback.message.answer(
        "What position would you like to practice for now? Tap a role, or "
        "type your own — job title plus any extra details or job description "
        "in the same message.",
        reply_markup=role_keyboard(),
    )


async def _advance(message: Message, state: FSMContext, bot: Bot) -> None:
    """Used only by /skip — jumps straight to the next question."""
    data = await state.get_data()
    index = data["current_index"] + 1
    session_size = data.get("session_size") or len(data.get("question_ids", []))
    await state.update_data(current_index=index)
    if index >= session_size:
        await _finish_session(message, state, bot)
        return
    await state.set_state(InterviewStates.awaiting_answer)
    await message.answer("Moving on! 🎙")
    await _send_current_question(message, state, bot)


async def _finish_session(
    message: Message, state: FSMContext, bot: Bot | None = None, actor=None
) -> None:
    data = await state.get_data()
    tg_id, username, first_name = _actor(message, actor)
    scores = data.get("scores", [])
    async with async_session_factory() as db:
        await repo.end_session(db, data["session_id"])
        user = await repo.get_or_create_user(
            db, tg_id, username=username, first_name=first_name
        )
        _score_avg = round(sum(scores) / len(scores), 1) if scores else 0
        payload = {
            "session_id": data["session_id"],
            "score_avg": _score_avg,
            "answered": len(scores),
        }
        await repo.log_event(db, "session_completed", user_id=user.id, payload=payload)
        await repo.log_event(db, "session_finished", user_id=user.id, payload=payload)
    quota = await get_quota(user)

    await message.answer(
        format_summary(data["position"], scores, data.get("categories", {}))
    )
    if not quota.is_subscribed and quota.available > 0:
        n = quota.available
        await message.answer(
            f"🎟 You still have <b>{n} free question{'s' if n != 1 else ''}</b> "
            "available this week — tap <b>More questions</b> to keep going."
        )

    # Offer to continue with more questions or change role. current_index is
    # parked at session_size so a stray /next doesn't re-finish the session.
    session_size = data.get("session_size") or len(data.get("question_ids", []))
    await state.update_data(
        scores=[], categories={}, current_index=session_size,
        answered_index=None, attempts=0,
    )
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
