"""
One-off customer-research outreach tool (Marketing Module 1).

Lets you (1) LIST users who actually engaged, hand-pick them, then
(2) SEND a personal research DM to your curated list, and (3) GRANT the
2-month Pro thank-you to people who help.

This talks to the PRODUCTION database and Telegram, so run it on the SERVER
(your Mac has no access to the prod DB). SSH in first, then:

    cd /home/deploy/interview-bot

    # 1) see engaged users; copy the paste-ready ID line it prints at the end:
    docker compose exec bot python scripts/outreach.py list

    # 2) preview exactly what would be sent (sends nothing) — keep only the IDs you want:
    docker compose exec bot python scripts/outreach.py send --ids 111 222 333

    # 3) actually send to your hand-picked list:
    docker compose exec bot python scripts/outreach.py send --ids 111 222 333 --confirm

    # 4) thank-you: give 2 months Pro to someone who helped:
    docker compose exec bot python scripts/outreach.py grant --telegram-id 111

Nothing is sent unless you pass --confirm. Users who blocked/deleted the bot
are skipped automatically.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# Ensure the repo root is on sys.path so `bot.*` imports work when the script
# is run directly (e.g. python scripts/outreach.py) rather than as a module.
sys.path.insert(0, str(Path(__file__).parent.parent))

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, select

from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory
from bot.db.models import Answer, BotEvent, Question, Session, User

# The research DM. Personal, honest, no hard sell. Edit freely before sending.
OUTREACH_MESSAGE = (
    "Hi 👋 I'm the developer of Tech Interview Coach — a real human, not a bot.\n\n"
    "You tried it a while back. Could you answer <b>5 quick questions</b> so I can "
    "make it better? Honest and critical is most welcome.\n\n"
    "As a thank-you you'll get <b>1 month of Pro free</b> when you finish 🙏\n\n"
    "Tap below to start 👇"
)

# Inline button that launches the automated interview (handled by
# bot/handlers/research.py via callback_data "research:start").
START_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="Start feedback (2 min) →", callback_data="research:start")]
    ]
)

GRANT_DAYS_DEFAULT = 30  # 1 month
SEND_DELAY_SECONDS = 2.0  # gentle pacing between personal DMs


async def _candidate_rows() -> list[dict]:
    """Users who started >=1 session, with funnel + reachability info."""
    async with async_session_factory() as db:
        session_count = func.count(func.distinct(Session.id)).label("sessions")
        answer_count = func.count(func.distinct(Answer.id)).label("answers")
        last_active = func.max(Session.started_at).label("last_active")

        stmt = (
            select(
                User.telegram_id,
                User.username,
                User.first_name,
                User.is_subscribed,
                User.bot_deleted_at,
                User.is_blocked,
                session_count,
                answer_count,
                last_active,
            )
            .join(Session, Session.user_id == User.id)
            .outerjoin(Question, Question.session_id == Session.id)
            .outerjoin(Answer, Answer.question_id == Question.id)
            .group_by(User.id)
            .order_by(answer_count.desc(), last_active.desc())
        )
        result = await db.execute(stmt)
        rows = []
        for r in result.all():
            rows.append(
                {
                    "telegram_id": r.telegram_id,
                    "username": r.username or "",
                    "first_name": r.first_name or "",
                    "is_subscribed": r.is_subscribed,
                    "reachable": r.bot_deleted_at is None and not r.is_blocked,
                    "sessions": r.sessions,
                    "answers": r.answers,
                    "last_active": r.last_active,
                }
            )
        return rows


async def cmd_list() -> None:
    rows = await _candidate_rows()
    reachable = [r for r in rows if r["reachable"]]

    print(f"\n{len(rows)} users started >=1 session "
          f"({len(reachable)} still reachable by DM).\n")
    header = f"{'telegram_id':>12}  {'@username':<18} {'sess':>4} {'ans':>4}  " \
             f"{'reach':<5} last_active"
    print(header)
    print("-" * len(header))
    for r in rows:
        last = r["last_active"].strftime("%Y-%m-%d") if r["last_active"] else "-"
        print(
            f"{r['telegram_id']:>12}  "
            f"{('@' + r['username']) if r['username'] else '(no handle)':<18} "
            f"{r['sessions']:>4} {r['answers']:>4}  "
            f"{'yes' if r['reachable'] else 'NO':<5} {last}"
        )

    paste_ids = " ".join(str(r["telegram_id"]) for r in reachable)
    print("\nPaste-ready IDs of all reachable users (delete the ones you DON'T want,"
          "\nthen pass them to `send --ids ...`):\n")
    print(paste_ids or "(none reachable)")


def _parse_from_file(path: str) -> list[int]:
    """Read telegram ids from a file: first token per non-comment line."""
    ids: list[int] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                ids.append(int(line.split()[0]))
            except ValueError:
                continue
    return ids


async def cmd_send(recipients: list[int], confirm: bool) -> None:
    # De-dupe while preserving order.
    seen: set[int] = set()
    recipients = [x for x in recipients if not (x in seen or seen.add(x))]
    if not recipients:
        raise SystemExit("No recipients. Pass --ids 111 222 ... or --from-file PATH.")

    print(f"\nRecipients selected: {len(recipients)}")
    print("Message preview:\n" + "-" * 40)
    print(OUTREACH_MESSAGE)
    print("-" * 40)

    if not confirm:
        print("\nDRY RUN — nothing sent. Re-run with --confirm to send for real.")
        return

    settings = get_settings()
    sent = skipped = failed = 0
    async with Bot(token=settings.bot_token) as bot:
        for telegram_id in recipients:
            try:
                await bot.send_message(
                    telegram_id,
                    OUTREACH_MESSAGE,
                    parse_mode="HTML",
                    reply_markup=START_KEYBOARD,
                )
                async with async_session_factory() as db:
                    user = await repo.get_user_by_telegram_id(db, telegram_id)
                    if user is not None:
                        await repo.log_event(
                            db, "research_outreach_sent", user_id=user.id
                        )
                sent += 1
                print(f"  sent -> {telegram_id}")
            except TelegramForbiddenError:
                async with async_session_factory() as db:
                    await repo.mark_bot_deleted(db, telegram_id)
                skipped += 1
                print(f"  skip -> {telegram_id} (blocked/deleted the bot)")
            except TelegramRetryAfter as exc:
                print(f"  rate-limited, waiting {exc.retry_after}s...")
                await asyncio.sleep(exc.retry_after)
                continue
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"  FAIL -> {telegram_id}: {exc}")
            await asyncio.sleep(SEND_DELAY_SECONDS)

    print(f"\nDone. sent={sent} skipped={skipped} failed={failed}")


async def cmd_grant(telegram_id: int, days: int) -> None:
    async with async_session_factory() as db:
        user = await repo.get_user_by_telegram_id(db, telegram_id)
        if user is None:
            raise SystemExit(f"No user with telegram_id={telegram_id}")
        await repo.grant_subscription(db, user.id, days=days)
        await repo.log_event(
            db, "research_pro_granted", user_id=user.id, payload={"days": days}
        )
    print(f"Granted {days} days of Pro to telegram_id={telegram_id}.")


async def cmd_report() -> None:
    """Print completed interview transcripts collected by the bot."""
    async with async_session_factory() as db:
        result = await db.execute(
            select(BotEvent, User)
            .join(User, User.id == BotEvent.user_id, isouter=True)
            .where(BotEvent.event_type == "research_interview_completed")
            .order_by(BotEvent.created_at)
        )
        rows = result.all()

    if not rows:
        print("No completed interviews yet.")
        return

    print(f"\n{len(rows)} completed interview(s):\n" + "=" * 60)
    for event, user in rows:
        payload = event.payload or {}
        handle = payload.get("username")
        who = f"@{handle}" if handle else (f"id {user.telegram_id}" if user else "?")
        when = event.created_at.strftime("%Y-%m-%d %H:%M") if event.created_at else ""
        print(f"\n### {who}  ({when})")
        for qa in payload.get("transcript", []):
            print(f"\nQ: {qa.get('q', '')}")
            print(f"A: {qa.get('a', '')}")
        print("-" * 60)


def main() -> None:
    parser = argparse.ArgumentParser(description="Customer-research outreach tool.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List engaged users and print paste-ready IDs.")
    sub.add_parser("report", help="Print completed interview transcripts.")

    send_p = sub.add_parser("send", help="Send the research DM to a hand-picked list.")
    send_p.add_argument(
        "--ids", type=int, nargs="+", default=[], help="Telegram IDs to message."
    )
    send_p.add_argument(
        "--from-file", help="Read Telegram IDs from a file (first token per line)."
    )
    send_p.add_argument(
        "--confirm", action="store_true", help="Actually send (default is dry-run)."
    )

    grant_p = sub.add_parser("grant", help="Grant Pro (thank-you) to a user.")
    grant_p.add_argument("--telegram-id", type=int, required=True)
    grant_p.add_argument("--days", type=int, default=GRANT_DAYS_DEFAULT)

    args = parser.parse_args()
    if args.command == "list":
        asyncio.run(cmd_list())
    elif args.command == "report":
        asyncio.run(cmd_report())
    elif args.command == "send":
        recipients = list(args.ids)
        if args.from_file:
            recipients += _parse_from_file(args.from_file)
        asyncio.run(cmd_send(recipients=recipients, confirm=args.confirm))
    elif args.command == "grant":
        asyncio.run(cmd_grant(telegram_id=args.telegram_id, days=args.days))


if __name__ == "__main__":
    main()
