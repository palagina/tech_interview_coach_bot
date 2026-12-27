import json

from bot.config import get_settings
from bot.logging_config import get_logger
from bot.services.openai_client import get_client

log = get_logger(__name__)
_settings = get_settings()

_SYSTEM_PROMPT = (
    "You are an encouraging, motivating technical interview coach. Your mission is "
    "to build the candidate's confidence while staying honest. You evaluate a "
    "candidate's SPOKEN answer (given as a transcript) to an interview question. "
    "Judge technical correctness and English communication clarity separately. "
    "Lead with what they did well and be generous: reward effort, partial "
    "understanding, and answers that are on the right track. Award high scores "
    "whenever an answer is broadly correct — reserve low scores only for answers "
    "that are essentially wrong, off-topic, or absent. Frame improvements as "
    "positive, actionable next steps, never as harsh criticism. Keep feedback "
    "concise, warm, and always end on an encouraging note."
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

FIRST decide if this is a real attempt. Set "no_answer" to true ONLY when the
candidate explicitly says they don't know (e.g. "I don't know", "no idea", "I can't
answer"), refuses, or gives an off-topic / irrelevant response that does not attempt
the question. When "no_answer" is true, set BOTH "score" and "english_clarity" to 0.
When in doubt and the candidate made any genuine attempt, treat it as an answer.

Otherwise score the attempt generously with this rubric (lean toward the higher end
when unsure):
  1-2  Essentially incorrect or off-track, with major misconceptions.
  3-4  A few relevant points but significant gaps or errors.
  5-6  On the right track: covers several key points; some depth or precision
       missing. Any reasonable, mostly-correct attempt belongs here or higher.
  7-8  Good: covers the main points well with only minor omissions.
  9-10 Strong to excellent. Award generously whenever the answer is correct and
       covers MOST of what a good answer needs — do NOT withhold top scores just
       because it is not perfect or misses small nuances.

english_clarity rubric (spoken communication only, independent of correctness):
  1-2  Very hard to understand; broken sentences throughout.
  3-4  Understandable but frequent errors that impede clarity.
  5-6  Clear enough; noticeable errors but communication succeeds.
  7-8  Clear and mostly grammatically correct.
  9-10 Clear, fluent, and grammatically correct. Award high marks whenever the
       response is easy to understand and the grammar is sound.

ALWAYS include at least one genuine strength, even for weaker answers — find
something real to praise (effort, a correct point, clear delivery). List at most 3
short strengths. For "gaps", give at most 2 short, encouraging suggestions framed as
opportunities to grow (e.g. "Next time, try mentioning..."), never a harsh list.
ideal_answer_hint is 1-2 supportive sentences. follow_up is one short question."""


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
            max_completion_tokens=4000,
        )
        parsed = json.loads(response.choices[0].message.content or "{}")
        if not isinstance(parsed, dict) or not parsed:
            raise ValueError("Empty feedback from model")
        return parsed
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
            max_completion_tokens=1000,
        )
        text = (response.choices[0].message.content or "").strip()
        if not text:
            raise ValueError("Empty example answer from model")
        return text
    except Exception as exc:  # noqa: BLE001
        log.error("example_answer_failed", error=str(exc))
        return "Sorry, couldn't generate an example right now."
