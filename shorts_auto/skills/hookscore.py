#!/usr/bin/env python3
"""hookscore.py - score a YouTube hook before you waste a take on it.

Copied from this project's ``shorts_auto/hookscore.py``, itself adapted from
Jakeschincariol/youtube-agent-skill `skills/yt-script/hookscore.py`
(MIT licence - see LICENSE-youtube-agent-skill.txt). The 21 hook formulas in
``shorts_auto/data/hooks.json`` come from the same repository.

Five properties, 0-100 each, and a verdict that is 60% the mean and 40% the
weakest one. The weakest-link weighting is deliberate: a hook with four
strong properties and one dead one is a hook that leaks at the dead one, and
averaging hides that. Extensions: Unicode-aware word counting and Tamil/Indic
keyword sets, so hooks written in the video's own language are scored too.

    python3 hookscore.py hooks.txt            # one hook per line, ranked
    python3 hookscore.py --hook "one line"    # score a single hook
    python3 hookscore.py --json hooks.txt     # machine-readable

WHAT THIS CAN AND CANNOT TELL YOU. It is a heuristic, not a view predictor.
Treat a low score as a reason to look again, never a high score as a promise.
"""
from __future__ import annotations

import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

_DATA = Path(__file__).resolve().parent.parent / "data" / "hooks.json"


@lru_cache(maxsize=1)
def formulas() -> list[dict[str, Any]]:
    with open(_DATA, "r", encoding="utf-8") as fh:
        return json.load(fh)["hooks"]


def formula_names() -> list[str]:
    return [f["name"] for f in formulas()]


# ------------------------------------------------------------------ lexicons
FILLER = {
    "basically", "actually", "literally", "just", "really", "very", "so", "kind", "sort", "like",
    "guys", "hey", "welcome", "today", "video", "subscribe", "channel",
}
VAGUE = {
    "amazing", "incredible", "insane", "crazy", "huge", "massive", "game", "changer", "secret",
    "powerful", "ultimate", "best", "revolutionary", "mind", "blowing", "unbelievable",
}
# Indic-script keywords (Tamil / Hindi) so the panel works beyond Latin text.
FILLER_INDIC = {"நண்பர்களே", "வணக்கம்", "இன்று", "இந்த", "வீடியோ", "அதனால்", "அப்போ", "சரி", "பாருங்க", "दोस्तों", "नमस्ते", "आज", "वीडियो"}
VAGUE_INDIC = {"அற்புதம்", "சூப்பர்", "மாஸ்", "சூப்பரான", "अद्भुत", "शानदार", "जबरदस्त"}

CONCRETE = re.compile(
    r"\b(\d[\d,.]*\s?(%|k|m|x|s|h|₹|rs\.?|crore|crores|lakh|lakhs| wicket| wickets| run| runs| "
    r"second|minute|hour|day|week|month|year)s?)\b|\d+\s?(விக்கெட்|ரன்|ஆண்டு|நாள்|மாதம்|சதவீதம்)",
    re.I,
)
NUMBER = re.compile(r"[\d\u0BE6-\u0BEF]+")
YOU = re.compile(r"\b(you|your|you're|youre|yourself)\b|நீங்க|உங்க|உன்ன|நீ\s|तुम|आप|आपका|तुम्हारा", re.I)
STAKE = re.compile(
    r"\b(lose|lost|wasting|waste|quit|fail|broke|cost|risk|before|stop|never|die|dying|dead|wrong|mistake)\b"
    r"|இழ|வேண்டாம்|நிறுத்து|தோற்க|கெட|ஆபத்து|முன்பே|தவறு|थोड़ा|गलती|रुको|खो|हार",
    re.I,
)
CURIOSITY = re.compile(
    r"\b(why|how|what|which|until|before|but|nobody|almost|except|reason|actually)\b"
    r"|ஏன்|எப்படி|என்ன|எது|யாரு|யார்|எப்போது|எங்கே|ஆனா|ஆனால்|மட்டும்|காரணம்|रहस्य|क्यों|कैसे|क्या|कौन|कब",
    re.I,
)

STRONG = 72
WORKABLE = 55
WEAK = 55

FIX = {
    "SPECIFICITY": "swap one adjective for a number, a name or a date",
    "ADDRESS": "say 'you' in the first six words",
    "STAKES": "name what it costs them to keep doing it the current way",
    "CURIOSITY": "cut the half of the sentence that answers itself",
    "BREVITY": "9 to 24 words. Read it out loud and stop where you run out of breath",
}


def words(text: str) -> list[str]:
    return re.findall(r"[\w'’]+(?:%|₹)?", (text or "").lower(), flags=re.UNICODE)


def _has_latin(text: str) -> bool:
    return bool(re.search(r"[A-Za-z]", text or ""))


def specificity(t: str) -> int:
    w = words(t)
    if not w:
        return 0
    latin = _has_latin(t)
    nums = len(CONCRETE.findall(t)) + (len(NUMBER.findall(t)) if not latin else 0)
    vague = sum(1 for x in w if x in VAGUE or x in VAGUE_INDIC)
    filler = sum(1 for x in w if x in FILLER or x in FILLER_INDIC)
    s = 34 + nums * 22 - vague * 16 - filler * 5
    # proper nouns that are not sentence-initial read as named things
    if latin:
        s += min(18, 6 * sum(1 for x in t.split()[1:] if x[:1].isupper()))
    return max(0, min(100, s))


def address(t: str) -> int:
    n = len(YOU.findall(t))
    first = 30 if YOU.search(" ".join(t.split()[:6])) else 0
    return max(0, min(100, 26 + n * 20 + first))


def stakes(t: str) -> int:
    n = len(STAKE.findall(t))
    return max(0, min(100, 22 + n * 26 + (14 if CONCRETE.search(t) or NUMBER.search(t) else 0)))


def curiosity(t: str) -> int:
    n = len(CURIOSITY.findall(t))
    q = 18 if t.strip().endswith("?") else 0
    # a hook that resolves itself has no gap left
    closed = -18 if re.search(r"\b(because|so that|which means)\b|ஏன்னா|ஏனென்றால்|क्योंकि", t, re.I) else 0
    return max(0, min(100, 24 + n * 17 + q + closed))


def brevity(t: str) -> int:
    n = len(words(t))
    if n == 0:
        return 0
    # 9-24 words is the band a spoken hook lands in at ~150wpm inside 10 seconds
    if 9 <= n <= 24:
        return 100
    if n < 9:
        return max(30, 100 - (9 - n) * 11)
    return max(10, 100 - (n - 24) * 7)


PROPS = [
    ("SPECIFICITY", specificity),
    ("ADDRESS", address),
    ("STAKES", stakes),
    ("CURIOSITY", curiosity),
    ("BREVITY", brevity),
]


def classify(t: str) -> tuple[str, int]:
    best, hits = None, 0
    for f in formulas():
        n = sum(1 for p in f.get("match", []) if re.search(p, t, re.I))
        if n > hits:
            best, hits = f, n
    if best:
        return str(best["name"]), hits
    if t.strip().endswith("?"):
        return "Direct Question", 1
    return "Unclassified", 0


def band(v: int) -> str:
    return "STRONG" if v >= STRONG else "WORKABLE" if v >= WORKABLE else "WEAK"


def score(text: str) -> dict[str, Any]:
    t = (text or "").strip()
    parts = {name: fn(t) for name, fn in PROPS}
    vals = list(parts.values())
    verdict = round(0.6 * (sum(vals) / len(vals)) + 0.4 * min(vals))
    name, hits = classify(t)
    weakest = min(parts, key=lambda k: parts[k])
    return {
        "hook": t,
        "properties": parts,
        "verdict": verdict,
        "band": band(verdict),
        "formula": name,
        "matched": hits,
        "weakest": weakest,
        "fix": FIX[weakest],
    }


def rank(hooks: list[str]) -> list[dict[str, Any]]:
    out = [score(h) for h in hooks if (h or "").strip()]
    out.sort(key=lambda r: -r["verdict"])
    return out


def best_hook(hooks: list[str]) -> dict[str, Any] | None:
    ranked = rank(hooks)
    return ranked[0] if ranked else None


def report(text: str) -> None:
    r = score(text)
    print(f"\n  {r['hook']}")
    print(f"  {'-' * min(72, max(20, len(r['hook'])))}")
    for k, v in r["properties"].items():
        print(f"    {k:<12} {v:3d}  {'#' * (v // 5)}")
    print(f"    {'VERDICT':<12} {r['verdict']:3d}  {r['band']}")
    print(f"    formula      {r['formula']}" + (f"  ({r['matched']} pattern{'s' if r['matched'] != 1 else ''} matched)" if r["matched"] else ""))
    print(f"    weakest      {r['weakest']} - {r['fix']}")


def main() -> None:
    a = sys.argv[1:]
    as_json = "--json" in a
    a = [x for x in a if x != "--json"]
    if "--hook" in a:
        lines = [a[a.index("--hook") + 1]]
    elif a and os.path.exists(a[0]):
        lines = [line for line in open(a[0], encoding="utf-8").read().splitlines() if line.strip()]
    else:
        print(__doc__)
        sys.exit(1 if not a else 0)
    out = rank(lines)
    if as_json:
        print(json.dumps([{k: v for k, v in r.items() if k != "matched"} for r in out], ensure_ascii=False, indent=1))
        return
    for r in out:
        report(r["hook"])
    if len(out) > 1:
        print(f"\n  winner: {out[0]['hook']}  ({out[0]['verdict']}, {out[0]['band']})\n")


if __name__ == "__main__":
    main()
