"""ffprobe helpers, subprocess wrapper and Shorts delivery checks."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any


class CommandError(Exception):
    def __init__(self, cmd: list[str], returncode: int, stderr: str = ""):
        self.cmd = cmd
        self.returncode = returncode
        self.stderr = stderr
        tail = "\n".join(stderr.strip().splitlines()[-12:])
        super().__init__(f"Command failed ({returncode}): {' '.join(cmd[:4])} ...\n{tail}")


def run_cmd(cmd: list[str], cwd: str | None = None, timeout: int = 600, check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise CommandError(cmd, 127, f"Executable not found: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError(cmd, 124, f"Timed out after {timeout}s") from exc
    if check and proc.returncode != 0:
        raise CommandError(cmd, proc.returncode, (proc.stderr or "") + "\n" + (proc.stdout or ""))
    return proc


def ffprobe_json(path: str | Path) -> dict[str, Any]:
    cmd = [
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    proc = run_cmd(cmd, timeout=60)
    try:
        return json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise CommandError(cmd, 1, "ffprobe returned invalid JSON") from exc


def _parse_fps(value: str | None) -> float:
    if not value or value == "0/0":
        return 0.0
    if "/" in value:
        a, b = value.split("/", 1)
        try:
            return float(a) / float(b) if float(b) else 0.0
        except ValueError:
            return 0.0
    try:
        return float(value)
    except ValueError:
        return 0.0


def probe_media(path: str | Path) -> dict[str, Any]:
    info = ffprobe_json(path)
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = info.get("format", {})
    out: dict[str, Any] = {
        "path": str(path),
        "duration": float(fmt.get("duration") or (v or {}).get("duration") or 0.0),
        "size_bytes": int(fmt.get("size") or 0),
        "has_video": v is not None,
        "has_audio": a is not None,
    }
    if v:
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        out.update(
            {
                "width": w,
                "height": h,
                "aspect": round(w / h, 4) if h else 0.0,
                "vcodec": v.get("codec_name"),
                "fps": round(_parse_fps(v.get("avg_frame_rate") or v.get("r_frame_rate")), 3),
                "pix_fmt": v.get("pix_fmt"),
            }
        )
    if a:
        out.update(
            {
                "acodec": a.get("codec_name"),
                "sample_rate": int(a.get("sample_rate") or 0),
                "channels": int(a.get("channels") or 0),
            }
        )
    return out


def measure_loudness(path: str | Path) -> dict[str, float] | None:
    """Integrated LUFS and true peak via ffmpeg's ebur128 filter."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-filter_complex", "ebur128=peak=true", "-f", "null", "-"]
    proc = run_cmd(cmd, timeout=180, check=False)
    text = (proc.stderr or "") + "\n" + (proc.stdout or "")
    summary = text.split("Summary:")[-1] if "Summary:" in text else text
    i = re.search(r"I:\s*(-?[\d.]+)\s*LUFS", summary)
    tp = re.search(r"Peak:\s*(-?[\d.]+)\s*dBFS", summary)
    if not i:
        return None
    return {"integrated_lufs": float(i.group(1)), "true_peak_dbfs": float(tp.group(1)) if tp else 0.0}


def check_short(
    path: str | Path,
    max_duration: float = 60.0,
    min_duration: float = 10.0,
    width: int = 1080,
    height: int = 1920,
    loudness_target: float | None = None,
    check_loudness: bool = False,
) -> dict[str, Any]:
    """Final gate before upload, mirroring ffmpeg-skill `check.py --platform youtube-shorts`."""
    rows: list[dict[str, Any]] = []
    try:
        m = probe_media(path)
    except Exception as exc:
        return {"passed": False, "rows": [{"check": "probe", "ok": False, "detail": str(exc)}], "media": {}}

    def add(name: str, ok: bool, detail: str) -> None:
        rows.append({"check": name, "ok": bool(ok), "detail": detail})

    add("video_stream", m.get("has_video", False), str(m.get("vcodec")))
    add("audio_stream", m.get("has_audio", False), f"{m.get('acodec')} {m.get('sample_rate')}Hz {m.get('channels')}ch")
    add("resolution", m.get("width") == width and m.get("height") == height, f"{m.get('width')}x{m.get('height')} (want {width}x{height})")
    aspect = m.get("aspect", 0.0)
    add("vertical_9_16", abs(aspect - (width / height)) < 0.01, f"aspect {aspect}")
    dur = float(m.get("duration", 0.0))
    add("duration_min", dur >= max(1.0, min_duration - 0.25), f"{dur:.2f}s (min {min_duration}s)")
    add("duration_max", dur <= max_duration + 0.25, f"{dur:.2f}s (max {max_duration}s)")
    add("video_codec_h264", m.get("vcodec") == "h264", str(m.get("vcodec")))
    add("pixel_format", m.get("pix_fmt") == "yuv420p", str(m.get("pix_fmt")))
    add("audio_codec_aac", m.get("acodec") == "aac", str(m.get("acodec")))
    if check_loudness:
        loud = measure_loudness(path)
        if loud:
            target = loudness_target if loudness_target is not None else -14.0
            add(
                "loudness",
                abs(loud["integrated_lufs"] - target) <= 2.0,
                f"{loud['integrated_lufs']:.1f} LUFS, TP {loud['true_peak_dbfs']:.1f} dBFS (target {target})",
            )
            m["integrated_lufs"] = loud["integrated_lufs"]
            m["true_peak_dbfs"] = loud["true_peak_dbfs"]
        else:
            add("loudness", True, "could not be measured (skipped)")
    passed = all(r["ok"] for r in rows)
    return {"passed": passed, "rows": rows, "media": m}


def format_check_report(result: dict[str, Any]) -> str:
    lines = []
    for r in result.get("rows", []):
        lines.append(f"  [{'PASS' if r['ok'] else 'FAIL'}] {r['check']}: {r['detail']}")
    return "\n".join(lines)
