"""Tests for hook scoring, title/tag linting, clip scoring, format mix, ASS and TTS helpers."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from tests.helpers import TempDirMixin, make_project, minimal_channel_yaml

from shorts_auto import ass, formats, hookscore, scoring, tts
from shorts_auto.config import AttrDict, load_config
from shorts_auto.db import DB
from shorts_auto.transcript import Word

UTC = timezone.utc


class HookscoreTests(unittest.TestCase):
    def test_21_formulas_loaded(self):
        self.assertEqual(len(hookscore.formulas()), 21)
        self.assertIn("The Question", hookscore.formula_names())

    def test_score_is_bounded_and_reports_parts(self):
        res = hookscore.score("Why do you keep losing money on the same mistake?")
        self.assertEqual(set(res["properties"]), {"SPECIFICITY", "ADDRESS", "STAKES", "CURIOSITY", "BREVITY"})
        self.assertTrue(all(0 <= v <= 100 for v in res["properties"].values()))
        self.assertEqual(res["verdict"], round(0.6 * (sum(res["properties"].values()) / 5) + 0.4 * min(res["properties"].values())))
        self.assertIn(res["band"], ("STRONG", "WORKABLE", "WEAK"))
        self.assertIn(res["weakest"], res["properties"])
        self.assertTrue(res["fix"])

    def test_specificity_rewards_numbers_and_concrete_bands_brevity(self):
        self.assertGreater(hookscore.specificity("India lost 3 wickets in 12 balls"), hookscore.specificity("It was really amazing basically"))
        self.assertEqual(hookscore.brevity(" ".join(["word"] * 12)), 100)
        self.assertLess(hookscore.brevity(" ".join(["word"] * 30)), 100)
        self.assertLess(hookscore.brevity("too short"), 100)

    def test_address_stakes_curiosity_detectors(self):
        self.assertGreater(hookscore.address("You will lose this"), hookscore.address("India will lose this"))
        self.assertGreater(hookscore.stakes("You will lose everything before the deadline"), hookscore.stakes("India plays tomorrow"))
        self.assertGreater(hookscore.curiosity("Why did nobody notice?"), hookscore.curiosity("India plays tomorrow") + 20)
        # a self-resolving sentence loses curiosity points vs the same open question
        self.assertLess(hookscore.curiosity("Why? Because it rained"), hookscore.curiosity("Why did it rain?"))

    def test_tamil_keywords_are_scored(self):
        res = hookscore.score("ஏன் நீங்கள் இந்த தவறை செய்கிறீர்கள்? 3 விக்கெட் இழந்தீர்கள்")
        self.assertGreater(res["properties"]["CURIOSITY"], 30)
        self.assertGreater(res["properties"]["STAKES"], 30)
        self.assertGreater(res["properties"]["SPECIFICITY"], 40)

    def test_rank_orders_desc_and_best_hook(self):
        ranked = hookscore.rank(["India plays tomorrow.", "Why do you keep losing 3 wickets in 12 balls before the deadline?"])
        self.assertGreaterEqual(ranked[0]["verdict"], ranked[1]["verdict"])
        self.assertEqual(hookscore.best_hook(["short", "Why do you keep losing 3 wickets in 12 balls before the deadline?"])["hook"],
                         "Why do you keep losing 3 wickets in 12 balls before the deadline?")
        self.assertIsNone(hookscore.best_hook(["", "  "]))

    def test_classify_matches_formula(self):
        name, hits = hookscore.classify("Why do you keep losing money?")
        self.assertGreaterEqual(hits, 1)
        self.assertNotEqual(name, "Unclassified")


class ScoringTests(unittest.TestCase):
    def test_title_lint_flags(self):
        bad = scoring.title_lint("This is an AMAZING HUGE MASSIVE CRAZY ultimate secret that makes no sense at all and is way too long for YouTube", "IND vs SL")
        kinds = {k for k, _ in bad["issues"]}
        self.assertIn("length", kinds)
        self.assertIn("shouting", kinds)
        self.assertIn("vague", kinds)
        self.assertIn("phrase-missing", kinds)
        self.assertLess(bad["score"], 60)

        good = scoring.title_lint("IND vs SL review: 6 bowlers, no depth", "IND vs SL")
        good_kinds = {k for k, _ in good["issues"]}
        self.assertNotIn("length", good_kinds)
        self.assertNotIn("phrase-missing", good_kinds)
        self.assertTrue(any("search phrase present" in g for g in good["good"]))
        self.assertTrue(any("figure" in g for g in good["good"]))

    def test_title_lint_mobile_and_brackets(self):
        r = scoring.title_lint("A" * 45 + " <b>", None)
        kinds = {k for k, _ in r["issues"]}
        self.assertIn("mobile", kinds)
        self.assertIn("chars", kinds)

    def test_choose_best_title_prefers_higher_score_then_shorter(self):
        title, reports = scoring.choose_best_title(
            ["IND vs SL review: 6 bowlers and no depth", "IND vs SL 2nd ODI review: six bowlers, zero depth | big mistake", "IND vs SL review: 6 bowlers, no depth"],
            "IND vs SL",
        )
        self.assertIn("IND vs SL", title)
        self.assertEqual(len(reports), 3)
        self.assertEqual(reports[0]["score"], max(r["score"] for r in reports))
        self.assertEqual(scoring.choose_best_title([], "x"), ("", []))

    def test_tags_char_count(self):
        self.assertEqual(scoring.tags_char_count([]), 0)
        self.assertEqual(scoring.tags_char_count(["a", "b"]), 3)
        # "a b" quoted = 3+2=5, "c"=1, one comma = 1 -> 7
        self.assertEqual(scoring.tags_char_count(["a b", "c"]), 7)

    def test_score_moment_rubric(self):
        r = scoring.score_moment({"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2}, hook_verdict=70, conflict=True)
        self.assertEqual(r["rubric_total"], 15)
        self.assertTrue(r["hook_ok"])
        self.assertAlmostEqual(r["total"], round(15 + 0.5 * 0.7 * 6 + 0.75, 2))
        r2 = scoring.score_moment({"hook": 1, "emotion": 9, "curiosity": -2}, hook_verdict=10)
        self.assertFalse(r2["hook_ok"])
        self.assertEqual(r2["scores"], {"hook": 1, "emotion": 3, "curiosity": 0, "story": 0, "value": 0, "relatable": 0})

    def test_numbers_grounded(self):
        src = "India squared the series with 2 games left"
        self.assertTrue(scoring.numbers_grounded("India squared the series", src))
        self.assertTrue(scoring.numbers_grounded("With 2 games left", src))
        self.assertFalse(scoring.numbers_grounded("99 percent of fans missed this", src))
        self.assertTrue(scoring.has_number("6 bowlers"))
        self.assertFalse(scoring.has_number("six bowlers"))

    def test_near_duplicate_and_hash(self):
        base = ["India picked six bowlers and lost their batting depth in the second ODI"]
        self.assertTrue(scoring.is_near_duplicate("India picked six bowlers and lost their batting depth", base))
        self.assertFalse(scoring.is_near_duplicate("Washington Sundar batted at the top of the order", base))
        self.assertFalse(scoring.is_near_duplicate("", base))
        self.assertEqual(scoring.quote_dedupe_hash("Hello, world!"), scoring.quote_dedupe_hash("hello world"))

    def test_title_fallback(self):
        t = scoring.title_fallback("one two three four five six seven eight nine ten eleven twelve", 25)
        self.assertLessEqual(len(t), 25)
        self.assertFalse(t.endswith(" "))


class FormatTests(TempDirMixin, unittest.TestCase):
    def test_eligible_formats_filters(self):
        enabled = ["hook_card", "stat_card", "question_hook", "commentary_intro", "bogus"]
        self.assertEqual(formats.eligible_formats(enabled, tts_available=True, has_stat=True, has_question=True), enabled[:4])
        self.assertEqual(formats.eligible_formats(enabled, tts_available=False, has_stat=False, has_question=False), [])
        self.assertEqual(formats.eligible_formats(enabled, tts_available=False, has_stat=True, has_question=False), ["stat_card"])
        self.assertEqual(formats.eligible_formats(enabled, tts_available=True, has_stat=False, has_question=True), ["hook_card", "question_hook", "commentary_intro"])

    def test_choose_format_balances_and_avoids_back_to_back(self):
        eligible = ["hook_card", "stat_card", "question_hook"]
        # nothing used -> first in rotation
        self.assertEqual(formats.choose_format([], eligible), "hook_card")
        # after hook_card, avoid repeating it
        self.assertNotEqual(formats.choose_format(["hook_card"], eligible), "hook_card")
        # least-used wins
        recent = ["hook_card", "stat_card", "hook_card", "stat_card"]
        self.assertEqual(formats.choose_format(recent, eligible), "question_hook")
        # four formats, one never used -> the least used wins
        recent = ["hook_card", "question_hook", "hook_card", "stat_card", "question_hook", "hook_card", "stat_card"]
        self.assertEqual(formats.choose_format(recent, eligible + ["commentary_intro"]), "commentary_intro")
        with self.assertRaises(ValueError):
            formats.choose_format([], [])

    def test_pick_format_uses_weekly_db_window(self):
        root = make_project(self.tmp, channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        app = load_config(root)
        ch = app.channels["alpha"]
        db = DB(":memory:")
        try:
            now = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
            for i, fmt in enumerate(["hook_card", "stat_card", "question_hook"]):
                cid = db.add_clip(channel="alpha", video_id="v", start_sec=float(i), end_sec=float(i) + 15, duration_sec=15.0,
                                  quote=f"q{i}", format=fmt, dedupe_hash=f"h{i}", created_at="2026-12-16T10:00:00Z")
                db.add_upload(clip_id=cid, channel="alpha", video_id="v", title="t", publish_at="2026-12-16T20:00:00Z",
                              status="uploaded", quota_units=1600, uploaded_at="2026-12-16T10:00:00Z")
            fmt = formats.pick_format(db, ch, app, {"stat_line": "", "question_hook": "Why?"}, tts_available=False, now=now)
            self.assertEqual(fmt, "question_hook")  # hook_card/stat_card both used; TTS formats excluded
            fmt2 = formats.pick_format(db, ch, app, {"stat_line": "", "question_hook": "Why?"}, tts_available=True, now=now)
            self.assertEqual(fmt2, "commentary_intro")  # least used eligible
            # when nothing is eligible at all, falls back to hook_card
            self.assertEqual(formats.pick_format(db, ch, app, {}, tts_available=False, now=now), "hook_card")
        finally:
            db.close()


class AssTests(unittest.TestCase):
    def test_time_and_colour(self):
        self.assertEqual(ass.format_ass_time(0), "0:00:00.00")
        self.assertEqual(ass.format_ass_time(75.256), "0:01:15.26")
        self.assertEqual(ass.hex_to_ass("0xFFC107"), "&H0007C1FF")
        self.assertEqual(ass.hex_to_ass("#00E5FF", alpha=128), "&H80FFE500")
        self.assertEqual(ass.hex_to_ass(0xFF4D6D), "&H006D4DFF")
        self.assertEqual(ass.hex_to_ass("nonsense"), "&H0007C1FF")

    def test_wrap_for_ass(self):
        self.assertEqual(ass.wrap_for_ass("one two three", 9, 2), r"one two\Nthree")
        wrapped = ass.wrap_for_ass("a b c d e f g h i j k l", 3, 2)
        self.assertEqual(wrapped.count(r"\N"), 1)
        self.assertTrue(wrapped.endswith("…"))
        self.assertEqual(ass.wrap_for_ass(""), "")

    def test_chunk_words_splits_on_gaps_punctuation_and_limits(self):
        words = [Word(0.0, 0.4, "One"), Word(0.4, 0.8, "two."), Word(0.9, 1.2, "Three"),
                 Word(1.3, 1.6, "four"), Word(1.7, 2.0, "five"), Word(2.1, 2.4, "six"),
                 Word(3.4, 3.9, "After")]
        chunks = ass.chunk_words(words, max_words=4, max_chars=24)
        self.assertEqual([len(c) for c in chunks], [2, 4, 1])
        self.assertEqual(chunks[0][-1].text, "two.")
        self.assertEqual(chunks[-1][0].text, "After")

    def test_build_captions_ass(self):
        words = [Word(0.5, 0.9, "India"), Word(1.0, 1.4, "won"), Word(1.5, 2.0, "the"), Word(2.1, 2.6, "series.")]
        text = ass.build_captions_ass(words, language="en", accent="0xFFC107", margin_v=235, font_size=70)
        self.assertIn("PlayResX: 1080", text)
        self.assertIn("PlayResY: 1920", text)
        self.assertIn("Style: Caption,DejaVu Sans,70,&H0007C1FF", text)
        self.assertIn("Dialogue:", text)
        self.assertIn(r"{\kf", text)
        self.assertIn("fad(50,40)", text)
        # timing: starts at first word time, ends after the last
        self.assertIn("0:00:00.50,", text)
        dial = [ln for ln in text.splitlines() if ln.startswith("Dialogue:")]
        self.assertEqual(len(dial), 1)
        self.assertTrue(dial[0].startswith("Dialogue: 0,0:00:00.50,"))
        # italic tags in input text would break override blocks - covered by clean text contract; basic building is stable
        self.assertIn("India", text.split("Dialogue:")[-1])

    def test_caption_language_font(self):
        rc = AttrDict({"caption_font_latin": "DejaVu Sans", "caption_font_tamil": "Noto Sans Tamil"})
        self.assertEqual(ass.font_for("en", rc), "DejaVu Sans")
        self.assertEqual(ass.font_for("ta-IN", rc), "Noto Sans Tamil")
        self.assertEqual(ass.font_for("hi", rc), "Noto Sans Tamil")
        self.assertEqual(ass.font_for("en", None), "DejaVu Sans")

    def test_overlay_cards(self):
        overlay = {"on_screen_hook": "Series squared. Big problem?", "stat_line": "6 bowlers, no depth",
                   "question_hook": "When will you all learn?"}
        hook = ass.build_hook_overlay_ass("hook_card", overlay, "0xFFC107", "en", "blur_frame", 2.8)
        self.assertIn("Style: HookCard", hook)
        import re as _re

        hook_plain = _re.sub(r"\{[^}]*\}", "", hook.split("Dialogue:")[-1]).replace(r"\N", " ")
        self.assertIn("Series squared. Big problem?", hook_plain)
        self.assertIn("\\fad(120,220)", hook)
        stat = ass.build_hook_overlay_ass("stat_card", overlay, "0xFFC107", "en", "blur_frame", 3.0)
        self.assertIn("Style: StatCard", stat)
        self.assertIn("6 bowlers, no depth", stat.replace(r"\N", " "))
        q = ass.build_hook_overlay_ass("question_hook", overlay, "0x00E5FF", "en", "blur_frame", 2.8)
        self.assertIn("Style: QuestionCard", q)
        self.assertIn("When will you all learn?", q.replace(r"\N", " "))

    def test_intro_card(self):
        text = ass.build_intro_ass("India picked six bowlers. Here is why.", "FULL CLIP BELOW", "@test", "0xFFC107", 4.2, "en")
        self.assertIn("Style: IntroBrand", text)
        self.assertIn("@test", text)
        self.assertIn("FULL CLIP BELOW", text)
        self.assertNotIn("▶", text)
        self.assertIn("0:00:04.15,", text)


class TtsHelperTests(unittest.TestCase):
    def test_clean_text(self):
        self.assertEqual(tts.clean_text_for_tts("  Hello *world* #shorts https://x.y  "), "Hello world shorts")

    def test_voice_for_channel_override_and_defaults(self):
        app = AttrDict({"tts": {"voices": {"en": "en-IN-PrabhatNeural", "ta": "ta-IN-ValluvarNeural"}}})
        ch = AttrDict({"language": "ta", "tts": {"voices": {"ta": "ta-IN-CustomNeural"}}})
        self.assertEqual(tts.voice_for(ch, app), "ta-IN-CustomNeural")
        self.assertEqual(tts.voice_for({"language": "hi"}, app), "hi-IN-MadhurNeural")
        self.assertEqual(tts.voice_for({"language": "en"}, app), "en-IN-PrabhatNeural")
        self.assertEqual(tts.voice_for({"language": "fr"}, app), "en-IN-PrabhatNeural")

    def test_tts_settings(self):
        app = AttrDict({"tts": {"rate": "+8%", "pitch": "+0Hz"}})
        self.assertEqual(tts.tts_settings(app, {"tts": {"rate": "+15%"}}), ("+15%", "+0Hz"))
        self.assertEqual(tts.tts_settings(app, {}), ("+8%", "+0Hz"))

    def test_synthesize_rejects_empty_text(self):
        with self.assertRaises(tts.TTSError):
            tts.synthesize_speech("  ###  ", "x.mp3", "en-IN-PrabhatNeural")


if __name__ == "__main__":
    unittest.main()
