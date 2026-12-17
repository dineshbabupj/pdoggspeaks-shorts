"""Talk to YouTube as a viewer: video info, captions, audio and clip downloads.

Uses yt-dlp for metadata and media, YouTube's caption payloads for transcripts,
and faster-whisper only when a video has no usable captions.
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

import requests
import yt_dlp

from .captions import parse_caption_payload
from .probe import run_cmd
from .transcript import Segment, Transcript, Word
from .util import atomic_write_json, read_json

log = logging.getLogger("shorts_auto.fetcher")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"


def _make_cookie_jar() -> str | None:
    """Write YT_COOKIES env var (Netscape format) to a temp file and return its path."""
    raw = os.environ.get("YT_COOKIES")
    if not raw:
        if _browser_cookie_spec() is None:
            log.info("YT_COOKIES not set in environment")
        return None
    # Netscape cookie files use one cookie per line; strip CR and blank lines
    lines = [ln.strip() for ln in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    clean = "\n".join(ln for ln in lines if ln) + "\n"
    fd, path = tempfile.mkstemp(suffix=".txt", prefix="yt_cookies_", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(clean)
        log.info("Created cookie jar at %s (len=%d chars, %d lines)", path, len(clean), clean.count("\n"))
    except Exception as exc:
        log.warning("Failed to write cookie jar: %s", exc)
        try:
            os.unlink(path)
        except Exception:
            pass
        return None
    return path


def _browser_cookie_spec() -> tuple[str, str | None, str | None, str | None] | None:
    """Parse YT_COOKIES_FROM_BROWSER, e.g. ``chromium`` or ``chromium:Default:basic``.

    Lets yt-dlp read a real browser profile's YouTube session directly. A
    cloud machine that a human logged into once can keep using that session
    from its own IP without exporting cookie files.
    """
    raw = (os.environ.get("YT_COOKIES_FROM_BROWSER") or "").strip()
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(":")]
    browser = parts[0].lower()
    if not browser:
        return None
    profile = parts[1] if len(parts) > 1 and parts[1] else None
    keyring = parts[2] if len(parts) > 2 and parts[2] else None
    container = parts[3] if len(parts) > 3 and parts[3] else None
    return (browser, profile, keyring, container)


# yt-dlp player clients to try in order when YouTube bot-checks a datacenter IP.
# The bgutil POT provider (if running) supplies PO tokens for these.
_PLAYER_CLIENT_FALLBACKS = (
    None,             # yt-dlp default clients
    "web_embedded",   # embedded player: usually no bot check
    "tv",             # TV app client
    "mweb",           # mobile web
    "android_vr",     # VR client
    "ios",            # iOS client
)

_BOT_CHECK_MARKERS = (
    "Sign in to confirm you",
    "Requested format is not available",
    "Video unavailable",
    "not a bot",
)


def _extract_info_with_fallback(
    url: str,
    base_opts: dict[str, Any],
    cookie_file: str | None,
    download: bool = False,
) -> dict[str, Any]:
    """Run yt-dlp extract_info trying several player clients until one works.

    YouTube's bot check on datacenter IPs is probabilistic; different player
    clients are challenged differently, so rotating clients usually gets a
    working response within a couple of attempts.
    """
    last_exc: Exception | None = None
    browser_spec = None if cookie_file else _browser_cookie_spec()
    if browser_spec:
        log.info("Using browser cookies from %s profile=%s", browser_spec[0], browser_spec[1] or "default")
    for client in _PLAYER_CLIENT_FALLBACKS:
        opts = dict(base_opts)
        if cookie_file:
            opts["cookiefile"] = cookie_file
        elif browser_spec:
            opts["cookiesfrombrowser"] = browser_spec
        if client:
            opts["extractor_args"] = {"youtube": {"player_client": [client]}}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=download)
            if info:
                if client:
                    log.info("yt-dlp succeeded with player_client=%s", client)
                return info
            raise FetchError("yt-dlp returned no info")
        except Exception as exc:  # noqa: BLE001 - classify then retry/raise
            msg = str(exc)
            if any(marker in msg for marker in _BOT_CHECK_MARKERS):
                last_exc = exc
                log.warning(
                    "yt-dlp client=%s blocked (%s), trying next client",
                    client or "default",
                    msg[:120].replace("\n", " "),
                )
                time.sleep(2)
                continue
            raise
    raise FetchError(f"All yt-dlp player clients failed: {last_exc}")


class FetchError(Exception):
    pass


class SourceMismatchError(FetchError):
    pass


class NoCaptionsError(FetchError):
    pass


def _watch_url(video_id_or_url: str) -> str:
    if video_id_or_url.startswith("http"):
        return video_id_or_url
    return f"https://www.youtube.com/watch?v={video_id_or_url}"


def _clean_info(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "video_id": info.get("id") or "",
        "title": info.get("title") or "",
        "description": info.get("description") or "",
        "tags": list(info.get("tags") or []),
        "duration": float(info.get("duration") or 0.0),
        "channel_id": info.get("channel_id") or "",
        "channel": info.get("channel") or info.get("uploader") or "",
        "uploader_id": info.get("uploader_id") or "",
        "webpage_url": info.get("webpage_url") or "",
        "upload_date": info.get("upload_date") or "",
        "thumbnail": info.get("thumbnail") or "",
        "view_count": info.get("view_count"),
        "subtitles": info.get("subtitles") or {},
        "automatic_captions": info.get("automatic_captions") or {},
    }


def fetch_video_info(video_id_or_url: str, cache_dir: Path | None = None, timeout_sec: int = 60) -> dict[str, Any]:
    """Fetch metadata via yt-dlp (no download). Cached for 6 hours."""
    vid = _extract_id(video_id_or_url)
    cache_file = (cache_dir / "meta" / f"{vid}.json") if (cache_dir and vid) else None
    if cache_file and cache_file.exists() and time.time() - cache_file.stat().st_mtime < 6 * 3600:
        data = read_json(cache_file)
        if data and data.get("title"):
            return data
    cookie_file = _make_cookie_jar()
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": timeout_sec,
        "extractor_retries": 2,
    }
    if cookie_file:
        log.info("Using cookie file: %s", cookie_file)
    elif _browser_cookie_spec():
        log.info("Using browser cookies from %s", _browser_cookie_spec()[0])
    else:
        log.warning("No YT_COOKIES or YT_COOKIES_FROM_BROWSER available, yt-dlp will run without cookies")
    try:
        info = _extract_info_with_fallback(_watch_url(video_id_or_url), opts, cookie_file, download=False)
    except FetchError:
        raise
    except Exception as exc:
        raise FetchError(f"yt-dlp metadata failed for {video_id_or_url}: {exc}") from exc
    finally:
        if cookie_file:
            try:
                os.unlink(cookie_file)
            except Exception:
                pass
    if not info:
        raise FetchError(f"No metadata returned for {video_id_or_url}")
    if info.get("_type") == "playlist":
        entries = info.get("entries") or []
        if not entries:
            raise FetchError(f"No playable entry for {video_id_or_url}")
        info = entries[0]
    clean = _clean_info(info)
    if cache_file:
        atomic_write_json(cache_file, clean)
    return clean


def _extract_id(video_id_or_url: str) -> str:
    if not video_id_or_url.startswith("http"):
        return video_id_or_url
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/)([\w-]{11})", video_id_or_url)
    return m.group(1) if m else ""


# ------------------------------------------------------------------ captions
_FORMAT_RANK = {"json3": 0, "srv3": 1, "json": 2, "vtt": 3, "srv1": 4, "ttml": 5, "srt": 6}


def _lang_keys(tracks: dict[str, Any], languages: list[str]) -> list[str]:
    keys: list[str] = []
    available = list(tracks.keys())
    for lang in languages:
        lang_l = lang.lower()
        cands = [lang]
        base = lang_l.split("-")[0]
        cands += [f"{lang}-orig", f"{base}-orig", base, f"{lang_l}-orig"]
        cands += [k for k in available if k.lower().split("-")[0] == base]
        for c in cands:
            for k in available:
                if k.lower() == c.lower() and k not in keys:
                    keys.append(k)
    return keys


def caption_candidates(info: dict[str, Any], languages: list[str], prefer: str = "auto") -> list[dict[str, Any]]:
    """Ordered list of caption payloads to try: {lang, source, ext, url}."""
    auto = info.get("automatic_captions") or {}
    manual = info.get("subtitles") or {}
    tracks_order = [(auto, "auto"), (manual, "manual")] if prefer != "manual" else [(manual, "manual"), (auto, "auto")]
    out: list[dict[str, Any]] = []
    for tracks, source in tracks_order:
        if not tracks:
            continue
        for lang in _lang_keys(tracks, languages):
            formats = sorted(tracks.get(lang) or [], key=lambda f: _FORMAT_RANK.get(str(f.get("ext", "")).lower(), 99))
            for f in formats:
                ext = str(f.get("ext", "")).lower()
                if ext not in _FORMAT_RANK or not f.get("url"):
                    continue
                out.append({"lang": lang, "source": source, "ext": ext, "url": f["url"]})
    return out


def fetch_transcript(
    video_id_or_url: str,
    languages: list[str],
    prefer: str,
    cache_dir: Path,
    info: dict[str, Any] | None = None,
    channel_id: str | None = None,
) -> Transcript:
    """Get transcript from YouTube captions (cached). Raises NoCaptionsError."""
    vid = _extract_id(video_id_or_url)
    cache_file = cache_dir / "transcripts" / f"{vid}.json"
    if cache_file.exists():
        cached = read_json(cache_file)
        if cached and cached.get("segments"):
            return Transcript.from_dict(cached)
    info = info or fetch_video_info(video_id_or_url, cache_dir)
    if channel_id and info.get("channel_id") and info["channel_id"] != channel_id:
        raise SourceMismatchError(
            f"Video {vid} belongs to channel {info['channel_id']}, not the configured source {channel_id}"
        )
    langs = list(languages)
    # Add the video's spoken language as a late fallback before giving up.
    if info.get("language") and info["language"] not in langs:
        langs.append(str(info["language"]))
    errors: list[str] = []
    session = requests.Session()
    for cand in caption_candidates(info, langs, prefer):
        try:
            resp = session.get(cand["url"], headers={"User-Agent": UA}, timeout=30)
            if resp.status_code != 200 or not resp.text.strip():
                errors.append(f"{cand['source']}:{cand['lang']}:{cand['ext']} HTTP {resp.status_code} empty={not resp.text.strip()}")
                continue
            payload: Any = resp.text
            if cand["ext"] in ("json3", "json"):
                try:
                    import json as _json

                    payload = _json.loads(resp.text)
                except ValueError:
                    payload = resp.text
            tr = parse_caption_payload(payload, cand["ext"], video_id=vid, language=cand["lang"], source=cand["source"])
            if tr.segments and len(tr.text) > 20:
                tr.save(str(cache_file))
                return tr
            errors.append(f"{cand['source']}:{cand['lang']}:{cand['ext']} parsed empty")
        except Exception as exc:  # network / parse
            errors.append(f"{cand['source']}:{cand['lang']}:{cand['ext']} {exc}")
            continue
    raise NoCaptionsError(f"No usable captions for {vid} (tried {len(errors)} candidates): {'; '.join(errors[:4])}")


# ------------------------------------------------------------------ audio / whisper
def download_audio(video_id_or_url: str, cache_dir: Path) -> Path:
    vid = _extract_id(video_id_or_url)
    out_dir = cache_dir / "audio"
    out_dir.mkdir(parents=True, exist_ok=True)
    wav = out_dir / f"{vid}.wav"
    if wav.exists() and wav.stat().st_size > 1024:
        return wav
    cookie_file = _make_cookie_jar()
    opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "bestaudio/best",
        "outtmpl": str(out_dir / f"{vid}.%(ext)s"),
        "noplaylist": True,
        "overwrites": True,
        "retries": 3,
        "socket_timeout": 60,
    }
    try:
        _extract_info_with_fallback(_watch_url(video_id_or_url), opts, cookie_file, download=True)
    except Exception as exc:
        raise FetchError(f"Audio download failed for {vid}: {exc}") from exc
    finally:
        if cookie_file:
            try:
                os.unlink(cookie_file)
            except Exception:
                pass
    src = next((p for p in out_dir.glob(f"{vid}.*") if p.suffix.lower() != ".wav"), None)
    if not src:
        raise FetchError(f"Audio file missing after download for {vid}")
    run_cmd(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
        timeout=600,
    )
    return wav


def transcribe_audio_with_whisper(
    audio_path: str | Path,
    language: str | None = "en",
    model_size: str = "small",
    cache_dir: Path | None = None,
    video_id: str = "",
) -> Transcript:
    """Local faster-whisper fallback with word timestamps."""
    try:
        from faster_whisper import WhisperModel
    except Exception as exc:
        raise FetchError("faster-whisper is not installed; cannot transcribe without captions") from exc
    download_root = str((cache_dir or Path("cache")) / "whisper")
    model = WhisperModel(model_size, device="cpu", compute_type="int8", download_root=download_root)
    lang_arg = (language or "").split("-")[0].lower() or None
    segments_iter, info = model.transcribe(
        str(audio_path), language=lang_arg, word_timestamps=True, vad_filter=True, beam_size=5
    )
    segments: list[Segment] = []
    for seg in segments_iter:
        words: list[Word] = []
        for w in seg.words or []:
            tok = (w.word or "").strip()
            if tok:
                words.append(Word(float(w.start), float(w.end), tok))
        text = (seg.text or "").strip()
        if text:
            segments.append(Segment(float(seg.start), float(seg.end), text, words))
    if not segments:
        raise FetchError("Whisper returned an empty transcript")
    lang = str(getattr(info, "language", None) or language or "en")
    return Transcript(segments=segments, language=lang, source="whisper", video_id=video_id)


# ------------------------------------------------------------------ media sections
def _find_media(out_stem: Path) -> Path | None:
    for ext in (".mp4", ".mkv", ".webm", ".mov"):
        cand = out_stem.with_suffix(ext)
        if cand.exists() and cand.stat().st_size > 1024:
            return cand
    return None


def _ydl_opts_section(out_tmpl: str, start: float, end: float, max_height: int) -> dict[str, Any]:
    return {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "overwrites": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 60,
        "format": (
            f"bv*[height<={max_height}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={max_height}]+ba/b[height<={max_height}][ext=mp4]/b"
        ),
        "merge_output_format": "mp4",
        "outtmpl": out_tmpl,
        "download_ranges": lambda info, ydl: [{"start_time": float(start), "end_time": float(end)}],
        "force_keyframes_at_cuts": True,
    }


def fetch_clip_video(
    video_id_or_url: str,
    start: float,
    end: float,
    out_path: Path,
    cache_dir: Path,
    max_height: int = 1080,
) -> tuple[Path, float]:
    """Download the source only around [start, end].

    Returns (media_path, offset) where `offset` is the clip's start time inside
    the returned file: 0 for a section download, `start` for a full fallback.
    """
    vid = _extract_id(video_id_or_url)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cache_sec = cache_dir / "clips" / f"{vid}_{int(start)}_{int(end)}.mp4"
    if cache_sec.exists() and cache_sec.stat().st_size > 4096:
        return cache_sec, 0.0
    cache_sec.parent.mkdir(parents=True, exist_ok=True)
    cookie_file = _make_cookie_jar()
    # 1) section download (fast: only the needed seconds)
    try:
        tmp_stem = cache_sec.with_suffix("")
        opts = _ydl_opts_section(str(tmp_stem) + ".%(ext)s", start, end, max_height)
        _extract_info_with_fallback(_watch_url(video_id_or_url), opts, cookie_file, download=True)
        media = _find_media(tmp_stem)
        if media and media.suffix != ".mp4":
            media = media.rename(cache_sec)
        if cache_sec.exists() and cache_sec.stat().st_size > 4096:
            return cache_sec, 0.0
    except Exception as exc:
        log.warning("Section download failed for %s [%s-%s]: %s", vid, start, end, str(exc)[:200])
    # 2) full download fallback (caller trims at `offset`)
    full = cache_dir / "clips" / f"{vid}_full.mp4"
    if not (full.exists() and full.stat().st_size > 4096):
        base = full.with_suffix("")
        opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "overwrites": True,
            "retries": 3,
            "socket_timeout": 60,
            "format": f"bv*[height<={min(max_height, 720)}][ext=mp4]+ba[ext=m4a]/b[height<={min(max_height, 720)}][ext=mp4]/b",
            "merge_output_format": "mp4",
            "outtmpl": str(base) + ".%(ext)s",
        }
        try:
            _extract_info_with_fallback(_watch_url(video_id_or_url), opts, cookie_file, download=True)
        except Exception as exc:
            raise FetchError(f"Video download failed for {vid}: {exc}") from exc
        finally:
            if cookie_file:
                try:
                    os.unlink(cookie_file)
                except Exception:
                    pass
        media = _find_media(base)
        if not media:
            raise FetchError(f"Downloaded file missing for {vid}")
        if media != full:
            if full.exists():
                full.unlink()
            media = media.rename(full)
    return full, float(start)
