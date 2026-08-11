"""
Quota logic:

Free users
  - Welcome pool: 5 questions (one-time, lifetime)
  - After that: 3 questions per rolling 7-day window

Pro subscribers
  - Welcome pool: 5 questions (one-time)
  - After that: 100 questions per rolling 30-day window
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.db.models import User

_settings = get_settings()

WELCOME_POOL = 5
FREE_WEEKLY = 3
PRO_MONTHLY = 100


def is_pro(user: User) -> bool:
    """Effective Pro status.

    A user is Pro when subscribed and either has no expiry (a permanent/manual
    admin grant) or the paid subscription has not lapsed yet.
    """
    if not user.is_subscribed:
        return False
    expires = user.subscription_expires_at
    return expires is None or expires > datetime.now(UTC)


@dataclass
class QuotaStatus:
    welcome_remaining: int   # questions left in the one-time welcome pool
    period_remaining: int    # questions left in the current week/month window
    is_subscribed: bool
    total_answered: int
    period_answered: int     # answered in the current rolling window
    bonus: int = 0           # admin-granted extra questions added to the period limit
    # when the oldest answer leaves the window
    period_resets_at: datetime | None = field(default=None)

    @property
    def available(self) -> int:
        return self.welcome_remaining + self.period_remaining

    @property
    def period_limit(self) -> int:
        base = PRO_MONTHLY if self.is_subscribed else FREE_WEEKLY
        return base + self.bonus

    @property
    def period_label(self) -> str:
        return "month" if self.is_subscribed else "week"

    def summary(self) -> str:
        lines = []
        if self.welcome_remaining > 0:
            lines.append(
                f"🎁 Welcome pool: <b>{self.welcome_remaining}</b> question"
                f"{'s' if self.welcome_remaining != 1 else ''} remaining"
            )
        period_line = (
            f"📅 This {self.period_label}: "
            f"<b>{self.period_remaining}/{self.period_limit}</b> questions remaining"
        )
        if self.period_resets_at and self.period_remaining < self.period_limit:
            reset_str = self.period_resets_at.strftime("%-d %b at %H:%M UTC")
            period_line += f" · resets <i>{reset_str}</i>"
        lines.append(period_line)
        if not self.is_subscribed:
            lines.append(
                f"\n<i>Upgrade to Pro for {PRO_MONTHLY} questions/month — /subscribe</i>"
            )
        return "\n".join(lines)


async def get_quota(user: User) -> QuotaStatus:
    subscribed = is_pro(user)
    window_days = 30 if subscribed else 7
    async with async_session_factory() as db:
        total = await repo.count_total_answers(db, user.id)
        if subscribed:
            period_answered = await repo.count_monthly_answers(db, user.id)
            period_limit = PRO_MONTHLY
        else:
            period_answered = await repo.count_weekly_answers(db, user.id)
            period_limit = FREE_WEEKLY
        oldest = await repo.oldest_answer_in_window(db, user.id, window_days)

    bonus = user.bonus_questions or 0
    period_limit += bonus

    welcome_remaining = max(0, WELCOME_POOL - total)

    # Period quota only counts questions beyond the welcome pool.
    post_welcome = max(0, total - WELCOME_POOL)
    period_post = min(period_answered, post_welcome)
    period_remaining = max(0, period_limit - period_post)

    # When will the oldest answer in the window fall out? That's the reset moment.
    period_resets_at = (oldest + timedelta(days=window_days)) if oldest else None

    return QuotaStatus(
        welcome_remaining=welcome_remaining,
        period_remaining=period_remaining,
        is_subscribed=subscribed,
        total_answered=total,
        period_answered=period_answered,
        bonus=bonus,
        period_resets_at=period_resets_at,
    )


async def has_questions_available(user: User) -> bool:
    quota = await get_quota(user)
    return quota.available > 0
