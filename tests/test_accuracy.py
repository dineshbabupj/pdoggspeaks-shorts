"""Tests for the accuracy / Shorts-pipeline upgrade:

- 30-60 s duration enforcement (style config, candidate validation, delivered gate)
- exact transcript quotes with word-timecode and sentence-boundary matching
- glossary name/spelling correction, Unicode/script checks and caption-size limits
- proofread + regenerate-once + block-upload gate
- open-source skills: deadair cue, hook panel gate, title lint gate
- demo/dry-run transparency fields (style, clip span, length, corrected text)
"""
from __future__ import annotations

import json
import shutil
import unicodedata
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from tests.helpers import (
    FakeLLM,
    TempDirMixin,
    default_pipeline_llm,
    make_project,
    make_transcript,
    minimal_channel_yaml,
    span_for_sentences,
)
from tests.test_pipeline import MAIN_CHANNEL_ID, REAL_TR

from shorts_auto import analyse, metadata, pipeline as pipeline_mod, skills, styles, terms
from shorts_auto.config import load_config
from shorts_auto.db import DB
from shorts_auto.pipeline import Pipeline, preupload_gate

UTC = timezone.utc
ROOT = Path(__file__).resolve().parent.parent

TAMIL_AMALRAJ = "அமல்ராஜ்"
TAMIL_WRONG = "அம்பலராஜ்"
TAMIL_ALSO_WRONG = "அமலராஜ்"
NON_NFC_TAMIL = "\u0b92\u0bd7"  # ஒ + ௗ ; NFC composes to ஔ (U+0B94)
GOOD_SPOKEN = "You picked six bowlers and zero depth. Why will you never learn before it costs you?"
GOOD_HOOK_PACK = {
    "spoken_hook": GOOD_SPOKEN,
    "on_screen_hook": "Six bowlers. Zero depth?",
    "commentary": "India picked six bowlers and lost their batting depth.",
    "stat_line": "",
    "question_hook": "When will you all learn?",
    "comment_bait": "Would you play six bowlers or seven batters?",
}
GOOD_META = {
    "title": "IND vs SL 2nd ODI review: the six-bowler mistake",
    "description": "IND vs SL 2nd ODI review: India squared the series but left the batting depth too thin.\n",
    "tags": ["IND vs SL 2nd ODI review", "cricket", "six bowlers"],
    "hashtags": ["#shorts", "#cricket"],
    "search_phrase": "IND vs SL 2nd ODI review",
    "comment_bait": "Would you play six bowlers or seven batters?",
    "pinned_comment": "Would you play six bowlers or seven batters?",
    "title_options": ["IND vs SL 2nd ODI review: the six-bowler mistake"],
}


def make_llm(
    *,
    spoken_hooks: list[str] | None = None,
    on_screen_hooks: list[str] | None = None,
    commentary: str | None = None,
    summary: str | None = None,
    hook_calls: list[int] | None = None,
) -> FakeLLM:
    """default_pipeline_llm with optional overrides; proofread echoes fields unchanged."""
    base = default_pipeline_llm()

    def handler(messages):
        system = messages[0]["content"]
        user = messages[-1]["content"]
        if "FIELDS TO PROOFREAD (JSON):" in user:
            payload = user.split("FIELDS TO PROOFREAD (JSON):", 1)[1].strip()
            try:
                fields = json.loads(payload)
            except ValueError:
                fields = {}
            return {"fields": fields if isinstance(fields, dict) else {}, "changes": []}
        if "spoken_hooks" in system:
            if hook_calls is not None:
                hook_calls.append(1)
            out = base.handler(messages)
            if spoken_hooks is not None:
                out["spoken_hooks"] = list(spoken_hooks)
            if on_screen_hooks is not None:
                out["on_screen_hooks"] = list(on_screen_hooks)
            if commentary is not None:
                out["commentary"] = commentary
            return out
        if "SEARCH PHRASE" in system:
            out = base.handler(messages)
            if summary is not None:
                out["summary"] = summary
            return out
        return base.handler(messages)

    return FakeLLM(handler=handler)


def llm_with_moments(moments: list[dict]) -> FakeLLM:
    base = default_pipeline_llm()

    def handler(messages):
        system = messages[0]["content"]
        if "candidate moments" in system:
            return {"moments": moments}
        return base.handler(messages)

    return FakeLLM(handler=handler)


class GlossaryTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.app = load_config(make_project(self.tmp / "proj"))
        self.sav = terms.load_glossary(self.app.channels["savukku"])
        self.pdoggs = terms.load_glossary(self.app.channels["pdoggspeaks"])

    def test_project_glossaries_load_for_both_channels(self):
        self.assertGreaterEqual(len(self.sav["names"]), 5)
        self.assertGreaterEqual(len(self.pdoggs["names"]), 5)
        amal = self.sav["names"][0]
        self.assertEqual(amal["english"], "Amalraj")
        self.assertEqual(amal["tamil"], TAMIL_AMALRAJ)
        self.assertIn(TAMIL_WRONG, amal["misheard"])
        self.assertIn("Ambalaraj", amal["misheard"])
        self.assertIn("Amalaraj", amal["misheard"])
        eng = {n["english"] for n in self.pdoggs["names"]}
        self.assertIn("Washington Sundar", eng)
        self.assertIn("Prasanna Agoram", eng)
        self.assertIn("Rohit Sharma", eng)

    def test_tamil_wrong_name_corrected_to_amalraj(self):
        text = f"{TAMIL_WRONG} பேசினார்"
        issues = terms.name_issues(text, self.sav)
        self.assertTrue(any("wrong name" in i and TAMIL_AMALRAJ in i for i in issues), issues)
        fixed = terms.correct_names(text, self.sav)
        self.assertIn(f"{TAMIL_AMALRAJ} பேசினார்", fixed)
        self.assertNotIn(TAMIL_WRONG, fixed)
        self.assertEqual(terms.name_issues(fixed, self.sav), [])
        # a listed Tamil misheard form is also rejected by validate_fields
        v = terms.validate_fields({"title": text}, self.sav, "ta")
        self.assertTrue(any("title" in i and "wrong name" in i for i in v), v)

    def test_english_misheard_and_fuzzy_misspelling(self):
        for wrong in ("Ambalaraj", "Amalaraj", "Ambalraj", "Amal Raj"):
            fixed = terms.correct_names(f"{wrong} picked six bowlers.", self.sav)
            self.assertIn("Amalraj picked six bowlers.", fixed)
            self.assertNotIn(wrong, fixed)
        # a close misspelling NOT in the misheard list is still flagged by fuzzy check
        issues = terms.name_issues("Amalraaj picked six bowlers.", self.sav)
        self.assertTrue(any("possible misspelling" in i and "Amalraj" in i for i in issues), issues)
        self.assertEqual(terms.correct_names("Amalraaj picked six bowlers.", self.sav), "Amalraaj picked six bowlers.")
        # canonical spellings never raise issues
        self.assertEqual(terms.name_issues(f"{TAMIL_AMALRAJ} (Amalraj) said it.", self.sav), [])
        # English channel fuzzy + misheard
        self.assertEqual(terms.correct_names("Wasington Sundar bowled well.", self.pdoggs), "Washington Sundar bowled well.")
        self.assertTrue(any("Wasington" in i or "wrong name" in i for i in terms.name_issues("Wasington Sundar bowled.", self.pdoggs)))

    def test_unicode_normalisation_and_script_checks(self):
        self.assertFalse(unicodedata.is_normalized("NFC", NON_NFC_TAMIL))
        issues = terms.unicode_issues(NON_NFC_TAMIL, "ta")
        self.assertTrue(any("NFC" in i for i in issues), issues)
        self.assertEqual(terms.normalize_text(NON_NFC_TAMIL), "\u0b94")
        # Tamil + Latin is fine for a Tamil channel
        self.assertEqual(terms.unicode_issues(f"{TAMIL_AMALRAJ} said Amalraj", "ta"), [])
        # mixed-script token (Tamil glued to Latin letters) is rejected
        mixed = terms.unicode_issues(f"{TAMIL_AMALRAJ}abc", "ta")
        self.assertTrue(any("mixed-script token" in i for i in mixed), mixed)
        # Tamil script in an English-only channel is rejected
        en_bad = terms.unicode_issues(TAMIL_AMALRAJ, "en")
        self.assertTrue(any("unexpected/mixed script" in i and "tamil" in i for i in en_bad), en_bad)
        # Devanagari in a Tamil channel is rejected
        deva = terms.unicode_issues("नमस्ते", "ta")
        self.assertTrue(any("unexpected/mixed script" in i for i in deva), deva)
        # replacement character / control chars
        self.assertTrue(any("U+FFFD" in i for i in terms.unicode_issues("bad \ufffd name", "en")))
        self.assertTrue(any("control" in i for i in terms.unicode_issues("bad \u200b name", "en")))

    def test_caption_size_limits_per_style(self):
        fit = "Six bowlers. Zero depth?"
        self.assertEqual(terms.caption_size_issues(fit, "news_clean"), [])
        bw = terms.caption_size_issues(fit, "behindwoods_quote")
        self.assertTrue(any("chars" in i and "18" in i for i in bw), bw)
        self.assertTrue(any("words" in i and "3" in i for i in bw), bw)
        self.assertEqual(terms.caption_size_issues("No depth?", "behindwoods_quote"), [])

    def test_proofread_fields_baseline_and_llm(self):
        fields = {
            "spoken_hook": "Ambalaraj picked six bowlers.",
            "commentary": f"{TAMIL_WRONG} said six bowlers is a mistake.",
            "title": "IND vs SL review: " + NON_NFC_TAMIL,
            "tags": "cricket, IND vs SL",
        }
        # LLM proofread returns an extra correction + a change; deterministic baseline still applies
        def handler(messages):
            user = messages[-1]["content"]
            self.assertIn("FIELDS TO PROOFREAD (JSON):", user)
            system = messages[0]["content"]
            self.assertIn("Amalraj", system)
            self.assertIn(TAMIL_AMALRAJ, system)
            self.assertIn("NEVER write", system)
            return {
                "fields": {
                    "spoken_hook": "Amalraj picked six bowlers.",
                    "commentary": f"{TAMIL_AMALRAJ} said six bowlers is a mistake.",
                    "title": "IND vs SL review: \u0b94",
                    "tags": "cricket, IND vs SL",
                    "unknown_key": "ignored",
                },
                "changes": [
                    {"field": "title", "from": "IND vs SL review: " + NON_NFC_TAMIL, "to": "IND vs SL review: \u0b94", "reason": "composition"},
                    {"field": "unknown_key", "from": "x", "to": "y", "reason": "ignored"},
                ],
            }

        llm = FakeLLM(handler=handler)
        res = terms.proofread_fields(llm, fields, self.sav, "ta")
        out = res["fields"]
        self.assertEqual(out["spoken_hook"], "Amalraj picked six bowlers.")
        self.assertEqual(out["commentary"], f"{TAMIL_AMALRAJ} said six bowlers is a mistake.")
        self.assertEqual(out["title"], "IND vs SL review: \u0b94")
        self.assertNotIn("unknown_key", out)
        self.assertEqual(out["tags"], "cricket, IND vs SL")
        changed = {c["field"] for c in res["changes"]}
        self.assertTrue({"spoken_hook", "commentary", "title"} <= changed, res["changes"])
        self.assertTrue(all(c["field"] != "unknown_key" for c in res["changes"]))
        # LLM garbled output still falls back to the deterministic baseline
        bad_llm = FakeLLM(responses=["not json"])
        res2 = terms.proofread_fields(bad_llm, fields, self.sav, "ta")
        self.assertIn("Amalraj", res2["fields"]["spoken_hook"])
        self.assertIn(TAMIL_AMALRAJ, res2["fields"]["commentary"])
        self.assertTrue(res2["changes"])


    def test_proofread_prompt_forbids_valid_word_substitution(self):
        system = terms.build_proofread_messages({"commentary": "x"}, self.sav, "ta")[0]["content"]
        self.assertIn("தவறுகளை", system)
        self.assertIn("வழக்குகளை", system)
        self.assertIn("strictly forbidden", system)
        self.assertIn("NEVER replace a valid Tamil or English word", system)
        self.assertIn("NOT proofreading", system)
        self.assertNotIn("spelling, grammar", system)

    def test_proofread_guard_rejects_valid_tamil_word_substitution(self):
        original = "நீங்கள் 15 கோப்புகளை இழக்காமல் தவறுகளை தவிர்க்கப் போகிறீர்கள்?"
        swapped = original.replace("தவறுகளை", "வழக்குகளை")
        llm = FakeLLM(handler=lambda messages: {
            "fields": {"spoken_hook": swapped, "commentary": swapped},
            "changes": [
                {"field": "spoken_hook", "from": original, "to": swapped, "reason": "context fit"},
                {"field": "commentary", "from": original, "to": swapped, "reason": "context fit"},
            ],
        })
        res = terms.proofread_fields(
            llm, {"spoken_hook": original, "commentary": original}, self.sav, "ta"
        )
        self.assertEqual(res["fields"]["spoken_hook"], original)
        self.assertEqual(res["fields"]["commentary"], original)
        self.assertNotIn("வழக்குகளை", res["fields"]["spoken_hook"] + res["fields"]["commentary"])
        self.assertEqual(res["changes"], [])  # rejected edits are not reported as applied changes
        self.assertEqual(len(res["rejected"]), 2)
        self.assertIn("தவறுகளை", res["rejected"][0]["from"])
        self.assertIn("வழக்குகளை", res["rejected"][0]["to"])

    def test_proofread_guard_allows_spelling_sandhi_and_corrupted_script_fixes(self):
        fields = {
            "spoken_hook": "இதை வாழ்கை என்று கொண்டு போகிறிர்கள்",
            "commentary": "அமலராஜ் recieve N\u043e depth, 15 runs",
            "title": "india review: Six bowlers",
            "on_screen_hook": "No depth",
        }
        fixed = {
            "spoken_hook": "இதை வாழ்க்கை என்றுகொண்டு போகிறீர்கள்",
            "commentary": "அமல்ராஜ் receive No depth, 15 runs",
            "title": "India review: Six bowlers",
            "on_screen_hook": "No depth?",
        }
        res = terms.proofread_fields(
            FakeLLM(handler=lambda messages: {"fields": fixed, "changes": []}),
            fields, self.sav, "ta",
        )
        self.assertEqual(res["rejected"], [])
        for key, expected in fixed.items():
            self.assertEqual(res["fields"][key], expected, key)
        # accepted edits are recorded even when the LLM omitted its changes list
        self.assertEqual(
            {c["field"] for c in res["changes"]}, set(fields)
        )

    def test_proofread_guard_rejects_number_changes_and_word_deletions(self):
        original = "நீங்கள் 15 கோப்புகளை இழக்காமல் தவிர்க்கப் போகிறீர்கள்?"
        cases = {
            "number": original.replace("15", "16"),
            "deletion": original.replace("கோப்புகளை ", ""),
            "addition": original.replace("இழக்காமல்", "இழக்காமல் வேண்டாம்"),
        }
        for label, candidate in cases.items():
            with self.subTest(label):
                res = terms.proofread_fields(
                    FakeLLM(handler=lambda messages, c=candidate: {"fields": {"spoken_hook": c}, "changes": []}),
                    {"spoken_hook": original}, self.sav, "ta",
                )
                self.assertEqual(res["fields"]["spoken_hook"], original)
                self.assertEqual(res["changes"], [])
                self.assertEqual(len(res["rejected"]), 1)


class SkillsGateTests(unittest.TestCase):
    def test_deadair_filler_only(self):
        self.assertTrue(skills.is_filler_only("um, uh, you know, like"))
        self.assertFalse(skills.is_filler_only("You picked six bowlers and zero depth."))

    def test_hook_panel_gate_rejects_low_scores(self):
        strong = skills.score_hook("Why will you never learn? Six bowlers and zero depth will cost you the series.")
        self.assertGreaterEqual(strong["verdict"], 55)
        weak = skills.score_hook("Stuff happened in the match.")
        self.assertLess(weak["verdict"], 55)
        self.assertEqual(weak["band"], "WEAK")
        ok = skills.hook_gate(GOOD_SPOKEN, "Six bowlers. Zero depth?")
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["issues"], [])
        self.assertEqual(ok["min_verdict"], 55)
        bad = skills.hook_gate("Stuff happened in the match.", "Six bowlers. Zero depth?")
        self.assertFalse(bad["ok"])
        self.assertTrue(any("needs WORKABLE >= 55" in i for i in bad["issues"]), bad)
        empty = skills.hook_gate("", "No depth?")
        self.assertFalse(empty["ok"])
        self.assertTrue(any("empty" in i for i in empty["issues"]))

    def test_title_gate_runs_title_py_on_title_and_on_screen_hook(self):
        long_title = "This is an extremely long title that goes well beyond the sixty character limit for YouTube"
        gate = skills.title_gate(long_title, "No depth at 8?", "IND vs SL 2nd ODI review")
        self.assertFalse(gate["ok"])
        self.assertTrue(any(i.startswith("length:") for i in gate["issues"]), gate)
        self.assertEqual(gate["lint"]["chars"], len(long_title))
        # title.py checks pairing with the on-screen hook: repeating the overlay words is flagged
        dup = skills.title_gate("Six bowlers and zero depth? IND vs SL review", "Six bowlers. Zero depth?", "IND vs SL review")
        self.assertTrue(any(i.startswith("duplicate:") for i in dup["issues"]), dup)
        short = skills.title_check("IND vs SL review: the six-bowler mistake", "No. 8 missing")
        self.assertEqual(short["chars"], len("IND vs SL review: the six-bowler mistake"))
        self.assertIn("score", short)

    def test_hook_pack_from_raw_prefers_working_hooks_and_fitting_overlay(self):
        source = "There has to be a batsman at number eight, and there also has to be depth."
        moment = {"start": 1.0, "end": 33.0, "quote": source, "hook": "Six bowlers and no depth? When will you all learn?", "on_screen_hook": "Six bowlers. Zero depth?"}
        raw = {
            "spoken_hooks": ["Stuff happened in the match.", GOOD_SPOKEN],
            "on_screen_hooks": ["Six bowlers. Zero depth?", "No depth?", "Zero depth?"],
            "stat_line": "99 percent missed this",
            "question_hook": "When will you all learn?",
            "commentary": "India picked six bowlers.",
            "comment_bait": "Six or seven?",
        }
        pack = analyse.hook_pack_from_raw(raw, moment, source, style_name="news_clean")
        self.assertEqual(pack["spoken_hook"], GOOD_SPOKEN)
        self.assertTrue(pack["spoken_ok"])
        self.assertGreaterEqual(pack["spoken_verdict"], 55)
        self.assertNotEqual(pack["on_screen_hook"], pack["spoken_hook"])
        self.assertFalse(terms.caption_size_issues(pack["on_screen_hook"], "news_clean"))
        self.assertEqual(pack["stat_line"], "")  # invented "99 percent" is rejected
        # behindwoods_quote's 18 char / 3 word limit picks a fitting overlay or reports the issue
        pack2 = analyse.hook_pack_from_raw(raw, moment, source, style_name="behindwoods_quote")
        self.assertFalse(terms.caption_size_issues(pack2["on_screen_hook"], "behindwoods_quote"))

    def test_hook_pack_drops_stat_line_in_wrong_channel_script(self):
        tamil_quote = (
            "இப்போ ஃபார் எக்ஸாம்பிள் நம்ம ரொமாரியோ ஷெப்பர்ட் பத்தி நிறைய பேசுறோம். "
            "ரொமாரியோ ஷெப்பர்ட் அவங்க பிளேயிங் 11ல ஸ்டார்டிங் லெவல்ல ஆடாமலே போலாம்."
        )
        moment = {"start": 4.2, "end": 34.7, "quote": tamil_quote, "hook": "Why will you drop Romario?",
                  "on_screen_hook": "Missing Finisher?"}
        raw = {
            "spoken_hooks": [GOOD_SPOKEN],
            "on_screen_hooks": ["Six bowlers. Zero depth?"],
            "stat_line": "11ல ஸ்டார்டிங் லெவல்",
            "question_hook": "Why does the plan fail?",
            "commentary": "RCB can bench Romario and play Shahrukh Khan.",
            "comment_bait": "Would you drop Romario?",
        }
        # English channel: never leak a Tamil-script stat_line derived from a Tamil quote
        en_pack = analyse.hook_pack_from_raw(raw, moment, tamil_quote + " RCB plan", style_name="news_clean", language="en")
        self.assertEqual(en_pack["stat_line"], "")
        en_issues = terms.validate_fields({"stat_line": en_pack["stat_line"]}, {"names": []}, "en")
        self.assertEqual(en_issues, [])
        # an English stat_line around a real quote number is kept
        raw_en = dict(raw, stat_line="Playing 11 at stake?")
        en_pack2 = analyse.hook_pack_from_raw(raw_en, moment, tamil_quote + " RCB plan", style_name="news_clean", language="en")
        self.assertEqual(en_pack2["stat_line"], "Playing 11 at stake?")
        # Tamil channel keeps the Tamil stat_line
        ta_pack = analyse.hook_pack_from_raw(raw, moment, tamil_quote, style_name="news_clean", language="ta")
        self.assertIn("ஸ்டார்டிங்", ta_pack["stat_line"])

    def test_preupload_gate_checks_every_field(self):
        app = load_config(make_project(self.tmp_dir()))
        sav = terms.load_glossary(app.channels["savukku"])
        gate = preupload_gate(GOOD_HOOK_PACK, GOOD_META, sav, "ta", "news_clean")
        self.assertTrue(gate["ok"], gate)
        self.assertEqual(gate["blocking"], [])
        self.assertEqual(gate["caption"], [])
        self.assertIn("skill", gate["title_gate"])
        # wrong Tamil name in the title blocks
        meta = dict(GOOD_META, title=f"{TAMIL_WRONG}: six bowlers and no depth")
        g2 = preupload_gate(GOOD_HOOK_PACK, meta, sav, "ta", "news_clean")
        self.assertFalse(g2["ok"])
        self.assertTrue(any("title" in b and "wrong name" in b for b in g2["blocking"]), g2["blocking"])
        # wrong Tamil name in description / tags blocks too
        meta3 = dict(GOOD_META, description="Caption: " + TAMIL_WRONG + "\n")
        self.assertTrue(any("description" in b for b in preupload_gate(GOOD_HOOK_PACK, meta3, sav, "ta", "news_clean")["blocking"]))
        meta4 = dict(GOOD_META, tags=["cricket", TAMIL_WRONG])
        self.assertTrue(any("tags" in b for b in preupload_gate(GOOD_HOOK_PACK, meta4, sav, "ta", "news_clean")["blocking"]))
        # non-NFC Tamil and mixed-script token block
        meta5 = dict(GOOD_META, title="IND review: " + NON_NFC_TAMIL)
        self.assertTrue(any("NFC" in b for b in preupload_gate(GOOD_HOOK_PACK, meta5, sav, "ta", "news_clean")["blocking"]))
        meta6 = dict(GOOD_META, description="Token " + TAMIL_AMALRAJ + "abc here.\n")
        self.assertTrue(any("mixed-script" in b for b in preupload_gate(GOOD_HOOK_PACK, meta6, sav, "ta", "news_clean")["blocking"]))
        # low spoken hook blocks through the hook panel
        weak_pack = dict(GOOD_HOOK_PACK, spoken_hook="Stuff happened in the match.")
        g7 = preupload_gate(weak_pack, GOOD_META, sav, "ta", "news_clean")
        self.assertFalse(g7["ok"])
        self.assertTrue(any("hook gate" in b for b in g7["blocking"]), g7["blocking"])
        # caption size is flagged separately (warning, not blocking)
        g8 = preupload_gate(GOOD_HOOK_PACK, GOOD_META, sav, "ta", "behindwoods_quote")
        self.assertTrue(g8["ok"])
        self.assertTrue(g8["caption"])
        # English channel rejects Tamil text
        pd = terms.load_glossary(app.channels["pdoggspeaks"])
        meta_en = dict(GOOD_META, description="Description " + TAMIL_AMALRAJ + "\n")
        g9 = preupload_gate(GOOD_HOOK_PACK, meta_en, pd, "en", "news_clean")
        self.assertFalse(g9["ok"])
        self.assertTrue(any("unexpected/mixed script" in b for b in g9["blocking"]), g9["blocking"])

    def tmp_dir(self):
        if not hasattr(self, "_tmp"):
            import tempfile

            self._td = tempfile.TemporaryDirectory(prefix="shorts_gate_")
            self._tmp = Path(self._td.name)
            self._cleanup = self._td.cleanup
            self.addCleanup(self._cleanup)
        return self._tmp

    def test_validate_metadata_reports_glossary_and_caption_issues(self):
        app = load_config(make_project(self.tmp_dir()))
        sav = terms.load_glossary(app.channels["savukku"])
        meta = dict(GOOD_META, title="Ambalaraj and six bowlers", on_screen_hook="Six bowlers. Zero depth?", spoken_hook=GOOD_SPOKEN,
                    tags=["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"], main_url="https://example.test/v")
        meta["description"] = GOOD_META["description"] + "https://example.test/v"
        issues = metadata.validate_metadata(meta, glossary=sav, language="ta", style_name="behindwoods_quote")
        self.assertTrue(any("wrong name" in i and "Amalraj" in i for i in issues), issues)
        self.assertTrue(any("on-screen hook" in i for i in issues), issues)

    def test_style_schedule_committed_for_both_channels(self):
        app = load_config(make_project(self.tmp_dir()))
        slot_1200 = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)   # 12:00 IST
        slot_1900 = datetime(2026, 12, 18, 13, 30, tzinfo=UTC)  # 19:00 IST
        expected = {
            "savukku": ("arasiyal_poster", "arasiyal_poster", {"arasiyal_poster": 1.0}),
            "pdoggspeaks": ("news_clean", "behindwoods_quote", {"news_clean": 0.5, "behindwoods_quote": 0.5}),
        }
        for name, (s12, s19, weights) in expected.items():
            ch = app.channels[name]
            self.assertEqual(ch.min_duration, 30)
            self.assertEqual(ch.max_duration, 60)
            self.assertEqual(styles.resolve_style(ch, app, slot=slot_1200), s12)
            self.assertEqual(styles.resolve_style(ch, app, slot=slot_1900), s19)
            st = ch.get("styles")
            self.assertTrue(st["enabled"])
            self.assertEqual(st["weights"], weights)
            self.assertEqual(set(st["slot_rotation"].values()), {s12, s19})
            # override still wins
            self.assertEqual(styles.resolve_style(ch, app, slot=slot_1200, override="behindwoods_quote"), "behindwoods_quote")


class AnalyseRuleTests(unittest.TestCase):
    def raw(self, i: int, j: int, **over) -> dict:
        start, end, quote = span_for_sentences(REAL_TR, i, j)
        m = {
            "start": start,
            "end": end,
            "quote": quote,
            "hook": GOOD_SPOKEN,
            "on_screen_hook": "Six bowlers. Zero depth?",
            "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2},
        }
        m.update(over)
        return m

    def test_duration_limits_30_to_60(self):
        short = self.raw(12, 14)   # ~18 s
        long = self.raw(12, 32)    # ~68 s
        ok = self.raw(12, 17)      # ~32 s
        rejected: list[dict] = []
        out = analyse.normalise_moments([short, long, ok], REAL_TR, max_duration=60.0, min_duration=30.0, rejected=rejected)
        self.assertEqual([m["quote"] for m in out], [ok["quote"]])
        self.assertGreaterEqual(out[0]["duration"], 30.0)
        self.assertLessEqual(out[0]["duration"], 60.0)
        reasons = " | ".join(r["reason"] for r in rejected)
        self.assertIn("too short", reasons)
        self.assertIn("too long", reasons)
        self.assertEqual(len(rejected), 2)

    def test_quote_must_be_exact_and_match_timecodes_and_boundaries(self):
        good = self.raw(12, 17)
        rejected: list[dict] = []
        # 1) quote not verbatim (case changed)
        altered = dict(good, quote=good["quote"].replace("There has to be", "there has to be"))
        # 2) quote starts mid-sentence (second word of sentence 12)
        sents = REAL_TR.sentences()
        i0 = sents[12].first_word + 1
        j0 = sents[13].last_word
        mid_quote = " ".join(w.text for w in REAL_TR.words[i0 : j0 + 1])
        mid = dict(
            good,
            start=round(REAL_TR.words[i0].start - 0.12, 3),
            end=round(REAL_TR.words[j0].end + 0.25, 3),
            quote=mid_quote,
        )
        # 3) exact quote but declared start does not match the quote word timecode
        bad_time = dict(good, start=round(good["start"] + 5.0, 3))
        # 4) quote is a made-up substring not in the transcript
        invented = dict(good, quote="India definitely picked seven bowlers and dropped the keeper.")
        # 5) end mismatched
        bad_end = dict(good, end=round(good["end"] - 4.0, 3))
        # 6) quote ends mid-sentence (up to the second-to-last word of sentence 13)
        j1 = sents[13].last_word - 1
        mid_end_quote = " ".join(w.text for w in REAL_TR.words[sents[12].first_word : j1 + 1])
        mid_end = dict(
            good,
            start=round(REAL_TR.words[sents[12].first_word].start - 0.12, 3),
            end=round(REAL_TR.words[j1].end + 0.25, 3),
            quote=mid_end_quote,
        )
        out = analyse.normalise_moments(
            [altered, mid, bad_time, invented, bad_end, mid_end, good], REAL_TR, rejected=rejected
        )
        self.assertEqual([m["quote"] for m in out], [good["quote"]], [r["reason"] for r in rejected])
        reasons = " | ".join(r["reason"] for r in rejected)
        self.assertIn("exact substring", reasons)
        self.assertIn("starts mid-sentence", reasons)
        self.assertIn("does not match quote word timecode", reasons)
        self.assertIn("ends mid-sentence", reasons)
        self.assertEqual(len(rejected), 6)
        self.assertEqual(out[0]["quote_start"], float(REAL_TR.words[sents[12].first_word].start))
        self.assertEqual(out[0]["sentence_start"], round(sents[12].start, 3))
        self.assertEqual(out[0]["sentence_end"], round(sents[17].end, 3))

    def test_moment_prompt_has_full_transcript_context_and_glossary(self):
        tmp = self.tmp_dir()
        app = load_config(make_project(tmp))
        ch = app.channels["savukku"]
        msgs = analyse.build_moment_messages(
            REAL_TR, {"title": "INDIA SQUARE THE SERIES", "description": "Review."}, ch, 12,
            max_duration=60, min_duration=30,
        )
        system, user = msgs[0]["content"], msgs[1]["content"]
        self.assertIn("30", system)
        self.assertIn("60", system)
        self.assertIn("full timestamped transcript", system.lower())
        self.assertIn("exact", system.lower())
        self.assertIn("sentence", system.lower())
        self.assertIn("NAME GLOSSARY", system)
        self.assertIn(TAMIL_AMALRAJ, system)
        self.assertIn("Amalraj", system)
        self.assertIn(TAMIL_WRONG, system)
        self.assertIn("FULL TRANSCRIPT", user)
        self.assertIn("That is what I said.", user)  # the whole transcript, not one window
        self.assertIn("[00:", user)
        self.assertIn("[02:0", user)  # late timestamps present too
        # hook prompt carries the full-transcript +/-60 s context and the glossary
        moment = analyse.normalise_moments([self.raw(12, 17)], REAL_TR)[0]
        hm = analyse.build_hook_messages(moment, REAL_TR, ch, {"title": "INDIA SQUARE THE SERIES"}, style_name="news_clean")
        h_sys, h_user = hm[0]["content"], hm[1]["content"]
        self.assertIn("NAME GLOSSARY", h_sys)
        self.assertIn(TAMIL_AMALRAJ, h_sys)
        self.assertIn("TRANSCRIPT CONTEXT (+/- 60 s", h_user)
        self.assertIn("*", h_user)
        self.assertIn("at most 24 characters", h_sys.lower())
        # hook prompt spells out the exact strict-hook rules and carries gate feedback on retry
        self.assertIn("MAX 9 WORDS", h_sys)
        self.assertIn("SCRIPT RULE", h_sys)
        hm2 = analyse.build_hook_messages(
            moment, REAL_TR, ch, {"title": "INDIA SQUARE THE SERIES"}, style_name="news_clean",
            feedback="- hook gate: needs WORKABLE >= 55; weakest link is BREVITY",
        )
        self.assertIn("VALIDATOR FEEDBACK", hm2[1]["content"])
        self.assertIn("needs WORKABLE >= 55", hm2[1]["content"])
        self.assertIn("MAX 9 WORDS", hm2[1]["content"])

    def test_moment_prompt_prints_sentence_seconds_and_retries_once_with_reasons(self):
        tmp = self.tmp_dir()
        app = load_config(make_project(tmp))
        ch = app.channels["savukku"]
        msgs = analyse.build_moment_messages(
            REAL_TR, {"title": "INDIA SQUARE THE SERIES", "description": "Review."}, ch, 12,
            max_duration=60, min_duration=30,
            feedback="- candidate 1-2s rejected: quote is not an exact substring of the transcript",
        )
        user = msgs[1]["content"]
        self.assertRegex(user, r"\(\d+\.\d{2}-\d+\.\d{2}s\)")  # exact sentence start-end seconds
        self.assertIn("VALIDATOR FEEDBACK", user)
        self.assertIn("quote is not an exact substring", user)
        self.assertIn("exactly", msgs[0]["content"].lower())
        self.assertIn("uppercase", msgs[0]["content"].lower())
        self.assertIn("overlap", msgs[0]["content"].lower())
        self.assertIn("empty \"moments\" list", msgs[0]["content"])
        frag_fb = analyse.build_moment_feedback(
            [{"start": 5.06, "end": 59.74, "reason": "quote starts with a context-dependent fragment (not a topic boundary)",
              "quote": "what is the backup for fast bowlers?"}]
        )
        self.assertIn("lowercase", frag_fb)
        self.assertIn("uppercase", frag_fb)
        self.assertIn("returned no moments", frag_fb)
        # first reply invalid -> reasons echoed once -> second reply valid
        good = self.raw(12, 17)
        bad = dict(self.raw(12, 14), quote="paraphrased quote from the clip")
        calls: list[str] = []

        def handler(messages):
            calls.append(messages[-1]["content"])
            return {"moments": [bad]} if len(calls) == 1 else {"moments": [good]}

        rej: list[dict] = []
        got = analyse.find_moments(FakeLLM(handler=handler), REAL_TR, {"title": "t"}, ch, rejected=rej)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("VALIDATOR FEEDBACK", calls[0])
        self.assertIn("VALIDATOR FEEDBACK", calls[1])
        self.assertIn("exact substring", calls[1])
        self.assertIn("too short", calls[1])
        self.assertEqual(len(rej), 1)
        self.assertEqual(got[0]["quote"], good["quote"])
        # never more than one retry, even when both replies are invalid
        calls2: list[str] = []

        def always_bad(messages):
            calls2.append(messages[-1]["content"])
            return {"moments": [bad]}

        got2 = analyse.find_moments(FakeLLM(handler=always_bad), REAL_TR, {"title": "t"}, ch)
        self.assertEqual(len(calls2), 2)
        self.assertEqual(got2, [])
        # an empty first reply gets the explicit no-moments instruction, then a valid reply is accepted
        calls3: list[str] = []

        def empty_then_good(messages):
            calls3.append(messages[-1]["content"])
            return {"moments": []} if len(calls3) == 1 else {"moments": [good]}

        got3 = analyse.find_moments(FakeLLM(handler=empty_then_good), REAL_TR, {"title": "t"}, ch)
        self.assertEqual(len(calls3), 2)
        self.assertIn("returned no moments", calls3[1])
        self.assertEqual(got3[0]["quote"], good["quote"])

    def tmp_dir(self) -> Path:
        if not hasattr(self, "_tmp"):
            import tempfile

            self._td = tempfile.TemporaryDirectory(prefix="shorts_analyse_")
            self._tmp = Path(self._td.name)
            self.addCleanup(self._td.cleanup)
        return self._tmp


class AccuracyPipelineTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(
            self.tmp / "proj",
            channels={"beta.yaml": minimal_channel_yaml("beta", MAIN_CHANNEL_ID, language="ta", max_clips_per_run=1)},
        )
        terms_dir = root / "channels" / "terms"
        terms_dir.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / "channels" / "terms" / "savukku.yaml", terms_dir / "beta.yaml")
        self.root = root
        self.app = load_config(root)
        self.ch = self.app.channels["beta"]
        self.db = DB(self.app.db_path)
        self.db.set_kv("bootstrapped:beta", "1")
        self.now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
        self.entries = [{"video_id": "vidACC000001", "title": "New video", "published_at": "2026-12-16T10:00:00+00:00"}]
        self.render_calls: list[dict] = []
        self.tts_calls: list[str] = []
        self.yt_created: list[str] = []
        self.alert_calls: list[tuple] = []
        self.source_video = self.tmp / "source.mp4"
        self.source_video.write_bytes(b"0" * 2048)

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def fake_info(self, url, cache_dir=None, **_kw):
        return {
            "video_id": pipeline_mod.extract_video_id(url),
            "title": "INDIA SQUARE THE SERIES | 2nd ODI Review | Pdoggspeaks",
            "description": "Review of the second ODI between India and Sri Lanka.",
            "channel_id": MAIN_CHANNEL_ID,
            "tags": ["cricket", "IND vs SL", "Pdoggspeaks", "ODI review", "Team India"],
            "webpage_url": url,
            "duration": 1777,
        }

    def fake_transcript(self, url, langs, prefer, cache_dir, info=None, channel_id=None):
        return REAL_TR

    def fake_clip(self, url, start, end, out_path, cache_dir, max_height=1080):
        return self.source_video, 0.0

    def fake_tts(self, text, out_path, voice, rate, pitch):
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"mp3" * 400)
        self.tts_calls.append(text)
        return p

    def fake_render(self, **kw):
        out = Path(kw["output_path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x" * 2048)
        self.render_calls.append(kw)
        fmt = kw["format_name"]
        intro = 4.0 if (fmt == "commentary_intro" and kw.get("intro_voice_path")) else 0.0
        return {
            "path": str(out), "duration": float(kw["duration"]) + intro, "clip_duration": kw["duration"],
            "intro_duration": intro, "format": fmt, "shots": [], "qc": {"passed": True},
        }

    def fake_qc(self, path, **kw):
        return {"passed": True, "rows": [], "media": {"width": 1080, "height": 1920, "duration": 32.4}}

    def no_yt(self, ch):
        self.yt_created.append(ch.name)
        raise AssertionError("YouTube client must not be created when the upload is blocked")

    def make_pipe(self, llm=None, render_fn=None, **over):
        kwargs = dict(
            llm=llm or default_pipeline_llm(),
            tts_fn=self.fake_tts,
            fetch_info_fn=self.fake_info,
            transcript_fn=self.fake_transcript,
            download_audio_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no whisper")),
            fetch_clip_fn=self.fake_clip,
            render_fn=render_fn or self.fake_render,
            qc_fn=self.fake_qc,
            yt_client_factory=self.no_yt,
            rss_fn=lambda cid: list(self.entries),
            alert_fn=lambda s, t: (self.alert_calls.append((s, t)), True)[1],
        )
        kwargs.update(over)
        return Pipeline(self.app, self.db, **kwargs)

    def test_dry_run_shows_style_span_length_and_corrected_text(self):
        llm = default_pipeline_llm()
        with self.assertLogs("shorts_auto.pipeline", level="INFO") as cm:
            res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["warnings"], [])
        self.assertEqual(res["shorts_made"], 1)
        self.assertEqual(res["shorts_uploaded"], 0)
        self.assertEqual(self.yt_created, [])
        clip = res["clips"][0]
        self.assertEqual(clip["style"], "news_clean")
        self.assertAlmostEqual(clip["start"], 43.66, places=2)
        self.assertAlmostEqual(clip["end"], 76.05, places=2)
        self.assertGreaterEqual(clip["length_sec"], 30.0)
        self.assertLessEqual(clip["length_sec"], 60.0)
        self.assertIn("batsman at number eight", clip["quote"])
        self.assertIn(clip["quote"], " ".join(REAL_TR.text.split()))
        self.assertTrue(clip["hook_ok"])
        self.assertGreaterEqual(clip["hook_verdict"], 55)
        corrected = clip["corrected_text"]
        self.assertEqual(corrected["spoken_hook"], GOOD_SPOKEN)
        self.assertEqual(corrected["on_screen_hook"], "Six bowlers. Zero depth?")
        self.assertTrue(corrected["title"])
        self.assertIn("▶ Watch the full video:", corrected["description"])
        # dry-run log line carries style, span, length and every corrected field
        log = "\n".join(cm.output)
        self.assertIn("[dry-run]", log)
        self.assertIn("[news_clean]", log)
        self.assertIn("clip 43.66-76.05s", log)
        self.assertIn("(32.39s)", log)
        for key in ("spoken_hook", "on_screen_hook", "commentary", "title", "description"):
            self.assertIn(f"corrected {key}:", log)
        # sidecar mirrors the corrected text, span and length
        sidecar = Path(clip["file"]).with_suffix(".json")
        side = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(side["style"], "news_clean")
        self.assertEqual(side["clip"]["start_sec"], clip["start"])
        self.assertEqual(side["clip"]["end_sec"], clip["end"])
        self.assertEqual(side["clip"]["length_sec"], clip["length_sec"])
        self.assertEqual(side["clip"]["quote"], clip["quote"])
        self.assertEqual(side["corrected_text"], corrected)
        self.assertEqual(side["warnings"], [])
        self.assertTrue(side["qc_passed"])
        self.assertTrue(side["hook_score"]["spoken_ok"])
        self.assertIn("title_gate", side)
        self.assertEqual(side["metadata_issues"], [])
        # proofread LLM was invoked with the glossary
        self.assertTrue(any("FIELDS TO PROOFREAD (JSON):" in m[-1]["content"] for m in llm.calls))
        proof_call = next(m for m in llm.calls if "FIELDS TO PROOFREAD (JSON):" in m[-1]["content"])
        self.assertIn(TAMIL_AMALRAJ, proof_call[0]["content"])
        # dry run publishes nothing: only a dry_run bookkeeping row
        rows = self.db.uploads_with_clips("beta")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "dry_run")
        self.assertIsNone(rows[0]["youtube_video_id"])

    def test_short_moment_rejected_before_any_work(self):
        start, end, quote = span_for_sentences(REAL_TR, 12, 14)  # ~18 s
        moment = {
            "start": start, "end": end, "quote": quote,
            "hook": GOOD_SPOKEN, "on_screen_hook": "Six bowlers. Zero depth?",
            "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2},
        }
        res = self.make_pipe(llm=llm_with_moments([moment])).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "no_clips")
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["shorts_made"], 0)
        self.assertTrue(res["warnings"], res)
        why = " ".join(res["warnings"])
        self.assertIn("no eligible 30-60s clip", why)
        self.assertIn("too short", why)
        self.assertIn("upload skipped with warning", why)
        self.assertEqual(self.db.uploads_with_clips("beta"), [])
        self.assertEqual(self.render_calls, [])
        self.assertEqual(self.tts_calls, [])
        self.assertEqual(self.yt_created, [])
        # dashboard run row carries the warning text
        run = self.db.recent_runs(1)[0]
        self.assertIn("no eligible 30-60s clip", run.get("error") or "")
        self.assertIn("too short", run.get("error") or "")

    def test_over_long_moment_rejected_before_any_work(self):
        start, end, quote = span_for_sentences(REAL_TR, 12, 32)  # ~68 s
        moment = {
            "start": start, "end": end, "quote": quote,
            "hook": GOOD_SPOKEN, "on_screen_hook": "Six bowlers. Zero depth?",
            "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2},
        }
        res = self.make_pipe(llm=llm_with_moments([moment])).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "no_clips")
        self.assertIn("too long", " ".join(res["warnings"]))
        self.assertEqual(self.db.uploads_with_clips("beta"), [])
        self.assertEqual(self.render_calls, [])

    def test_delivered_duration_outside_30_60_blocks_upload(self):
        def short_render(**kw):
            info = self.fake_render(**kw)
            info["duration"] = 20.0
            return info

        res = self.make_pipe(render_fn=short_render).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "no_clips")
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["shorts_made"], 0)
        why = " ".join(res["warnings"])
        self.assertIn("rendered Short is 20.00s", why)
        self.assertIn("outside 30-60s", why)
        self.assertIn("upload skipped with warning", why)
        self.assertEqual(self.db.uploads_with_clips("beta"), [])
        self.assertEqual(self.yt_created, [])

    def test_misheard_names_autocorrected_by_proofread_before_metadata(self):
        llm = make_llm(
            spoken_hooks=["Ambalaraj picked six bowlers and zero depth. Why will you never learn before it costs you?"],
            commentary=f"{TAMIL_WRONG} said India picked six bowlers and left the batting depth too thin.",
            summary="Ambalaraj picked six bowlers and left the batting depth too thin.",
        )
        res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["warnings"], [])
        clip = res["clips"][0]
        corrected = clip["corrected_text"]
        self.assertIn("Amalraj picked six bowlers", corrected["spoken_hook"])
        self.assertNotIn("Ambalaraj", corrected["spoken_hook"])
        self.assertIn(TAMIL_AMALRAJ, corrected["commentary"])
        self.assertNotIn(TAMIL_WRONG, corrected["commentary"])
        self.assertIn("Amalraj picked six bowlers", corrected["description"])
        self.assertNotIn("Ambalaraj", corrected["description"])
        fields = {c["field"] for c in clip["proofread_changes"]}
        self.assertTrue({"spoken_hook", "commentary", "summary"} <= fields, clip["proofread_changes"])
        self.assertTrue(clip["hook_ok"])
        # TTS / voice and DB upload carry the corrected text
        self.assertTrue(self.tts_calls)
        self.assertIn("Amalraj picked six bowlers", self.tts_calls[0])
        rows = self.db.uploads_with_clips("beta")
        self.assertEqual(len(rows), 1)
        meta = json.loads(rows[0]["meta_json"])
        # every upload field carries the canonical name; only the proofread audit trail shows the old form
        upload_text = meta["title"] + "\n" + meta["description"] + "\n" + json.dumps(meta["hook_pack"], ensure_ascii=False)
        self.assertNotIn("Ambalaraj", upload_text)
        self.assertNotIn(TAMIL_WRONG, upload_text)
        self.assertIn("Amalraj", upload_text)
        self.assertIn("Amalraj", meta["description"])
        self.assertIn(TAMIL_AMALRAJ, meta["hook_pack"]["commentary"])
        self.assertEqual(meta["title"], clip["title"])
        side = json.loads(Path(clip["file"]).with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(side["corrected_text"], corrected)
        self.assertEqual(side["metadata_issues"], [])

    def test_unresolved_wrong_name_regenerates_once_then_blocks_upload(self):
        hook_calls: list[int] = []
        bad_hook = "You picked six bowlers and zero depth, Amalraaj. Why will you never learn before it costs you?"
        llm = make_llm(
            spoken_hooks=[bad_hook],
            summary="Amalraaj picked six bowlers and left the batting depth too thin.",
            hook_calls=hook_calls,
        )
        res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res["outcome"], "no_clips")
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["shorts_made"], 0)
        self.assertEqual(len(hook_calls), 2)  # generated, rejected by the gate, regenerated once, still rejected
        hook_msgs = [c[-1]["content"] for c in llm.calls if "spoken_hooks" in c[0]["content"]]
        self.assertEqual(len(hook_msgs), 2)
        self.assertNotIn("VALIDATOR FEEDBACK", hook_msgs[0])
        self.assertIn("VALIDATOR FEEDBACK", hook_msgs[1])
        self.assertIn("MAX 9 WORDS", hook_msgs[1])
        why = " ".join(res["warnings"] + [str(c.get("warning") or "") for c in res["clips"]])
        self.assertIn("blocked after regenerate", why)
        self.assertIn("Amalraaj", why)
        self.assertIn("Amalraj", why)
        self.assertEqual(self.db.uploads_with_clips("beta"), [])
        self.assertEqual(self.yt_created, [])
        self.assertEqual(self.render_calls, [])
        self.assertEqual(self.alert_calls, [])
        self.assertTrue(all(c.get("status") == "blocked" for c in res["clips"]), res["clips"])

    def test_weak_spoken_hook_regenerates_once_then_blocks_upload(self):
        hook_calls: list[int] = []
        llm = make_llm(spoken_hooks=["Stuff happened in the match."], hook_calls=hook_calls)
        res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res["outcome"], "no_clips")
        self.assertEqual(res["errors"], [])
        self.assertEqual(len(hook_calls), 2)
        hook_msgs = [c[-1]["content"] for c in llm.calls if "spoken_hooks" in c[0]["content"]]
        self.assertIn("VALIDATOR FEEDBACK", hook_msgs[1])
        self.assertIn("needs WORKABLE >= 55", hook_msgs[1])
        why = " ".join(res["warnings"] + [str(c.get("warning") or "") for c in res["clips"]])
        self.assertIn("blocked after regenerate", why)
        self.assertIn("hook gate", why)
        self.assertIn("needs WORKABLE >= 55", why)
        self.assertEqual(self.db.uploads_with_clips("beta"), [])
        self.assertEqual(self.yt_created, [])
        self.assertEqual(self.render_calls, [])

    def test_proofread_word_swap_is_reverted_before_gate_and_upload(self):
        base = default_pipeline_llm()
        original = "நீங்கள் கோப்புகளை இழக்காமல் தவறுகளை தவிர்த்துக்கொள்ள வேண்டும்."
        seen_proof_keys: list[str] = []

        def handler(messages):
            system = messages[0]["content"]
            user = messages[-1]["content"]
            if "FIELDS TO PROOFREAD (JSON):" in user:
                fields = json.loads(user.split("FIELDS TO PROOFREAD (JSON):", 1)[1].strip())
                out_fields: dict[str, str] = {}
                changes = []
                for k, v in fields.items():
                    if isinstance(v, str) and "தவறுகளை" in v:
                        seen_proof_keys.append(k)
                        nv = v.replace("தவறுகளை", "வழக்குகளை")
                        out_fields[k] = nv
                        changes.append({"field": k, "from": v, "to": nv, "reason": "context fit"})
                    else:
                        out_fields[k] = v
                return {"fields": out_fields, "changes": changes}
            out = base.handler(messages)
            if "spoken_hooks" in system:
                out = dict(out, commentary=original)
            return out

        llm = FakeLLM(handler=handler)
        with self.assertLogs("shorts_auto.pipeline", level="WARNING") as cm:
            res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["errors"], [])
        self.assertTrue(seen_proof_keys)
        clip = res["clips"][0]
        self.assertIn("தவறுகளை", clip["corrected_text"]["commentary"])
        self.assertNotIn("வழக்குகளை", clip["corrected_text"]["commentary"])
        self.assertEqual(clip["proofread_changes"], [])
        self.assertTrue(any("Proofread guard rejected edit" in line for line in cm.output), cm.output)

    def test_crosspost_caption_is_checked_against_glossary(self):
        from shorts_auto import crosspost
        from shorts_auto.config import AttrDict

        ch = AttrDict({
            "name": "beta",
            "language": "ta",
            "terms": {"names": [{
                "tamil": TAMIL_AMALRAJ, "english": "Amalraj",
                "misheard": [TAMIL_WRONG, "Ambalaraj"],
            }]},
            "crosspost": {"caption_suffix": "#shorts"},
        })
        clip_path = self.tmp / "crosspost_clip.mp4"
        clip_path.write_bytes(b"mp4" * 100)
        bad_id = self.db.add_clip(
            channel="beta", video_id="vidX", start_sec=0, end_sec=32, duration_sec=32,
            quote="q", hook_text="h", format="hook_card", dedupe_hash="cross-bad",
            file_path=str(clip_path), status="scheduled",
            meta_json=json.dumps({"description": f"{TAMIL_WRONG} picked six bowlers.\n"}),
        )
        with self.assertRaises(crosspost.MetaError) as ctx:
            crosspost._process_one(
                self.db, ch, {"clip_id": bad_id, "platform": "facebook"},
                session=object(), media_server=None, media_server_factory=lambda p: None,
            )
        self.assertIn("glossary/spelling", str(ctx.exception))
        self.assertIn("wrong name", str(ctx.exception))
        # canonical name + Unicode passes the caption gate and reaches the FB publisher
        good_path = self.tmp / "crosspost_good.mp4"
        good_path.write_bytes(b"mp4" * 100)
        good_id = self.db.add_clip(
            channel="beta", video_id="vidX", start_sec=0, end_sec=32, duration_sec=32,
            quote="q", hook_text="h", format="hook_card", dedupe_hash="cross-good",
            file_path=str(good_path), status="scheduled",
            meta_json=json.dumps({"description": f"{TAMIL_AMALRAJ} (Amalraj) picked six bowlers.\n"}),
        )
        env = {crosspost._secret_name(ch, "facebook", "page_id_secret", "META_PAGE_ID"): "p1",
               crosspost._secret_name(ch, "facebook", "token_secret", "META_PAGE_ACCESS_TOKEN"): "tok"}
        with mock.patch.dict("os.environ", env), \
                mock.patch.object(crosspost, "publish_facebook_reel", return_value="fb999") as fb:
            _, remote, err = crosspost._process_one(
                self.db, ch, {"clip_id": good_id, "platform": "facebook"},
                session=object(), media_server=None, media_server_factory=lambda p: None,
            )
        self.assertEqual((remote, err), ("fb999", None))
        self.assertIn("Amalraj", fb.call_args.kwargs["description"])
        self.assertTrue(fb.call_args.kwargs["description"].endswith("#shorts"))

    def test_oversized_on_screen_hook_is_flagged_for_style_but_not_blocked(self):
        # no fitting alternate on-screen hook: the style-size overflow must be flagged, not silently ignored
        llm = make_llm(on_screen_hooks=["Six bowlers. Zero depth?"])
        res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=True, now=self.now, style="behindwoods_quote")
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["shorts_made"], 1)
        clip = res["clips"][0]
        self.assertEqual(clip["style"], "behindwoods_quote")
        self.assertTrue(clip["warnings"], res)
        self.assertTrue(any("caption size" in w and "behindwoods_quote" in w for w in res["warnings"]), res["warnings"])
        self.assertEqual(clip["warnings"], res["warnings"])
        side = json.loads(Path(clip["file"]).with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(side["warnings"], res["warnings"])
        self.assertTrue(any("on-screen hook" in i for i in side["metadata_issues"]), side["metadata_issues"])
        self.assertEqual(len(self.db.uploads_with_clips("beta")), 1)


if __name__ == "__main__":
    unittest.main()
