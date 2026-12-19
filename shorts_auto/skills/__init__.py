"""Open-source skill helpers adopted from MIT-licensed YouTube creator skills.

- Jakeschincariol/youtube-agent-skill: ``deadair.py`` (dead-air / filler-only
  cue), ``hookscore.py`` (five-property hook panel) and ``title.py`` (title +
  thumbnail/on-screen pairing lint). See LICENSE-youtube-agent-skill.txt.
- op7418/Youtube-clipper-skill (part 2 topic/sentence-boundary cut idea only)
- AgriciDaniel/claude-youtube (prompt rules only)

The pipeline runs the hook panel on every spoken hook and the title lint on
every title option and the on-screen hook before any upload. Low-scoring
hooks are rejected.
"""
from __future__ import annotations

from typing import Any

from . import deadair, hookscore, title


def is_filler_only(text: str) -> bool:
    return deadair.is_filler_only(text)


def score_hook(text: str) -> dict[str, Any]:
    return hookscore.score(text)


def title_check(title_text: str, on_screen_hook: str | None = None) -> dict[str, Any]:
    return title.check(title_text, on_screen_hook)


def hook_gate(spoken_hook: str, on_screen_hook: str | None = None, min_verdict: int | None = None) -> dict[str, Any]:
    """Run the hook panel on the spoken hook and the on-screen hook text."""
    floor = hookscore.WORKABLE if min_verdict is None else int(min_verdict)
    spoken = hookscore.score(spoken_hook)
    on_screen = hookscore.score(on_screen_hook or "")
    issues: list[str] = []
    if not str(spoken_hook or "").strip():
        issues.append("spoken hook is empty")
    elif spoken["verdict"] < floor:
        issues.append(
            f"spoken hook scored {spoken['verdict']} ({spoken['band']}) - needs WORKABLE >= {floor}; "
            f"weakest {spoken['weakest']}: {spoken['fix']}"
        )
    return {
        "spoken": spoken,
        "on_screen": on_screen,
        "min_verdict": floor,
        "issues": issues,
        "ok": not issues,
    }


def title_gate(title_text: str, on_screen_hook: str | None = None, search_phrase: str | None = None) -> dict[str, Any]:
    """Run the upstream title.py pairing lint on the title + on-screen hook."""
    from .. import scoring

    skill_report = title.check(title_text, on_screen_hook)
    lint_report = scoring.title_lint(title_text, search_phrase)
    issues = [f"{kind}: {msg}" for kind, msg in skill_report.get("issues", [])]
    return {
        "title": title_text,
        "on_screen_hook": on_screen_hook or "",
        "skill": skill_report,
        "lint": lint_report,
        "issues": issues,
        "ok": not issues,
    }


__all__ = [
    "deadair",
    "hookscore",
    "title",
    "is_filler_only",
    "score_hook",
    "title_check",
    "hook_gate",
    "title_gate",
]
