"""Clip scoring, title linting and duplicate detection.

Rubric pieces adopted from the MIT-licensed open-source skills listed in
README.md (clipwise scoring rubric, youtube-agent-skill / yt-package title
linter and yt-seo/woopsocial limits). Heuristics, not guarantees.
"""
from __future__ import annotations

import re
from typing import Any

from .util import jaccard, normalize_text, sha1_short, tokens

# ------------------------------------------------------------------ clip rubric
RUBRIC_KEYS = ("hook", "emotion", "curiosity", "story", "value", "relatable")

# ------------------------------------------------------------------ title lint
DESKTOP_LIMIT = 60
MOBILE_LIMIT = 40
HARD_LIMIT = 100
TITLE_VAGUE = {
    "amazing", "incredible", "insane", "crazy", "huge", "massive", "ultimate", "best", "powerful",
    "secret", "revolutionary", "mindblowing", "epic", "perfect", "complete", "everything", "shocking",
}
TITLE_STOP = {
    "the", "a", "an", "of", "for", "to", "in", "on", "and", "or", "is", "are", "with", "your", "you",
    "my", "i", "this", "that", "it", "how", "what", "why",
}


def _latin_words(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z0-9']+", (text or "").lower())


def title_lint(title: str, search_phrase: str | None = None) -> dict[str, Any]:
    """Title checks (length, shouting, vagueness, figure, search phrase)."""
    t = (title or "").strip()
    n = len(t)
    issues: list[tuple[str, str]] = []
    good: list[str] = []
    if n > HARD_LIMIT:
        issues.append(("length", f"{n} characters - YouTube's hard limit is {HARD_LIMIT}"))
    elif n > DESKTOP_LIMIT:
        issues.append(("length", f"{n} characters - desktop search cuts near {DESKTOP_LIMIT}"))
    else:
        good.append(f"{n} characters, inside the {DESKTOP_LIMIT}-character desktop cut")
    if n > MOBILE_LIMIT:
        head = t[:MOBILE_LIMIT].rsplit(" ", 1)[0]
        issues.append(("mobile", f'a mobile feed shows about "{head}..." - check the subject survives'))
    if "<" in t or ">" in t:
        issues.append(("chars", "contains < or > which YouTube rejects"))
    caps = [w for w in t.split() if len(w) > 2 and w.isupper() and any(c.isalpha() for c in w)]
    if len(caps) > 2:
        issues.append(("shouting", f"{len(caps)} ALL-CAPS words - two is the ceiling before it reads as spam"))
    elif caps:
        good.append(f"{len(caps)} ALL-CAPS word for emphasis")
    lw = _latin_words(t)
    vague = [w for w in lw if w in TITLE_VAGUE]
    if vague:
        issues.append(("vague", f"{', '.join(sorted(set(vague)))} - swap for a number, a name or a date"))
    nums = re.findall(r"\d[\d,.]*%?", t)
    if nums:
        good.append(f"carries a concrete figure ({', '.join(nums[:3])})")
    else:
        issues.append(("no-number", "no number, date or name - add one if the clip supports it"))
    if t.endswith("?"):
        good.append("open question in the title")
    front = [w for w in lw[:3] if w not in TITLE_STOP]
    if t and not front:
        issues.append(("front-load", "the first three words are all filler - move the subject forward"))
    if search_phrase:
        phrase_toks = [x for x in tokens(search_phrase) if len(x) > 1]
        title_toks = set(tokens(t))
        present = [x for x in phrase_toks if x in title_toks]
        if phrase_toks and len(present) == len(phrase_toks):
            good.append(f"search phrase present: '{search_phrase}'")
            # early placement: phrase words appear inside the first 5 words where possible
            first_words = set(_latin_words(t)[:5]) | set(tokens(t)[:5])
            if all(x in first_words for x in phrase_toks):
                good.append("search phrase is front-loaded")
            else:
                issues.append(("phrase-late", f"move '{search_phrase}' closer to the start of the title"))
        elif phrase_toks:
            missing = [x for x in phrase_toks if x not in title_toks]
            issues.append(("phrase-missing", f"search phrase '{search_phrase}' is missing ({', '.join(missing)})"))
    score = max(0, min(100, 100 - 14 * len(issues) + 4 * len(good)))
    return {"title": t, "chars": n, "score": score, "issues": issues, "good": good}


def choose_best_title(options: list[str], search_phrase: str | None = None) -> tuple[str, list[dict[str, Any]]]:
    reports = [title_lint(t, search_phrase) for t in options if (t or "").strip()]
    if not reports:
        return "", []
    reports.sort(key=lambda r: (-r["score"], r["chars"]))
    return reports[0]["title"], reports


# ------------------------------------------------------------------ tags / description limits
def tags_char_count(tags: list[str]) -> int:
    """YouTube counts a tag with spaces as if quoted (+2) and commas between tags."""
    if not tags:
        return 0
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + (len(tags) - 1)


# ------------------------------------------------------------------ moment scoring
def _clamp_rubric(raw: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    raw = raw if isinstance(raw, dict) else {}
    for k in RUBRIC_KEYS:
        try:
            v = int(round(float(raw.get(k, 0))))
        except (TypeError, ValueError):
            v = 0
        out[k] = max(0, min(3, v))
    return out


def score_moment(raw_scores: Any, hook_verdict: int = 50, conflict: bool = False) -> dict[str, Any]:
    """Combine the 0-3 clipwise rubric with the hook panel verdict."""
    scores = _clamp_rubric(raw_scores)
    rubric_total = sum(scores.values())
    hook_ok = scores["hook"] >= 2
    total = rubric_total + 0.5 * (hook_verdict / 100.0) * 6 + (0.75 if conflict else 0.0)
    return {
        "scores": scores,
        "rubric_total": rubric_total,
        "hook_ok": hook_ok,
        "total": round(total, 2),
    }


def quote_dedupe_hash(text: str) -> str:
    return sha1_short(" ".join(tokens(text)), 16)


def is_near_duplicate(text: str, existing: list[str], threshold: float = 0.55) -> bool:
    a = tokens(text)
    if not a:
        return False
    for old in existing:
        if jaccard(a, tokens(old)) >= threshold:
            return True
    return False


def numbers_grounded(text: str, source_text: str) -> bool:
    """Reject lines that introduce a number absent from the source (stops invented stats)."""
    src = normalize_text(source_text)
    for num in re.findall(r"\d[\d,.]*", text or ""):
        clean = num.strip(".,")
        if clean and clean not in src and clean.replace(",", "") not in src.replace(",", ""):
            return False
    return True


def has_number(text: str) -> bool:
    return bool(re.search(r"\d", text or ""))


def title_fallback(title: str, limit: int = DESKTOP_LIMIT) -> str:
    t = re.sub(r"\s+", " ", (title or "").replace("<", "").replace(">", "")).strip()
    if len(t) <= limit:
        return t
    cut = t[: limit + 1]
    cut = cut.rsplit(" ", 1)[0] if " " in cut else t[:limit]
    return cut.rstrip(" ,.;:-–—|?")[:limit]
