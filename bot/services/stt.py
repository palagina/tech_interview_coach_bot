import io

from bot.config import get_settings
from bot.logging_config import get_logger
from bot.services.openai_client import get_client

log = get_logger(__name__)
_settings = get_settings()


async def transcribe(audio_bytes: bytes, filename: str = "voice.ogg") -> str:
    """Transcribe a user's voice reply to English text via OpenAI transcription."""
    buffer = io.BytesIO(audio_bytes)
    buffer.name = filename
    try:
        result = await get_client().audio.transcriptions.create(
            model=_settings.stt_model,
            file=buffer,
            language="en",
            response_format="text",
        )
        # response_format="text" returns a plain string.
        return result.strip() if isinstance(result, str) else result.text.strip()
    except Exception as exc:  # noqa: BLE001
        log.error("transcription_failed", error=str(exc))
        return ""
