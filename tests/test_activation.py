"""Unit tests for the activation batch in bot/handlers/session.py.

Covers the pure helpers only — session sizing, role-button mapping and the
typed-first-answer gate. Handler flows need Telegram/DB and are not faked
here beyond what test_receive_answer.py already covers.
"""

from bot.handlers.session import (
    MAX_TYPED_ANSWER_CHARS,
    ROLE_BUTTONS,
    ROLE_POSITIONS,
    clean_typed_answer,
    role_keyboard,
    session_size_for,
)
from bot.services.quota import WELCOME_POOL, QuotaStatus


def _quota(**kwargs) -> QuotaStatus:
    defaults = {
        "welcome_remaining": WELCOME_POOL,
        "period_remaining": 3,
        "is_subscribed": False,
        "total_answered": 0,
        "period_answered": 0,
    }
    defaults.update(kwargs)
    return QuotaStatus(**defaults)


# --- session_size_for -------------------------------------------------------

def test_first_free_session_is_welcome_pool():
    # New free user: 5 welcome + 3 weekly available, session capped at 5 so
    # it can actually be finished before the paywall.
    assert session_size_for(_quota(), pro_questions_per_session=10) == 5


def test_returning_weekly_user_gets_three_question_session():
    quota = _quota(welcome_remaining=0, period_remaining=3, total_answered=8)
    assert session_size_for(quota, pro_questions_per_session=10) == 3


def test_partly_used_welcome_pool_caps_at_available():
    quota = _quota(welcome_remaining=2, period_remaining=0, total_answered=3)
    assert session_size_for(quota, pro_questions_per_session=10) == 2


def test_pro_session_uses_configured_size():
    quota = _quota(is_subscribed=True, welcome_remaining=0, period_remaining=97)
    assert session_size_for(quota, pro_questions_per_session=10) == 10
    assert session_size_for(quota, pro_questions_per_session=7) == 7


# --- role buttons -----------------------------------------------------------

def test_role_slugs_are_unique_and_mapped():
    slugs = [slug for slug, _label, _position in ROLE_BUTTONS]
    assert len(slugs) == len(set(slugs))
    assert set(ROLE_POSITIONS) == set(slugs)
    for slug, label, position in ROLE_BUTTONS:
        assert label
        assert position
        assert ROLE_POSITIONS[slug] == position


def test_role_keyboard_has_every_role_plus_custom():
    keyboard = role_keyboard()
    callback_data = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    for slug, _label, _position in ROLE_BUTTONS:
        assert f"role:{slug}" in callback_data
    assert "role:custom" in callback_data


# --- clean_typed_answer -----------------------------------------------------

def test_typed_answer_allowed_for_first_question():
    text = "  I have five years of backend experience.  "
    assert clean_typed_answer(0, text) == "I have five years of backend experience."


def test_typed_answer_rejected_after_first_question():
    assert clean_typed_answer(1, "I have five years of backend experience.") is None
    assert clean_typed_answer(4, "I have five years of backend experience.") is None


def test_typed_answer_rejected_when_too_short_or_empty():
    assert clean_typed_answer(0, "yes") is None
    assert clean_typed_answer(0, "   ") is None
    assert clean_typed_answer(0, "") is None
    assert clean_typed_answer(0, None) is None


def test_typed_answer_is_capped():
    cleaned = clean_typed_answer(0, "a" * (MAX_TYPED_ANSWER_CHARS + 500))
    assert cleaned is not None
    assert len(cleaned) == MAX_TYPED_ANSWER_CHARS
