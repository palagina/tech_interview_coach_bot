"""
Unit tests for bot/services/tts.py (Realtime API TTS).

OpenAI Realtime and ffmpeg are mocked — no API key or ffmpeg binary needed.
"""

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.services.tts import synthesize_voice


class _FakeConnection:
    def __init__(self, events):
        self._events = events
        self.session = SimpleNamespace(update=AsyncMock())
        self.response = SimpleNamespace(create=AsyncMock())

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def gen():
            for event in self._events:
                yield event

        return gen()


def _mock_client(events):
    conn = _FakeConnection(events)
    client = MagicMock()
    client.realtime.connect = MagicMock(return_value=conn)
    return client, conn


def _audio_events(pcm: bytes):
    return [
        SimpleNamespace(
            type="response.output_audio.delta",
            delta=base64.b64encode(pcm).decode(),
        ),
        SimpleNamespace(type="response.done"),
    ]


@pytest.mark.asyncio
async def test_synthesize_voice_returns_bytes():
    fake_ogg = b"fake-ogg-data"
    client, _conn = _mock_client(_audio_events(b"\x00\x01" * 100))

    with (
        patch("bot.services.tts.get_client", return_value=client),
        patch("asyncio.to_thread", new=AsyncMock(return_value=fake_ogg)),
    ):
        result = await synthesize_voice("Hello, this is a test question.")

    assert result == fake_ogg


@pytest.mark.asyncio
async def test_synthesize_voice_uses_realtime_verbatim():
    client, conn = _mock_client(_audio_events(b"\x00\x01" * 10))

    with (
        patch("bot.services.tts.get_client", return_value=client),
        patch("asyncio.to_thread", new=AsyncMock(return_value=b"ogg")),
    ):
        await synthesize_voice("Tell me about yourself.")

    assert client.realtime.connect.call_args.kwargs["model"] == "gpt-realtime-2.1-mini"
    session = conn.session.update.call_args.kwargs["session"]
    assert session["audio"]["output"]["voice"] == "ash"
    assert session["audio"]["output"]["format"] == {
        "type": "audio/pcm",
        "rate": 24000,
    }
    response = conn.response.create.call_args.kwargs["response"]
    assert "Tell me about yourself." in response["instructions"]
    assert response["output_modalities"] == ["audio"]


@pytest.mark.asyncio
async def test_synthesize_voice_raises_on_error_event():
    client, _conn = _mock_client([SimpleNamespace(type="error", error="boom")])

    with patch("bot.services.tts.get_client", return_value=client):
        with pytest.raises(RuntimeError):
            await synthesize_voice("Hello.")


@pytest.mark.asyncio
async def test_synthesize_voice_raises_on_empty_audio():
    client, _conn = _mock_client([SimpleNamespace(type="response.done")])

    with patch("bot.services.tts.get_client", return_value=client):
        with pytest.raises(RuntimeError):
            await synthesize_voice("Hello.")
