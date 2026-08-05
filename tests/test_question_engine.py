"""
Unit tests for bot/services/question_engine.py

All OpenAI calls are mocked — no API key or network needed.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.services.question_engine import generate_questions, _FALLBACK


def _make_openai_response(payload: dict) -> MagicMock:
    msg = MagicMock()
    msg.content = json.dumps(payload)
    choice = MagicMock()
    choice.message = msg
    response = MagicMock()
    response.choices = [choice]
    return response


def _patch_create(return_value=None, side_effect=None):
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        return_value=return_value, side_effect=side_effect
    )
    return patch("bot.services.question_engine.get_client", return_value=mock_client)


@pytest.mark.asyncio
async def test_generate_questions_returns_list():
    questions = [
        {"category": "algorithms", "difficulty": "medium", "question": f"Q{i}"}
        for i in range(10)
    ]
    response = _make_openai_response({"questions": questions})

    with _patch_create(return_value=response):
        result = await generate_questions("Python Engineer", None, n=10)

    assert isinstance(result, list)
    assert len(result) == 10
    assert result[0]["question"] == "Q0"


@pytest.mark.asyncio
async def test_generate_questions_respects_limit():
    """Returns at most QUESTIONS_PER_SESSION items even if model returns more."""
    questions = [
        {"category": "algorithms", "difficulty": "easy", "question": f"Q{i}"}
        for i in range(20)
    ]
    response = _make_openai_response({"questions": questions})

    with _patch_create(return_value=response):
        result = await generate_questions("Backend Dev", None)

    from bot.config import get_settings
    assert len(result) <= get_settings().questions_per_session


@pytest.mark.asyncio
async def test_generate_questions_uses_fallback_on_api_error():
    with _patch_create(side_effect=RuntimeError("API error")):
        result = await generate_questions("DevOps Engineer", None)

    assert result == _FALLBACK


@pytest.mark.asyncio
async def test_generate_questions_uses_fallback_on_empty_response():
    response = _make_openai_response({"questions": []})

    with _patch_create(return_value=response):
        result = await generate_questions("Frontend Dev", "Some vacancy")

    assert result == _FALLBACK
