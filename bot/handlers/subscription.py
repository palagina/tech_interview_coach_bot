from datetime import UTC, datetime

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.logging_config import get_logger
from bot.services.quota import FREE_WEEKLY, PRO_MONTHLY, WELCOME_POOL, get_quota

log = get_logger(__name__)
settings = get_settings()
router = Router()

# Payload prefix used to identify our Pro invoices on payment callbacks.
_PRO_PAYLOAD_PREFIX = "pro"

# Telegram Stars recurring subscriptions must use a 30-day period (2 592 000s).
_SUBSCRIPTION_PERIOD_SECONDS = 30 * 24 * 60 * 60


@router.message(Command("quota"))
async def cmd_quota(message: Message) -> None:
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )

    quota = await get_quota(user)
    tier = "⭐ Pro subscriber" if quota.is_subscribed else "🆓 Free"

    lines = [
        "<b>📊 Your question quota</b>",
        f"Tier: {tier}",
        "",
        quota.summary(),
        "",
        f"Total questions answered: <b>{quota.total_answered}</b>",
    ]
    await message.answer("\n".join(lines))


@router.message(Command("subscribe"))
async def cmd_subscribe(message: Message, bot: Bot) -> None:
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )

    quota = await get_quota(user)
    if quota.is_subscribed:
        await message.answer(
            "✅ You're already a <b>Pro subscriber</b>!\n\n"
            f"You have <b>{PRO_MONTHLY} questions/month</b>. "
            "Use /quota to check your balance.\n\n"
            "<i>Manage or cancel anytime from your Telegram "
            "Settings → My Stars.</i>"
        )
        return

    price = settings.pro_price_stars

    # A recurring subscription invoice link. Telegram bills the user every
    # 30 days automatically until they cancel in their Telegram settings.
    link = await bot.create_invoice_link(
        title="Interview Coach Pro",
        description=(
            f"{PRO_MONTHLY} interview questions every month. "
            "Auto-renews monthly — cancel anytime in Telegram."
        ),
        payload=f"{_PRO_PAYLOAD_PREFIX}:sub",
        currency="XTR",
        prices=[LabeledPrice(label="Pro — 1 month", amount=price)],
        subscription_period=_SUBSCRIPTION_PERIOD_SECONDS,
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"⭐ Subscribe — {price}★ / month", url=link)]
        ]
    )

    await message.answer(
        "<b>⭐ Upgrade to Pro</b>\n\n"
        f"🆓 <b>Free plan:</b>\n"
        f"  • {WELCOME_POOL} welcome questions (one-time)\n"
        f"  • Then {FREE_WEEKLY} questions per week\n\n"
        f"⭐ <b>Pro plan — {price}★ / month:</b>\n"
        f"  • {PRO_MONTHLY} questions per month\n"
        f"  • Uninterrupted practice\n"
        f"  • Auto-renews monthly, cancel anytime\n\n"
        "<i>Tap below to subscribe with Telegram Stars.</i>",
        reply_markup=keyboard,
    )


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery) -> None:
    # Stars payments must be approved within ~10s; nothing to validate here.
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message) -> None:
    payment = message.successful_payment

    # Recurring subscriptions report the exact next-charge date. Fall back to a
    # 30-day window for any non-subscription payment.
    expires_at: datetime | None = None
    if payment.subscription_expiration_date is not None:
        expires_at = payment.subscription_expiration_date
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)

    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        if expires_at is not None:
            await repo.grant_subscription(db, user.id, expires_at=expires_at)
        else:
            await repo.grant_subscription(db, user.id, days=settings.pro_period_days)
        await repo.log_event(
            db,
            "subscription_purchased",
            user_id=user.id,
            payload={
                "stars": payment.total_amount,
                "is_recurring": bool(payment.is_recurring),
                "is_first_recurring": bool(payment.is_first_recurring),
                "charge_id": payment.telegram_payment_charge_id,
            },
        )

    log.info(
        "subscription_purchased",
        user_id=user.id,
        stars=payment.total_amount,
        is_recurring=bool(payment.is_recurring),
        is_first_recurring=bool(payment.is_first_recurring),
    )

    # Silent auto-renewals: only greet on the first charge, thank on renewals.
    if payment.is_recurring and not payment.is_first_recurring:
        await message.answer("🔄 Your Pro subscription renewed — thanks! ⭐")
        return

    await message.answer(
        "✅ <b>Payment received — welcome to Pro!</b> ⭐\n\n"
        f"You now have <b>{PRO_MONTHLY} questions/month</b>. It auto-renews "
        "monthly — cancel anytime in Telegram Settings → My Stars.\n\n"
        "Send /next to keep practising, or /start a new session."
    )


