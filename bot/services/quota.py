"""
Quota logic:

Free users
  - Welcome pool: 10 questions (one-time, lifetime)
  - After that: 3 questions per rolling 7-day window

Subscribed users
  - Welcome pool: 10 questions (one-time)
  - After that: 50 questions per rolling 7-day window
"""

from dataclasses import dataclass

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.db.models import User

_settings = get_settings()

WELCOME_POOL = 10
FREE_WEEKLY = 3
SUB_WEEKLY = 50


@dataclass
class QuotaStatus:
    welcome_remaining: int   # questions left in the one-time welcome pool
    weekly_remaining: int    # questions left in the current weekly window
    is_subscribed: bool
    total_answered: int
    weekly_answered: int

    @property
    def available(self) -> int:
        return self.welcome_remaining + self.weekly_remaining

    @property
    def weekly_limit(self) -> int:
        return SUB_WEEKLY if self.is_subscribed else FREE_WEEKLY

    def summary(self) -> str:
        lines = []
        if self.welcome_remaining > 0:
            lines.append(
                f"🎁 Welcome pool: <b>{self.welcome_remaining}</b> question"
                f"{'s' if self.welcome_remaining != 1 else ''} remaining"
            )
        lines.append(
            f"📅 This week: <b>{self.weekly_remaining}/{self.weekly_limit}</b> questions remaining"
        )
        if not self.is_subscribed:
            lines.append(
                "\n<i>Upgrade to Pro for 50 questions/week — /subscribe</i>"
            )
        return "\n".join(lines)


async def get_quota(user: User) -> QuotaStatus:
    async with async_session_factory() as db:
        total = await repo.count_total_answers(db, user.id)
        weekly = await repo.count_weekly_answers(db, user.id)

    welcome_remaining = max(0, WELCOME_POOL - total)

    # Weekly quota only counts questions beyond the welcome pool.
    post_welcome = max(0, total - WELCOME_POOL)
    weekly_limit = SUB_WEEKLY if user.is_subscribed else FREE_WEEKLY
    # Weekly window: questions answered this week that are post-welcome.
    weekly_post = min(weekly, post_welcome)
    weekly_remaining = max(0, weekly_limit - weekly_post)

    return QuotaStatus(
        welcome_remaining=welcome_remaining,
        weekly_remaining=weekly_remaining,
        is_subscribed=user.is_subscribed,
        total_answered=total,
        weekly_answered=weekly,
    )


async def has_questions_available(user: User) -> bool:
    quota = await get_quota(user)
    return quota.available > 0
