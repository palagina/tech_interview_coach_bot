"""Automated customer-research interview.

Users who tap the "Start feedback" button (sent by scripts/outreach.py) are
walked through a short fixed sequence of open questions. Each answer is stored;
when all questions are answered the user is granted 1 month of Pro as a
thank-you and the full transcript is saved as a single BotEvent that
scripts/outreach.py can turn into a report.

The flow is state-scoped (ResearchStates.answering) so it never interferes with
the normal /start → session → voice-answer flow. The previous FSM state is
saved and restored, so a user mid-session is not disrupted.
"""

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.handlers.states import ResearchStates
from bot.logging_config import get_logger

log = get_logger(__name__)
settings = get_settings()
router = Router()

GRANT_DAYS = 30  # 1 month of Pro for completing the interview

# Open-ended, past-focused questions (Mom Test style — ask about behaviour, not
# hypotheticals). Keep them answerable asynchronously in a sentence or two.
QUESTIONS = [
    "1/5 — When you first tried the bot, were you actively preparing for a job "
    "interview? What was going on for you at the time?",
    "2/5 — What made you open it that first time — what did you hope it would do "
    "for you?",
    "3/5 — You didn't keep using it. What made you stop or not come back?",
    "4/5 — Where do you prepare for interviews now instead (ChatGPT, YouTube, a "
    "friend, nothing…)? Why that?",
    "5/5 — If you could change one thing to make it genuinely useful for you, "
    "what would it be?",
]

_INTRO = (
    "🙏 Thank you! Just <b>5 quick questions</b> — reply to each in your own "
    "words (a sentence or two is perfect). Honest and critical is most useful.\n\n"
    "Send /cancel anytime to stop."
)


async def _start(state: FSMContext, target: Message) -> None:
    current = await state.get_state()
    await state.update_data(_prev_state=current, q_index=0, answers=[])
    await state.set_state(ResearchStates.answering)
    await target.answer(_INTRO)
    await target.answer(QUESTIONS[0])


@router.callback_query(F.data == "research:start")
async def cb_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await _start(state, callback.message)


@router.message(Command("interview"))
async def cmd_start(message: Message, state: FSMContext) -> None:
    await _start(state, message)


@router.message(ResearchStates.answering, Command("cancel"))
async def cancel(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.set_state(data.get("_prev_state"))
    await message.answer("No problem — stopped. Thanks anyway! 👍")


@router.message(ResearchStates.answering, F.text)
async def receive_answer(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    q_index: int = data.get("q_index", 0)
    answers: list[str] = list(data.get("answers", []))
    answers.append((message.text or "").strip())

    # More questions to go — ask the next one.
    if q_index + 1 < len(QUESTIONS):
        await state.update_data(q_index=q_index + 1, answers=answers)
        await message.answer(QUESTIONS[q_index + 1])
        return

    # All questions answered — persist, reward, and finish.
    user = message.from_user
    transcript = [
        {"q": QUESTIONS[i], "a": answers[i]} for i in range(len(QUESTIONS))
    ]
    async with async_session_factory() as db:
        db_user = await repo.get_or_create_user(
            db, user.id, username=user.username, first_name=user.first_name
        )
        await repo.grant_subscription(db, db_user.id, days=GRANT_DAYS)
        await repo.log_event(
            db,
            "research_interview_completed",
            user_id=db_user.id,
            payload={"username": user.username, "transcript": transcript},
        )

    await state.set_state(data.get("_prev_state"))
    await message.answer(
        "🎉 That's everything — thank you so much!\n\n"
        "I've added <b>1 month of Pro free</b> to your account. "
        "Send /start whenever you'd like to practice. 🙌\n\n"
        "<i>If anything else comes to mind, use /feedback anytime.</i>"
    )
    log.info("research_interview_completed", user_id=db_user.id)

    # Notify the owner with the full transcript, best-effort.
    if settings.admin_chat_id is not None:
        from html import escape

        handle = f"@{user.username}" if user.username else "(no username)"
        lines = [
            "📝 <b>New feedback interview completed</b>",
            f"From: {escape(user.first_name or '')} {handle} · <code>{user.id}</code>",
            "",
        ]
        for qa in transcript:
            lines.append(f"<b>{escape(qa['q'])}</b>")
            lines.append(escape(qa["a"]) or "<i>(blank)</i>")
            lines.append("")
        try:
            await bot.send_message(settings.admin_chat_id, "\n".join(lines))
        except Exception as exc:  # noqa: BLE001 - never fail the user on delivery
            log.error("research_notify_failed", error=str(exc))


@router.message(ResearchStates.answering)
async def non_text(message: Message) -> None:
    await message.answer(
        "Please type your answer as text 🙏 (or /cancel to stop)."
    )
