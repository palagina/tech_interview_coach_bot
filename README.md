# Interview Practice Bot

A Telegram bot that helps you practise tech interviews **orally in English**. It
asks tailored interview questions as **voice messages**, listens to your **voice
replies**, and gives structured text feedback.

See [interview-bot-plan.md](interview-bot-plan.md) for the full plan and cost estimate.

## How it works

1. `/start` → tell the bot your target position
2. Optionally paste the vacancy description (or `/skip`)
3. The bot generates questions and asks them one by one as voice messages
4. You reply by voice; the bot transcribes, evaluates, and gives feedback
5. At the end you get a session summary with scores per category

## Tech stack

- **aiogram 3** — Telegram bot framework (async, FSM)
- **OpenAI** — GPT-4o (questions), GPT-4o-mini (feedback), TTS, Whisper (STT)
- **PostgreSQL** — sessions, questions, answers, scores
- **Redis** — FSM conversation state
- **ffmpeg** — MP3 → OGG/Opus conversion for Telegram voice

## Quick start (Docker)

```bash
cp .env.example .env
# edit .env: add BOT_TOKEN (from @BotFather) and OPENAI_API_KEY
docker compose up --build
```

## Local development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
# make sure ffmpeg is installed and Postgres/Redis are running
cp .env.example .env   # set POSTGRES_HOST=localhost, REDIS_HOST=localhost
python -m bot.main
```

## Project layout

```
bot/
├── config.py              # Pydantic settings from .env
├── logging_config.py      # structlog setup
├── main.py                # entry point (long polling)
├── db/
│   ├── models.py          # SQLAlchemy models
│   ├── engine.py          # async engine / session factory
│   └── repository.py      # data-access functions
├── services/
│   ├── openai_client.py   # shared AsyncOpenAI client
│   ├── question_engine.py # GPT-4o question generation
│   ├── tts.py             # OpenAI TTS → OGG voice
│   ├── stt.py             # Whisper transcription
│   └── feedback.py        # answer analysis
└── handlers/
    ├── states.py          # FSM states
    ├── session.py         # conversation flow
    └── formatting.py      # message formatting
```

## Notes

- TTS audio is cached: after the first send, the Telegram `file_id` is stored and
  reused, so repeated questions cost nothing extra.
- Answer length is capped (default 180s) to keep Whisper costs predictable.
- Daily session limit (default 3) prevents abuse.
