import json

from bot.config import get_settings
from bot.logging_config import get_logger
from bot.services.openai_client import get_client

log = get_logger(__name__)
_settings = get_settings()

_SYSTEM_PROMPT = (
    "You are a supportive but honest technical interview coach. You evaluate a "
    "candidate's SPOKEN answer (given as a transcript) to an interview question. "
    "Judge both technical correctness and English communication clarity. Be concise "
    "and constructive."
)

_USER_PROMPT_TEMPLATE = """Role: {position}
Question ({category}, {difficulty}): {question}

Candidate's spoken answer (transcript):
\"\"\"{transcript}\"\"\"

Return ONLY valid JSON with this exact shape:
{{
  "score": 7,
  "english_clarity": 8,
  "strengths": ["..."],
  "gaps": ["..."],
  "ideal_answer_hint": "...",
  "follow_up": "..."
}}

Scoring: score and english_clarity are integers 1-10.
Keep strengths and gaps to at most 3 short bullet points each.
ideal_answer_hint is 1-2 sentences. follow_up is one short question."""


def _empty_feedback(reason: str) -> dict:
    return {
        "score": 0,
        "english_clarity": 0,
        "strengths": [],
        "gaps": [reason],
        "ideal_answer_hint": "",
        "follow_up": "",
    }


async def analyse_answer(
    position: str,
    question: str,
    category: str,
    difficulty: str,
    transcript: str,
) -> dict:
    if not transcript.strip():
        return _empty_feedback(
            "We couldn't hear an answer. Please try recording again."
        )

    prompt = _USER_PROMPT_TEMPLATE.format(
        position=position,
        category=category,
        difficulty=difficulty,
        question=question,
        transcript=transcript,
    )
    try:
        response = await get_client().chat.completions.create(
            model=_settings.feedback_model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.4,
        )
        return json.loads(response.choices[0].message.content)
    except Exception as exc:  # noqa: BLE001
        log.error("feedback_failed", error=str(exc))
        return _empty_feedback("Feedback generation failed. Please try again.")
