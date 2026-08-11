import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from admin.queries import dashboard_stats, event_counts, list_users, recent_events, user_detail
from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory, init_db
from bot.db.models import User
from bot.security import assert_secure_secrets

# Fail fast at import time if admin/DB secrets are unset or weak.
assert_secure_secrets(require_admin=True)

ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "changeme")
PORT = int(os.environ.get("PORT", 8080))

security = HTTPBasic()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(title="Interview Bot Admin", lifespan=lifespan)


def require_auth(credentials: HTTPBasicCredentials = Depends(security)):
    ok_user = secrets.compare_digest(credentials.username.encode(), ADMIN_USER.encode())
    ok_pass = secrets.compare_digest(credentials.password.encode(), ADMIN_PASSWORD.encode())
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect credentials",
            headers={"WWW-Authenticate": "Basic"},
        )


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, _=Depends(require_auth)):
    stats = await dashboard_stats()
    counts = await event_counts()
    events = await recent_events(limit=30)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {"stats": stats, "event_counts": counts, "events": events},
    )


@app.get("/users", response_class=HTMLResponse)
async def users_list(request: Request, _=Depends(require_auth)):
    users = await list_users()
    return templates.TemplateResponse(request, "users.html", {"users": users})


@app.get("/users/{user_id}", response_class=HTMLResponse)
async def user_page(user_id: int, request: Request, _=Depends(require_auth)):
    user = await user_detail(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return templates.TemplateResponse(request, "user_detail.html", {"user": user})


@app.post("/users/{user_id}/quota")
async def update_quota(
    user_id: int,
    bonus_questions: int = Form(...),
    _=Depends(require_auth),
):
    async with async_session_factory() as db:
        await repo.set_bonus_questions(db, user_id, bonus_questions)
    return RedirectResponse(url=f"/users/{user_id}", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/users/{user_id}/subscription")
async def update_subscription(
    user_id: int,
    action: str = Form(...),
    _=Depends(require_auth),
):
    async with async_session_factory() as db:
        if action == "grant":
            await repo.grant_subscription(db, user_id)
        elif action == "revoke":
            await repo.revoke_subscription(db, user_id)
            # Also cancel the Dodo subscription so it doesn't auto-renew and
            # re-grant Pro.  We retrieve the subscription_id from the last
            # subscription_activated event payload (stored by the webhook).
            settings = get_settings()
            if settings.dodo_api_key:
                last_evt = await repo.get_last_event(db, user_id, "subscription_activated")
                sub_id = (
                    (last_evt.payload or {}).get("subscription_id")
                    if last_evt
                    else None
                )
                if sub_id:
                    try:
                        from dodopayments import AsyncDodoPayments

                        async with AsyncDodoPayments(
                            bearer_token=settings.dodo_api_key,
                            environment=settings.dodo_mode,
                        ) as dodo:
                            await dodo.subscriptions.update(
                                sub_id,
                                cancel_at_next_billing_date=True,
                                cancel_reason="cancelled_by_merchant",
                            )
                    except Exception:
                        import logging
                        logging.getLogger(__name__).warning(
                            "admin_dodo_cancel_failed", extra={"sub_id": sub_id}
                        )
    return RedirectResponse(url=f"/users/{user_id}", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/users/{user_id}/block")
async def toggle_block(
    user_id: int,
    action: str = Form(...),
    _=Depends(require_auth),
):
    """Block or unblock a user (admin abuse kill-switch).

    A blocked user cannot trigger any bot processing — no speech-to-text, TTS,
    or AI generation — until unblocked.
    """
    blocked = action == "block"
    async with async_session_factory() as db:
        await repo.set_blocked(db, user_id, blocked)
        await repo.log_event(
            db,
            "user_blocked" if blocked else "user_unblocked",
            user_id=user_id,
        )
    return RedirectResponse(url=f"/users/{user_id}", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/users/{user_id}/refund")
async def refund_payment(
    user_id: int,
    charge_id: str = Form(...),
    _=Depends(require_auth),
):
    """Refund a Telegram Stars charge and revoke the subscription.

    Calls Telegram's refundStarPayment with the buyer's Telegram id and the
    payment charge id. On success we revoke Pro access and record a
    ``subscription_refunded`` event so the charge is marked refunded in the UI.
    """
    async with async_session_factory() as db:
        user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    settings = get_settings()
    bot = Bot(token=settings.bot_token)
    try:
        await bot.refund_star_payment(
            user_id=user.telegram_id,
            telegram_payment_charge_id=charge_id,
        )
    except TelegramAPIError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Refund failed: {exc}",
        ) from exc
    finally:
        await bot.session.close()

    async with async_session_factory() as db:
        await repo.revoke_subscription(db, user_id)
        await repo.log_event(
            db,
            "subscription_refunded",
            user_id=user_id,
            payload={"charge_id": charge_id},
        )
    return RedirectResponse(url=f"/users/{user_id}", status_code=status.HTTP_303_SEE_OTHER)
