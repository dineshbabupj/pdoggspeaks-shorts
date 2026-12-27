"""Tests for slot scheduling, quota tracking, metadata building and LLM analysis."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone

from tests.helpers import (
    FIXTURES,
    FakeLLM,
    TempDirMixin,
    default_pipeline_llm,
    make_project,
    make_transcript,
    minimal_channel_yaml,
    sample_moment_dict,
)

from shorts_auto import analyse, metadata, scheduling
from shorts_auto.captions import parse_json3
from shorts_auto.config import load_config
from shorts_auto.db import DB
from shorts_auto.scheduling import QuotaExceeded, QuotaTracker
from shorts_auto.scoring import quote_dedupe_hash

UTC = timezone.utc


class SchedulingTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(self.tmp, channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        self.app = load_config(root)
        self.ch = self.app.channels["alpha"]
        self.db = DB(":memory:")

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def _book(self, publish_at: str, status: str = "scheduled", source_id: str | None = None) -> int:
        cid = self.db.add_clip(channel="alpha", video_id="v", source_channel_id=source_id,
                               start_sec=0.0, end_sec=15.0, duration_sec=15.0,
                               quote=f"q{publish_at}", format="hook_card", dedupe_hash=quote_dedupe_hash(publish_at))
        return self.db.add_upload(clip_id=cid, channel="alpha", video_id="v", title="t", publish_at=publish_at,
                                  status=status, quota_units=1600, uploaded_at="2026-12-17T00:00:00Z")

    def test_slot_utc_conversion(self):
        self.assertEqual(scheduling.slot_datetime_utc("2026-12-17", "12:00", "Asia/Kolkata"), datetime(2026, 12, 17, 6, 30, tzinfo=UTC))
        self.assertEqual(scheduling.slot_datetime_utc("2026-12-17", "19:00", "Asia/Kolkata"), datetime(2026, 12, 17, 13, 30, tzinfo=UTC))

    def test_choose_next_slot_today(self):
        now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)  # 06:30 IST
        self.assertEqual(scheduling.choose_publish_slot(self.db, self.ch, now), datetime(2026, 12, 17, 6, 30, tzinfo=UTC))

    def test_lead_time_pushes_to_next_slot(self):
        now = datetime(2026, 12, 17, 6, 20, tzinfo=UTC)  # 11:50 IST, inside 15 min lead of 12:00
        self.assertEqual(scheduling.choose_publish_slot(self.db, self.ch, now), datetime(2026, 12, 17, 13, 30, tzinfo=UTC))

    def test_after_last_slot_rolls_to_tomorrow(self):
        now = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)  # 19:30 IST
        self.assertEqual(scheduling.choose_publish_slot(self.db, self.ch, now), datetime(2026, 12, 18, 6, 30, tzinfo=UTC))

    def test_booked_slots_and_daily_cap(self):
        now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
        self._book("2026-12-17T06:30:00Z")
        self.assertEqual(scheduling.choose_publish_slot(self.db, self.ch, now), datetime(2026, 12, 17, 13, 30, tzinfo=UTC))
        self._book("2026-12-17T13:30:00Z")
        # cap of 2 reached for 17 Dec -> next day
        self.assertEqual(scheduling.choose_publish_slot(self.db, self.ch, now), datetime(2026, 12, 18, 6, 30, tzinfo=UTC))

    def test_extra_booked_does_not_double_book(self):
        now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
        slot = scheduling.choose_publish_slot(self.db, self.ch, now, extra_booked=["2026-12-17T06:30:00Z"])
        self.assertEqual(slot, datetime(2026, 12, 17, 13, 30, tzinfo=UTC))
        # two extra bookings fill the day
        slot2 = scheduling.choose_publish_slot(
            self.db, self.ch, now, extra_booked=["2026-12-17T06:30:00Z", "2026-12-17T13:30:00Z"]
        )
        self.assertEqual(slot2, datetime(2026, 12, 18, 6, 30, tzinfo=UTC))

    def test_dry_run_rows_do_not_block_real_slots(self):
        now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
        self._book("2026-12-17T06:30:00Z", status="dry_run")
        self.assertEqual(scheduling.choose_publish_slot(self.db, self.ch, now), datetime(2026, 12, 17, 6, 30, tzinfo=UTC))

    def test_horizon_exhaustion_returns_none(self):
        now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
        self.assertIsNone(scheduling.choose_publish_slot(self.db, self.ch, now, horizon_days=0,
                                                         extra_booked=["2026-12-17T06:30:00Z", "2026-12-17T13:30:00Z"]))

    def test_per_source_cap_moves_that_source_to_next_day(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        ch = {
            "name": "alpha", "timezone": "Asia/Kolkata", "publish_lead_minutes": 15,
            "slots": ["09:00", "11:30", "14:00", "17:00", "20:00"],
            "max_per_day": 5, "max_per_source_per_day": 2,
        }
        now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)  # 06:30 IST
        # Two Shorts from source A already booked on 17 Dec (09:00 and 11:30 IST).
        self._book("2026-12-17T03:30:00Z", source_id=src_a)
        self._book("2026-12-17T06:00:00Z", source_id=src_a)
        # Source A is at its per-source cap -> next day, even though the total cap is 5.
        self.assertEqual(
            scheduling.choose_publish_slot(self.db, ch, now, source_id=src_a),
            datetime(2026, 12, 18, 3, 30, tzinfo=UTC),
        )
        # Source B still gets today's next free slot (14:00 IST) and is not affected by A's cap.
        self.assertEqual(
            scheduling.choose_publish_slot(self.db, ch, now, source_id=src_b),
            datetime(2026, 12, 17, 8, 30, tzinfo=UTC),
        )
        # Two dry-run previews from B count toward B's source cap only.
        self.assertEqual(
            scheduling.choose_publish_slot(
                self.db, ch, now, source_id=src_b,
                extra_booked=["2026-12-17T08:30:00Z", "2026-12-17T11:30:00Z"],
                extra_source_booked=["2026-12-17T08:30:00Z", "2026-12-17T11:30:00Z"],
            ),
            datetime(2026, 12, 18, 3, 30, tzinfo=UTC),
        )

    def test_upcoming_slots_states(self):
        now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
        self._book("2026-12-17T06:30:00Z")
        slots = scheduling.upcoming_slots(self.db, self.ch, now, count=3)
        self.assertEqual([s["local"] for s in slots], ["2026-12-17 12:00", "2026-12-17 19:00", "2026-12-18 12:00"])
        self.assertEqual(slots[0]["state"], "booked")
        self.assertEqual(slots[1]["state"], "free")

    def test_quota_tracker_and_pacific_day(self):
        # 07:30 UTC = 23:30 PST on 16 Dec; 08:30 UTC = 00:30 PST on 17 Dec
        self.assertEqual(scheduling.quota_day(datetime(2026, 12, 17, 7, 30, tzinfo=UTC)), "2026-12-16")
        self.assertEqual(scheduling.quota_day(datetime(2026, 12, 17, 8, 30, tzinfo=UTC)), "2026-12-17")
        q = QuotaTracker(self.db, "alpha", daily_limit=3000)
        t1 = datetime(2026, 12, 17, 7, 30, tzinfo=UTC)
        t2 = datetime(2026, 12, 17, 8, 30, tzinfo=UTC)
        self.assertTrue(q.can_spend(1600, t1))
        q.spend(1600, t1)
        self.assertEqual(q.remaining(t1), 1400)
        self.assertFalse(q.can_spend(1600, t1))
        with self.assertRaises(QuotaExceeded):
            q.spend(1600, t1)
        # new Pacific day resets the budget
        self.assertTrue(q.can_spend(1600, t2))
        snap = q.snapshot(t2)
        self.assertEqual((snap["used"], snap["limit"], snap["remaining"], snap["day"]), (0, 3000, 3000, "2026-12-17"))
        self.assertEqual(QT_daily_default := QuotaTracker(self.db, "alpha").daily_limit, 10000)
        self.assertEqual(QT_daily_default, 10000)


MAIN_INFO = {
    "video_id": "iiYEKPnGQpU",
    "title": "INDIA SQUARE THE SERIES | 2nd ODI Review | Pdoggspeaks",
    "description": "Review of the second ODI between India and Sri Lanka.",
    "tags": ["cricket", "IND vs SL", "Pdoggspeaks", "ODI review", "Team India"],
    "webpage_url": "https://www.youtube.com/watch?v=iiYEKPnGQpU",
}

MAIN_URL = "https://www.youtube.com/watch?v=iiYEKPnGQpU"


class MetadataTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(self.tmp, channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        self.app = load_config(root)
        self.ch = self.app.channels["alpha"]

    def _raw(self):
        return {
            "search_phrase": "IND vs SL 2nd ODI review",
            "title_options": [
                "IND vs SL review: six bowlers and no depth",
                "Six bowlers, zero depth? | IND vs SL 2nd ODI review",
                "IND vs SL 2nd ODI review: the big balance mistake",
            ],
            "description_hook": [
                "IND vs SL 2nd ODI review: India squared the series, but team balance is a real problem.",
                "Six bowlers and no batting depth at number eight is a mistake waiting to repeat.",
            ],
            "summary": "India won the second ODI and squared the series. The panel explains why playing six bowlers leaves the batting depth too thin.",
            "tags": ["IND vs SL 2nd ODI review", "India cricket", "IND vs SL", "Pdoggspeaks", "Washington Sundar",
                     "India team balance", "six bowlers", "cricket analysis", "ODI series", "Sri Lanka cricket",
                     "cricket shorts", "IND vs SL highlights"],
            "hashtags": ["#shorts", "#INDvsSL", "#cricket", "#TeamIndia"],
            "comment_bait": "Would you play six bowlers or seven batters?",
        }

    def test_build_metadata_full_package(self):
        moment = sample_moment_dict()
        moment["hook_text"] = moment["on_screen_hook"]
        moment["hook_voice"] = moment["hook"]
        meta = metadata.build_metadata(self._raw(), moment, MAIN_INFO, self.ch, MAIN_URL, has_synthetic_voice=True)
        self.assertEqual(meta["issues"], [])
        self.assertLessEqual(len(meta["title"]), 60)
        self.assertIn("IND vs SL", meta["title"])
        self.assertIn("2nd ODI review", meta["title"])
        desc = meta["description"]
        self.assertTrue(desc.startswith("IND vs SL 2nd ODI review"))
        self.assertIn(f"▶ Watch the full video: {MAIN_URL}", desc)
        self.assertIn("Credit: @test", desc)
        self.assertIn("AI voice", desc)
        self.assertIn("#shorts", desc)
        self.assertIn("#INDvsSL2ndODIreview", desc)  # derived from the search phrase
        self.assertIn(MAIN_URL, meta["pinned_comment"])
        self.assertIn("Would you play six bowlers", meta["pinned_comment"])
        self.assertGreaterEqual(len(meta["tags"]), 10)
        self.assertLessEqual(len(meta["tags"]), 15)
        self.assertLessEqual(meta["tag_chars"], 500)
        self.assertTrue(meta["has_synthetic_voice"])
        self.assertEqual(meta["search_phrase"], "IND vs SL 2nd ODI review")
        self.assertFalse(meta["fallback"])

    def test_no_disclosure_when_no_synthetic_voice(self):
        meta = metadata.build_metadata(self._raw(), sample_moment_dict(), MAIN_INFO, self.ch, MAIN_URL, has_synthetic_voice=False)
        self.assertNotIn("AI voice", meta["description"])
        self.assertNotIn("synthetic", meta["description"].lower())

    def test_fallback_metadata_without_llm(self):
        moment = sample_moment_dict()
        moment["hook_text"] = moment["on_screen_hook"]
        moment["hook_voice"] = moment["hook"]
        meta = metadata.build_metadata({}, moment, MAIN_INFO, self.ch, MAIN_URL, has_synthetic_voice=False, fallback=True)
        self.assertTrue(meta["fallback"])
        self.assertTrue(meta["title"])
        self.assertLessEqual(len(meta["title"]), 60)
        self.assertIn(MAIN_URL, meta["description"])
        self.assertGreaterEqual(len(meta["tags"]), 10)
        self.assertEqual(meta["issues"], [])
        self.assertEqual(meta["pinned_comment"], f"▶ Full video: {MAIN_URL}")

    def test_credit_and_handle_placeholders_use_matching_source(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        self.ch["sources"] = [
            {"channel_id": src_a, "handle": "@alpha_src", "url": f"https://www.youtube.com/channel/{src_a}"},
            {"channel_id": src_b, "handle": "@beta_src", "url": f"https://www.youtube.com/channel/{src_b}"},
        ]
        self.ch["source"] = self.ch["sources"][0]
        self.ch["metadata"]["credit"] = "Credit: {handle} - watch the full video on the original channel."
        self.ch["metadata"]["channel_handle"] = "{handle}"
        info = {**MAIN_INFO, "channel_id": src_b}
        meta = metadata.build_metadata(self._raw(), sample_moment_dict(), info, self.ch, MAIN_URL, False)
        self.assertIn("Credit: @beta_src - watch the full video on the original channel.", meta["description"])
        self.assertNotIn("{handle}", meta["description"])
        # With no LLM tags the source handle is used as a fallback tag.
        raw_no_tags = {**self._raw(), "tags": [], "search_phrase": "beta", "hashtags": []}
        info_no_tags = {**info, "tags": []}
        meta_tags = metadata.build_metadata(raw_no_tags, sample_moment_dict(), info_no_tags, self.ch, MAIN_URL, False)
        self.assertIn("beta_src", meta_tags["tags"])
        self.assertNotIn("alpha_src", meta_tags["tags"])
        # Without a channel_id match the first configured source is used.
        meta_first = metadata.build_metadata(self._raw(), sample_moment_dict(), MAIN_INFO, self.ch, MAIN_URL, False)
        self.assertIn("Credit: @alpha_src", meta_first["description"])

    def test_title_is_trimmed_and_sanitised(self):
        raw = self._raw()
        raw["title_options"] = ["<b>" + "Extremely long title about India versus Sri Lanka ODI review " * 2 + "</b>"]
        meta = metadata.build_metadata(raw, sample_moment_dict(), MAIN_INFO, self.ch, MAIN_URL, False)
        self.assertNotIn("<", meta["title"])
        self.assertNotIn(">", meta["title"])
        self.assertLessEqual(len(meta["title"]), 60)

    def test_tags_and_hashtags_normalisation(self):
        self.assertEqual(metadata.normalize_hashtags(["shorts", "#Cricket", "#cricket", ""], ["#cricket", "#test"]),
                         ["#shorts", "#Cricket", "#test"])
        self.assertEqual(len(metadata.normalize_hashtags([f"#t{i}" for i in range(10)], ["#shorts"])), 5)
        tags = metadata.normalize_tags([" a  b ", "#hashtag", "x" * 80, "a b", "cricket"], "cricket", ["cricket", "test"])
        self.assertEqual(tags[0], "a b")
        self.assertEqual(tags[1], "hashtag")
        self.assertIn("cricket", tags)
        self.assertGreaterEqual(len(tags), 10)

    def test_validate_metadata_catches_problems(self):
        issues = metadata.validate_metadata({
            "title": "x" * 70, "description": "no link", "main_url": MAIN_URL,
            "tags": ["only"], "hashtags": ["no-hash"],
        })
        joined = " | ".join(issues)
        self.assertIn("title is 70 chars", joined)
        self.assertIn("does not link the full main video", joined)
        self.assertIn("tags count is 1", joined)
        self.assertIn("hashtag count is 1", joined)

    def test_compose_description_keeps_byte_limit(self):
        desc = metadata.compose_description(["line1", "line2"], "word " * 4000, MAIN_URL, "Credit", ["#shorts"], "")
        self.assertLessEqual(len(desc.encode("utf-8")), metadata.MAX_DESC_BYTES)
        self.assertIn(MAIN_URL, desc)


class AnalyseTests(unittest.TestCase):
    def setUp(self):
        self.tr = make_transcript(0.0, 60.0, words_per_seg=8)
        self.ch = load_config(make_project_temp()).channels["alpha"]
        self.info = {"title": "Main title", "description": "desc", "video_id": "v"}

    def test_normalise_moments_snaps_caps_and_scores(self):
        sents = self.tr.sentences()
        total = self.tr.duration

        def span(i, j):
            return (
                round(max(0.0, sents[i].start - 0.12), 3),
                round(min(total, sents[j].end + 0.25), 3),
                " ".join(s.text for s in sents[i : j + 1]),
            )

        a_s, a_e, a_q = span(0, 2)
        b_s, b_e, b_q = span(4, 6)
        e_s, e_e, e_q = span(5, 8)
        f_s, f_e, f_q = span(2, 4)
        d_s, d_e, d_q = span(9, 9)
        raw = [
            {"start": a_s, "end": a_e, "quote": a_q, "hook": "Why do you keep losing 3 wickets before the deadline?", "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2}, "category": "conflict", "conflict": True},
            {"start": b_s, "end": b_e, "quote": b_q, "hook": "A long one", "scores": {"hook": 2}},
            {"start": "bad", "end": 20.0},
            {"start": d_s, "end": d_e, "quote": d_q, "hook": "too short"},
            {"start": e_s, "end": e_e, "quote": e_q, "hook": "weak hook", "scores": {"hook": 1, "emotion": 3}},
            {"start": f_s, "end": f_e, "quote": f_q, "hook": "Grounded hook with no number", "scores": {"hook": 2, "emotion": 1}, "payoff_start": 99.0},
            # starts mid-sentence (second word): must be rejected even though the quote is exact
            {"start": round(self.tr.words[1].start - 0.12, 3), "end": a_e, "quote": " ".join(w.text for w in self.tr.words[1 : sents[2].last_word + 1]), "hook": "Mid-sentence start"},
            # exact quote but declared timecodes do not match the words
            {"start": b_s + 5.0, "end": b_e, "quote": b_q, "hook": "Wrong timecode"},
        ]
        out = analyse.normalise_moments(raw, self.tr, max_duration=60.0, min_duration=10.0)
        self.assertEqual(len(out), 4)
        # sorted by score descending
        scores = [m["score"] for m in out]
        self.assertEqual(scores, sorted(scores, reverse=True))
        # every quote comes verbatim from the transcript words
        for m in out:
            self.assertTrue(m["quote"])
            self.assertLessEqual(m["duration"], 60.01)
            self.assertGreaterEqual(m["duration"], 10.0)
            self.assertIn(m["quote"], " ".join(w.text for w in self.tr.words))
        first = next(m for m in out if m["hook"].startswith("Why do you keep"))
        self.assertEqual(first["category"], "conflict")
        self.assertTrue(first["conflict"])
        self.assertLessEqual(first["end"] - first["start"], 60.0)
        # snaps to word boundaries
        self.assertLess(first["start"], 1.0)
        # hook < 2 is not eligible
        weak = [m for m in out if m["hook"] == "weak hook"]
        self.assertEqual(len(weak), 1)
        self.assertFalse(weak[0]["hook_ok"])
        # payoff clamped into range
        grounded = next(m for m in out if m["hook"] == "Grounded hook with no number")
        self.assertIsNotNone(grounded["payoff_start"])
        self.assertGreaterEqual(grounded["payoff_start"], grounded["start"])
        self.assertLessEqual(grounded["payoff_start"], grounded["end"])
        self.assertEqual(grounded["payoff_start"], grounded["end"])  # 99.0 clamped to the end

    def test_select_moments_filters_hook_low_and_duplicates(self):
        base = {
            "start": 0.0, "end": 15.0, "duration": 15.0, "quote": "India picked six bowlers and lost their batting depth in the second ODI.",
            "dedupe_key": "six bowlers no depth", "hook_ok": True, "score": 18.0,
        }
        dup_quote = {**base, "quote": "India picked six bowlers and lost their batting depth in the second ODI today", "dedupe_key": "other", "score": 17.0}
        dup_key = {**base, "quote": "Washington Sundar batted at the top of the order and it worked", "dedupe_key": "six bowlers no depth", "score": 16.0}
        weak = {**base, "quote": "Completely different sentence about the weather and the pitch report today", "dedupe_key": "weather", "hook_ok": False, "score": 30.0, "start": 20.0, "end": 35.0}
        other = {**base, "quote": "The selectors need to decide what kind of team they actually want right now", "dedupe_key": "selectors decide", "score": 12.0, "start": 40.0, "end": 55.0}
        picked = analyse.select_moments([base, dup_quote, dup_key, weak, other], existing_quotes=[], limit=3)
        self.assertEqual([m["dedupe_key"] for m in picked], ["six bowlers no depth", "selectors decide"])
        # existing quote filter
        none = analyse.select_moments([base], existing_quotes=[base["quote"]], limit=2)
        self.assertEqual(none, [])

    def test_find_moments_with_fake_llm_on_real_caption_fixture(self):
        tr = parse_json3((FIXTURES / "sample.json3").read_text(encoding="utf-8"), video_id="iiYEKPnGQpU", language="en", source="manual")
        llm = default_pipeline_llm()
        moments = analyse.find_moments(llm, tr, MAIN_INFO, self.ch, max_candidates=12, existing_quotes=["An old quote"], max_duration=60.0)
        self.assertEqual(len(moments), 3)
        # system prompt carries the rubric, channel notes and the used-quotes block
        system = llm.calls[0][0]["content"]
        self.assertIn("candidate moments", system)
        self.assertIn("ALREADY USED", system)
        self.assertIn("Never invent a number", system)
        self.assertIn("CHANNEL NOTES", system)
        user = llm.calls[0][1]["content"]
        self.assertIn("MAIN VIDEO TITLE: INDIA SQUARE THE SERIES", user)
        self.assertIn("[00:", user)
        # top moment quotes the real transcript around 44-76 s (exact, sentence-boundary, >=30 s)
        top = moments[0]
        self.assertIn("batsman at number eight", top["quote"])
        self.assertGreaterEqual(top["duration"], 30.0)
        self.assertLessEqual(top["duration"], 60.0)
        self.assertGreater(top["score"], moments[1]["score"])
        picked = analyse.select_moments(moments, [], limit=2)
        self.assertEqual(len(picked), 2)
        self.assertNotEqual(picked[0]["quote"], picked[1]["quote"])

    def test_hook_pack_grounding_rejects_invented_numbers(self):
        moment = sample_moment_dict(quote="India need 6 bowlers and 3 batters at number eight. That balance is a mistake they keep repeating.")
        raw = {
            "spoken_hooks": [
                "99 percent of fans missed this rule change",  # invented number -> rejected
                "You picked 6 bowlers, but where is the batting depth?",
                "India need 6 bowlers and 3 batters, but where is the depth?",
            ],
            "on_screen_hooks": ["99% missed this", "Six bowlers. Zero depth?", "6 bowlers. No depth?"],
            "stat_line": "6 bowlers and 3 batters needed",
            "question_hook": "Where is the batting depth",
            "commentary": "India picked 6 bowlers and lost depth. That is why this balance is a problem.",
            "comment_bait": "Six or seven?",
        }
        pack = analyse.hook_pack_from_raw(raw, moment, moment["quote"] + " Main title")
        self.assertNotIn("99", pack["spoken_hook"])
        self.assertIn("6 bowlers", pack["spoken_hook"])
        self.assertTrue(any(r["hook"] == pack["spoken_hook"] for r in pack["spoken_report"]))
        self.assertEqual(pack["stat_line"], "6 bowlers and 3 batters needed")
        self.assertTrue(pack["question_hook"].endswith("?"))
        self.assertEqual(pack["commentary"], raw["commentary"])
        self.assertEqual(pack["comment_bait"], "Six or seven?")
        self.assertNotEqual(analyse.fold_text(pack["on_screen_hook"]), analyse.fold_text(pack["spoken_hook"]))

    def test_hook_pack_fallbacks_when_everything_is_ungrounded(self):
        moment = sample_moment_dict(quote="There is a big chance the match itself will drift away while chasing that balance.")
        moment["on_screen_hook"] = "That balance will drift away"
        moment["hook"] = "The balance will drift away while chasing it"
        raw = {"spoken_hooks": ["99 percent of fans missed this"], "on_screen_hooks": ["99% missed this"],
               "stat_line": "99 percent", "question_hook": "Who has 99 percent?", "commentary": "99 percent of teams fail at this."}
        pack = analyse.hook_pack_from_raw(raw, moment, moment["quote"])
        self.assertNotIn("99", pack["spoken_hook"])
        self.assertEqual(pack["stat_line"], "")  # no digit in the quote -> no stat card
        self.assertEqual(pack["question_hook"], "")
        self.assertNotIn("99", pack["commentary"])
        # 'question_hook' can be recovered from a draft hook ending in "?"
        moment2 = sample_moment_dict()
        moment2["on_screen_hook"] = "Six bowlers. Zero depth?"
        pack2 = analyse.hook_pack_from_raw({}, moment2, moment2["quote"])
        self.assertEqual(pack2["question_hook"], "Six bowlers. Zero depth?")
        self.assertTrue(pack2["spoken_hook"])
        self.assertTrue(pack2["on_screen_hook"])
        self.assertTrue(pack2["commentary"])

    def test_hook_pack_stat_extracted_from_quote(self):
        moment = sample_moment_dict(quote="India need 6 bowlers and 3 batters at number eight.")
        pack = analyse.hook_pack_from_raw({"stat_line": "no digits here"}, moment, moment["quote"])
        self.assertTrue(analyse.has_number(pack["stat_line"]))
        self.assertIn("6 bowlers", pack["stat_line"])

    def test_write_hook_pack_and_metadata_raw_with_fake_llm(self):
        llm = default_pipeline_llm()
        moment = sample_moment_dict()
        pack = analyse.write_hook_pack(llm, moment, self.tr, self.ch, self.info)
        self.assertTrue(pack["spoken_hook"])
        self.assertTrue(pack["commentary"])
        hook_sys = llm.calls[-1][0]["content"]
        self.assertIn("spoken_hooks", hook_sys)
        self.assertIn("Never invent a number", hook_sys)
        raw_meta = analyse.write_metadata_raw(llm, moment, pack, self.tr, self.info, self.ch, "hook_card")
        self.assertEqual(raw_meta["search_phrase"], "IND vs SL 2nd ODI review")
        meta_sys = llm.calls[-1][0]["content"]
        self.assertIn("SEARCH PHRASE", meta_sys)
        self.assertIn("IND vs SL", meta_sys)
        self.assertIn("MAIN VIDEO TAGS", llm.calls[-1][1]["content"])

    def test_prompt_includes_language_and_existing_quotes(self):
        msgs = analyse.build_moment_messages(self.tr, MAIN_INFO, self.ch, 8, existing_quotes=["one", "two"], max_duration=45)
        self.assertIn("LANGUAGE: English", msgs[0]["content"])
        self.assertIn("- one", msgs[0]["content"])
        self.assertIn("at most 45 seconds", msgs[1]["content"])
        self.assertEqual(analyse._language_name("ta"), "Tamil (தமிழ்)")
        self.assertEqual(analyse._language_name("xx"), "xx")


def make_project_temp():
    import tempfile

    from tests.helpers import ROOT

    d = tempfile.mkdtemp(prefix="shorts_ch_")
    return make_project(d, channels={"alpha.yaml": minimal_channel_yaml("alpha")})


if __name__ == "__main__":
    unittest.main()
