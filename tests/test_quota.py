"""Unit tests for subscription-expiry logic in bot/services/quota.py."""

from datetime import UTC, datetime, timedelta

from bot.db.models import User
from bot.services.quota import is_pro


def _user(**kwargs) -> User:
    defaults = {
        "is_subscribed": False,
        "subscription_expires_at": None,
    }
    defaults.update(kwargs)
    return User(**defaults)


def test_not_subscribed_is_not_pro():
    assert is_pro(_user(is_subscribed=False)) is False


def test_permanent_grant_is_pro():
    # Admin comp: subscribed with no expiry never lapses.
    assert is_pro(_user(is_subscribed=True, subscription_expires_at=None)) is True


def test_active_paid_subscription_is_pro():
    future = datetime.now(UTC) + timedelta(days=5)
    assert is_pro(_user(is_subscribed=True, subscription_expires_at=future)) is True


def test_expired_paid_subscription_is_not_pro():
    past = datetime.now(UTC) - timedelta(minutes=1)
    assert is_pro(_user(is_subscribed=True, subscription_expires_at=past)) is False
