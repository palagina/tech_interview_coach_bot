import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from admin.queries import (
    api_stats,
    dashboard_stats,
    event_counts,
    list_users,
    recent_events,
    user_detail,
)
from bot.config import get_settings
from bot.db import repository as repo
from bot.db.engine import async_session_factory, init_db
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


@app.get("/api/stats")
async def stats_api(x_api_key: str | None = Header(default=None)):
    """Aggregate-only funnel stats for external tooling over Tailscale.

    Protected by a dedicated X-API-Key (STATS_API_KEY env var) instead of
    the admin Basic auth, so a read-only consumer never needs the admin
    password. Fails closed when the key is not configured. Returns counts
    only — no user-identifying data (see admin.queries.api_stats).
    """
    expected = os.environ.get("STATS_API_KEY", "")
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Stats API is not configured",
        )
    if not x_api_key or not secrets.compare_digest(
        x_api_key.encode(), expected.encode()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )
    return await api_stats()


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
async def users_list(
    request: Request,
    sort: str = "last_active",
    pin_premium: bool = False,
    pin_paywall: bool = False,
    only_lost: bool = False,
    _=Depends(require_auth),
):
    users = await list_users(
        sort=sort,
        pin_premium=pin_premium,
        pin_paywall=pin_paywall,
        only_lost=only_lost,
    )
    return templates.TemplateResponse(
        request,
        "users.html",
        {
            "users": users,
            "sort": sort,
            "pin_premium": pin_premium,
            "pin_paywall": pin_paywall,
            "only_lost": only_lost,
        },
    )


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
