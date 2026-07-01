# Tech Interview Practice Telegram Bot — Implementation Plan & Cost Estimate

---

## Overview

A Telegram chatbot that simulates real tech interview conditions. The bot:
1. Collects the user's target position and optional vacancy description
2. Generates relevant interview questions using an LLM
3. Asks each question as a **voice message** (TTS)
4. Receives the user's **voice reply** (STT transcription)
5. Analyses the answer and returns structured **text feedback**

Primary goal: train candidates to answer technical questions **orally in English**.

---

## Architecture

```
User (Telegram)
    │
    ▼
Telegram Bot API
    │
    ▼
Bot Backend (Python / aiogram 3)
    ├── Session Manager  ←→  Redis (conversation state)
    ├── Question Engine  ←→  OpenAI GPT-4o (question generation)
    ├── TTS Module       ←→  OpenAI TTS (question → .ogg voice)
    ├── STT Module       ←→  OpenAI Whisper (user voice → text)
    ├── Feedback Engine  ←→  OpenAI GPT-4o (answer analysis)
    └── Persistence      ←→  PostgreSQL (sessions, history, scores)
```

---

## Conversation Flow

```
/start
  └─▶ "What position are you preparing for?" (text)
        └─▶ [user: e.g. "Senior Python Backend Engineer"]
              └─▶ "Paste the vacancy description (optional, send /skip)"
                    └─▶ [user: text or /skip]
                          └─▶ Generate 10 tailored questions
                                └─▶ [loop per question]
                                      │
                                      ├─▶ Send question as 🎙 voice message (TTS)
                                      │
                                      ├─▶ "Please reply with a voice message"
                                      │
                                      ├─▶ [user sends voice message]
                                      │
                                      ├─▶ Transcribe voice → text (Whisper)
                                      │
                                      └─▶ Analyse answer → send text feedback
                                            (score, strengths, gaps, ideal answer hint)
                                [end of session]
  └─▶ Send session summary (overall score, weak areas, recommended topics)
```

---

## Implementation Phases

### Phase 1 — Project Skeleton (Week 1)

**Goal:** Runnable bot with basic conversation flow, no AI yet.

- [ ] Set up Python project with `aiogram 3`, `poetry`/`uv`
- [ ] Register bot via @BotFather, configure webhook
- [ ] Implement FSM (Finite State Machine) conversation states:
  - `WAITING_POSITION` → `WAITING_VACANCY` → `IN_SESSION` → `AWAITING_ANSWER`
- [ ] PostgreSQL schema:
  - `users(telegram_id, created_at)`
  - `sessions(id, user_id, position, vacancy, started_at, ended_at)`
  - `questions(id, session_id, text, audio_file_id, order_index)`
  - `answers(id, question_id, transcript, feedback_json, score, answered_at)`
- [ ] Redis session store for in-memory FSM state
- [ ] Docker Compose: bot + postgres + redis
- [ ] Health-check endpoint (FastAPI or aiohttp)

**Deliverables:** Bot runs locally, accepts text, persists sessions to DB.

---

### Phase 2 — Question Generation (Week 1–2)

**Goal:** Generate position-specific interview questions.

- [ ] OpenAI client wrapper with retry/back-off
- [ ] Question generation prompt:
  - Input: `position`, `vacancy_description` (optional)
  - Output: JSON array of 10 questions, each with `category` (system design, algorithms, behavioural, etc.)
  - Use structured outputs / `response_format: json_object`
- [ ] Cache generated question sets per position hash (Redis, 24 h TTL) to reduce API costs
- [ ] Fallback: curated static question bank for common roles (Python dev, Frontend, DevOps, etc.)

**Prompt template (simplified):**
```
You are a senior technical interviewer. Generate 10 interview questions for a
"{position}" role. {vacancy_context} Return JSON:
[{"id":1,"category":"algorithms","question":"...","difficulty":"medium"}, ...]
Include a mix: 3 technical/domain, 2 algorithms/DS, 2 system design,
2 behavioural, 1 English communication quality check.
```

---

### Phase 3 — Voice I/O (Week 2–3)

**Goal:** Bot speaks questions; bot listens to user audio replies.

#### Text → Speech (TTS)
- Use **OpenAI TTS API** (`tts-1` model, voice: `onyx` or `nova`)
- Convert question text → MP3 → re-encode to OGG Opus (Telegram voice format)
- Use `ffmpeg` for format conversion
- Cache audio files: store `file_id` in DB after first upload to Telegram CDN

#### Speech → Text (STT)
- Telegram sends voice messages as OGG Opus files
- Download file via Bot API → pass to **OpenAI Whisper API** (`whisper-1`)
- Language hint: `language="en"` to improve accuracy
- Store raw transcript + confidence in `answers` table

**Key implementation detail:**
Telegram voice messages are limited to arbitrary length; add a 3-minute cap with a user warning to keep Whisper costs predictable.

---

### Phase 4 — Answer Analysis & Feedback (Week 3)

**Goal:** Evaluate transcribed answers and produce actionable feedback.

- [ ] Feedback generation prompt:
  - Input: `question`, `transcript`, `position`, `difficulty`
  - Output: structured JSON feedback
- [ ] Feedback schema:
```json
{
  "score": 7,              // 1–10
  "english_clarity": 8,   // pronunciation proxy via fluency of transcript
  "strengths": ["..."],
  "gaps": ["..."],
  "ideal_answer_hint": "...",
  "follow_up": "..."       // optional follow-up question
}
```
- [ ] Format feedback as readable Telegram message with emojis and sections
- [ ] Track running score across the session

---

### Phase 5 — Session Summary & UX Polish (Week 3–4)

**Goal:** Complete, polished user experience.

- [ ] End-of-session summary:
  - Overall score, per-category breakdown
  - Top 3 weak areas with recommended study resources (links)
  - Comparison to previous sessions (progress tracking)
- [ ] Commands:
  - `/start` — new session
  - `/skip` — skip vacancy description or current question
  - `/repeat` — replay current question audio
  - `/history` — list past sessions with scores
  - `/stats` — personal progress chart (text-based sparkline)
  - `/help` — usage guide
- [ ] Rate limiting: max 3 sessions/day per user (free tier)
- [ ] Error handling: transcription failures, API timeouts, empty answers
- [ ] Onboarding message with instructions

---

### Phase 6 — Deployment & Monitoring (Week 4)

**Goal:** Production-ready deployment.

- [ ] Dockerise all services
- [ ] Deploy to VPS (Hetzner CX21 or DigitalOcean Droplet)
- [ ] Nginx reverse proxy + SSL (Let's Encrypt)
- [ ] Telegram webhook over HTTPS
- [ ] Environment secrets via `.env` / Docker secrets
- [ ] Structured logging (`structlog`) → stdout
- [ ] Sentry for error tracking (free tier)
- [ ] Basic Prometheus metrics: requests/min, API latency, error rate
- [ ] Automated DB backups (pg_dump cron → S3/Backblaze)

---

## Tech Stack Summary

| Layer | Technology | Rationale |
|---|---|---|
| Bot framework | `aiogram 3` (Python) | Async, FSM built-in, well maintained |
| LLM | OpenAI GPT-4o | Best quality, structured outputs |
| TTS | OpenAI TTS (`tts-1`) | Simple, good English quality |
| STT | OpenAI Whisper (`whisper-1`) | Accurate, handles accents well |
| Database | PostgreSQL 16 | Reliable, relational session/history data |
| Cache / FSM | Redis 7 | Fast ephemeral state |
| Audio conversion | ffmpeg | OGG ↔ MP3 conversion |
| Deployment | Docker Compose on VPS | Simple, reproducible |
| Monitoring | Sentry + Prometheus | Error tracking + metrics |
| CI/CD | GitHub Actions | Lint, test, deploy on push |

---

## Repository Structure

```
interview-bot/
├── bot/
│   ├── handlers/          # Telegram message handlers per state
│   │   ├── onboarding.py
│   │   ├── session.py
│   │   └── voice.py
│   ├── services/
│   │   ├── question_engine.py   # GPT-4o question generation
│   │   ├── tts.py               # OpenAI TTS → Telegram voice
│   │   ├── stt.py               # Whisper transcription
│   │   └── feedback.py          # Answer analysis
│   ├── db/
│   │   ├── models.py            # SQLAlchemy models
│   │   └── migrations/          # Alembic migrations
│   ├── cache/
│   │   └── redis_client.py
│   ├── config.py                # Pydantic settings
│   └── main.py                  # Entry point
├── tests/
├── docker-compose.yml
├── Dockerfile
├── .env.example
└── pyproject.toml
```

---

## Cost Estimate

### OpenAI API Usage (per session assumptions)

| Metric | Value |
|---|---|
| Questions per session | 10 |
| Avg question length | ~25 words / ~130 chars |
| Avg user voice reply | ~90 seconds / ~150 words |
| Avg feedback response | ~200 words / ~1,300 chars |
| Question generation prompt | ~500 input tokens, ~400 output tokens |

#### Per-session API costs

| Service | Usage | Unit price | Cost/session |
|---|---|---|---|
| GPT-4o — question generation | 500 in + 400 out tokens | $2.50 / $10 per 1M | ~$0.0053 |
| GPT-4o — feedback (×10 questions) | 10 × (800 in + 500 out) tokens | $2.50 / $10 per 1M | ~$0.07 |
| OpenAI TTS (`tts-1`) | 10 × 130 chars = 1,300 chars | $15 / 1M chars | ~$0.00002 |
| OpenAI Whisper | 10 × 90 sec = 15 min | $0.006 / min | ~$0.09 |
| **Total per session** | | | **~$0.17** |

> TTS costs are near-zero when audio files are cached after first generation.

#### Monthly cost projections (API only)

| Active users / day | Sessions / day | OpenAI API / month |
|---|---|---|
| 10 | 10 | ~$51 |
| 50 | 50 | ~$255 |
| 200 | 200 | ~$1,020 |
| 1,000 | 1,000 | ~$5,100 |

---

### Infrastructure Costs (monthly)

| Resource | Option | Cost/month |
|---|---|---|
| VPS (bot + db + redis) | Hetzner CX21 (2 vCPU, 4 GB RAM) | ~$6 |
| VPS (bot + db + redis) | DigitalOcean Basic Droplet (2 vCPU, 4 GB) | ~$18 |
| Managed PostgreSQL (optional) | Supabase free tier | $0 (up to 500 MB) |
| Managed PostgreSQL (optional) | DigitalOcean managed DB | ~$15 |
| Object storage (audio cache) | Backblaze B2 (10 GB) | ~$0.10 |
| Domain + SSL | Let's Encrypt (free) + domain | ~$1 |
| Sentry error tracking | Developer plan | $0 |
| **Infrastructure total** | **(self-hosted VPS)** | **~$7–20/month** |

---

### Total Cost Summary

| Scale | OpenAI API | Infrastructure | **Monthly Total** |
|---|---|---|---|
| MVP / testing (10 users/day) | ~$51 | ~$7 | **~$58** |
| Small community (50 users/day) | ~$255 | ~$20 | **~$275** |
| Growth (200 users/day) | ~$1,020 | ~$40 | **~$1,060** |

#### Cost optimisation levers
- **Cache TTS audio**: After first generation, store `file_id` in DB. Re-sending a cached Telegram file costs $0. Saves ~100% of TTS costs after warm-up.
- **Cache question sets**: Same position+vacancy hash → reuse generated questions for 24 h.
- **Use `gpt-4o-mini` for feedback**: At $0.15 / $0.60 per 1M tokens (vs $2.50 / $10), feedback cost drops ~15×. Quality is slightly lower but acceptable for feedback.
- **Whisper batching**: Process audio asynchronously to avoid idle wait costs.
- **Session limits**: 3 free sessions/day per user prevents abuse.

With `gpt-4o-mini` for feedback + TTS caching, cost per session drops to ~**$0.09**, halving all figures above.

---

## Timeline

| Week | Phase | Milestone |
|---|---|---|
| 1 | Phase 1 + 2 | Bot runs, collects position, generates questions (text only) |
| 2 | Phase 3 (TTS) | Bot sends questions as voice messages |
| 3 | Phase 3 (STT) + Phase 4 | User can reply by voice, receives text feedback |
| 4 | Phase 5 + 6 | Session summary, polish, deployed to production |

**Total estimated development time: 3–4 weeks** (solo developer, part-time ~3 h/day).

---

## Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Whisper poor accuracy for non-native English | Add transcript confidence score; prompt user to speak clearly; show transcript to user for confirmation |
| OpenAI API costs spike with viral growth | Per-user daily limits + token usage monitoring alerts |
| Telegram file size limits (voice > 50 MB) | Cap reply duration at 3 minutes; TTS output is always small |
| GPT-4o rate limits | Exponential back-off + queue; fall back to cached question bank |
| User privacy (voice recordings) | Delete audio files from Telegram CDN after transcription; store only transcript; add privacy policy |

---

## Future Enhancements (Post-MVP)

- **Subscription tiers**: Free (3 sessions/day), Pro (unlimited + harder questions)
- **Multi-language support**: Non-English interview practice
- **Mock interview mode**: Full simulated interview with time pressure
- **Progress dashboard**: Web UI with session history and charts
- **Peer comparison**: Anonymous benchmarking against other candidates for same role
- **CV upload**: Parse PDF CV to personalise questions further
- **Follow-up questions**: Dynamic follow-up based on detected gaps in answer
