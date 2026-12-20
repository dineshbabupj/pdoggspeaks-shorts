"""Transcript model shared by caption fetchers, Whisper and the renderer."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .util import fmt_time, read_json, atomic_write_json


@dataclass
class Word:
    start: float
    end: float
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"s": round(self.start, 3), "e": round(self.end, 3), "t": self.text}

    @classmethod
    def from_dict(cls, d: dict) -> "Word":
        return cls(float(d["s"]), float(d["e"]), str(d["t"]))


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "words": [w.to_dict() for w in self.words],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Segment":
        return cls(
            float(d["start"]),
            float(d["end"]),
            str(d.get("text", "")),
            [Word.from_dict(w) for w in d.get("words", [])],
        )


def distribute_words(text: str, start: float, end: float) -> list[Word]:
    """Split text into words and spread [start, end] proportionally to word length."""
    toks = [t for t in re.split(r"\s+", text.strip()) if t]
    if not toks:
        return []
    end = max(end, start + 0.05)
    weights = [max(1, len(re.sub(r"\W", "", t, flags=re.UNICODE))) for t in toks]
    total = float(sum(weights))
    out: list[Word] = []
    cur = start
    for tok, w in zip(toks, weights):
        dur = (end - start) * (w / total)
        out.append(Word(round(cur, 3), round(cur + dur, 3), tok))
        cur += dur
    if out:
        out[-1].end = round(end, 3)
    return out


_SENTENCE_END = ".?!।…॥"
_CLOSERS = "\"')]}»”’"
_SENTENCE_MAX_GAP = 1.25


@dataclass
class Sentence:
    start: float
    end: float
    text: str
    first_word: int = 0
    last_word: int = 0  # inclusive index into Transcript.words


@dataclass
class Transcript:
    segments: list[Segment]
    language: str = "en"
    source: str = "captions"  # captions | whisper | manual
    video_id: str = ""

    @property
    def duration(self) -> float:
        if not self.segments:
            return 0.0
        return max(s.end for s in self.segments)

    @property
    def words(self) -> list[Word]:
        out: list[Word] = []
        for seg in self.segments:
            if seg.words:
                out.extend(seg.words)
            else:
                out.extend(distribute_words(seg.text, seg.start, seg.end))
        return out

    @property
    def text(self) -> str:
        return " ".join(s.text.strip() for s in self.segments if s.text.strip())

    def words_between(self, start: float, end: float, rebase: bool = False) -> list[Word]:
        """Words whose midpoint falls in [start, end); optionally shift to clip-local time."""
        out: list[Word] = []
        for w in self.words:
            mid = (w.start + w.end) / 2
            if start <= mid < end:
                if rebase:
                    out.append(Word(max(0.0, w.start - start), max(0.0, w.end - start), w.text))
                else:
                    out.append(Word(w.start, w.end, w.text))
        return out

    def text_between(self, start: float, end: float) -> str:
        return " ".join(w.text for w in self.words_between(start, end))

    # ------------------------------------------------------------------ semantics
    def sentences(self) -> list[Sentence]:
        """Sentence/semantic units derived from word punctuation and pauses.

        A sentence ends when a spoken word closes with terminal punctuation
        (``. ? ! । …``) or when the next word starts after a long pause.  Cuts
        are only ever allowed at these boundaries, never on arbitrary seconds.
        """
        words = self.words
        if not words:
            return []
        units: list[list[Any]] = []
        cur: list[Any] = []
        for idx, w in enumerate(words):
            if not str(w.text or "").strip():
                continue
            if cur and w.start - cur[-1][1].end > _SENTENCE_MAX_GAP:
                units.append(cur)
                cur = []
            cur.append((idx, w))
            stripped = w.text.strip().rstrip(_CLOSERS)
            if stripped and stripped[-1] in _SENTENCE_END:
                units.append(cur)
                cur = []
        if cur:
            units.append(cur)
        out: list[Sentence] = []
        for unit in units:
            text = " ".join(str(w.text).strip() for _i, w in unit if str(w.text).strip()).strip()
            if not text:
                continue
            out.append(
                Sentence(
                    start=round(min(float(w.start) for _i, w in unit), 3),
                    end=round(max(float(w.end) for _i, w in unit), 3),
                    text=text,
                    first_word=int(unit[0][0]),
                    last_word=int(unit[-1][0]),
                )
            )
        return out

    def sentence_at(self, t: float) -> Sentence | None:
        """Sentence containing time ``t`` (midpoint of a word in that sentence)."""
        for s in self.sentences():
            if s.start <= t < s.end:
                return s
        return None

    def format_context(self, start: float, end: float, pad: float = 60.0, max_chars: int = 24000) -> str:
        """Transcript lines within ``pad`` seconds before/after [start, end]."""
        lo, hi = max(0.0, float(start) - float(pad)), float(end) + float(pad)
        lines = []
        for seg in self.segments:
            if seg.end < lo or seg.start > hi:
                continue
            if not seg.text.strip():
                continue
            mark = "*" if (seg.end > start and seg.start < end) else " "
            lines.append(f"{mark}[{fmt_time(max(lo, seg.start))}] {seg.text.strip()}")
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n...(truncated)"
        return text

    def format_for_prompt(self, max_chars: int = 60000) -> str:
        """One line per complete sentence with exact start/end seconds + verbatim text.

        The LLM must copy ``quote`` word-for-word from these lines and copy
        ``start``/``end`` from the first/last sentence's ``(start-end s)``.
        Lines are trimmed to ``max_chars`` (evenly spaced chunks for long videos).
        """
        sents = self.sentences()
        if not sents:
            lines = [
                f"[{fmt_time(s.start)}] ({float(s.start):.2f}-{float(s.end):.2f}s) {s.text.strip()}"
                for s in self.segments if s.text.strip()
            ]
        else:
            lines = [
                f"[{fmt_time(s.start)}] ({s.start:.2f}-{s.end:.2f}s) {s.text.strip()}"
                for s in sents if s.text.strip()
            ]
        text = "\n".join(lines)
        if len(text) <= max_chars:
            return text
        # Long videos: keep evenly spaced chunks across the whole video.
        keep = max(200, max_chars // len(lines[0]) - 1 if lines else 200)
        step = max(1, len(lines) // keep)
        sampled = lines[::step]
        return "\n".join(sampled)[:max_chars]

    def to_dict(self) -> dict[str, Any]:
        return {
            "video_id": self.video_id,
            "language": self.language,
            "source": self.source,
            "duration": self.duration,
            "segments": [s.to_dict() for s in self.segments],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Transcript":
        return cls(
            segments=[Segment.from_dict(s) for s in d.get("segments", [])],
            language=str(d.get("language", "en")),
            source=str(d.get("source", "captions")),
            video_id=str(d.get("video_id", "")),
        )

    def save(self, path: str) -> None:
        atomic_write_json(path, self.to_dict())

    @classmethod
    def load(cls, path: str) -> "Transcript":
        data = read_json(path)
        if not data:
            raise FileNotFoundError(path)
        return cls.from_dict(data)
