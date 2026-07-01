"""
Unit tests for bot/services/feedback.py

OpenAI completions are mocked — no API key needed.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.services.feedback import analyse_answer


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
    return patch("bot.services.feedback.get_client", return_value=mock_client)


_GOOD_FEEDBACK = {
    "score": 8,
    "english_clarity": 7,
    "strengths": ["Clear explanation", "Good examples"],
    "gaps": ["Missed time complexity"],
    "ideal_answer_hint": "Mention Big-O notation.",
    "follow_up": "What is the space complexity?",
}


@pytest.mark.asyncio
async def test_analyse_answer_returns_feedback_dict():
    response = _make_openai_response(_GOOD_FEEDBACK)

    with _patch_create(return_value=response):
        result = await analyse_answer(
            position="Python Engineer",
            question="Explain list comprehensions.",
            category="technical",
            difficulty="easy",
            transcript="A list comprehension creates a new list from an iterable.",
        )

    assert result["score"] == 8
    assert result["english_clarity"] == 7
    assert "Clear explanation" in result["strengths"]


@pytest.mark.asyncio
async def test_analyse_answer_empty_transcript_skips_api():
    with _patch_create() as mock_patch:
        result = await analyse_answer(
            position="Python Engineer",
            question="What is a generator?",
            category="technical",
            difficulty="medium",
            transcript="",
        )

    assert result["score"] == 0
    assert result["gaps"]


@pytest.mark.asyncio
async def test_analyse_answer_returns_error_feedback_on_api_failure():
    with _patch_create(side_effect=RuntimeError("API down")):
        result = await analyse_answer(
            position="DevOps",
            question="What is Kubernetes?",
            category="system-design",
            difficulty="medium",
            transcript="Kubernetes is an orchestration platform.",
        )

    assert result["score"] == 0
    assert result["english_clarity"] == 0


@pytest.mark.asyncio
async def test_analyse_answer_whitespace_transcript_skips_api():
    with _patch_create() as mock_patch:
        result = await analyse_answer(
            position="QA Engineer",
            question="Describe your testing strategy.",
            category="behavioural",
            difficulty="easy",
            transcript="   ",
        )

    assert result["score"] == 0
