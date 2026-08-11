"""User feedback / bug-report flow.

Users tap a button or send /feedback, type their message, and it is forwarded
to the owner (``ADMIN_CHAT_ID``) and stored in the database. The user's current
FSM state is preserved and restored so an in-progress interview is not lost.
"""

import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.handlers.states import SupportStates
from bot.logging_config import get_logger

log = get_logger(__name__)
settings = get_settings()
router = Router()

_UID_RE = re.compile(r"uid:(\d+)")

_PROMPT = (
    "🐞 <b>Send feedback or report a bug</b>\n\n"
    "Type your message below and I'll pass it straight to the team. "
    "Include what you were doing when something went wrong, if relevant.\n\n"
    "<i>Send /cancel to go back.</i>"
)


async def _start_feedback(state: FSMContext, prompt_target: Message) -> None:
    # Remember where the user was so we can drop them back after they're done.
    current = await state.get_state()
    await state.update_data(_prev_state=current)
    await state.set_state(SupportStates.waiting_feedback)
    await prompt_target.answer(_PROMPT)


@router.message(Command("feedback"))
async def cmd_feedback(message: Message, state: FSMContext) -> None:
    await _start_feedback(state, message)


@router.callback_query(F.data == "support:feedback")
async def cb_feedback(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await _start_feedback(state, callback.message)


@router.message(SupportStates.waiting_feedback, Command("cancel"))
async def cancel_feedback(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    prev = data.get("_prev_state")
    await state.set_state(prev)
    await message.answer("No problem — cancelled. 👍")


@router.message(SupportStates.waiting_feedback, F.text)
async def receive_feedback(message: Message, state: FSMContext, bot: Bot) -> None:
    text = (message.text or "").strip()

    data = await state.get_data()
    prev = data.get("_prev_state")

    user = message.from_user
    async with async_session_factory() as db:
        db_user = await repo.get_or_create_user(
            db, user.id, username=user.username, first_name=user.first_name
        )
        await repo.log_event(
            db,
            "user_feedback",
            user_id=db_user.id,
            payload={"text": text, "username": user.username},
        )

    # Forward to the owner, if configured.
    if settings.admin_chat_id is not None:
        handle = f"@{user.username}" if user.username else "(no username)"
        name = escape(user.first_name or "")
        forwarded = (
            "📩 <b>New feedback</b>\n"
            f"From: {name} {handle} · <code>{user.id}</code>\n\n"
            f"{escape(text)}\n\n"
            f"↩️ <i>Reply to this message to answer the user</i> · uid:{user.id}"
        )
        try:
            await bot.send_message(settings.admin_chat_id, forwarded)
        except Exception as exc:  # noqa: BLE001 - never fail the user on delivery
            log.error("feedback_forward_failed", error=str(exc))
    else:
        log.warning("feedback_no_admin_chat_id", user_id=db_user.id)

    # Restore the user's previous state so an interview can continue.
    await state.set_state(prev)
    await message.answer(
        "🙏 Thanks for your feedback — it's been sent to the team!\n\n"
        "You can keep going where you left off."
    )


@router.message(SupportStates.waiting_feedback)
async def feedback_non_text(message: Message) -> None:
    await message.answer(
        "Please send your feedback as a text message, or /cancel to go back."
    )


def _is_admin_reply(message: Message) -> bool:
    """Match only replies made by the owner to a forwarded feedback message."""
    if settings.admin_chat_id is None or message.chat.id != settings.admin_chat_id:
        return False
    reply = message.reply_to_message
    return bool(reply and reply.text and _UID_RE.search(reply.text))


@router.message(_is_admin_reply, F.text)
async def relay_admin_reply(message: Message, bot: Bot) -> None:
    """Send the owner's reply back to the original user, anonymously."""
    match = _UID_RE.search(message.reply_to_message.text or "")
    if not match:
        return
    target_id = int(match.group(1))
    reply_text = (message.text or "").strip()

    try:
        await bot.send_message(
            target_id,
            f"💬 <b>Reply from the team</b>\n\n{escape(reply_text)}",
        )
    except Exception as exc:  # noqa: BLE001 - surface delivery issues to the owner
        log.error("admin_reply_failed", target_id=target_id, error=str(exc))
        await message.reply("⚠️ Couldn't deliver that — the user may have blocked the bot.")
        return

    await message.reply("✅ Sent to the user.")
