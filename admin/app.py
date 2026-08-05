import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from admin.queries import dashboard_stats, event_counts, list_users, recent_events, user_detail
from bot.db.engine import init_db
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
        "dashboard.html",
        {"request": request, "stats": stats, "event_counts": counts, "events": events},
    )


@app.get("/users", response_class=HTMLResponse)
async def users_list(request: Request, _=Depends(require_auth)):
    users = await list_users()
    return templates.TemplateResponse("users.html", {"request": request, "users": users})


@app.get("/users/{user_id}", response_class=HTMLResponse)
async def user_page(user_id: int, request: Request, _=Depends(require_auth)):
    user = await user_detail(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return templates.TemplateResponse("user_detail.html", {"request": request, "user": user})
