"""
Unit tests for bot/services/tts.py

OpenAI TTS and ffmpeg are mocked — no API key or ffmpeg binary needed.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.services.tts import synthesize_voice


def _make_tts_response(data: bytes) -> MagicMock:
    r = MagicMock()
    r.content = data
    return r


def _patch_speech(return_value=None):
    mock_client = MagicMock()
    mock_client.audio.speech.create = AsyncMock(return_value=return_value)
    return patch("bot.services.tts.get_client", return_value=mock_client)


@pytest.mark.asyncio
async def test_synthesize_voice_returns_bytes():
    fake_ogg = b"fake-ogg-data"

    with (
        _patch_speech(return_value=_make_tts_response(b"fake-mp3")),
        patch("asyncio.to_thread", new=AsyncMock(return_value=fake_ogg)),
    ):
        result = await synthesize_voice("Hello, this is a test question.")

    assert result == fake_ogg


@pytest.mark.asyncio
async def test_synthesize_voice_calls_api_with_text():
    fake_ogg = b"ogg-bytes"
    mock_client = MagicMock()
    create_mock = AsyncMock(return_value=_make_tts_response(b"mp3"))
    mock_client.audio.speech.create = create_mock

    with (
        patch("bot.services.tts.get_client", return_value=mock_client),
        patch("asyncio.to_thread", new=AsyncMock(return_value=fake_ogg)),
    ):
        await synthesize_voice("Tell me about yourself.")

    call_kwargs = create_mock.call_args.kwargs
    assert call_kwargs["input"] == "Tell me about yourself."
    assert call_kwargs["response_format"] == "mp3"
