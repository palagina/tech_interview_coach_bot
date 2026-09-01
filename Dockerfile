FROM python:3.11-slim

# ffmpeg is required for TTS OGG/Opus conversion
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml alembic.ini ./
COPY bot ./bot
COPY admin ./admin
COPY webhook ./webhook
COPY scripts ./scripts
RUN pip install --no-cache-dir .

# Drop root privileges — run as an unprivileged user
RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

CMD ["python", "-m", "bot.main"]
