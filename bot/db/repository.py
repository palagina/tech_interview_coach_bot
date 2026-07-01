from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.db.models import Answer, Question, Session, User


async def get_or_create_user(db: AsyncSession, telegram_id: int) -> User:
    result = await db.execute(select(User).where(User.telegram_id == telegram_id))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(telegram_id=telegram_id)
        db.add(user)
        await db.commit()
        await db.refresh(user)
    return user


async def count_sessions_today(db: AsyncSession, user_id: int) -> int:
    since = datetime.now(UTC) - timedelta(days=1)
    result = await db.execute(
        select(func.count(Session.id)).where(
            Session.user_id == user_id, Session.started_at >= since
        )
    )
    return result.scalar_one()


async def create_session(
    db: AsyncSession, user_id: int, position: str, vacancy: str | None
) -> Session:
    session = Session(user_id=user_id, position=position, vacancy=vacancy)
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return session


async def add_questions(
    db: AsyncSession, session_id: int, questions: list[dict]
) -> list[Question]:
    rows = [
        Question(
            session_id=session_id,
            order_index=i,
            category=q.get("category", "general"),
            difficulty=q.get("difficulty", "medium"),
            text=q["question"],
        )
        for i, q in enumerate(questions)
    ]
    db.add_all(rows)
    await db.commit()
    for row in rows:
        await db.refresh(row)
    return rows


async def get_question(db: AsyncSession, question_id: int) -> Question | None:
    return await db.get(Question, question_id)


async def set_question_audio(
    db: AsyncSession, question_id: int, file_id: str
) -> None:
    question = await db.get(Question, question_id)
    if question is not None:
        question.audio_file_id = file_id
        await db.commit()


async def save_answer(
    db: AsyncSession,
    question_id: int,
    transcript: str,
    feedback: dict,
    score: int,
) -> Answer:
    answer = Answer(
        question_id=question_id,
        transcript=transcript,
        feedback=feedback,
        score=score,
    )
    db.add(answer)
    await db.commit()
    await db.refresh(answer)
    return answer


async def end_session(db: AsyncSession, session_id: int) -> None:
    session = await db.get(Session, session_id)
    if session is not None:
        session.ended_at = datetime.now(UTC)
        await db.commit()


async def get_session_scores(db: AsyncSession, session_id: int) -> list[Answer]:
    result = await db.execute(
        select(Answer)
        .join(Question, Answer.question_id == Question.id)
        .where(Question.session_id == session_id)
        .order_by(Question.order_index)
    )
    return list(result.scalars().all())


async def get_recent_sessions(
    db: AsyncSession, user_id: int, limit: int = 10
) -> list[Session]:
    result = await db.execute(
        select(Session)
        .where(Session.user_id == user_id, Session.ended_at.is_not(None))
        .order_by(Session.started_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_session_with_answers(
    db: AsyncSession, session_id: int
) -> list[tuple[Question, Answer | None]]:
    """Return (question, answer) pairs for a completed session."""
    q_result = await db.execute(
        select(Question)
        .where(Question.session_id == session_id)
        .options(selectinload(Question.answer))
        .order_by(Question.order_index)
    )
    questions = list(q_result.scalars().all())
    return [(q, q.answer) for q in questions]


async def get_all_scores_for_user(
    db: AsyncSession, user_id: int
) -> list[tuple[datetime, float]]:
    """Return (session_date, avg_score) for all completed sessions, oldest first."""
    result = await db.execute(
        select(Session.started_at, func.avg(Answer.score).label("avg_score"))
        .join(Question, Question.session_id == Session.id)
        .join(Answer, Answer.question_id == Question.id)
        .where(Session.user_id == user_id, Session.ended_at.is_not(None))
        .group_by(Session.id, Session.started_at)
        .order_by(Session.started_at.asc())
    )
    return [(row.started_at, float(row.avg_score)) for row in result.all()]


async def count_total_answers(db: AsyncSession, user_id: int) -> int:
    """Total questions ever answered by this user across all sessions."""
    result = await db.execute(
        select(func.count(Answer.id))
        .join(Question, Answer.question_id == Question.id)
        .join(Session, Question.session_id == Session.id)
        .where(Session.user_id == user_id)
    )
    return result.scalar_one()


async def count_weekly_answers(db: AsyncSession, user_id: int) -> int:
    """Questions answered in the last 7 days (rolling window)."""
    since = datetime.now(UTC) - timedelta(days=7)
    result = await db.execute(
        select(func.count(Answer.id))
        .join(Question, Answer.question_id == Question.id)
        .join(Session, Question.session_id == Session.id)
        .where(Session.user_id == user_id, Answer.answered_at >= since)
    )
    return result.scalar_one()


async def grant_subscription(db: AsyncSession, user_id: int) -> None:
    user = await db.get(User, user_id)
    if user is not None:
        user.is_subscribed = True
        user.subscribed_at = datetime.now(UTC)
        await db.commit()


async def revoke_subscription(db: AsyncSession, user_id: int) -> None:
    user = await db.get(User, user_id)
    if user is not None:
        user.is_subscribed = False
        await db.commit()


async def increment_paywall_hit(db: AsyncSession, user_id: int) -> None:
    user = await db.get(User, user_id)
    if user is not None:
        user.paywall_hit_count = (user.paywall_hit_count or 0) + 1
        await db.commit()

