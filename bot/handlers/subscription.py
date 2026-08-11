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


def plan_picker_keyboard() -> InlineKeyboardMarkup:
    """Inline keyboard offering the monthly / yearly Pro plans.

    Shared by /subscribe and the paywall messages so the upgrade path is always
    a single tap away.
    """
    return InlineKeyboardMarkup(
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



async def send_plan_checkout(
    message: Message, telegram_id: int, full_name: str, plan: str, username: str | None = None
) -> None:
    """Generate a Dodo checkout link for `plan` and send it as a Pay button.

    Shared by the inline plan-picker callback and the website deep-link so the
    Telegram user id is always attached to the checkout metadata.
    """
    if plan == "yearly":
        product_id = settings.dodo_product_id_yearly
        label = _YEARLY_LABEL
    else:
        product_id = settings.dodo_product_id_monthly
        label = _MONTHLY_LABEL

    try:
        url = await create_checkout_url(
            telegram_id=telegram_id,
            display_name=full_name or f"User {telegram_id}",
            product_id=product_id,
            username=username,
        )
    except Exception:
        log.exception("dodo_checkout_failed", user_id=telegram_id)
        await message.answer(
            "❌ Could not generate checkout link. Please try again later."
        )
        return

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=f"💳 Pay {label}", url=url)]]
    )
    await message.answer(
        f"<b>Pro — {label}</b>\n\n"
        "Tap the button below to complete your payment securely.\n"
        "<i>Card, Apple Pay and Google Pay accepted.</i>",
        reply_markup=keyboard,
    )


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

    keyboard = plan_picker_keyboard()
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
    await callback.message.edit_text("⏳ Generating secure checkout link…")
    await send_plan_checkout(
        callback.message,
        telegram_id=callback.from_user.id,
        full_name=callback.from_user.full_name,
        plan=plan,
        username=callback.from_user.username,
    )


