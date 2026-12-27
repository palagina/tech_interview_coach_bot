# Tech Interview Coach Bot

A Telegram bot that helps you practise tech interviews **orally in English**. It
asks tailored interview questions as **voice messages**, listens to your **voice
replies**, and gives structured text feedback on your answers and English clarity.

## How it works

1. `/start` → tell the bot your target position
2. Optionally paste the vacancy description (or `/skip`)
3. The bot generates 10 questions tailored to your role and asks them one by one as voice messages
4. You reply by voice; the bot transcribes, evaluates, and gives feedback
5. At the end you get a session summary with scores per category
6. When you finish all questions, a new batch is generated — **previously asked questions are never repeated**

## Commands

| Command | Description |
|---|---|
| `/start` | Start a new interview session |
| `/newrole` | Switch to a different position |
| `/skip` | Skip the current question |
| `/repeat` | Replay the current question voice message |
| `/cancel` | Stop the current session |
| `/quota` | Check your question balance |
| `/subscribe` | Upgrade to Pro |
| `/history` | Your last 10 sessions |
| `/stats` | Progress chart and trend |
| `/help` | How to use the bot |

## Plans

| | Free | Pro |
|---|---|---|
| Welcome pool | 5 questions (one-time) | 5 questions (one-time) |
| After that | 3 / week | 100 / month |
| Notifications | Weekly reset reminder | — |

Users are identified by Telegram ID — deleting and re-adding the bot does **not** reset the welcome pool.

## Tech stack

- **aiogram 3** — Telegram bot framework (async, FSM)
- **OpenAI** — GPT-6.1 Terra (questions), GPT-6 Luna (feedback), Realtime TTS (gpt-realtime-2.1-mini), GPT Transcribe (STT)
- **PostgreSQL 16** — users, sessions, questions, answers, events
- **Redis 7** — FSM conversation state
- **ffmpeg** — PCM → OGG/Opus conversion for Telegram voice messages
- **FastAPI + Jinja2** — admin web panel
- **Docker Compose** — local dev and production
- **GitHub Actions** — CI (pytest) + CD (auto-deploy to Hetzner on push to main)

## Project layout

```
bot/
├── config.py              # Pydantic settings from .env
├── main.py                # entry point — polling + background notification loop
├── db/
│   ├── models.py          # SQLAlchemy models (User, Session, Question, Answer, BotEvent)
│   ├── engine.py          # async engine / session factory
│   ├── repository.py      # all data-access functions
│   └── migrations/        # Alembic migration versions
├── services/
│   ├── openai_client.py   # shared AsyncOpenAI client (lazy, lru_cache)
│   ├── question_engine.py # question generation (exclude already-asked)
│   ├── tts.py             # Realtime TTS → OGG voice
│   ├── stt.py             # transcription
│   ├── feedback.py        # answer analysis
│   ├── quota.py           # free/pro quota logic
│   └── notifications.py   # weekly quota-reset background task
└── handlers/
    ├── states.py          # FSM states
    ├── session.py         # main conversation flow
    ├── history.py         # /history and /stats
    ├── subscription.py    # /quota and /subscribe
    └── formatting.py      # message formatting helpers
admin/
├── app.py                 # FastAPI app with HTTP Basic Auth
├── queries.py             # read-only DB queries for the panel
└── templates/             # Bootstrap 5 Jinja2 templates
scripts/
└── setup_server.sh        # one-time Hetzner server bootstrap
```

## Local development

```bash
# Prerequisites: Python 3.11+, ffmpeg, PostgreSQL 16, Redis
brew install ffmpeg postgresql@16 redis
brew services start postgresql@16 redis

python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env
# Set POSTGRES_HOST=localhost, REDIS_HOST=localhost
# Add BOT_TOKEN and OPENAI_API_KEY

createuser -s interview && createdb -O interview interview_bot
python3 -m alembic upgrade head
python3 -m bot.main
```

Run tests:
```bash
python3 -m pytest tests/ -v
```

## Deployment (Hetzner)

### Server: `<SERVER_IP>` (CX23, Ubuntu 24.04)

### First-time setup

```bash
# Bootstrap the server (installs Docker, creates deploy user, clones repo)
ssh <DEPLOY_USER>@<SERVER_IP> "bash -s" < scripts/setup_server.sh

# Set secrets on the server
ssh <DEPLOY_USER>@<SERVER_IP> "nano /home/deploy/interview-bot/.env"
# Fill in: BOT_TOKEN, OPENAI_API_KEY, ADMIN_PASSWORD, POSTGRES_PASSWORD
# Keep:    POSTGRES_HOST=postgres, REDIS_HOST=redis  (Docker service names)
# Keep:    POSTGRES_BIND_HOST=127.0.0.1 (never expose Postgres publicly)

# Start everything
ssh <DEPLOY_USER>@<SERVER_IP> "cd /home/deploy/interview-bot && \
  docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build"

# Run migrations
ssh <DEPLOY_USER>@<SERVER_IP> "cd /home/deploy/interview-bot && \
  docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  exec bot python3 -m alembic upgrade head"
```

### Auto-deploy on push

Every push to `main` triggers GitHub Actions:
1. Runs `pytest` — if tests pass →
2. SSHs into the server → `git pull` → `docker compose up --build` → `alembic upgrade head`

Required GitHub secrets (repo → Settings → Secrets → Actions):

| Secret | Value |
|---|---|
| `HETZNER_HOST` | `<SERVER_IP>` |
| `HETZNER_SSH_KEY` | contents of `~/.ssh/<deploy_key>` (private key) |

### Manual deploy

```bash
git add -A && git commit -m "your message" && git push
# GitHub Actions handles the rest — watch progress under the Actions tab
```

### PostgreSQL security hardening (important)

- PostgreSQL must not be exposed on a public interface.
- In this project, [docker-compose.yml](docker-compose.yml) binds DB to `127.0.0.1` by default.
- Keep `POSTGRES_BIND_HOST=127.0.0.1` on the server.
- If remote DB administration is needed, use SSH tunneling or VPN, not a public `5432` port.

Useful checks on the server:

```bash
# Should show 127.0.0.1:5432 (or no host binding), never 0.0.0.0:5432
sudo ss -lntp | grep 5432

# If UFW is enabled, make sure 5432 is denied publicly
sudo ufw status
```

### Admin panel

Access via SSH tunnel (no domain needed):
```bash
ssh -L 8080:localhost:8080 <DEPLOY_USER>@<SERVER_IP>
```
Then open **http://localhost:8080** — login with `<ADMIN_USER>` / your `ADMIN_PASSWORD`.

The dashboard shows:
- Total users, sessions, answers, subscribers, paywall hits
- Event counts per type (last 30 days): `new_user`, `session_started`, `session_completed`, `paywall_hit`, `quota_reset_notified`
- Recent events table with timestamps and payloads

### Stats API

`GET /api/stats` on the admin app returns aggregate marketing-funnel counts
as JSON (totals, last 7/30 days, event counts, website start sources) — no
user-identifying data. It is protected by a dedicated `X-API-Key` header
checked against the `STATS_API_KEY` env var, separate from the admin
login/password, and fails closed (503) when `STATS_API_KEY` is unset.

The admin app is not exposed publicly, so the endpoint is reachable only
via Tailscale or an SSH tunnel, e.g.:

```bash
curl -H "X-API-Key: <STATS_API_KEY>" https://interview-admin.tail7a65d9.ts.net/api/stats
# or, through the SSH tunnel above:
curl -H "X-API-Key: <STATS_API_KEY>" http://localhost:8080/api/stats
```

Generate the key with `openssl rand -hex 32` and set it only in the server
`.env`; never commit the real value.

## Data & backups

### Where data lives

- **PostgreSQL** data: Docker named volume `pgdata` on the server
- Survives: restarts, redeployments, `docker compose down`
- Destroyed only by: `docker compose down -v` (explicit volume deletion)

### Automatic daily backup

A `backup` service runs daily inside Docker, dumping the DB to:
```
/home/deploy/interview-bot/backups/db_YYYYMMDD_HHMMSS.sql.gz
```
Files older than 7 days are deleted automatically.

### Copy backups to your Mac

```bash
rsync -avz -e "ssh -i ~/.ssh/<deploy_key>" \
  <DEPLOY_USER>@<SERVER_IP>:/home/deploy/interview-bot/backups/ \
  ~/Desktop/hetzner-backups/
```

### Restore from backup

```bash
ssh <DEPLOY_USER>@<SERVER_IP>
cd /home/deploy/interview-bot
gunzip -c backups/db_20260701_030000.sql.gz | \
  docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  exec -T postgres psql -U interview interview_bot
```

### Offsite backup (optional — Backblaze B2)

Add to `.env` on the server:
```
B2_KEY_ID=your-key-id
B2_APP_KEY=your-app-key
B2_BUCKET=interview-bot-backups
B2_ENDPOINT=https://s3.us-west-004.backblazeb2.com
```
Each daily backup is then also uploaded to B2. Leave blank to skip.

## Notes

- TTS audio is cached: after the first send the Telegram `file_id` is stored so repeated questions cost nothing extra.
- Answer length is capped (default 180 s) to keep transcription costs predictable.
- Daily session limit (default 3) prevents abuse.
- `httpx` is pinned to `>=0.27.0,<0.28.0` due to a transport compatibility issue with the OpenAI SDK.
