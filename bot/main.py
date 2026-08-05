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
from bot.security import assert_secure_secrets
from bot.services.notifications import run_notification_loop

log = get_logger(__name__)

_COMMANDS = [
    BotCommand(command="start", description="Start a new interview session"),
    BotCommand(command="newrole", description="Switch to a different position"),
    BotCommand(command="skip", description="Skip the current question"),
    BotCommand(command="repeat", description="Replay the current question"),
    BotCommand(command="cancel", description="Stop the current session"),
    BotCommand(command="quota", description="Check your question balance"),
    BotCommand(command="subscribe", description="Upgrade to Pro (100 questions/month)"),
    BotCommand(command="history", description="Your last 10 sessions"),
    BotCommand(command="stats", description="Progress chart and trend"),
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

    await bot.set_my_commands(_COMMANDS)
    log.info("bot_commands_set", count=len(_COMMANDS))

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
