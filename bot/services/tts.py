import asyncio
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from bot.config import get_settings
from bot.logging_config import get_logger
from bot.services.openai_client import get_client

log = get_logger(__name__)
_settings = get_settings()


def _convert_mp3_to_ogg(mp3_path: Path, ogg_path: Path) -> None:
    """Re-encode MP3 to OGG/Opus so Telegram treats it as a voice message."""
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(mp3_path),
            "-c:a",
            "libopus",
            "-b:a",
            "48k",
            str(ogg_path),
        ],
        check=True,
        capture_output=True,
    )


async def synthesize_voice(text: str) -> bytes:
    """Generate speech from text and return OGG/Opus bytes for a Telegram voice."""
    response = await get_client().audio.speech.create(
        model=_settings.tts_model,
        voice=_settings.tts_voice,
        input=text,
        response_format="mp3",
    )
    mp3_bytes = response.content

    def _process() -> bytes:
        with TemporaryDirectory() as tmp:
            mp3_path = Path(tmp) / "speech.mp3"
            ogg_path = Path(tmp) / "speech.ogg"
            mp3_path.write_bytes(mp3_bytes)
            _convert_mp3_to_ogg(mp3_path, ogg_path)
            return ogg_path.read_bytes()

    return await asyncio.to_thread(_process)
