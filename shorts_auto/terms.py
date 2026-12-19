"""Per-channel name glossary and Tamil/English spelling, Unicode and caption guards.

Every LLM prompt (clip picker, hook writer, metadata, proofread) receives the
channel's glossary from ``channels/terms/<channel>.yaml``. Generated text is
validated against it: misheard person names, wrong Unicode normalisation and
mixed/unexpected scripts are rejected or corrected; the model gets one
proofread pass and one regeneration attempt before an upload is blocked with a
warning.  Tamil names are checked with NFC normalisation and common misheard
forms (e.g. ``அம்பலராஜ்`` -> ``அமல்ராஜ்``).
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any

import yaml

from . import styles as styles_mod

# Unicode script ranges we know how to identify. Anything outside them is
# simply "other" and rejected for both channels (unexpected/mixed characters).
SCRIPT_RANGES: list[tuple[str, int, int]] = [
    ("tamil", 0x0B80, 0x0BFF),
    ("devanagari", 0x0900, 0x097F),
    ("bengali", 0x0980, 0x09FF),
    ("gurmukhi", 0x0A00, 0x0A7F),
    ("gujarati", 0x0A80, 0x0AFF),
    ("oriya", 0x0B00, 0x0B7F),
    ("telugu", 0x0C00, 0x0C7F),
    ("kannada", 0x0C80, 0x0CFF),
    ("malayalam", 0x0D00, 0x0D7F),
    ("sinhala", 0x0D80, 0x0DFF),
    ("arabic", 0x0600, 0x06FF),
    ("hebrew", 0x0590, 0x05FF),
    ("cyrillic", 0x0400, 0x04FF),
    ("greek", 0x0370, 0x03FF),
    ("thai", 0x0E00, 0x0E7F),
    ("cjk", 0x4E00, 0x9FFF),
    ("hangul", 0xAC00, 0xD7AF),
    ("latin", 0x0041, 0x007A),
]
ALLOWED_SCRIPTS = {
    "ta": {"tamil", "latin"},
    "en": {"latin"},
}
TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
LATIN_RE = re.compile(r"[A-Za-z]")


def script_of(ch: str) -> str:
    cp = ord(ch)
    if not ch.isalpha():
        return ""
    for name, lo, hi in SCRIPT_RANGES:
        if lo <= cp <= hi:
            return name
    # Latin extended letters (e.g. é) are still Latin.
    if "LATIN" in unicodedata.name(ch, ""):
        return "latin"
    return "other"


def normalize_text(text: str | None) -> str:
    """NFC-normalise text (Tamil vowel signs and pulli compose correctly)."""
    return unicodedata.normalize("NFC", str(text or ""))


def _glossary_path(channel: Any) -> Path | None:
    try:
        path = channel.get("_path") if hasattr(channel, "get") else None
        root = channel.get("_root") if hasattr(channel, "get") else None
    except Exception:
        return None
    if path:
        p = Path(path).resolve().parent / "terms" / f"{channel.get('name') if hasattr(channel, 'get') else ''}.yaml"
        if p.is_file():
            return p
        if root:
            p2 = Path(root).resolve() / "channels" / "terms" / p.name
            if p2.is_file():
                return p2
    if root:
        name = channel.get("name") if hasattr(channel, "get") else ""
        p3 = Path(root).resolve() / "channels" / "terms" / f"{name}.yaml"
        if p3.is_file():
            return p3
    return None


def _clean_entry(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    tamil = normalize_text(entry.get("tamil") or "").strip()
    english = normalize_text(entry.get("english") or "").strip()
    if not tamil and not english:
        return None
    misheard = [normalize_text(x).strip() for x in (entry.get("misheard") or []) if str(x or "").strip()]
    return {"tamil": tamil, "english": english, "misheard": misheard}


def load_glossary(channel: Any, root: Any = None) -> dict[str, Any]:
    """Load a channel's glossary (inline ``terms`` block or channels/terms/<name>.yaml)."""
    data: dict[str, Any] = {}
    try:
        inline = channel.get("terms") if hasattr(channel, "get") else None
    except Exception:
        inline = None
    if isinstance(inline, dict):
        data = inline
    else:
        path = None
        try:
            if root is not None:
                name = channel.get("name") if hasattr(channel, "get") else ""
                cand = Path(root) / "channels" / "terms" / f"{name}.yaml"
                if cand.is_file():
                    path = cand
            if path is None:
                path = _glossary_path(channel)
        except Exception:
            path = None
        if path is not None:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    loaded = yaml.safe_load(fh) or {}
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
    names = [_clean_entry(e) for e in (data.get("names") or [])]
    return {"names": [n for n in names if n], "source": str(data.get("channel") or "")}


def _variant_target(variant: str, entry: dict[str, Any]) -> str:
    if TAMIL_RE.search(variant) and not LATIN_RE.search(variant):
        return entry.get("tamil") or entry.get("english") or ""
    if LATIN_RE.search(variant) and not TAMIL_RE.search(variant):
        return entry.get("english") or entry.get("tamil") or ""
    return entry.get("tamil") or entry.get("english") or ""


def _canonical_forms(entry: dict[str, Any]) -> list[str]:
    return [x for x in (entry.get("tamil"), entry.get("english")) if x]


def _find_variants(text: str, glossary: dict[str, Any]) -> list[tuple[str, str]]:
    """Return (found_variant, canonical_name) pairs present in text."""
    found: list[tuple[str, str]] = []
    t = text or ""
    low = t.lower()
    for entry in glossary.get("names") or []:
        for variant in entry.get("misheard") or []:
            target = _variant_target(variant, entry)
            if not variant or not target:
                continue
            if TAMIL_RE.search(variant):
                if variant in t:
                    found.append((variant, target))
            else:
                if re.search(r"(?<!\w)" + re.escape(variant.lower()) + r"(?!\w)", low):
                    found.append((variant, target))
    return found


def _levenshtein(a: str, b: str, limit: int = 2) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


TAMIL_TOKEN_RE = re.compile(r"[\u0B80-\u0BFF]+")


def _fuzzy_name_issues(text: str, glossary: dict[str, Any]) -> list[str]:
    """Catch close misspellings of known English/Tamil names (e.g. Amalaraj, அமல்ராஜூ)."""
    issues: list[str] = []
    lw = re.findall(r"[A-Za-z][A-Za-z']+", text or "")
    tw = TAMIL_TOKEN_RE.findall(text or "")
    for entry in glossary.get("names") or []:
        english = str(entry.get("english") or "").strip()
        misheard_low = {str(v).lower() for v in entry.get("misheard") or []}
        if len(english) >= 5:
            tokens = [w for w in re.split(r"\s+", english) if len(w) >= 5]
            for token in tokens:
                low = token.lower()
                for w in lw:
                    wl = w.lower()
                    if wl == low or wl in misheard_low:
                        continue
                    limit = 2 if len(wl) >= 8 else 1
                    if wl.startswith(low[:2]) or low.startswith(wl[:2]):
                        if _levenshtein(wl, low, limit) <= limit:
                            issues.append(f"possible misspelling '{w}' (use '{english}')")
        tamil = str(entry.get("tamil") or "").strip()
        if len(tamil) >= 5 and not re.search(r"\s", tamil):
            misheard_ta = {str(v) for v in entry.get("misheard") or [] if TAMIL_RE.search(str(v))}
            for w in tw:
                if w == tamil or w in misheard_ta:
                    continue
                limit = 1 if len(w) < 8 else 2
                if abs(len(w) - len(tamil)) <= limit and w[:3] == tamil[:3]:
                    if _levenshtein(w, tamil, limit) <= limit:
                        issues.append(f"possible misspelling '{w}' (use '{tamil}')")
    return issues


def name_issues(text: str, glossary: dict[str, Any]) -> list[str]:
    """Human-readable name problems in ``text`` against the glossary."""
    out: list[str] = []
    variants = _find_variants(text, glossary)
    for wrong, right in variants:
        out.append(f"wrong name '{wrong}' (use '{right}')")
    seen_low = {w.lower() for w, _ in variants}
    for msg in _fuzzy_name_issues(text, glossary):
        # Already reported as a listed misheard form - avoid duplicate messages.
        if any(f"'{v}'" in msg.lower() for v in seen_low):
            continue
        out.append(msg)
    return out


def correct_names(text: str, glossary: dict[str, Any]) -> str:
    """Deterministically replace listed misheard names with the canonical spelling."""
    t = text or ""
    pairs: list[tuple[str, str]] = []
    for entry in glossary.get("names") or []:
        for variant in entry.get("misheard") or []:
            target = _variant_target(variant, entry)
            if variant and target:
                pairs.append((variant, target))
    pairs.sort(key=lambda p: -len(p[0]))
    for variant, target in pairs:
        if TAMIL_RE.search(variant):
            t = t.replace(variant, target)
        else:
            t = re.sub(
                r"(?<!\w)" + re.escape(variant) + r"(?!\w)",
                lambda _m, rep=target: rep,
                t,
                flags=re.IGNORECASE,
            )
    return normalize_text(t)


def unicode_issues(text: str, language: str = "en") -> list[str]:
    """Tamil Unicode normalisation, invalid characters and mixed-script checks."""
    out: list[str] = []
    t = str(text or "")
    if not t:
        return out
    if t != unicodedata.normalize("NFC", t):
        out.append("text is not NFC-normalised (Tamil Unicode must be composed)")
    if "\ufffd" in t:
        out.append("contains replacement character U+FFFD")
    if any(unicodedata.category(ch) in ("Cc", "Cf") and ch not in "\n\r\t\u200c\u200d" for ch in t):
        out.append("contains control or invisible formatting characters")
    allowed = ALLOWED_SCRIPTS.get(str(language or "en").split("-")[0], {"latin"})
    scripts: set[str] = set()
    for ch in t:
        if ch.isalpha():
            sc = script_of(ch)
            if sc:
                scripts.add(sc)
    extra = sorted(s for s in scripts if s not in allowed and s != "other")
    if extra:
        out.append(f"unexpected/mixed script(s): {', '.join(extra)} (allowed: {', '.join(sorted(allowed))})")
    if "other" in scripts and any(unicodedata.category(ch).startswith("L") and script_of(ch) == "other" for ch in t):
        out.append("contains unsupported characters")
    # Mixed-script token: Tamil and Latin/Cyrillic letters glued together.
    for tok in re.findall(r"[^\s]+", t):
        st = {script_of(ch) for ch in tok if ch.isalpha()}
        st.discard("")
        if "tamil" in st and len(st) > 1:
            out.append(f"mixed-script token '{tok}'")
    return out


def normalise_fields(fields: dict[str, Any]) -> dict[str, str]:
    return {k: normalize_text(v) for k, v in fields.items() if isinstance(v, str)}


def validate_fields(fields: dict[str, Any], glossary: dict[str, Any], language: str = "en") -> list[str]:
    issues: list[str] = []
    for field, value in fields.items():
        if not isinstance(value, str) or not value.strip():
            continue
        for msg in unicode_issues(value, language):
            issues.append(f"{field}: {msg}")
        for msg in name_issues(value, glossary):
            issues.append(f"{field}: {msg}")
    return issues


def caption_size_issues(text: str, style_name: str | None) -> list[str]:
    """Flag on-screen text that exceeds the chosen style's caption size limits."""
    t = str(text or "").strip()
    if not t:
        return []
    spec = styles_mod.get_style(style_name).get("caption") or {}
    max_chars = int(spec.get("max_chars") or 24)
    max_words = int(spec.get("max_words") or 4)
    words = [w for w in re.split(r"\s+", t) if w]
    out: list[str] = []
    if len(t) > max_chars:
        out.append(f"on-screen hook is {len(t)} chars (style '{style_name or 'news_clean'}' allows {max_chars})")
    if len(words) > max_words:
        out.append(f"on-screen hook has {len(words)} words (style '{style_name or 'news_clean'}' allows {max_words})")
    return out


def glossary_prompt_block(glossary: dict[str, Any]) -> str:
    entries = glossary.get("names") or []
    if not entries:
        return ""
    lines = ["NAME GLOSSARY (exact spelling in Tamil AND English - never use a misheard form):"]
    for e in entries:
        bits = []
        if e.get("tamil"):
            bits.append(f"Tamil: {e['tamil']}")
        if e.get("english"):
            bits.append(f"English: {e['english']}")
        if e.get("misheard"):
            bits.append("NEVER write: " + ", ".join(e["misheard"]))
        lines.append("- " + " | ".join(bits))
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ proofread
PROOFREAD_SYSTEM = """You are a strict {language_name} + English proofreader for a YouTube Shorts channel.
Proofread every field for spelling, grammar, sandhi, spacing and Unicode normalisation in Tamil and English.
Do NOT change the meaning, do NOT add facts, numbers, names or claims, and keep the same language.

{glossary_block}HARD RULES:
- Every person name must match the glossary exactly in Tamil and English; replace misheard spellings with the canonical spelling from the glossary.
- Keep numbers, quotes and factual claims unchanged.
- Fix Tamil sandhi/spacing/Unicode composition and English typos only.
- Return the same keys you were given.

Return ONLY this JSON shape:
{{
  "fields": {{"field_name": "corrected text"}},
  "changes": [{{"field": "field_name", "from": "old", "to": "new", "reason": "short reason"}}]
}}"""


def build_proofread_messages(fields: dict[str, str], glossary: dict[str, Any], language: str = "en") -> list[dict[str, str]]:
    from .analyse import _language_name  # local import to avoid cycle

    system = PROOFREAD_SYSTEM.format(
        language_name=_language_name(language),
        glossary_block=glossary_prompt_block(glossary),
    )
    import json

    user = "FIELDS TO PROOFREAD (JSON):\n" + json.dumps(fields, ensure_ascii=False, indent=2)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def proofread_fields(
    llm: Any,
    fields: dict[str, str],
    glossary: dict[str, Any],
    language: str = "en",
) -> dict[str, Any]:
    """Run the LLM proofread step; returns corrected fields + change list."""
    original = {k: normalize_text(v) for k, v in fields.items() if isinstance(v, str)}
    # Deterministic baseline first (NFC + known misheard names).
    baseline = {k: correct_names(v, glossary) for k, v in original.items()}
    messages = build_proofread_messages(baseline, glossary, language)
    raw = llm.chat_json(messages)
    if not isinstance(raw, dict):
        raw = {}
    returned = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
    out = dict(baseline)
    for k in list(out):
        val = returned.get(k)
        if isinstance(val, str) and val.strip():
            out[k] = normalize_text(val.strip())
    # LLM may return corrections for keys we didn't ask about; ignore unknown keys.
    changes = raw.get("changes") if isinstance(raw.get("changes"), list) else []
    clean_changes = []
    # Deterministic NFC / glossary fixes are part of the change list too.
    for k in out:
        if original.get(k, "") != baseline.get(k, ""):
            clean_changes.append(
                {"field": k, "from": original.get(k, ""), "to": baseline.get(k, ""), "reason": "glossary/Unicode normalisation"}
            )
    seen_changes = {(c["field"], c["to"]) for c in clean_changes}
    for ch in changes:
        if isinstance(ch, dict) and ch.get("field") in out:
            item = {
                "field": str(ch.get("field")),
                "from": str(ch.get("from") or ""),
                "to": str(ch.get("to") or ""),
                "reason": str(ch.get("reason") or ""),
            }
            if (item["field"], item["to"]) not in seen_changes:
                seen_changes.add((item["field"], item["to"]))
                clean_changes.append(item)
    return {"fields": out, "changes": clean_changes, "ok": True}
