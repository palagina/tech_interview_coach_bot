"""Aiogram middleware that enforces the admin block kill-switch.

Blocked users must not be able to trigger any bot processing — no speech-to-text,
no TTS, and no AI generation. This outer middleware runs before any handler (and
before FSM state is resolved), looks the user up once, and drops the update with a
short static notice if they are blocked.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.db import repository as repo
from bot.db.engine import async_session_factory


class BlockCheckMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None:
            async with async_session_factory() as db:
                db_user = await repo.get_user_by_telegram_id(db, user.id)
            if db_user is not None and db_user.is_blocked:
                await self._notify(event)
                return None  # stop propagation — no handler runs
        return await handler(event, data)

    @staticmethod
    async def _notify(event: TelegramObject) -> None:
        text = "🚫 Your access to this bot has been suspended."
        if isinstance(event, CallbackQuery):
            await event.answer(text, show_alert=True)
        elif isinstance(event, Message):
            await event.answer(text)
