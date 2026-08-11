"""
Unit tests for the empty-audio / anti-spam branches of receive_answer.

These branches all return before touching the database, so only the bot,
message and FSM context need to be faked.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.handlers import session as session_mod
from bot.handlers.session import (
    EMPTY_COOLDOWN_SECONDS,
    EMPTY_MAX,
    receive_answer,
)


class _DummyActionCM:
    """Stand-in for ChatActionSender.typing(...) — does nothing."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeState:
    def __init__(self, data=None):
        self._data = dict(data or {})
        self.state = None

    async def get_data(self):
        return dict(self._data)

    async def update_data(self, **kwargs):
        self._data.update(kwargs)
        return dict(self._data)

    async def set_state(self, state):
        self.state = state


def _make_message(duration: int = 3):
    message = MagicMock()
    message.voice.duration = duration
    message.voice.file_id = "file-123"
    message.chat.id = 999
    message.answer = AsyncMock()
    return message


def _answers(message) -> str:
    return " ".join(str(call.args[0]) for call in message.answer.call_args_list)


@pytest.fixture(autouse=True)
def _patch_action_sender():
    with patch.object(session_mod, "ChatActionSender") as sender:
        sender.typing.return_value = _DummyActionCM()
        yield sender


@pytest.mark.asyncio
async def test_short_clip_is_not_evaluated():
    message = _make_message(duration=0)  # below MIN_VOICE_SECONDS
    state = FakeState({"current_index": 0, "question_ids": [1], "position": "X"})
    bot = AsyncMock()

    with (
        patch.object(session_mod, "transcribe", new=AsyncMock()) as transcribe,
        patch.object(session_mod, "analyse_answer", new=AsyncMock()) as analyse,
    ):
        await receive_answer(message, state, bot)

    transcribe.assert_not_awaited()          # short clip skips STT entirely
    analyse.assert_not_awaited()             # nothing is evaluated
    assert state._data["empty_attempts"] == 1
    assert "couldn't hear" in _answers(message).lower()


@pytest.mark.asyncio
async def test_blank_transcript_is_not_evaluated():
    message = _make_message(duration=3)
    state = FakeState({"current_index": 0, "question_ids": [1], "position": "X"})
    bot = AsyncMock()

    with (
        patch.object(session_mod, "transcribe", new=AsyncMock(return_value="   ")),
        patch.object(session_mod, "analyse_answer", new=AsyncMock()) as analyse,
    ):
        await receive_answer(message, state, bot)

    analyse.assert_not_awaited()
    assert state._data["empty_attempts"] == 1


@pytest.mark.asyncio
async def test_repeated_empties_trigger_cooldown():
    message = _make_message(duration=3)
    state = FakeState(
        {
            "current_index": 0,
            "question_ids": [1],
            "position": "X",
            "empty_attempts": EMPTY_MAX - 1,
        }
    )
    bot = AsyncMock()

    with (
        patch.object(session_mod, "transcribe", new=AsyncMock(return_value="")),
        patch.object(session_mod, "analyse_answer", new=AsyncMock()) as analyse,
    ):
        await receive_answer(message, state, bot)

    analyse.assert_not_awaited()
    assert state._data["empty_attempts"] == 0           # counter reset
    assert state._data["empty_cooldown_until"] > 0       # cooldown armed
    assert str(EMPTY_COOLDOWN_SECONDS) in _answers(message)


@pytest.mark.asyncio
async def test_active_cooldown_blocks_before_any_work():
    import time

    message = _make_message(duration=3)
    state = FakeState(
        {
            "current_index": 0,
            "question_ids": [1],
            "position": "X",
            "empty_cooldown_until": time.time() + 100,
        }
    )
    bot = AsyncMock()

    with (
        patch.object(session_mod, "transcribe", new=AsyncMock()) as transcribe,
        patch.object(session_mod, "analyse_answer", new=AsyncMock()) as analyse,
    ):
        await receive_answer(message, state, bot)

    transcribe.assert_not_awaited()          # no STT while on cooldown
    analyse.assert_not_awaited()
    assert "slow down" in _answers(message).lower()
