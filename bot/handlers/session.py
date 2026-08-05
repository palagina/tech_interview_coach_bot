from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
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


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    from sqlalchemy import select as sa_select

    from bot.db.models import Session as SessionModel
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        used = await repo.count_sessions_today(db, user.id)
        # Log new_user event on their very first session ever
        total_sessions = (
            await db.execute(
                sa_select(SessionModel).where(SessionModel.user_id == user.id)
            )
        ).scalars().all()
        if len(total_sessions) == 0:
            await repo.log_event(db, "new_user", user_id=user.id)

    if used >= settings.sessions_per_day:
        await message.answer(
            "You've reached today's practice limit "
            f"({settings.sessions_per_day} sessions). Come back tomorrow! 👋"
        )
        return

    await state.clear()
    await state.set_state(InterviewStates.waiting_position)
    await message.answer(
        "👋 <b>Welcome to your interview coach!</b>\n\n"
        "I'll ask you interview questions as voice messages. You reply by voice, "
        "and I'll give you feedback on your answers and English.\n\n"
        "🎁 <b>You start with 10 free questions.</b> After that:\n"
        "• 🆓 Free: 3 questions/week\n"
        "• ⭐ Pro: 100 questions/month — /subscribe\n\n"
        "Your answers are saved so questions never repeat.\n\n"
        "<b>What position are you preparing for?</b>\n"
        "e.g. <i>Senior Python Backend Engineer</i>"
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "<b>How it works</b>\n"
        "1. /start a new session\n"
        "2. Tell me the position (and optionally paste the vacancy)\n"
        "3. Listen to each question 🎙 and reply with a voice message\n"
        "4. Get instant feedback\n\n"
        "<b>Commands</b>\n"
        "/start — new session\n"
        "/next — go to the next question\n"
        "/skip — skip vacancy or current question\n"
        "/repeat — replay the current question\n"
        "/newrole — switch to a different position\n"
        "/cancel — stop the session\n"
        "/history — your last 10 sessions\n"
        "/stats — progress chart and trend\n"
        "/quota — check your question balance\n"
        "/subscribe — upgrade to Pro (50 questions/week)"
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    from aiogram.types import ReplyKeyboardRemove
    await state.clear()
    await message.answer(
        "Session cancelled. Send /start when you're ready. 👋",
        reply_markup=ReplyKeyboardRemove(),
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


async def _begin_session(
    message: Message, state: FSMContext, bot: Bot, vacancy: str | None
) -> None:
    data = await state.get_data()
    position = data["position"]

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
        f"Ready! I'll ask you <b>{len(question_ids)}</b> questions. "
        "Listen and reply by voice. 🎙"
    )
    await _send_current_question(message, state, bot)


async def _send_current_question(
    message: Message, state: FSMContext, bot: Bot
) -> None:
    data = await state.get_data()
    index = data["current_index"]
    question_ids = data["question_ids"]
    question_id = question_ids[index]

    # --- Quota check ---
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
        await message.answer(
            "⛔ <b>You've used all your available questions.</b>\n\n"
            + quota.summary()
            + "\n\nUpgrade to Pro for <b>100 questions/month</b> → /subscribe"
        )
        await state.clear()
        return

    async with async_session_factory() as db:
        question = await repo.get_question(db, question_id)
        cached_file_id = question.audio_file_id

    caption = f"🎙 <b>Question {index + 1}/{len(question_ids)}</b>"

    async with ChatActionSender.record_voice(bot=bot, chat_id=message.chat.id):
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

    await message.answer("Reply with a voice message when you're ready. 🎤")


@router.message(InterviewStates.awaiting_answer, Command("repeat"))
async def repeat_question(message: Message, state: FSMContext, bot: Bot) -> None:
    await _send_current_question(message, state, bot)


@router.message(InterviewStates.awaiting_answer, Command("skip"))
async def skip_question(message: Message, state: FSMContext, bot: Bot) -> None:
    await message.answer("Skipping this one. ⏭")
    await _advance(message, state, bot)


@router.message(InterviewStates.awaiting_answer, F.voice)
async def receive_answer(message: Message, state: FSMContext, bot: Bot) -> None:
    if message.voice.duration > settings.max_answer_seconds:
        await message.answer(
            f"That's a bit long (max {settings.max_answer_seconds}s). "
            "Please answer more concisely. Try /repeat."
        )
        return

    data = await state.get_data()
    index = data["current_index"]
    question_ids = data["question_ids"]
    question_id = question_ids[index]
    total = len(question_ids)

    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        file = await bot.get_file(message.voice.file_id)
        buffer = await bot.download_file(file.file_path)
        audio_bytes = buffer.read()

        transcript = await transcribe(audio_bytes)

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

    # Track running stats in FSM.
    scores = data.get("scores", [])
    scores.append(score)
    categories = data.get("categories", {})
    categories.setdefault(category, []).append(score)
    await state.update_data(scores=scores, categories=categories)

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
    await message.answer(format_feedback(feedback, index + 1, total), reply_markup=example_kb)

    # Don't auto-advance — let the user decide when they're ready.
    next_index = index + 1
    if next_index >= len(question_ids):
        await _finish_session(message, state, bot)
        return

    remaining = len(question_ids) - next_index
    await state.update_data(current_index=next_index)
    await state.set_state(InterviewStates.awaiting_next)
    await message.answer(
        f"({remaining} question{'s' if remaining != 1 else ''} left)"
        " — /next to continue, /cancel to stop."
    )


@router.message(InterviewStates.awaiting_next, Command("next"))
async def cmd_next_question(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.set_state(InterviewStates.awaiting_answer)
    await _send_current_question(message, state, bot)


@router.message(InterviewStates.awaiting_next, F.text)
async def awaiting_next_text(message: Message) -> None:
    await message.answer('Send /next to continue, or /cancel to stop.')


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
    question_ids = data["question_ids"]

    if index >= len(question_ids):
        await _finish_session(message, state, bot)
        return

    await state.update_data(current_index=index)
    await state.set_state(InterviewStates.awaiting_answer)
    await message.answer("Moving on! 🎙")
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


@router.message(InterviewStates.awaiting_answer)
async def expect_voice(message: Message) -> None:
    await message.answer(
        "Please reply with a <b>voice message</b> 🎤 (or /skip, /repeat)."
    )
