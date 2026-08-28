import json

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import select
from standardwebhooks import Webhook

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.db.models import BotEvent
from bot.logging_config import get_logger
from bot.services.quota import PRO_MONTHLY

log = get_logger(__name__)
settings = get_settings()

app = FastAPI()

# Events that activate/extend Pro access.
_GRANT_EVENTS = ("subscription.active", "subscription.renewed")
# Events that end access or indicate a problem the user should hear about.
_CANCEL_EVENTS = ("subscription.cancelled", "subscription.expired")
_FAILED_EVENTS = ("subscription.failed", "subscription.on_hold", "payment.failed")


def _plan_days(product_id: str) -> int:
    """Return subscription days based on Dodo product ID."""
    if product_id == settings.dodo_product_id_yearly:
        return 365
    return 30  # monthly fallback


async def _notify(telegram_id: int, text: str) -> None:
    """Best-effort Telegram DM to the user."""
    try:
        from aiogram import Bot
        from aiogram.exceptions import TelegramForbiddenError

        try:
            async with Bot(token=settings.bot_token) as bot:
                await bot.send_message(telegram_id, text, parse_mode="HTML")
        except TelegramForbiddenError:
            # User blocked/deleted the bot — flag them but keep the row.
            async with async_session_factory() as db:
                await repo.mark_bot_deleted(db, telegram_id)
            log.info("user_deleted_bot_detected", telegram_id=telegram_id)
    except Exception:
        log.exception("dodo_webhook_notify_failed", telegram_id=telegram_id)


@app.get("/health")
async def health() -> dict:
    return {"ok": True}


@app.post("/webhook/dodo")
async def webhook_dodo(request: Request) -> dict:
    raw_body = await request.body()
    headers = dict(request.headers)

    # Verify standardwebhooks signature (webhook-id / webhook-timestamp / webhook-signature).
    try:
        Webhook(settings.dodo_webhook_secret).verify(raw_body.decode(), headers)
    except Exception as exc:
        log.warning("dodo_webhook_invalid_signature", error=str(exc))
        raise HTTPException(status_code=400, detail="Invalid signature") from exc

    event = json.loads(raw_body)
    event_type: str = event.get("type", "")

    handled = _GRANT_EVENTS + _CANCEL_EVENTS + _FAILED_EVENTS
    if event_type not in handled:
        return {"ok": True}

    event_id: str = event.get("id", "") or headers.get("webhook-id", "")
    data: dict = event.get("data", {})
    metadata: dict = data.get("metadata") or {}
    telegram_user_id_str: str | None = metadata.get("telegram_user_id")
    product_id: str = data.get("product_id", "")
    subscription_id: str = data.get("subscription_id", "")

    if not telegram_user_id_str:
        log.warning("dodo_webhook_no_telegram_id", event_type=event_type)
        return {"ok": True}

    telegram_id = int(telegram_user_id_str)

    async with async_session_factory() as db:
        user = await repo.get_user_by_telegram_id(db, telegram_id)
        if user is None:
            log.warning("dodo_webhook_unknown_user", telegram_id=telegram_id)
            return {"ok": True}

        if event_type in _GRANT_EVENTS:
            days = _plan_days(product_id)
            # Idempotency: skip if this exact Dodo event was already processed.
            if event_id:
                dup = await db.execute(
                    select(BotEvent).where(
                        BotEvent.payload["dodo_event_id"].as_string() == event_id
                    ).limit(1)
                )
                already = dup.scalar_one_or_none()
            else:
                already = None
            if already:
                log.info("dodo_webhook_duplicate_skipped", event_id=event_id)
                return {"ok": True}
            await repo.grant_subscription(db, user.id, days=days)
            await repo.log_event(
                db,
                "subscription_activated",
                user_id=user.id,
                payload={
                    "dodo_event_id": event_id,
                    "event_type": event_type,
                    "product_id": product_id,
                    "subscription_id": subscription_id,
                },
            )
            log.info(
                "subscription_activated",
                telegram_id=telegram_id,
                days=days,
                event_type=event_type,
            )
            plan_label = "30-day" if days == 30 else "1-year"
            await _notify(
                telegram_id,
                "✅ <b>Payment confirmed — welcome to Pro!</b>\n\n"
                f"Your {plan_label} Pro subscription is now active.\n"
                f"You have <b>{PRO_MONTHLY} questions</b> available.\n\n"
                "Send /start to begin a new session, or /next to continue.",
            )

        elif event_type in _CANCEL_EVENTS:
            await repo.revoke_subscription(db, user.id)
            await repo.log_event(
                db,
                "subscription_ended",
                user_id=user.id,
                payload={
                    "event_type": event_type,
                    "product_id": product_id,
                    "subscription_id": subscription_id,
                },
            )
            log.info(
                "subscription_ended", telegram_id=telegram_id, event_type=event_type
            )
            if event_type == "subscription.expired":
                await _notify(
                    telegram_id,
                    "⌛ <b>Your Pro subscription has expired.</b>\n\n"
                    "You're back on the free plan. Renew anytime with /subscribe "
                    "to get 100 questions/month again.",
                )
            else:
                await _notify(
                    telegram_id,
                    "🚫 <b>Your Pro subscription was cancelled.</b>\n\n"
                    "You're back on the free plan. You can re-subscribe anytime "
                    "with /subscribe.",
                )

        else:  # _FAILED_EVENTS
            await repo.log_event(
                db,
                "subscription_payment_failed",
                user_id=user.id,
                payload={
                    "event_type": event_type,
                    "product_id": product_id,
                    "subscription_id": subscription_id,
                },
            )
            log.warning(
                "subscription_payment_failed",
                telegram_id=telegram_id,
                event_type=event_type,
            )
            await _notify(
                telegram_id,
                "⚠️ <b>Your payment didn't go through.</b>\n\n"
                "Your Pro subscription could not be activated. No charge was made.\n"
                "Please try again with /subscribe, or use a different payment method.",
            )

    return {"ok": True}

