import asyncio
import base64
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from bot.config import get_settings
from bot.logging_config import get_logger
from bot.services.openai_client import get_client

log = get_logger(__name__)
_settings = get_settings()

# Realtime TTS streams raw PCM16 mono at 24 kHz.
_PCM_RATE = 24000
_TIMEOUT_SECONDS = 60


def _convert_pcm_to_ogg(pcm_path: Path, ogg_path: Path) -> None:
    """Encode raw PCM16/24kHz/mono to OGG/Opus for Telegram voice messages."""
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "s16le",
            "-ar",
            str(_PCM_RATE),
            "-ac",
            "1",
            "-i",
            str(pcm_path),
            "-c:a",
            "libopus",
            "-b:a",
            "48k",
            str(ogg_path),
        ],
        check=True,
        capture_output=True,
    )


async def _collect_pcm(text: str) -> bytes:
    """Ask the Realtime model to speak `text` verbatim; return PCM16 bytes."""
    chunks: list[bytes] = []
    async with get_client().realtime.connect(model=_settings.tts_model) as conn:
        await conn.session.update(
            session={
                "type": "realtime",
                "output_modalities": ["audio"],
                "audio": {
                    "output": {
                        "voice": _settings.tts_voice,
                        "format": {"type": "audio/pcm", "rate": _PCM_RATE},
                    }
                },
            }
        )
        await conn.response.create(
            response={
                "output_modalities": ["audio"],
                "instructions": (
                    "Say exactly the following, nothing else:\n" + text
                ),
                "input": [],
            }
        )
        async for event in conn:
            event_type = getattr(event, "type", "")
            if event_type == "response.output_audio.delta":
                delta = getattr(event, "delta", "") or ""
                if delta:
                    chunks.append(base64.b64decode(delta))
            elif event_type == "error":
                raise RuntimeError(f"Realtime TTS error: {event}")
            elif event_type == "response.done":
                break
    pcm = b"".join(chunks)
    if not pcm:
        raise RuntimeError("Realtime TTS returned no audio")
    return pcm


async def synthesize_voice(text: str) -> bytes:
    """Generate speech from text and return OGG/Opus bytes for a Telegram voice."""
    pcm_bytes = await asyncio.wait_for(_collect_pcm(text), timeout=_TIMEOUT_SECONDS)

    def _process() -> bytes:
        with TemporaryDirectory() as tmp:
            pcm_path = Path(tmp) / "speech.pcm"
            ogg_path = Path(tmp) / "speech.ogg"
            pcm_path.write_bytes(pcm_bytes)
            _convert_pcm_to_ogg(pcm_path, ogg_path)
            return ogg_path.read_bytes()

    return await asyncio.to_thread(_process)
