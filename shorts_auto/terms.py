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

import difflib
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
Your ONLY job is a narrow mechanical correction pass:
1. Spelling/typographical errors (for Tamil: wrong or missing vowel-length marks, missing pulli, missing consonant doubling; for English: ordinary typos).
2. Tamil sandhi and word spacing (join or split words, correct whitespace) and Unicode NFC composition.
3. Corrupted or wrong-script characters (garbled letters, mixed-script glitches) repaired back to the channel's allowed script.
4. Canonical person-name spellings from the name glossary below.

NEVER replace a valid Tamil or English word with another valid word of a different meaning, even if the other word seems to fit the context better.
NEVER paraphrase, rephrase, rewrite, translate, reorder, add words, delete words, or "improve" style, facts, names, numbers or quotes.
If a word is already a valid word in the text's language, keep it exactly as written; when in doubt, leave the original text unchanged.
Forbidden example: changing தவறுகளை to வழக்குகளை is strictly forbidden. Both are valid Tamil words with different meanings (mistakes vs cases); that is a word substitution, NOT proofreading, so keep தவறுகளை exactly.
Do NOT change the meaning, do NOT add facts, numbers, names or claims, and keep the same language.

{glossary_block}HARD RULES:
- Every person name must match the glossary exactly in Tamil and English; replace misheard spellings with the canonical spelling from the glossary.
- Keep numbers, quotes and factual claims unchanged.
- Fix Tamil sandhi/spacing/Unicode composition and English typos only.
- Do not delete filler words, add words or swap valid words for synonyms.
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


# ---- deterministic proofread guard -----------------------------------------
# The LLM proofread pass may only fix spelling, sandhi/spacing, Unicode
# composition, corrupted scripts and glossary names.  Any edit that replaces a
# valid word with a different-meaning word (e.g. தவறுகளை -> வழக்குகளை) or alters
# facts/numbers is rejected and the field falls back to the deterministic
# baseline.
_PROOF_TOKEN_RE = re.compile(r"[\w\u0B80-\u0BFF]+|[^\s]")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _proof_tokens(text: str) -> list[str]:
    return [m.group(0) for m in _PROOF_TOKEN_RE.finditer(text or "")]


def _token_core(token: str) -> str:
    """Word/akshara characters of a token without surrounding punctuation."""
    return "".join(ch for ch in token if ch.isalnum() or "\u0B80" <= ch <= "\u0BFF")


def _tamil_clusters(word: str) -> list[str]:
    """Group Tamil base characters with their combining vowel signs/pulli."""
    out: list[str] = []
    for ch in word:
        if unicodedata.category(ch) in ("Mn", "Mc") and out:
            out[-1] += ch
        else:
            out.append(ch)
    return out


def _bad_script_or_char(text: str, language: str) -> bool:
    """True when text has a disallowed script, mixed-script token or bad char."""
    allowed = ALLOWED_SCRIPTS.get(str(language or "en").split("-")[0], {"latin"})
    scripts: set[str] = set()
    for ch in text or "":
        if ch == "\ufffd":
            return True
        if unicodedata.category(ch) in ("Cc", "Cf") and ch not in "\n\r\t\u200c\u200d":
            return True
        if ch.isalpha():
            sc = script_of(ch)
            if sc not in allowed:
                return True
            if sc:
                scripts.add(sc)
    if "tamil" in scripts and len(scripts) > 1:
        return True
    return False


def _glossary_lookup(glossary: dict[str, Any] | None) -> tuple[set[str], set[str]]:
    canonical: set[str] = set()
    misheard: set[str] = set()
    for entry in (glossary or {}).get("names") or []:
        if not isinstance(entry, dict):
            continue
        for key in ("tamil", "english"):
            val = normalize_text(str(entry.get(key) or "")).strip()
            if val:
                canonical.add(val.lower())
        for variant in entry.get("misheard") or []:
            val = normalize_text(str(variant or "")).strip()
            if val:
                misheard.add(val.lower())
    return canonical, misheard


def _token_pair_allowed(
    before: str,
    after: str,
    language: str,
    canonical: set[str],
    misheard: set[str],
) -> bool:
    if before == after:
        return True
    a, b = _token_core(before), _token_core(after)
    if not a or not b:
        return not a and not b  # pure punctuation edit is fine; never swap punctuation with a word
    if a.lower() == b.lower():
        return True  # capitalisation fix
    if _bad_script_or_char(before, language) and not _bad_script_or_char(after, language):
        return True  # corrupted/wrong-script character repaired
    if b.lower() in canonical and a.lower() not in canonical:
        if a.lower() in misheard or _levenshtein(a.lower(), b.lower(), limit=2) <= 2:
            return True
    a_tamil = bool(TAMIL_RE.search(a))
    b_tamil = bool(TAMIL_RE.search(b))
    if a_tamil != b_tamil:
        return False  # never translate/transliterate between scripts
    if a_tamil:
        ca, cb = _tamil_clusters(a), _tamil_clusters(b)
        if not ca or not cb or ca[0] != cb[0]:
            return False
        # One akshara-level spelling fix (missing pulli, missing consonant
        # doubling, short/long vowel mark) in a word of 4+ aksharas.
        return max(len(ca), len(cb)) >= 4 and _levenshtein(ca, cb, limit=1) <= 1
    if not LATIN_RE.search(a) or not LATIN_RE.search(b):
        return False  # numbers/symbol-only tokens must match exactly
    if a[:1].lower() != b[:1].lower():
        return False
    dist = _levenshtein(a.lower(), b.lower(), limit=2)
    if dist <= 1 and min(len(a), len(b)) >= 3:
        return True
    if dist <= 2 and min(len(a), len(b)) >= 5:
        return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.8
    return False


def _proof_hunk_allowed(
    a_tokens: list[str],
    b_tokens: list[str],
    language: str,
    canonical: set[str],
    misheard: set[str],
) -> bool:
    if not a_tokens and not b_tokens:
        return True
    if _NUMBER_RE.findall(" ".join(a_tokens)) != _NUMBER_RE.findall(" ".join(b_tokens)):
        return False  # facts/numbers must stay identical
    if "".join(a_tokens) == "".join(b_tokens):
        return True  # whitespace / sandhi join-split only
    a_core = "".join(_token_core(t) for t in a_tokens)
    b_core = "".join(_token_core(t) for t in b_tokens)
    if a_core == b_core:
        return True  # punctuation-only edit
    # Dynamic alignment so independent typo fixes and sandhi merges/splits
    # inside one changed span can each be checked separately.
    n, m = len(a_tokens), len(b_tokens)
    memo: dict[tuple[int, int], bool] = {}

    def ok(i: int, j: int) -> bool:
        if i == n and j == m:
            return True
        key = (i, j)
        if key in memo:
            return memo[key]
        res = False
        if i < n and j < m:
            if a_tokens[i] == b_tokens[j] or _token_pair_allowed(
                a_tokens[i], b_tokens[j], language, canonical, misheard
            ):
                res = ok(i + 1, j + 1)
            if not res:
                for k in range(2, n - i + 1):
                    if "".join(a_tokens[i : i + k]) == b_tokens[j] and ok(i + k, j + 1):
                        res = True
                        break
            if not res:
                for k in range(2, m - j + 1):
                    if a_tokens[i] == "".join(b_tokens[j : j + k]) and ok(i + 1, j + k):
                        res = True
                        break
        if not res and j < m and not _token_core(b_tokens[j]):
            res = ok(i, j + 1)  # inserted punctuation token
        if not res and i < n and not _token_core(a_tokens[i]):
            res = ok(i + 1, j)  # deleted punctuation token
        memo[key] = res
        return res

    return ok(0, 0)


def _proofread_candidate_allowed(
    baseline: str,
    candidate: str,
    language: str,
    canonical: set[str],
    misheard: set[str],
) -> bool:
    a_tokens, b_tokens = _proof_tokens(baseline), _proof_tokens(candidate)
    if a_tokens == b_tokens:
        return True
    matcher = difflib.SequenceMatcher(None, a_tokens, b_tokens, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if not _proof_hunk_allowed(
            a_tokens[i1:i2], b_tokens[j1:j2], language, canonical, misheard
        ):
            return False
    return True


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
    canonical, misheard = _glossary_lookup(glossary)
    out = dict(baseline)
    rejected: list[dict[str, str]] = []
    for k in list(out):
        val = returned.get(k)
        if not (isinstance(val, str) and val.strip()):
            continue
        cand = normalize_text(val.strip())
        if cand == baseline.get(k, ""):
            out[k] = cand
            continue
        if _proofread_candidate_allowed(
            baseline.get(k, ""), cand, language, canonical, misheard
        ):
            out[k] = cand
        else:
            rejected.append(
                {
                    "field": k,
                    "from": baseline.get(k, ""),
                    "to": cand,
                    "reason": "proofread guard: edit is not a spelling/sandhi/Unicode/glossary fix",
                }
            )
    # LLM may return corrections for keys we didn't ask about; ignore unknown keys.
    changes = raw.get("changes") if isinstance(raw.get("changes"), list) else []
    clean_changes: list[dict[str, str]] = []
    # Deterministic NFC / glossary fixes are part of the change list too.
    for k in out:
        if original.get(k, "") != baseline.get(k, ""):
            clean_changes.append(
                {"field": k, "from": original.get(k, ""), "to": baseline.get(k, ""), "reason": "glossary/Unicode normalisation"}
            )
    rejected_fields = {r["field"] for r in rejected}
    seen_changes = {(c["field"], c["to"]) for c in clean_changes}
    for ch in changes:
        if isinstance(ch, dict) and ch.get("field") in out:
            field = str(ch.get("field"))
            if field in rejected_fields:
                continue
            item = {
                "field": field,
                "from": str(ch.get("from") or ""),
                "to": str(ch.get("to") or ""),
                "reason": str(ch.get("reason") or ""),
            }
            # Keep only changes that match the field text actually kept
            # (rejected edits were reverted to the baseline above).
            if item["to"] != out.get(field, ""):
                continue
            if (item["field"], item["to"]) not in seen_changes:
                seen_changes.add((item["field"], item["to"]))
                clean_changes.append(item)
    # Record accepted edits that the LLM applied but did not list.
    listed = {(c["field"], c["to"]) for c in clean_changes}
    for k in out:
        if baseline.get(k, "") != out.get(k, "") and (k, out[k]) not in listed:
            clean_changes.append(
                {"field": k, "from": baseline.get(k, ""), "to": out[k], "reason": "proofread spelling/sandhi/Unicode fix"}
            )
    return {"fields": out, "changes": clean_changes, "ok": True, "rejected": rejected}
