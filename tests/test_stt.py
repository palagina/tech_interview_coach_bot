"""
Unit tests for bot/services/stt.py

Whisper is mocked — no API key or audio file needed.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.services.stt import transcribe


def _patch_transcribe(return_value=None, side_effect=None):
    mock_client = MagicMock()
    mock_client.audio.transcriptions.create = AsyncMock(
        return_value=return_value, side_effect=side_effect
    )
    return patch("bot.services.stt.get_client", return_value=mock_client)


@pytest.mark.asyncio
async def test_transcribe_returns_text():
    with _patch_transcribe(return_value="Hello, this is my answer."):
        result = await transcribe(b"fake-audio-bytes")

    assert result == "Hello, this is my answer."


@pytest.mark.asyncio
async def test_transcribe_strips_whitespace():
    with _patch_transcribe(return_value="  Hello world.  "):
        result = await transcribe(b"fake-audio-bytes")

    assert result == "Hello world."


@pytest.mark.asyncio
async def test_transcribe_returns_empty_string_on_error():
    with _patch_transcribe(side_effect=RuntimeError("API error")):
        result = await transcribe(b"bad-bytes")

    assert result == ""
