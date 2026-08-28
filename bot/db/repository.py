from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.db.models import Answer, BotEvent, Question, Session, User


async def get_or_create_user(
    db: AsyncSession,
    telegram_id: int,
    username: str | None = None,
    first_name: str | None = None,
) -> User:
    result = await db.execute(select(User).where(User.telegram_id == telegram_id))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(telegram_id=telegram_id, username=username, first_name=first_name)
        db.add(user)
        await db.commit()
        await db.refresh(user)
    else:
        # Keep profile fields in sync when Telegram provides them.
        updated = False
        if username is not None and user.username != username:
            user.username = username
            updated = True
        if first_name is not None and user.first_name != first_name:
            user.first_name = first_name
            updated = True
        # Any interaction proves their DM is reachable again — clear the
        # "deleted the bot" marker so they drop off the unreachable list.
        if user.bot_deleted_at is not None:
            user.bot_deleted_at = None
            updated = True
        if updated:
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
    # Continue numbering after any questions already in this session, so batches
    # topped up mid-session keep a correct, monotonic order_index.
    existing = await db.execute(
        select(func.count())
        .select_from(Question)
        .where(Question.session_id == session_id)
    )
    offset = existing.scalar_one()
    rows = [
        Question(
            session_id=session_id,
            order_index=offset + i,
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
    """Insert an answer for a question, or update it in place on a retry.

    Question↔Answer is one-to-one and quota is counted by answer rows, so a
    re-attempt must overwrite the existing answer rather than create a new one.
    """
    existing = (
        await db.execute(select(Answer).where(Answer.question_id == question_id))
    ).scalar_one_or_none()
    if existing is not None:
        existing.transcript = transcript
        existing.feedback = feedback
        existing.score = score
        existing.answered_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(existing)
        return existing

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


async def get_asked_question_texts(
    db: AsyncSession, user_id: int, position: str | None = None
) -> list[str]:
    """Return all question texts ever shown to this user (optionally filtered by position)."""
    query = (
        select(Question.text)
        .join(Session, Question.session_id == Session.id)
        .where(Session.user_id == user_id)
    )
    if position is not None:
        query = query.where(Session.position == position)
    result = await db.execute(query)
    return list(result.scalars().all())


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


async def oldest_answer_in_window(
    db: AsyncSession, user_id: int, days: int
) -> datetime | None:
    """Return the answered_at of the earliest answer inside the rolling window.

    This lets callers compute when the oldest answer will fall out of the window
    (i.e. when the quota resets): oldest_answer_in_window + timedelta(days=days).
    Returns None if no answers exist in the window.
    """
    since = datetime.now(UTC) - timedelta(days=days)
    result = await db.execute(
        select(func.min(Answer.answered_at))
        .join(Question, Answer.question_id == Question.id)
        .join(Session, Question.session_id == Session.id)
        .where(Session.user_id == user_id, Answer.answered_at >= since)
    )
    return result.scalar_one_or_none()


async def count_monthly_answers(db: AsyncSession, user_id: int) -> int:
    """Questions answered in the last 30 days (rolling window)."""
    since = datetime.now(UTC) - timedelta(days=30)
    result = await db.execute(
        select(func.count(Answer.id))
        .join(Question, Answer.question_id == Question.id)
        .join(Session, Question.session_id == Session.id)
        .where(Session.user_id == user_id, Answer.answered_at >= since)
    )
    return result.scalar_one()


async def count_answers_since(
    db: AsyncSession, user_id: int, since: datetime
) -> int:
    """Questions answered at or after ``since``."""
    result = await db.execute(
        select(func.count(Answer.id))
        .join(Question, Answer.question_id == Question.id)
        .join(Session, Question.session_id == Session.id)
        .where(Session.user_id == user_id, Answer.answered_at >= since)
    )
    return result.scalar_one()


async def grant_subscription(
    db: AsyncSession,
    user_id: int,
    days: int | None = None,
    expires_at: datetime | None = None,
) -> None:
    """Mark a user as Pro.

    - No ``days``/``expires_at``: permanent grant (admin comp).
    - ``expires_at``: set the expiry to an exact time (recurring Stars renewals
      report the precise next-charge date).
    - ``days``: set expiry ``days`` from now, stacking onto any remaining time.
    """
    user = await db.get(User, user_id)
    if user is not None:
        now = datetime.now(UTC)
        user.is_subscribed = True
        user.subscribed_at = now
        if expires_at is not None:
            user.subscription_expires_at = expires_at
        elif days is not None:
            current = user.subscription_expires_at
            base = current if current is not None and current > now else now
            user.subscription_expires_at = base + timedelta(days=days)
        await db.commit()


async def revoke_subscription(db: AsyncSession, user_id: int) -> None:
    user = await db.get(User, user_id)
    if user is not None:
        user.is_subscribed = False
        await db.commit()


async def set_bonus_questions(db: AsyncSession, user_id: int, value: int) -> None:
    user = await db.get(User, user_id)
    if user is not None:
        user.bonus_questions = max(0, value)
        await db.commit()


async def set_blocked(db: AsyncSession, user_id: int, blocked: bool) -> None:
    """Block or unblock a user (admin kill-switch)."""
    user = await db.get(User, user_id)
    if user is not None:
        user.is_blocked = blocked
        await db.commit()


async def mark_bot_deleted(db: AsyncSession, telegram_id: int) -> None:
    """Record that a user has blocked/deleted the bot (unreachable DM).

    Idempotent: keeps the first-detected timestamp so we don't reset it on
    repeated failed sends. The user row is retained for analytics; the marker
    is cleared automatically the next time the user interacts with the bot.
    """
    user = await get_user_by_telegram_id(db, telegram_id)
    if user is not None and user.bot_deleted_at is None:
        user.bot_deleted_at = datetime.now(UTC)
        await db.commit()


async def get_user_by_telegram_id(
    db: AsyncSession, telegram_id: int
) -> User | None:
    """Read-only lookup by Telegram id (does not create the user)."""
    result = await db.execute(select(User).where(User.telegram_id == telegram_id))
    return result.scalar_one_or_none()


async def increment_paywall_hit(db: AsyncSession, user_id: int) -> None:
    user = await db.get(User, user_id)
    if user is not None:
        user.paywall_hit_count = (user.paywall_hit_count or 0) + 1
        await db.commit()


# ---------------------------------------------------------------------------
# Event logging
# ---------------------------------------------------------------------------

async def log_event(
    db: AsyncSession,
    event_type: str,
    user_id: int | None = None,
    payload: dict | None = None,
) -> None:
    db.add(BotEvent(user_id=user_id, event_type=event_type, payload=payload))
    await db.commit()


async def get_recent_events(
    db: AsyncSession, limit: int = 100
) -> list[BotEvent]:
    result = await db.execute(
        select(BotEvent)
        .order_by(BotEvent.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_last_event(
    db: AsyncSession, user_id: int, event_type: str
) -> BotEvent | None:
    result = await db.execute(
        select(BotEvent)
        .where(BotEvent.user_id == user_id, BotEvent.event_type == event_type)
        .order_by(BotEvent.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def get_free_users_for_quota_notification(db: AsyncSession) -> list[User]:
    """
    Return free users who:
    - Have used their welcome pool (total_answers >= 10)
    - Have 0 answers in the last 7 days (fresh weekly window)
    - Have not been notified about this reset yet (no quota_reset_notified event in last 7 days)
    """
    since_7d = datetime.now(UTC) - timedelta(days=7)

    # Users who answered something in last 7 days — exclude them
    recently_active_subq = (
        select(Session.user_id)
        .join(Question, Question.session_id == Session.id)
        .join(Answer, Answer.question_id == Question.id)
        .where(Answer.answered_at >= since_7d)
        .distinct()
        .scalar_subquery()
    )

    # Users notified in last 7 days — exclude them
    recently_notified_subq = (
        select(BotEvent.user_id)
        .where(
            BotEvent.event_type == "quota_reset_notified",
            BotEvent.created_at >= since_7d,
        )
        .distinct()
        .scalar_subquery()
    )

    # Users past welcome pool: total answers >= 10
    past_welcome_subq = (
        select(Session.user_id)
        .join(Question, Question.session_id == Session.id)
        .join(Answer, Answer.question_id == Question.id)
        .group_by(Session.user_id)
        .having(func.count(Answer.id) >= 10)
        .scalar_subquery()
    )

    result = await db.execute(
        select(User).where(
            User.is_subscribed.is_(False),
            User.id.in_(past_welcome_subq),
            User.id.not_in(recently_active_subq),
            User.id.not_in(recently_notified_subq),
        )
    )
    return list(result.scalars().all())

