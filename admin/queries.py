"""
Read-only queries for the admin dashboard.
All functions return plain dicts/lists — no ORM objects cross the boundary.
"""

import re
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



# website_start sources are untrusted /start payloads typed by anyone, so
# they must never be returned verbatim from the stats API: only short
# slug-like values pass through, referral codes collapse to "referral"
# (the code itself is never exposed), everything else becomes "other".
_SAFE_SOURCE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def sanitize_website_source(source: str | None) -> str:
    if not source or not _SAFE_SOURCE_RE.match(source):
        return "other"
    if source.startswith("ref_"):
        return "referral"
    return source


def collapse_website_sources(rows) -> list[dict]:
    """Aggregate (source, starts) rows after sanitizing each source."""
    counts: dict[str, int] = {}
    for source, starts in rows:
        safe = sanitize_website_source(source)
        counts[safe] = counts.get(safe, 0) + int(starts)
    return [
        {"source": source, "starts": starts}
        for source, starts in sorted(
            counts.items(), key=lambda item: item[1], reverse=True
        )
    ]

async def _scalar(db, stmt) -> int:
    return (await db.execute(stmt)).scalar_one() or 0


async def api_stats() -> dict:
    """Aggregate-only marketing funnel stats for GET /api/stats.

    Returns counts only — never user ids, usernames, transcripts, feedback
    or research text. Reuses dashboard_stats()/event_counts() for the
    headline totals and 30-day event counts.
    """
    now = datetime.now(UTC)
    since_7d = now - timedelta(days=7)
    since_30d = now - timedelta(days=30)

    dashboard = await dashboard_stats()
    events_30d = await event_counts()

    async with async_session_factory() as db:
        # Active subscribers: manual/permanent grants have no expiry; paid
        # subscriptions lapse at subscription_expires_at (see quota.is_pro).
        subscribers = await _scalar(
            db,
            select(func.count(User.id)).where(
                User.is_subscribed.is_(True),
                (User.subscription_expires_at.is_(None))
                | (User.subscription_expires_at > now),
            ),
        )
        # Answer has no user_id; reach the user via Question -> Session.
        users_with_answer = await _scalar(
            db,
            select(func.count(Session.user_id.distinct()))
            .join(Question, Question.session_id == Session.id)
            .join(Answer, Answer.question_id == Question.id),
        )
        users_with_answer_30d = await _scalar(
            db,
            select(func.count(Session.user_id.distinct()))
            .join(Question, Question.session_id == Session.id)
            .join(Answer, Answer.question_id == Question.id)
            .where(Answer.answered_at >= since_30d),
        )
        users_completed_session = await _scalar(
            db,
            select(func.count(Session.user_id.distinct())).where(
                Session.ended_at.isnot(None)
            ),
        )
        users_completed_session_30d = await _scalar(
            db,
            select(func.count(Session.user_id.distinct())).where(
                Session.ended_at.isnot(None), Session.ended_at >= since_30d
            ),
        )
        # There is no referral column on User. Referral deep-links would
        # arrive as a website_start event with source "ref_<code>", so count
        # distinct users from those events (0 until such links exist).
        referred_users = await _scalar(
            db,
            select(func.count(BotEvent.user_id.distinct())).where(
                BotEvent.event_type == "website_start",
                BotEvent.payload["source"].astext.like("ref_%"),
            ),
        )
        referred_users_30d = await _scalar(
            db,
            select(func.count(BotEvent.user_id.distinct())).where(
                BotEvent.event_type == "website_start",
                BotEvent.payload["source"].astext.like("ref_%"),
                BotEvent.created_at >= since_30d,
            ),
        )

        async def period(since: datetime) -> dict:
            return {
                "new_users": await _scalar(
                    db,
                    select(func.count(User.id)).where(User.created_at >= since),
                ),
                "sessions": await _scalar(
                    db,
                    select(func.count(Session.id)).where(
                        Session.started_at >= since
                    ),
                ),
                "answers": await _scalar(
                    db,
                    select(func.count(Answer.id)).where(
                        Answer.answered_at >= since
                    ),
                ),
                "active_users": await _scalar(
                    db,
                    select(func.count(Session.user_id.distinct())).where(
                        Session.started_at >= since
                    ),
                ),
            }

        last_7d = await period(since_7d)
        last_30d = await period(since_30d)
        last_30d.update(
            {
                "users_with_answer": users_with_answer_30d,
                "users_completed_session": users_completed_session_30d,
                "referred_users": referred_users_30d,
                "website_starts": events_30d.get("website_start", 0),
                "feedback_count": events_30d.get("user_feedback", 0),
                "research_surveys": events_30d.get(
                    "research_interview_completed", 0
                ),
            }
        )

        # Reuse one expression object: two separately built payload["source"]
        # expressions get distinct bind params, and Postgres then rejects the
        # GROUP BY as not matching the selected expression.
        source_expr = BotEvent.payload["source"].astext
        source_rows = await db.execute(
            select(
                source_expr.label("source"),
                func.count(BotEvent.id).label("starts"),
            )
            .where(
                BotEvent.event_type == "website_start",
                BotEvent.created_at >= since_30d,
            )
            .group_by(source_expr)
            .order_by(func.count(BotEvent.id).desc())
        )
        website_sources_30d = collapse_website_sources(
            (r.source, r.starts) for r in source_rows.all()
        )

    return {
        "generated_at": now.isoformat(),
        "totals": {
            "users": dashboard["total_users"],
            "sessions": dashboard["total_sessions"],
            "answers": dashboard["total_answers"],
            "subscribers": subscribers,
            "paywall_hits": dashboard["paywall_hits"],
            "users_with_answer": users_with_answer,
            "users_completed_session": users_completed_session,
            "referred_users": referred_users,
        },
        "last_7d": last_7d,
        "last_30d": last_30d,
        "events_30d": events_30d,
        "website_sources_30d": website_sources_30d,
    }
