"""Render one real demo Short end-to-end (dry run) on the sample video section.

What is real here: a 30-45 s source section of the main channel's video (cut on
sentence boundaries in the transcript), the transcript (a real manual-caption
fixture), the exact-quote / 30-60 s moment gate, the hook panel + title lint,
the glossary/proofread gate, FFmpeg rendering, karaoke captions, the hook card,
the matter of fact QC gate (ffprobe + EBU R128 loudness), the metadata composer,
the SQLite state and the dashboard JSON.

What is scripted: the LLM replies (a deterministic fixture so the demo works
without an API key) and - when edge-tts is unreachable - the hook voice.

Usage (from the repo root, no secrets needed):

    python scripts/make_demo.py --style news_clean --out output/demo/styles/news_clean
    python scripts/make_demo.py --style behindwoods_quote --out output/demo/styles/behindwoods_quote
    python scripts/make_demo.py --clip path/to/section.mp4 --clip-origin 43.6
    python scripts/make_demo.py --format question_hook

Outputs go to the --out directory (git-ignored):
    demo_short.mp4 / demo_short_<style>.mp4   the rendered Short
    demo_short.json                           metadata sidecar (+ corrected_text, clip span, warnings)
    project/                                  throw-away project (state, docs, cache)
    report.txt                                human-readable summary
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shorts_auto import dashboard, fetcher, render, styles  # noqa: E402
from shorts_auto.captions import parse_json3  # noqa: E402
from shorts_auto.config import load_config  # noqa: E402
from shorts_auto.db import DB  # noqa: E402
from shorts_auto.pipeline import Pipeline  # noqa: E402
from shorts_auto.probe import format_check_report, measure_loudness, probe_media  # noqa: E402
from shorts_auto.tts import TTSError, synthesize_speech  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "sample.json3"
SAMPLE_CACHE = Path(os.environ.get("TEMP", "")) / "opencode" / "sample" / "sec_iiYEKPnGQpU.mp4"
SAMPLE_LONG_CACHE = Path(os.environ.get("TEMP", "")) / "opencode" / "sample" / "sec_long_iiYEKPnGQpU.mp4"
SAMPLE_TTS = Path(os.environ.get("TEMP", "")) / "opencode" / "sample" / "tts_test.mp3"

VIDEO_ID = "iiYEKPnGQpU"
MAIN_URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"
SOURCE_CHANNEL_ID = "UCDA9RcW2ftEWIh5wS6dkhJA"
# A 30-60 s demo must be cut on complete sentence/topic boundaries, never on an
# arbitrary second. The demo uses sentences 12-17 of the caption fixture
# (43.78 s - 75.80 s -> 32 s); the padded span and exact quote are derived from
# the transcript at run time. The cached long section starts at 43.6 s.

MAIN_INFO = {
    "video_id": VIDEO_ID,
    "title": "INDIA SQUARE THE SERIES | 2nd ODI Review | Pdoggspeaks",
    "description": "Review of the second ODI between India and Sri Lanka: India squared the series, but the team balance is a real problem.",
    "channel_id": SOURCE_CHANNEL_ID,
    "tags": ["cricket", "IND vs SL", "Pdoggspeaks", "ODI review", "Team India", "Washington Sundar", "six bowlers"],
    "webpage_url": MAIN_URL,
    "duration": 1777,
}

def demo_moment(transcript) -> tuple[float, float, str]:
    """Padded 30-60 s span + exact verbatim quote for fixture sentences 12-17."""
    sents = transcript.sentences()
    first, last = sents[12], sents[17]
    total = float(transcript.duration or transcript.words[-1].end)
    start = round(max(0.0, float(first.start) - 0.12), 3)
    end = round(min(total, float(last.end) + 0.25), 3)
    quote = " ".join(s.text for s in sents[12:18])
    return start, end, quote


HOOK_PACK = {
    "spoken_hooks": [
        "You picked six bowlers and zero depth. Why will you never learn before it costs you?",
        "You picked six bowlers and zero depth, Washington Sundar cannot fix that. Why will you never learn?",
        "Six bowlers and zero depth? Why will you never learn before it costs you?",
    ],
    "on_screen_hooks": ["No depth at 8?", "No. 8 missing", "No depth?", "Six bowlers. Zero depth?"],
    "stat_line": "",  # no real digit is said in this clip -> no stat card
    "question_hook": "When will you all learn?",
    "commentary": "India packed the side with six bowlers and left the batting depth far too thin. Here is why that balance is a problem.",
    "comment_bait": "Would you play six bowlers or seven batters?",
}

METADATA_RAW = {
    "search_phrase": "IND vs SL 2nd ODI review",
    "title_options": [
        "IND vs SL review: six bowlers and no depth",
        "Six bowlers, zero depth? | IND vs SL 2nd ODI review",
        "IND vs SL 2nd ODI review: the big balance mistake",
    ],
    "description_hook": [
        "IND vs SL 2nd ODI review: India squared the series, but the team balance is a real problem.",
        "Six bowlers and no batting depth at number eight is a mistake waiting to repeat.",
    ],
    "summary": (
        "The panel explains why playing six bowlers leaves the batting depth far too thin. "
        "A batsman at number eight and depth are both needed, or the match can drift away while chasing."
    ),
    "tags": [
        "IND vs SL 2nd ODI review", "India cricket", "IND vs SL", "Pdoggspeaks", "Washington Sundar",
        "India team balance", "six bowlers", "cricket analysis", "ODI series", "Sri Lanka cricket",
        "cricket shorts", "IND vs SL highlights",
    ],
    "hashtags": ["#shorts", "#INDvsSL", "#cricket", "#TeamIndia"],
    "comment_bait": "Would you play six bowlers or seven batters?",
}


class DemoLLM:
    """Deterministic stand-in for the LLM prompts (no API key needed)."""

    def __init__(self, moment_start: float, moment_end: float, quote: str):
        self.moment_start = moment_start
        self.moment_end = moment_end
        self.quote = quote

    def chat_json(self, messages: list[dict[str, str]], **_kw: Any) -> dict[str, Any]:
        system = messages[0]["content"]
        user = messages[-1]["content"] if messages else ""
        if "FIELDS TO PROOFREAD (JSON):" in user:
            payload = user.split("FIELDS TO PROOFREAD (JSON):", 1)[1].strip()
            try:
                fields = json.loads(user.split("FIELDS TO PROOFREAD (JSON):", 1)[1].strip())
            except ValueError:
                fields = {}
            return {"fields": fields if isinstance(fields, dict) else {}, "changes": []}
        if "candidate moments" in system:
            return {
                "moments": [
                    {
                        "start": self.moment_start,
                        "end": self.moment_end,
                        "first_line": "There has to be a batsman at number eight and depth",
                        "quote": self.quote,
                        "hook": "Six bowlers and no depth? When will you all learn?",
                        "on_screen_hook": "No depth at 8?",
                        "hook_alt": "Where is the batting depth?",
                        "on_screen_hook_alt": "Where is the batting depth?",
                        "why": "Bold selection claim with a clear pay-off question; every cricket fan has an opinion.",
                        "category": "opinion",
                        "conflict": True,
                        "dedupe_key": "six bowlers no depth",
                        "payoff_start": None,
                        "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2},
                    }
                ]
            }
        if "spoken_hooks" in system:
            return dict(HOOK_PACK)
        if "SEARCH PHRASE" in system:
            return dict(METADATA_RAW)
        raise AssertionError(f"unexpected prompt: {system[:80]}")

    def chat(self, messages: list[dict[str, str]], **_kw: Any) -> str:
        return json.dumps(self.chat_json(messages))


def _make_tone_voice(out_path: Path, duration: float = 2.0) -> Path:
    """Last-resort fallback voice so the demo still renders without network."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi",
        "-i", f"sine=frequency=220:sample_rate=44100:duration={duration}",
        "-af", "tremolo=f=6:d=0.6,volume=0.6", "-c:a", "libmp3lame", "-b:a", "96k", str(out_path),
    ]
    subprocess.run(cmd, check=True)
    return out_path


def make_tts_fn(voice: str, rate: str, pitch: str, tts_mode: str, work_root: Path):
    """Return a tts_fn(text, out_path, voice, rate, pitch) -> Path."""
    counter = {"n": 0}

    def real_tts(text: str, out_path: Path, v: str, r: str, p: str) -> Path:
        counter["n"] += 1
        log = logging.getLogger("demo")
        if tts_mode in ("auto", "edge"):
            try:
                log.info("Synthesising hook voice with edge-tts (%s %s %s)...", v, r, p)
                return synthesize_speech(text, out_path, v, r, p)
            except TTSError as exc:
                if tts_mode == "edge":
                    raise
                log.warning("edge-tts unavailable (%s); falling back", str(exc)[:140])
        if SAMPLE_TTS.exists():
            log.info("Using cached sample edge-tts voice: %s", SAMPLE_TTS)
            out = Path(out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SAMPLE_TTS, out)
            return out
        log.info("Using a synthetic tone as a stand-in voice")
        return _make_tone_voice(Path(out_path))

    return real_tts


def find_clip(explicit: str | None) -> tuple[Path | None, float]:
    """Locate a cached section of the sample video. Returns (path, origin_seconds)."""
    if explicit:
        return Path(explicit), float(os.environ.get("DEMO_CLIP_ORIGIN", "43.6"))
    env_clip = os.environ.get("SHORTS_DEMO_CLIP")
    if env_clip and Path(env_clip).exists():
        return Path(env_clip), float(os.environ.get("SHORTS_DEMO_CLIP_ORIGIN", "43.6"))
    if SAMPLE_LONG_CACHE.exists():
        return SAMPLE_LONG_CACHE, 43.6
    if SAMPLE_CACHE.exists():
        return SAMPLE_CACHE, 43.8
    return None, 0.0


def make_project(out_root: Path, force_format: str | None, force_style: str | None = None) -> Path:
    """Create the throw-away project (config copies + state + docs)."""
    project = out_root / "project"
    if project.exists():
        shutil.rmtree(project)
    (project / "channels").mkdir(parents=True)
    (project / "state").mkdir(parents=True)
    (project / "docs").mkdir(parents=True)
    shutil.copy2(ROOT / "config.yaml", project / "config.yaml")
    shutil.copy2(ROOT / "channels" / "pdoggspeaks.yaml", project / "channels" / "pdoggspeaks.yaml")
    terms_src = ROOT / "channels" / "terms"
    if terms_src.is_dir():
        shutil.copytree(terms_src, project / "channels" / "terms")
    index = ROOT / "docs" / "index.html"
    if index.exists():
        shutil.copy2(index, project / "docs" / "index.html")
    if force_format or force_style:
        import yaml

        ch_path = project / "channels" / "pdoggspeaks.yaml"
        data = yaml.safe_load(ch_path.read_text(encoding="utf-8")) or {}
        if force_format:
            data.setdefault("formats", {})["order"] = [force_format]
        if force_style:
            st = data.setdefault("styles", {})
            st["enabled"] = False
            st["default"] = force_style
        ch_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return project


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default=str(ROOT / "output" / "demo"), help="output directory (default: output/demo)")
    parser.add_argument("--clip", default=None, help="path to a cached 30-45 s section of the sample video")
    parser.add_argument("--clip-origin", type=float, default=None, help="where the section starts in the main video (seconds)")
    parser.add_argument("--format", default=None, choices=["hook_card", "question_hook", "commentary_intro", "stat_card"],
                        help="force one format (default: weekly mix picks one)")
    parser.add_argument("--style", default=None, choices=styles.style_names(),
                        help="force one edit style (default: channel config / news_clean)")
    parser.add_argument("--tts", default="auto", choices=["auto", "edge", "cached"], help="voice source (default: auto)")
    parser.add_argument("--voice", default="en-IN-PrabhatNeural")
    parser.add_argument("--keep", action="store_true", help="keep the throw-away project directory (default: keep)")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")
    log = logging.getLogger("demo")
    out_root = Path(args.out).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    if not FIXTURE.exists():
        log.error("Missing caption fixture: %s", FIXTURE)
        return 2
    transcript = parse_json3(FIXTURE.read_text(encoding="utf-8"), video_id=VIDEO_ID, language="en", source="manual")

    clip_path, origin = find_clip(args.clip)
    if args.clip_origin is not None:
        origin = args.clip_origin
    if clip_path is not None and not clip_path.exists():
        log.error("Clip not found: %s", clip_path)
        return 2

    project = make_project(out_root, args.format, args.style)
    app = load_config(project)
    channel = app.channels["pdoggspeaks"]
    db = DB(app.db_path)

    now = datetime.now(timezone.utc).replace(microsecond=0)
    clip_source: dict[str, Any] = {}

    def fetch_info_fn(url: str, cache_dir: Path | None = None, **_kw: Any) -> dict[str, Any]:
        return dict(MAIN_INFO)

    def transcript_fn(url, langs, prefer, cache_dir, info=None, channel_id=None):
        return transcript

    def fetch_clip_fn(url, start, end, out_path, cache_dir, max_height=1080):
        """Real pipeline: yt-dlp downloads just [start, end]. Demo: reuse a cached section or download."""
        if clip_path is not None:
            offset = max(0.0, float(start) - float(origin))
            available = float(probe_media(clip_path).get("duration") or 15.0)
            needed = offset + (float(end) - float(start))
            if needed > available + 0.35:
                raise RuntimeError(
                    f"moment {start:.2f}-{end:.2f} needs {needed:.2f}s of the cached section starting at {origin}s "
                    f"but only {available:.1f}s are cached; pass --clip/--clip-origin or drop the cache to download."
                )
            clip_source.update({"kind": "cached section", "path": str(clip_path), "origin": origin})
            return Path(clip_path), round(offset, 3)
        log.info("No cached section found; downloading %.1f-%0.1f s with yt-dlp...", start, end)
        path, offset = fetcher.fetch_clip_video(url, float(start), float(end), Path(out_path), Path(cache_dir), max_height=max_height)
        clip_source.update({"kind": "yt-dlp section", "path": str(path), "offset": offset})
        return Path(path), float(offset)

    def alert_fn(subject: str, text: str) -> bool:
        log.warning("ALERT: %s\n%s", subject, text)
        return False

    voice, rate, pitch = args.voice, "+8%", "+0Hz"
    moment_start, moment_end, moment_quote = demo_moment(transcript)
    log.info("Demo moment: %.2f-%.2fs (%.2fs), exact quote from fixture sentences 12-17", moment_start, moment_end, moment_end - moment_start)
    llm = DemoLLM(moment_start, moment_end, moment_quote)
    pipe = Pipeline(
        app, db, llm=llm,
        tts_fn=make_tts_fn(voice, rate, pitch, args.tts, out_root),
        fetch_info_fn=fetch_info_fn,
        transcript_fn=transcript_fn,
        fetch_clip_fn=fetch_clip_fn,
        rss_fn=lambda _cid: [],
        alert_fn=alert_fn,
    )
    try:
        res = pipe.run_channel(channel, dry_run=True, force_video=VIDEO_ID, now=now, style=args.style)
        data = dashboard.write_dashboard(app, db, now)
    finally:
        db.close()

    lines: list[str] = []
    lines.append("=== Auto Shorts demo run ===")
    lines.append(f"when: {now.isoformat()}")
    lines.append(f"project: {project}")
    lines.append(f"clip source: {clip_source}")
    lines.append(f"outcome: {res['outcome']}  clips: {res['shorts_made']}  errors: {res['errors']}")
    ok = res["outcome"] == "ok" and len(res["clips"]) == 1
    clip = res["clips"][0] if res["clips"] else None
    if clip:
        out_file = Path(clip["file"])
        sidecar = out_file.with_suffix(".json")
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        media = probe_media(out_file)
        loud = measure_loudness(out_file)
        qc = meta.get("qc", {})
        lines.append("")
        lines.append(f"rendered: {out_file}  ({out_file.stat().st_size / 1e6:.2f} MB)")
        lines.append(f"format: {clip['format']}   style: {clip.get('style', 'news_clean')}   title: {clip['title']}")
        lines.append(f"clip span: {clip['start']:.2f}-{clip['end']:.2f} s  length {clip['length_sec']:.2f} s (limits 30-60 s)")
        lines.append(f"exact transcript quote ({len(clip['quote'])} chars): {clip['quote'][:160]}{'...' if len(clip['quote']) > 160 else ''}")
        lines.append(f"hook panel: verdict {clip.get('hook_verdict')} ok={clip.get('hook_ok')}")
        if clip.get("warnings"):
            lines.append(f"warnings: {clip['warnings']}")
        corrected = clip.get("corrected_text") or {}
        if corrected:
            lines.append("")
            lines.append("--- corrected text (glossary + proofread gate) ---")
            for key in ("spoken_hook", "on_screen_hook", "commentary", "title", "description"):
                if key in corrected:
                    val = corrected[key]
                    if key == "description":
                        lines.append(f"corrected {key} ({len(val)} chars): {val.splitlines()[0] if val else ''}")
                    else:
                        lines.append(f"corrected {key}: {val}")
        lines.append(f"proofread changes: {clip.get('proofread_changes') or []}")
        lines.append(f"would schedule at: {clip['publish_at']} (dry-run)")
        lines.append(f"video: {media['width']}x{media['height']} {media['fps']:.2f} fps {media['vcodec']}/{media['acodec']} "
                     f"{media['sample_rate']} Hz {media['channels']}ch  duration {media['duration']:.2f}s")
        if loud:
            lines.append(f"loudness: {loud['integrated_lufs']:.2f} LUFS integrated, true peak {loud['true_peak_dbfs']:.2f} dBFS")
        lines.append(f"qc gate: {'PASS' if meta.get('qc_passed') else 'FAIL'}")
        for row in meta.get("qc_checks", []):
            lines.append(f"  [{'PASS' if row['ok'] else 'FAIL'}] {row['check']}: {row['detail']}")
        lines.append("")
        lines.append("--- upload metadata ---")
        lines.append(f"title ({len(meta['title'])} chars): {meta['title']}")
        lines.append("description:")
        lines.append(meta["description"].rstrip())
        lines.append(f"tags ({len(meta['tags'])}): {', '.join(meta['tags'])}")
        lines.append(f"pinned comment: {meta['pinned_comment']}")
        lines.append(f"metadata lint issues: {meta.get('metadata_issues')}")
        # copy the deliverables to the demo root
        shutil.copy2(out_file, out_root / "demo_short.mp4")
        shutil.copy2(sidecar, out_root / "demo_short.json")
        style_name = clip.get("style") or "news_clean"
        shutil.copy2(out_file, out_root / f"demo_{style_name}.mp4")
        lines.append("")
        lines.append(f"copied: {out_root / 'demo_short.mp4'}  (style copy: {out_root / ('demo_' + style_name + '.mp4')})")
        lines.append(f"copied: {out_root / 'demo_short.json'}")
    lines.append("")
    lines.append(f"dashboard data: {project / 'docs' / 'data.json'} (channels: {[c['name'] for c in data['channels']]}, "
                 f"planned today: {data['channels'][0]['planned_today']})")
    report = "\n".join(lines)
    (out_root / "report.txt").write_text(report + "\n", encoding="utf-8")
    print()
    print(report)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
