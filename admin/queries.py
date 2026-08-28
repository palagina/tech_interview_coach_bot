"""
Read-only queries for the admin dashboard.
All functions return plain dicts/lists — no ORM objects cross the boundary.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from bot.db.engine import async_session_factory
from bot.db.models import Answer, BotEvent, Question, Session, User
from bot.services.quota import get_quota


async def dashboard_stats() -> dict:
    async with async_session_factory() as db:
        total_users = (await db.execute(select(func.count(User.id)))).scalar_one()
        total_sessions = (await db.execute(select(func.count(Session.id)))).scalar_one()
        total_answers = (await db.execute(select(func.count(Answer.id)))).scalar_one()
        subscribed = (
            await db.execute(
                select(func.count(User.id)).where(User.is_subscribed.is_(True))
            )
        ).scalar_one()
        paywall_hits = (
            await db.execute(select(func.sum(User.paywall_hit_count)))
        ).scalar_one() or 0
        since_7d = datetime.now(UTC) - timedelta(days=7)
        new_users_7d = (
            await db.execute(
                select(func.count(User.id)).where(User.created_at >= since_7d)
            )
        ).scalar_one()
        lost_users = (
            await db.execute(
                select(func.count(User.id)).where(User.bot_deleted_at.isnot(None))
            )
        ).scalar_one()
    return {
        "total_users": total_users,
        "total_sessions": total_sessions,
        "total_answers": total_answers,
        "subscribed": subscribed,
        "paywall_hits": paywall_hits,
        "new_users_7d": new_users_7d,
        "lost_users": lost_users,
    }


# Sort options for the users list. "last_active" (default) uses the most
# recent session start time, falling back to signup date for users who
# never started a session.
_SORT_COLUMNS = {"last_active", "newest", "most_questions"}


async def list_users(
    limit: int = 200,
    sort: str = "last_active",
    pin_premium: bool = False,
    pin_paywall: bool = False,
    only_lost: bool = False,
) -> list[dict]:
    if sort not in _SORT_COLUMNS:
        sort = "last_active"

    async with async_session_factory() as db:
        last_active = func.coalesce(func.max(Session.started_at), User.created_at).label(
            "last_active"
        )
        answer_count = func.count(Answer.id).label("answer_count")

        order_by = []
        if pin_premium:
            order_by.append(User.is_subscribed.desc())
        if pin_paywall:
            order_by.append((User.paywall_hit_count > 0).desc())
        if sort == "newest":
            order_by.append(User.created_at.desc())
        elif sort == "most_questions":
            order_by.append(answer_count.desc())
        else:
            order_by.append(last_active.desc())
        order_by.append(User.id.desc())  # stable tie-breaker

        stmt = (
            select(
                User.id,
                User.telegram_id,
                User.username,
                User.first_name,
                User.is_subscribed,
                User.subscribed_at,
                User.paywall_hit_count,
                User.created_at,
                User.bot_deleted_at,
                func.count(Session.id.distinct()).label("session_count"),
                answer_count,
                func.avg(Answer.score).label("avg_score"),
                last_active,
            )
            .outerjoin(Session, Session.user_id == User.id)
            .outerjoin(Question, Question.session_id == Session.id)
            .outerjoin(Answer, Answer.question_id == Question.id)
        )
        # "Lost" users are those who blocked/deleted the bot (unreachable DM).
        if only_lost:
            stmt = stmt.where(User.bot_deleted_at.isnot(None))
        rows = await db.execute(
            stmt.group_by(User.id).order_by(*order_by).limit(limit)
        )
        return [
            {
                "id": r.id,
                "telegram_id": r.telegram_id,
                "username": r.username,
                "first_name": r.first_name,
                "is_subscribed": r.is_subscribed,
                "subscribed_at": r.subscribed_at,
                "paywall_hit_count": r.paywall_hit_count,
                "created_at": r.created_at,
                "bot_deleted_at": r.bot_deleted_at,
                "last_active": r.last_active,
                "session_count": r.session_count,
                "answer_count": r.answer_count,
                "avg_score": round(float(r.avg_score), 1) if r.avg_score else None,
            }
            for r in rows.all()
        ]


async def user_detail(user_id: int) -> dict | None:
    async with async_session_factory() as db:
        user = await db.get(User, user_id)
        if not user:
            return None

        sessions_rows = await db.execute(
            select(Session)
            .where(Session.user_id == user_id)
            .order_by(Session.started_at.desc())
        )
        sessions = []
        for s in sessions_rows.scalars().all():
            q_rows = await db.execute(
                select(
                    Question.order_index,
                    Question.category,
                    Question.difficulty,
                    Question.text,
                    Answer.score,
                )
                .outerjoin(Answer, Answer.question_id == Question.id)
                .where(Question.session_id == s.id)
                .order_by(Question.order_index)
            )
            questions = [
                {
                    "index": r.order_index + 1,
                    "category": r.category,
                    "difficulty": r.difficulty,
                    "text": r.text,
                    "score": r.score,
                }
                for r in q_rows.all()
            ]
            answered = [q for q in questions if q["score"] is not None]
            avg = round(sum(q["score"] for q in answered) / len(answered), 1) if answered else None
            sessions.append(
                {
                    "id": s.id,
                    "position": s.position,
                    "started_at": s.started_at,
                    "ended_at": s.ended_at,
                    "questions": questions,
                    "avg_score": avg,
                }
            )

        # Live quota snapshot for the admin panel.
        quota = await get_quota(user)

        return {
            "id": user.id,
            "telegram_id": user.telegram_id,
            "username": user.username,
            "first_name": user.first_name,
            "is_subscribed": user.is_subscribed,
            "subscribed_at": user.subscribed_at,
            "paywall_hit_count": user.paywall_hit_count,
            "bonus_questions": user.bonus_questions,
            "is_blocked": user.is_blocked,
            "bot_deleted_at": user.bot_deleted_at,
            "created_at": user.created_at,
            "sessions": sessions,
            "quota": {
                "welcome_remaining": quota.welcome_remaining,
                "period_remaining": quota.period_remaining,
                "period_limit": quota.period_limit,
                "period_label": quota.period_label,
                "period_resets_at": quota.period_resets_at,
                "is_subscribed": quota.is_subscribed,
                "total_answered": quota.total_answered,
                "bonus": quota.bonus,
            },
        }


async def recent_events(limit: int = 50) -> list[dict]:
    async with async_session_factory() as db:
        rows = await db.execute(
            select(
                BotEvent.id,
                BotEvent.event_type,
                BotEvent.payload,
                BotEvent.created_at,
                User.telegram_id,
            )
            .outerjoin(User, User.id == BotEvent.user_id)
            .order_by(BotEvent.created_at.desc())
            .limit(limit)
        )
        return [
            {
                "id": r.id,
                "event_type": r.event_type,
                "payload": r.payload,
                "created_at": r.created_at,
                "telegram_id": r.telegram_id,
            }
            for r in rows.all()
        ]


async def event_counts() -> dict:
    """Summary counts per event type for the last 30 days."""
    since_30d = datetime.now(UTC) - timedelta(days=30)
    async with async_session_factory() as db:
        rows = await db.execute(
            select(BotEvent.event_type, func.count(BotEvent.id).label("cnt"))
            .where(BotEvent.created_at >= since_30d)
            .group_by(BotEvent.event_type)
            .order_by(func.count(BotEvent.id).desc())
        )
        return {r.event_type: r.cnt for r in rows.all()}
