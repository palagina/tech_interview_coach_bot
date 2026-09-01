from aiogram import Router

from bot.handlers.history import router as history_router
from bot.handlers.research import router as research_router
from bot.handlers.session import router as session_router
from bot.handlers.subscription import router as subscription_router
from bot.handlers.support import router as support_router

router = Router()
router.include_router(research_router)
router.include_router(support_router)
router.include_router(session_router)
router.include_router(history_router)
router.include_router(subscription_router)

__all__ = ["router"]
