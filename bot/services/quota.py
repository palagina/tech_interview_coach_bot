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


def _pro_period_start(user: User, now: datetime) -> datetime:
    """Start of the current Pro allowance window.

    Pro gives a fresh ``PRO_MONTHLY`` questions from the moment the user
    subscribes — pre-subscription (free) usage never counts against it. The
    window is anchored at ``subscribed_at`` and advances in fixed 30-day periods
    so the allowance renews monthly for the life of the subscription (works for
    both monthly and yearly plans). Legacy Pro users with no ``subscribed_at``
    fall back to a rolling 30-day window.
    """
    started = user.subscribed_at
    if started is None:
        return now - timedelta(days=30)
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    if started > now:
        return started
    periods_elapsed = (now - started).days // 30
    return started + timedelta(days=periods_elapsed * 30)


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
    now = datetime.now(UTC)
    window_days = 30 if subscribed else 7
    async with async_session_factory() as db:
        total = await repo.count_total_answers(db, user.id)
        if subscribed:
            # Fresh 100 from the start of the subscription, ignoring any
            # questions used before upgrading. Anchored at subscribed_at and
            # renewed every 30 days.
            period_start = _pro_period_start(user, now)
            period_answered = await repo.count_answers_since(db, user.id, period_start)
            period_limit = PRO_MONTHLY
            period_resets_at = period_start + timedelta(days=window_days)
        else:
            period_answered = await repo.count_weekly_answers(db, user.id)
            period_limit = FREE_WEEKLY
            oldest = await repo.oldest_answer_in_window(db, user.id, window_days)
            period_resets_at = (
                (oldest + timedelta(days=window_days)) if oldest else None
            )

    bonus = user.bonus_questions or 0
    period_limit += bonus

    welcome_remaining = max(0, WELCOME_POOL - total)

    # Period quota only counts questions beyond the welcome pool.
    post_welcome = max(0, total - WELCOME_POOL)
    period_post = min(period_answered, post_welcome)
    period_remaining = max(0, period_limit - period_post)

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
