import asyncio

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotCommand

from bot.config import get_settings
from bot.db.engine import init_db
from bot.handlers import router
from bot.logging_config import configure_logging, get_logger
from bot.middlewares import BlockCheckMiddleware
from bot.security import assert_secure_secrets
from bot.services.notifications import run_notification_loop

log = get_logger(__name__)

_COMMANDS = [
    BotCommand(command="start", description="Start a new interview session"),
    BotCommand(command="newrole", description="Switch to a different position"),
    BotCommand(command="skip", description="Skip the current question"),
    BotCommand(command="quota", description="Your plan and questions remaining"),
    BotCommand(command="subscribe", description="Upgrade to Pro (100 questions/month)"),
    BotCommand(command="stats", description="Progress chart and trend"),
    BotCommand(command="feedback", description="Send feedback or report a bug"),
    BotCommand(command="help", description="How to use this bot"),
]


async def main() -> None:
    configure_logging()
    assert_secure_secrets()
    settings = get_settings()

    await init_db()

    storage = RedisStorage.from_url(settings.redis_url)
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=storage)
    dp.include_router(router)

    # Enforce the admin block kill-switch before any handler runs.
    block_mw = BlockCheckMiddleware()
    dp.message.outer_middleware(block_mw)
    dp.callback_query.outer_middleware(block_mw)

    await bot.set_my_commands(_COMMANDS)
    log.info("bot_commands_set", count=len(_COMMANDS))

    # Profile texts shown on the bot's info page. Best-effort — a transient
    # Telegram error here should not stop the bot from starting.
    try:
        await bot.set_my_short_description(
            "AI mock interview coach. Practice by voice, get instant feedback. "
            "https://techinterviewcoach.net/"
        )
        await bot.set_my_description(
            "Practice technical interviews by speaking out loud. Get instant AI "
            "feedback, a score out of 10, and the ideal answer — right here in "
            "Telegram.\n\n"
            "🌐 Website: https://techinterviewcoach.net/\n"
            "Send /start to begin or /help for how it works."
        )
    except Exception:  # noqa: BLE001
        log.warning("bot_profile_update_failed", exc_info=True)

    log.info("bot_starting")
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        asyncio.create_task(run_notification_loop(bot))
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await storage.close()


if __name__ == "__main__":
    asyncio.run(main())
