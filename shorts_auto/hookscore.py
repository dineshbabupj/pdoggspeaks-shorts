"""Compatibility shim: the hook scorer now lives in ``shorts_auto/skills/hookscore.py``.

Adapted from Jakeschincariol/youtube-agent-skill `skills/yt-script/hookscore.py`
(MIT licence - see LICENSE-youtube-agent-skill.txt). See
``shorts_auto/skills/README`` notes in README.md / THIRD_PARTY_NOTICES.md.
"""
from .skills.hookscore import *  # noqa: F401,F403
from .skills.hookscore import (  # noqa: F401
    CONCRETE,
    CURIOSITY,
    FILLER,
    FILLER_INDIC,
    FIX,
    NUMBER,
    PROPS,
    STAKE,
    STRONG,
    VAGUE,
    VAGUE_INDIC,
    WEAK,
    WORKABLE,
    YOU,
    band,
    best_hook,
    brevity,
    classify,
    curiosity,
    formula_names,
    formulas,
    rank,
    report,
    score,
    specificity,
    stakes,
    words,
)
