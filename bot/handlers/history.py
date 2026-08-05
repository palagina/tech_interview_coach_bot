from datetime import UTC
from html import escape

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.db import repository as repo
from bot.db.engine import async_session_factory

router = Router()

# A simple text-based sparkline — no dependencies needed.
_SPARK = " ▁▂▃▄▅▆▇█"


def _sparkline(values: list[float]) -> str:
    if not values:
        return ""
    lo, hi = min(values), max(values)
    rng = hi - lo or 1
    return "".join(_SPARK[round((v - lo) / rng * (len(_SPARK) - 1))] for v in values)


def _fmt_date(dt) -> str:
    if dt is None:
        return "?"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.strftime("%d %b %Y")


@router.message(Command("history"))
async def cmd_history(message: Message) -> None:
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(
            db, message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
        sessions = await repo.get_recent_sessions(db, user.id, limit=10)

    if not sessions:
        await message.answer(
            "No completed sessions yet. Send /start to practise! 🎙"
        )
        return

    lines = ["<b>📋 Your last sessions</b>\n"]
    for i, s in enumerate(sessions, 1):
        date = _fmt_date(s.started_at)
        pos = escape(s.position[:40])
        lines.append(f"{i}. <b>{pos}</b> — {date}")

    await message.answer("\n".join(lines))


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    async with async_session_factory() as db:
        user = await repo.get_or_create_user(db, message.from_user.id)
        history = await repo.get_all_scores_for_user(db, user.id)

    if not history:
        await message.answer(
            "No data yet — complete a session first. Send /start! 🎙"
        )
        return

    dates = [_fmt_date(dt) for dt, _ in history]
    scores = [s for _, s in history]
    avg = round(sum(scores) / len(scores), 1)
    trend = _sparkline(scores)
    best = round(max(scores), 1)
    latest = round(scores[-1], 1)

    lines = [
        "<b>📊 Your progress</b>",
        "",
        f"Sessions completed: <b>{len(scores)}</b>",
        f"Average score:      <b>{avg}/10</b>",
        f"Best session:       <b>{best}/10</b>",
        f"Latest session:     <b>{latest}/10</b>",
        "",
        f"Trend: <code>{trend}</code>",
        f"        {dates[0]}  →  {dates[-1]}",
    ]

    if len(scores) >= 3:
        first_half = scores[: len(scores) // 2]
        second_half = scores[len(scores) // 2 :]
        first_avg = sum(first_half) / len(first_half)
        second_avg = sum(second_half) / len(second_half)
        delta = second_avg - first_avg
        direction = (
            "📈 improving" if delta > 0.3
            else "📉 declining" if delta < -0.3
            else "➡️ steady"
        )
        lines.append(f"\nOverall trajectory: {direction} ({delta:+.1f} pts)")

    await message.answer("\n".join(lines))
