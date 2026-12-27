import json

from bot.config import get_settings
from bot.logging_config import get_logger
from bot.services.openai_client import get_client

log = get_logger(__name__)
_settings = get_settings()

_SYSTEM_PROMPT = (
    "You are a senior technical interviewer. Generate concise interview questions "
    "that a candidate must answer OUT LOUD in English. Keep each question phrased "
    "naturally, as if spoken. Avoid questions that require writing code on screen."
)

_USER_PROMPT_TEMPLATE = """Generate {n} interview questions for the role: "{position}".
{vacancy_block}
{exclude_block}
Return ONLY valid JSON with this exact shape:
{{
  "questions": [
    {{"category": "algorithms", "difficulty": "medium", "question": "..."}}
  ]
}}

Rules:
- Mix categories across technical/domain, algorithms/data-structures,
  system-design, behavioural, and English-communication.
- difficulty is one of: easy, medium, hard.
- Questions must be answerable verbally in 1-2 minutes.
- Exactly {n} questions."""


def _build_user_prompt(
    position: str, vacancy: str | None, n: int, exclude: list[str] | None = None
) -> str:
    vacancy_block = (
        f"Vacancy description to tailor questions to:\n{vacancy}\n"
        if vacancy
        else "No vacancy description provided; use general expectations for the role.\n"
    )
    if exclude:
        items = "\n".join(f"- {q}" for q in exclude[:50])  # cap to keep prompt small
        exclude_block = (
            f"The candidate has already been asked these questions — "
            f"do NOT repeat them or ask about the same topic:\n{items}\n"
        )
    else:
        exclude_block = ""
    return _USER_PROMPT_TEMPLATE.format(
        n=n, position=position, vacancy_block=vacancy_block, exclude_block=exclude_block
    )


# Minimal static fallback so a session can always start even if the API fails.
_FALLBACK = [
    {
        "category": "behavioural",
        "difficulty": "easy",
        "question": "Tell me about yourself and your experience for this role.",
    },
    {
        "category": "technical",
        "difficulty": "medium",
        "question": "Describe a technically challenging project you worked on.",
    },
    {
        "category": "system-design",
        "difficulty": "medium",
        "question": "How would you design a URL shortening service?",
    },
]


async def generate_questions(
    position: str, vacancy: str | None, exclude: list[str] | None = None, n: int | None = None
) -> list[dict]:
    n = n or _settings.questions_per_session
    try:
        response = await get_client().chat.completions.create(
            model=_settings.question_model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": _build_user_prompt(position, vacancy, n, exclude)},
            ],
            max_completion_tokens=4000,
        )
        payload = json.loads(response.choices[0].message.content or "{}")
        questions = payload.get("questions", [])
        if not questions:
            raise ValueError("Empty questions list from model")
        return questions[:n]
    except Exception as exc:  # noqa: BLE001 - fall back gracefully
        log.error("question_generation_failed", error=str(exc))
        return _FALLBACK
