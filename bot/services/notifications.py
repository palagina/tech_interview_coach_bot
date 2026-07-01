"""
Background task: sends weekly quota-reset notifications to free users.
Runs once per day; finds users whose 7-day window just became fresh.
"""

import asyncio

from aiogram import Bot

from bot.db.engine import async_session_factory
from bot.db import repository as repo
from bot.logging_config import get_logger
from bot.services.quota import FREE_WEEKLY

log = get_logger(__name__)

_CHECK_INTERVAL_SECONDS = 6 * 60 * 60  # run every 6 hours


async def _send_quota_notifications(bot: Bot) -> None:
    async with async_session_factory() as db:
        users = await repo.get_free_users_for_quota_notification(db)

    if not users:
        return

    log.info("quota_notifications_sending", count=len(users))
    for user in users:
        try:
            await bot.send_message(
                user.telegram_id,
                f"🎉 <b>Your weekly questions have reset!</b>\n\n"
                f"You have <b>{FREE_WEEKLY} new free questions</b> available this week.\n\n"
                f"Send /start to begin a new practice session.",
                parse_mode="HTML",
            )
            async with async_session_factory() as db:
                await repo.log_event(
                    db,
                    "quota_reset_notified",
                    user_id=user.id,
                    payload={"questions_granted": FREE_WEEKLY},
                )
            log.info("quota_notification_sent", user_id=user.id)
        except Exception as exc:  # noqa: BLE001
            # User may have blocked the bot — don't crash the loop
            log.warning("quota_notification_failed", user_id=user.id, error=str(exc))


async def run_notification_loop(bot: Bot) -> None:
    """Long-running background task started from main.py."""
    log.info("notification_loop_started")
    while True:
        try:
            await _send_quota_notifications(bot)
        except Exception as exc:  # noqa: BLE001
            log.error("notification_loop_error", error=str(exc))
        await asyncio.sleep(_CHECK_INTERVAL_SECONDS)
