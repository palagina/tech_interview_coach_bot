from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.db.engine import async_session_factory
from bot.db import repository as repo
from bot.services.quota import FREE_WEEKLY, SUB_WEEKLY, WELCOME_POOL, get_quota

router = Router()

# Replace this with your actual payment link / Telegram Stars invoice when ready.
PAYMENT_LINK = "https://t.me/TechInterviewCoach_bot"  # placeholder


@router.message(Command("quota"))
async def cmd_quota(message: Message) -> None:
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(db, message.from_user.id)

    quota = await get_quota(user)
    tier = "⭐ Pro subscriber" if quota.is_subscribed else "🆓 Free"

    lines = [
        f"<b>📊 Your question quota</b>",
        f"Tier: {tier}",
        "",
        quota.summary(),
        "",
        f"Total questions answered: <b>{quota.total_answered}</b>",
    ]
    await message.answer("\n".join(lines))


@router.message(Command("subscribe"))
async def cmd_subscribe(message: Message) -> None:
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(db, message.from_user.id)

    if user.is_subscribed:
        await message.answer(
            "✅ You're already a <b>Pro subscriber</b>!\n\n"
            f"You have <b>{SUB_WEEKLY} questions/week</b>. "
            "Use /quota to check your balance."
        )
        return

    await message.answer(
        "<b>⭐ Upgrade to Pro</b>\n\n"
        f"<b>Free plan:</b> {WELCOME_POOL} welcome questions, then {FREE_WEEKLY}/week\n"
        f"<b>Pro plan:</b> {WELCOME_POOL} welcome questions, then {SUB_WEEKLY}/week\n\n"
        "To subscribe, contact the bot admin or use the link below:\n"
        f"{PAYMENT_LINK}\n\n"
        "<i>Once payment is confirmed your account will be upgraded automatically.</i>"
    )
