from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.logging_config import get_logger
from bot.services.dodo_client import create_checkout_url
from bot.services.quota import FREE_WEEKLY, PRO_MONTHLY, WELCOME_POOL, get_quota

log = get_logger(__name__)
settings = get_settings()
router = Router()

_MONTHLY_LABEL = "$8.50/month"
_YEARLY_LABEL = "$75/year"


@router.message(Command("subscribe"))
async def cmd_subscribe(message: Message) -> None:
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db,
            message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )

    quota = await get_quota(user)
    if quota.is_subscribed:
        await message.answer(
            "✅ You're already a <b>Pro subscriber</b>!\n\n"
            f"You have <b>{PRO_MONTHLY} questions/month</b>. "
            "Use /quota to check your balance."
        )
        return

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"📅 Monthly — {_MONTHLY_LABEL}", callback_data="plan:monthly"
                ),
                InlineKeyboardButton(
                    text=f"📆 Yearly — {_YEARLY_LABEL}", callback_data="plan:yearly"
                ),
            ]
        ]
    )
    await message.answer(
        "<b>Upgrade to Pro</b>\n\n"
        f"🆓 <b>Free plan:</b>\n"
        f"  • {WELCOME_POOL} welcome questions (one-time)\n"
        f"  • Then {FREE_WEEKLY} questions per week\n\n"
        f"⭐ <b>Pro plan — {PRO_MONTHLY} questions/month:</b>\n"
        f"  • Uninterrupted practice sessions\n"
        f"  • Voice-to-text answers\n"
        f"  • AI feedback after every answer\n\n"
        "Choose a plan:",
        reply_markup=keyboard,
    )


@router.callback_query(F.data.in_({"plan:monthly", "plan:yearly"}))
async def on_plan_selected(callback: CallbackQuery) -> None:
    await callback.answer()
    plan = callback.data.split(":")[1]
    if plan == "monthly":
        product_id = settings.dodo_product_id_monthly
        label = _MONTHLY_LABEL
    else:
        product_id = settings.dodo_product_id_yearly
        label = _YEARLY_LABEL

    await callback.message.edit_text("⏳ Generating secure checkout link…")

    try:
        url = await create_checkout_url(
            telegram_id=callback.from_user.id,
            display_name=callback.from_user.full_name or f"User {callback.from_user.id}",
            product_id=product_id,
        )
    except Exception:
        log.exception("dodo_checkout_failed", user_id=callback.from_user.id)
        await callback.message.edit_text(
            "❌ Could not generate checkout link. Please try again later."
        )
        return

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=f"💳 Pay {label}", url=url)]]
    )
    await callback.message.edit_text(
        f"<b>Pro — {label}</b>\n\n"
        "Tap the button below to complete your payment securely.\n"
        "<i>Card, Apple Pay and Google Pay accepted.</i>",
        reply_markup=keyboard,
    )


