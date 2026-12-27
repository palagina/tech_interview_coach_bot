"""Model migration guards: defaults, call params, voice->text fallback."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.config import Settings
from bot.handlers import session as session_mod
from bot.services.feedback import analyse_answer, generate_example_answer
from bot.services.question_engine import generate_questions


def test_model_defaults_are_current():
    s = Settings(_env_file=None, BOT_TOKEN="0:test", OPENAI_API_KEY="sk-test")
    assert s.question_model == "gpt-6.1-terra"
    assert s.feedback_model == "gpt-6-luna"
    assert s.tts_model == "gpt-realtime-2.1-mini"
    assert s.tts_voice == "ash"
    assert s.stt_model == "gpt-transcribe"


def _response(content):
    msg = MagicMock()
    msg.content = content
    choice = MagicMock()
    choice.message = msg
    response = MagicMock()
    response.choices = [choice]
    return response


def _mock_create(module, content):
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=_response(content))
    return client, patch(f"{module}.get_client", return_value=client)


@pytest.mark.asyncio
async def test_question_call_has_no_temperature():
    payload = json.dumps(
        {"questions": [{"category": "t", "difficulty": "easy", "question": "Q?"}]}
    )
    client, ctx = _mock_create("bot.services.question_engine", payload)
    with ctx:
        await generate_questions("Backend", None, n=1)
    kwargs = client.chat.completions.create.call_args.kwargs
    assert "temperature" not in kwargs
    assert "max_tokens" not in kwargs
    assert kwargs["max_completion_tokens"] >= 2000


@pytest.mark.asyncio
async def test_feedback_calls_have_no_temperature():
    client, ctx = _mock_create("bot.services.feedback", json.dumps({"score": 5}))
    with ctx:
        await analyse_answer("Backend", "Q?", "technical", "easy", "An answer.")
    kwargs = client.chat.completions.create.call_args.kwargs
    assert "temperature" not in kwargs
    assert "max_tokens" not in kwargs
    assert kwargs["max_completion_tokens"] >= 2000

    client, ctx = _mock_create("bot.services.feedback", "Model answer.")
    with ctx:
        await generate_example_answer("Backend", "Q?", "technical", "easy")
    kwargs = client.chat.completions.create.call_args.kwargs
    assert "temperature" not in kwargs
    assert "max_tokens" not in kwargs
    assert kwargs["max_completion_tokens"] == 1000


@pytest.mark.asyncio
async def test_empty_content_does_not_crash():
    client, ctx = _mock_create("bot.services.feedback", None)
    with ctx:
        result = await analyse_answer("Backend", "Q?", "technical", "easy", "Ans.")
    assert result["score"] == 0  # empty-feedback fallback, no crash

    client, ctx = _mock_create("bot.services.question_engine", None)
    with ctx:
        result = await generate_questions("Backend", None, n=1)
    assert result  # static fallback


class _FakeSender:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.mark.asyncio
async def test_tts_failure_falls_back_to_text():
    message = MagicMock()
    message.chat.id = 1
    message.answer = AsyncMock()
    message.answer_voice = AsyncMock()
    question = SimpleNamespace(text="Explain <async> & await.", audio_file_id=None)

    with (
        patch.object(
            session_mod.ChatActionSender, "record_voice", return_value=_FakeSender()
        ),
        patch.object(
            session_mod,
            "synthesize_voice",
            new=AsyncMock(side_effect=RuntimeError("tts down")),
        ),
    ):
        await session_mod._deliver_question_audio(
            message, MagicMock(), question, 42, "🎙 <b>Question 1/5</b>"
        )

    message.answer.assert_awaited_once()
    sent = message.answer.call_args.args[0]
    assert "Question 1/5" in sent
    assert "Explain &lt;async&gt; &amp; await." in sent
