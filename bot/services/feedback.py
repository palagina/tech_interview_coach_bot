import json

from bot.config import get_settings
from bot.logging_config import get_logger
from bot.services.openai_client import get_client

log = get_logger(__name__)
_settings = get_settings()

_SYSTEM_PROMPT = (
    "You are a supportive but fair technical interview coach. You evaluate a "
    "candidate's SPOKEN answer (given as a transcript) to an interview question. "
    "Judge technical correctness and English communication clarity separately. "
    "Reward good answers generously: award full marks when the answer covers most "
    "of what a strong answer needs, even if minor nuances are missing. Be concise "
    "and constructive."
)

_USER_PROMPT_TEMPLATE = """Role: {position}
Question ({category}, {difficulty}): {question}

Candidate's spoken answer (transcript):
\"\"\"{transcript}\"\"\"

Return ONLY valid JSON with this exact shape:
{{
  "score": <integer 0-10>,
  "english_clarity": <integer 0-10>,
  "no_answer": <true or false>,
  "strengths": ["..."],
  "gaps": ["..."],
  "ideal_answer_hint": "...",
  "follow_up": "..."
}}

FIRST decide if this is a real attempt. Set "no_answer" to true when the candidate
explicitly says they don't know (e.g. "I don't know", "no idea", "I can't answer"),
refuses, or gives an off-topic / irrelevant response that does not attempt the
question. When "no_answer" is true, set BOTH "score" and "english_clarity" to 0.

Otherwise score the attempt with this rubric (use the FULL scale, be decisive):
  1-2  Largely incorrect, or only a vague awareness with major misconceptions.
  3-4  Partial: a few correct points but notable gaps or errors.
  5-6  Adequate to competent: covers the basics; some depth or precision missing.
  7    Good: covers the main points well with only minor omissions.
  8-10 Strong to excellent. Award full marks when the answer matches MOST of the
       requirements of a good answer and is correct — do NOT withhold top scores
       just because it is not perfect or misses small nuances.

english_clarity rubric (spoken communication only, independent of correctness):
  1-2  Very hard to understand; broken sentences throughout.
  3-4  Understandable but frequent errors that impede clarity.
  5-6  Clear enough; noticeable errors but communication succeeds.
  7-8  Clear and mostly grammatically correct.
  9-10 Clear, fluent, and grammatically correct. Award high marks whenever the
       response is easy to understand and the grammar is sound.

Keep strengths and gaps to at most 3 short bullet points each.
ideal_answer_hint is 1-2 sentences. follow_up is one short question."""


def _empty_feedback(reason: str) -> dict:
    return {
        "score": 0,
        "english_clarity": 0,
        "no_answer": True,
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


_EXAMPLE_SYSTEM_PROMPT = (
    "You are a senior technical interviewer. "
    "Write a concise, high-quality model answer to an interview question for the given role. "
    "Use plain spoken English suitable for a verbal interview (no bullet lists or markdown). "
    "Keep it under 120 words."
)


async def generate_example_answer(
    position: str,
    question: str,
    category: str,
    difficulty: str,
) -> str:
    prompt = (
        f"Role: {position}\n"
        f"Question ({category}, {difficulty}): {question}\n\n"
        "Give a model spoken answer."
    )
    try:
        response = await get_client().chat.completions.create(
            model=_settings.feedback_model,
            messages=[
                {"role": "system", "content": _EXAMPLE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.6,
            max_tokens=200,
        )
        return response.choices[0].message.content.strip()
    except Exception as exc:  # noqa: BLE001
        log.error("example_answer_failed", error=str(exc))
        return "Sorry, couldn't generate an example right now."
