"""Parse YouTube caption formats (json3, srv3, vtt) into a Transcript.

json3/srv3 from automatic captions usually carry word-level timestamps
(`tOffsetMs`), which feed the word-by-word karaoke captions. Manual captions
are sentence-level; word timings are then distributed across each cue.
"""
from __future__ import annotations

import html
import json
import re
from typing import Any

from .transcript import Segment, Transcript, Word, distribute_words
from .util import normalize_text


def _word_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\u00a0", " ")).strip()


def parse_json3(data: str | dict, video_id: str = "", language: str = "en", source: str = "captions") -> Transcript:
    """Parse YouTube json3 (or srv3 XML) caption data."""
    if isinstance(data, str):
        stripped = data.lstrip()
        if stripped.startswith("<"):
            return parse_srv3(data, video_id=video_id, language=language, source=source)
        data = json.loads(data)
    # First pass: collect raw events so overlapping cues (common in json3) can be clamped.
    raw_events: list[dict[str, Any]] = []
    for ev in data.get("events", []):
        segs = ev.get("segs") or []
        if not segs:
            continue
        start = float(ev.get("tStartMs", 0)) / 1000.0
        dur = float(ev.get("dDurationMs", 0)) / 1000.0
        end = start + dur if dur > 0 else start + 1.5
        # Build tokens with offsets where available (text may contain entities like &amp;)
        raw_tokens: list[tuple[str, float | None]] = []
        for s in segs:
            txt = s.get("utf8", "")
            off = s.get("tOffsetMs")
            # split in case a seg holds multiple words
            parts = [p for p in re.split(r"(\s+)", txt) if p]
            for p in parts:
                if p.isspace():
                    continue
                tok = _word_text(html.unescape(p))
                if not tok:
                    continue
                raw_tokens.append((tok, (start + float(off) / 1000.0) if off is not None else None))
        if not raw_tokens:
            continue
        full = " ".join(t for t, _ in raw_tokens)
        raw_events.append({"start": start, "end": end, "tokens": raw_tokens, "full": full})
    raw_events.sort(key=lambda e: e["start"])

    segments: list[Segment] = []
    for idx, ev in enumerate(raw_events):
        start, end = ev["start"], ev["end"]
        raw_tokens = ev["tokens"]
        full = ev["full"]
        # Clamp an event's end to the next event's start so word timings stay monotonic.
        next_start = raw_events[idx + 1]["start"] if idx + 1 < len(raw_events) else None
        if next_start is not None and start < next_start < end:
            end = next_start
        words: list[Word] = []
        if all(o is not None for _, o in raw_tokens):
            tokens = [t for t, _ in raw_tokens]
            starts = [float(o) for _, o in raw_tokens]  # type: ignore[arg-type]
            for i, (tok, t0) in enumerate(zip(tokens, starts)):
                t0 = max(t0, start)
                nxt = starts[i + 1] if i + 1 < len(starts) else max(end, t0 + 0.12)
                if nxt <= t0:
                    nxt = t0 + 0.12
                words.append(Word(round(t0, 3), round(min(nxt, max(end, t0 + 0.12)), 3), tok))
            seg_end = max(end, words[-1].end if words else end)
            segments.append(Segment(start, round(seg_end, 3), full, words))
        else:
            words = distribute_words(full, start, end) if end > start else distribute_words(full, start, start + 0.5)
            segments.append(Segment(start, words[-1].end if words else end, full, words))
    return Transcript(segments=_dedupe_segments(segments), language=language, source=source, video_id=video_id)


def parse_srv3(xml_text: str, video_id: str = "", language: str = "en", source: str = "captions") -> Transcript:
    """Parse YouTube srv3 XML: <p t="ms" d="ms"><s t="ms">word</s>...</p>."""
    segments: list[Segment] = []
    for m in re.finditer(r'<p\s+([^>]*)>(.*?)</p>', xml_text, flags=re.S):
        attrs, body = m.group(1), m.group(2)
        t_start = _attr_int(attrs, "t") or 0
        d = _attr_int(attrs, "d") or 0
        start, end = t_start / 1000.0, (t_start + d) / 1000.0 if d else t_start / 1000.0 + 1.5
        body = re.sub(r"<br\s*/?>", "\n", body)
        sms = re.findall(r'<s(?:\s+([^>]*))?>([^<]*)</s>', body)
        joined = "".join(html.unescape(t) for _, t in sms) if sms else re.sub(r"<[^>]+>", "", body)
        if sms and not re.search(r"\s", joined):
            # <s> tokens written back-to-back with no whitespace: single-space join
            joined = " ".join(html.unescape(t).strip() for _, t in sms if t.strip())
        text = _word_text(html.unescape(joined))
        if not text:
            continue
        if sms and all(_attr_int(a or "", "t") is not None for a, _ in sms):
            words: list[Word] = []
            times = [_attr_int(a or "", "t") or 0 for a, _ in sms]
            for i, ((_, txt), ts) in enumerate(zip(sms, times)):
                tok = html.unescape(txt).strip()
                if not tok:
                    continue
                t0 = start + ts / 1000.0 if ts else start
                nxt = [x for x in times[i + 1:] if x > ts]
                t1 = (start + nxt[0] / 1000.0) if nxt else max(end, t0 + 0.12)
                if t1 <= t0:
                    t1 = t0 + 0.12
                words.append(Word(round(t0, 3), round(min(t1, max(end + 0.5, t0 + 0.12)), 3), tok))
            segments.append(Segment(start, max(end, words[-1].end if words else end), text, words))
        else:
            segments.append(Segment(start, end, text, distribute_words(text, start, end)))
    return Transcript(segments=segments, language=language, source=source, video_id=video_id)


def _attr_int(attrs: str, name: str) -> int | None:
    m = re.search(rf'\b{name}="(-?\d+)"', attrs)
    return int(m.group(1)) if m else None


_TS = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_TAG = re.compile(r"<[^>]+>")


def _parse_vtt_ts(s: str) -> float | None:
    m = _TS.search(s)
    if not m:
        return None
    h = int(m.group(1) or 0)
    return h * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4).ljust(3, "0")) / 1000.0


def parse_vtt(vtt_text: str, video_id: str = "", language: str = "en", source: str = "captions") -> Transcript:
    """Parse WebVTT, including YouTube's inline <hh:mm:ss.mmm> word timings."""
    text = vtt_text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", text)
    cues: list[tuple[float, float, str]] = []
    for block in blocks:
        lines = [l for l in block.split("\n") if l.strip()]
        timing_idx = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if timing_idx is None:
            continue
        left, _, right = lines[timing_idx].partition("-->")
        t0, t1 = _parse_vtt_ts(left), _parse_vtt_ts(right)
        if t0 is None or t1 is None:
            continue
        body = "\n".join(lines[timing_idx + 1:])
        if body.strip():
            cues.append((t0, t1, body))
    segments: list[Segment] = []
    for start, end, body in cues:
        # tokens with optional inline timestamps
        parts = re.split(r"(<\d{1,2}:\d{2}:\d{2}\.\d{1,3}>|<(?:\d{1,2}:)?\d{2}:\d{2}\.\d{1,3}>)", body)
        cur_t = start
        raw_tokens: list[tuple[str, float]] = []
        for part in parts:
            if not part:
                continue
            if part.startswith("<") and _parse_vtt_ts(part) is not None and re.match(r"^<\d", part):
                cur_t = max(start, _parse_vtt_ts(part) or start)
                continue
            clean = html.unescape(_TAG.sub("", part)).replace("\u00a0", " ")
            for tok in clean.split():
                raw_tokens.append((tok.strip(), cur_t))
        if not raw_tokens:
            continue
        plain = " ".join(t for t, _ in raw_tokens).strip()
        if not plain:
            continue
        words: list[Word] = []
        for i, (tok, t0) in enumerate(raw_tokens):
            nxt = raw_tokens[i + 1][1] if i + 1 < len(raw_tokens) else end
            if nxt <= t0:
                nxt = min(end, t0 + 0.15) if end > t0 + 0.02 else t0 + 0.2
            words.append(Word(round(t0, 3), round(nxt, 3), tok))
        segments.append(Segment(start, max(end, words[-1].end), plain, words))
    return Transcript(segments=_dedupe_segments(segments), language=language, source=source, video_id=video_id)


def _dedupe_segments(segments: list[Segment]) -> list[Segment]:
    """Drop empty segments, exact duplicates, and rolling-caption repeats, then sort by time."""
    out: list[Segment] = []
    seen_exact: set[tuple[float, str]] = set()
    for seg in sorted(segments, key=lambda s: (s.start, s.end)):
        if not seg.text.strip() or seg.end <= seg.start:
            continue
        norm = normalize_text(seg.text)
        exact = (round(seg.start, 2), norm)
        if exact in seen_exact:
            continue
        seen_exact.add(exact)
        if out and normalize_text(out[-1].text) == norm and seg.start <= out[-1].end + 0.6:
            # rolling captions repeat the same line in the next cue: keep the first one
            out[-1] = Segment(out[-1].start, max(out[-1].end, seg.end), out[-1].text, out[-1].words)
            continue
        out.append(seg)
    return out


def parse_caption_payload(payload: str | bytes | dict, ext: str, video_id: str = "", language: str = "en", source: str = "captions") -> Transcript:
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", "ignore")
    ext = ext.lower().lstrip(".")
    if isinstance(payload, dict) or ext in ("json3", "json", "srv3"):
        if isinstance(payload, str) and payload.lstrip().startswith("<"):
            return parse_srv3(payload, video_id=video_id, language=language, source=source)
        if isinstance(payload, str) and ext != "json3" and not payload.lstrip().startswith("{"):
            return parse_vtt(payload, video_id=video_id, language=language, source=source)
        return parse_json3(payload, video_id=video_id, language=language, source=source)
    if ext in ("vtt", "webvtt") or (isinstance(payload, str) and payload.lstrip().startswith("WEBVTT")):
        return parse_vtt(payload, video_id=video_id, language=language, source=source)
    if ext in ("srt",):
        tr = parse_vtt(payload.replace(",", "."), video_id=video_id, language=language, source=source)
        if not tr.segments:
            raise ValueError("no cues found in srt payload")
        return tr
    if ext in ("json3", "json", "srv3", "vtt", "webvtt"):
        return parse_json3(payload, video_id=video_id, language=language, source=source)
    raise ValueError(f"unsupported caption format: {ext!r}")
