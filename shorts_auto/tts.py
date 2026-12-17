"""Text-to-speech via edge-tts (free, keyless) with clean failure handling."""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger("shorts_auto.tts")

DEFAULT_VOICES = {
    "en": "en-IN-PrabhatNeural",
    "ta": "ta-IN-ValluvarNeural",
    "hi": "hi-IN-MadhurNeural",
}


class TTSError(Exception):
    pass


def clean_text_for_tts(text: str) -> str:
    t = str(text or "")
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[#*_`~<>]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def voice_for(channel: dict, app_cfg: Any, language: str | None = None) -> str:
    lang = (language or channel.get("language", "en")).split("-")[0].lower()
    ch_voices = (channel.get("tts") or {}).get("voices") or {}
    if lang in ch_voices:
        return str(ch_voices[lang])
    voices = getattr(app_cfg, "tts", {}).get("voices", {}) if app_cfg is not None else {}
    return str(voices.get(lang) or DEFAULT_VOICES.get(lang) or DEFAULT_VOICES["en"])


def tts_settings(app_cfg: Any, channel: dict) -> tuple[str, str]:
    base = getattr(app_cfg, "tts", {}) if app_cfg is not None else {}
    ch_tts = channel.get("tts") or {}
    rate = str(ch_tts.get("rate") or base.get("rate") or "+0%")
    pitch = str(ch_tts.get("pitch") or base.get("pitch") or "+0Hz")
    return rate, pitch


def tts_available(app_cfg: Any) -> bool:
    provider = str(getattr(app_cfg, "tts", {}).get("provider", "edge") if app_cfg is not None else "edge").lower()
    if provider in ("none", "off", "disabled", ""):
        return False
    try:
        import edge_tts  # noqa: F401
    except Exception:
        return False
    return True


async def _edge_save(text: str, voice: str, out_path: str, rate: str, pitch: str) -> None:
    import edge_tts

    communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
    await communicate.save(out_path)


def synthesize_speech(
    text: str,
    out_path: str | Path,
    voice: str,
    rate: str = "+8%",
    pitch: str = "+0Hz",
    retries: int = 1,
) -> Path:
    """Synthesize text to an MP3 file. Raises TTSError on failure."""
    clean = clean_text_for_tts(text)
    if not clean:
        raise TTSError("empty text for TTS")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        import edge_tts  # noqa: F401
    except Exception as exc:
        raise TTSError("edge-tts is not installed") from exc
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            if out.exists():
                out.unlink()
            asyncio.run(_edge_save(clean, voice, str(out), rate, pitch))
            if not out.exists() or out.stat().st_size < 800:
                raise TTSError("edge-tts returned an empty audio file")
            return out
        except Exception as exc:
            last_err = exc
            log.warning("TTS attempt %s failed: %s", attempt + 1, str(exc)[:160])
    raise TTSError(f"TTS failed for voice {voice}: {last_err}")
