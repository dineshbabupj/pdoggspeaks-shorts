"""Tests for util, config, transcript, captions, RSS detection and the DB layer."""
from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.helpers import FIXTURES, ROOT, TempDirMixin, make_project, minimal_channel_yaml

from shorts_auto import captions, detect as detect_mod, util
from shorts_auto.config import ConfigError, channel_source_ids, channel_sources, deep_merge, load_config, validate_config
from shorts_auto.db import DB
from shorts_auto.detect import DetectError, detect_new_videos, fetch_channel_entries, parse_rss
from shorts_auto.transcript import Transcript, distribute_words

UTC = timezone.utc

RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
  <title>Test Channel</title>
  <entry>
    <id>yt:video:vidNEW000001</id>
    <yt:videoId>vidNEW000001</yt:videoId>
    <yt:channelId>UCtestsource0000000000000</yt:channelId>
    <title>New video title &amp; more</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=vidNEW000001"/>
    <published>2026-12-16T10:00:00+00:00</published>
    <media:group>
      <media:description>Description here</media:description>
    </media:group>
  </entry>
  <entry>
    <id>yt:video:vidOLD000002</id>
    <yt:videoId>vidOLD000002</yt:videoId>
    <title>Older video</title>
    <published>2026-12-14T10:00:00+00:00</published>
  </entry>
</feed>
"""


class UtilTests(unittest.TestCase):
    def test_iso_and_parse_roundtrip(self):
        dt = datetime(2026, 12, 17, 6, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        self.assertEqual(util.iso(dt), "2026-12-17T01:00:00Z")
        self.assertEqual(util.parse_iso("2026-12-17T01:00:00Z"), dt.astimezone(UTC))
        self.assertIsNone(util.parse_iso(None))
        self.assertIsNone(util.parse_iso("not a date"))

    def test_ist_local_date_and_bounds(self):
        # 20:00 UTC on 16 Dec = 01:30 IST on 17 Dec
        now = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
        self.assertEqual(util.local_date(now, "Asia/Kolkata"), "2026-12-17")
        start, end = util.local_day_bounds_utc("2026-12-17", "Asia/Kolkata")
        self.assertEqual(start, datetime(2026, 12, 16, 18, 30, tzinfo=UTC))
        self.assertEqual(end - start, timedelta(days=1))

    def test_text_helpers(self):
        self.assertEqual(util.normalize_text("  Hello,   WORLD!  "), "hello world")
        self.assertAlmostEqual(util.jaccard(["a", "b", "c"], ["b", "c", "d"]), 0.5)
        self.assertEqual(util.slugify("IND vs SL: 2nd ODI!"), "ind-vs-sl-2nd-odi")
        self.assertEqual(util.truncate_at_word("one two three four", 11), "one two")
        self.assertEqual(util.fmt_time(75.25), "01:15.2")
        self.assertEqual(util.strip_html_like("a <b> c"), "a b c")
        self.assertEqual(util.sha1_short("abc", 8), util.sha1_short("abc", 8))


class AtomicWriteTests(TempDirMixin, unittest.TestCase):
    def test_atomic_write_text_and_json(self):
        target = self.tmp / "nested" / "file.txt"
        util.atomic_write_text(target, "hello\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "hello\n")
        util.atomic_write_json(target.with_suffix(".json"), {"a": 1, "ü": "é"})
        self.assertEqual(util.read_json(target.with_suffix(".json")), {"a": 1, "ü": "é"})
        self.assertEqual(util.read_json(self.tmp / "missing.json", default={"x": 2}), {"x": 2})


class ConfigTests(TempDirMixin, unittest.TestCase):
    def test_real_config_loads_with_pdoggspeaks(self):
        app = load_config(ROOT)
        self.assertIn("pdoggspeaks", app.channels)
        self.assertNotIn("_template", app.channels)
        ch = app.channels["pdoggspeaks"]
        self.assertEqual(ch.get_path("source.channel_id"), "UCDA9RcW2ftEWIh5wS6dkhJA")
        self.assertEqual(ch.quota_project, "youtube")
        self.assertEqual(ch.get_path("destination.channel_id"), "UCyW8Dh8yICriRekbwvBGjqg")
        self.assertEqual(ch.get_path("destination.handle"), "@pdoggspeaksshorts")
        self.assertEqual(ch.slots, ["12:00", "19:00"])
        self.assertEqual(ch.max_per_day, 2)
        self.assertEqual(ch.timezone, "Asia/Kolkata")
        self.assertEqual(ch.get_path("reframe.layout"), "blur_frame")
        # channel_defaults are merged in
        self.assertTrue(ch.get_path("policy.disclose_synthetic_voice"))
        self.assertEqual(ch.get_path("destination.client_id_secret"), "YT_CLIENT_ID")
        self.assertEqual(app.llm.get("model"), "deepseek-v4.1-flash-free")
        self.assertEqual(app.llm.get("fallback_model"), "big-pickle")
        self.assertEqual(validate_config(app), [])

    def test_real_config_includes_multi_source_trichy_channel(self):
        app = load_config(ROOT)
        self.assertIn("trichy360students", app.channels)
        ch = app.channels["trichy360students"]
        self.assertTrue(ch.enabled)
        self.assertEqual(ch.language, "ta")
        self.assertEqual(ch.get_path("destination.channel_id"), "UC2L_zDrZlaNqZL9WevDgcLQ")
        self.assertEqual(ch.get_path("destination.refresh_token_secret"), "YT_REFRESH_TOKEN_TRICHY360STUDENTS")
        self.assertEqual(ch.get_path("destination.client_id_secret"), "YT_CLIENT_ID_TRICHY360STUDENTS")
        self.assertEqual(ch.get_path("destination.client_secret_secret"), "YT_CLIENT_SECRET_TRICHY360STUDENTS")
        self.assertEqual(ch.get_path("destination.handle"), "@trichy360_students")
        # Dedicated Google Cloud project quota: 5/day x 1650 = 8250 units <= 10000.
        self.assertEqual(ch.quota_project, "milk-feed-app")
        self.assertEqual(ch.max_per_day, 5)
        self.assertEqual(ch.max_per_source_per_day, 2)
        self.assertEqual(ch.get_path("limits.max_clips_per_run"), 5)
        self.assertEqual(ch.slots, ["09:00", "11:30", "14:00", "17:00", "20:00"])
        self.assertEqual(ch.get_path("reframe.layout"), "blur_frame")
        self.assertEqual(
            channel_source_ids(ch),
            [
                "UCGupctr_Cwu_fRgJFHBcmcw",
                "UCuJmg9Gw1uO-JGVLk9iACDw",
                "UCOYIUzi3QFBhxKWBQL-NbBA",
            ],
        )
        # `source` stays the primary (first) source for legacy callers.
        self.assertEqual(ch["source"]["channel_id"], "UCGupctr_Cwu_fRgJFHBcmcw")
        self.assertEqual(len(channel_sources(ch)), 3)
        self.assertTrue(ch.get("process_backlog"))
        self.assertEqual(validate_config(app), [])
        # Existing channels keep their single source unchanged.
        self.assertEqual(channel_source_ids(app.channels["savukku"]), ["UC3MiyqRMvE5GZm8mqmbOQBg"])
        self.assertEqual(channel_source_ids(app.channels["pdoggspeaks"]), ["UCDA9RcW2ftEWIh5wS6dkhJA"])

    def test_multi_source_channel_loading_and_validation(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        root = make_project(self.tmp / "multi", channels={
            "multi.yaml": minimal_channel_yaml("multi", sources=[(src_a, "@source_a"), (src_b, "@source_b")]),
        })
        app = load_config(root)
        ch = app.channels["multi"]
        self.assertEqual(channel_source_ids(ch), [src_a, src_b])
        self.assertEqual(ch["source"]["channel_id"], src_a)  # primary mirror
        self.assertEqual(len(channel_sources(ch)), 2)
        self.assertEqual(validate_config(app), [])

    def test_negative_per_source_cap_is_rejected(self):
        root = make_project(self.tmp / "badcap", channels={
            "alpha.yaml": minimal_channel_yaml("alpha", max_per_source_per_day=-1),
        })
        issues = validate_config(load_config(root))
        self.assertTrue(any("max_per_source_per_day" in i for i in issues), issues)

    def test_multi_source_validation_flags_duplicates_and_bad_ids(self):
        src_a = "UCsrcA" + "0" * 18
        root = make_project(self.tmp / "badmulti", channels={
            "multi.yaml": minimal_channel_yaml("multi", sources=[
                (src_a, "@source_a"),
                (src_a, "@source_a_again"),
                ("not-a-source-id", "@bad"),
            ]),
        })
        issues = "\n".join(validate_config(load_config(root)))
        self.assertIn(f"multi: duplicate source channel {src_a}", issues)
        self.assertIn("multi: sources[2].channel_id looks invalid", issues)

    def test_multi_source_sharing_source_with_other_channel_is_flagged(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        root = make_project(self.tmp / "dup", channels={
            "alpha.yaml": minimal_channel_yaml("alpha", src_a),
            "beta.yaml": minimal_channel_yaml("beta", "UCsrcC" + "0" * 18, sources=[(src_b, "@b"), (src_a, "@a")]),
        })
        issues = "\n".join(validate_config(load_config(root)))
        self.assertIn(f"beta: source channel {src_a} also used by alpha (duplicate content risk)", issues)

    def test_deep_merge_nested(self):
        merged = deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"c": 3}, "d": 4})
        self.assertEqual(merged, {"a": {"b": 1, "c": 3}, "d": 4})

    def test_add_channel_by_yaml_only(self):
        root = make_project(self.tmp, channels={
            "alpha.yaml": minimal_channel_yaml("alpha", "UCalpha00000000000000000"),
            "beta.yaml": minimal_channel_yaml("beta", "UCbeta000000000000000000", quota_project="beta-proj"),
            "_draft.yaml": "name: draft\n",
        })
        app = load_config(root)
        self.assertEqual(sorted(app.channels), ["alpha", "beta"])
        self.assertEqual(app.channels["beta"].quota_project, "beta-proj")
        self.assertEqual([c.name for c in app.enabled_channels()], ["alpha", "beta"])
        self.assertEqual([c.name for c in app.enabled_channels(["beta"])], ["beta"])
        with self.assertRaises(ConfigError):
            app.enabled_channels(["nope"])
        self.assertEqual(validate_config(app), [])

    def test_validate_detects_shared_quota_project_and_bad_source(self):
        root = make_project(self.tmp, channels={
            "alpha.yaml": minimal_channel_yaml("alpha", "UCalpha00000000000000000", max_per_day=4),
            "beta.yaml": minimal_channel_yaml("beta", "UCbeta000000000000000000", quota_project="alpha", max_per_day=4),
            "gamma.yaml": minimal_channel_yaml("gamma", "not-a-channel-id"),
            "delta.yaml": minimal_channel_yaml("delta", "UCalpha00000000000000000", quota_project="d"),
        })
        issues = validate_config(load_config(root))
        text = "\n".join(issues)
        self.assertIn("quota_project 'alpha' also used by alpha", text)
        self.assertIn("gamma: source.channel_id looks invalid", text)
        self.assertIn("also used by alpha (duplicate content risk)", text)

    def test_env_resolution(self):
        root = make_project(self.tmp, channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        ch = load_config(root).channels["alpha"]
        with mock.patch.dict(os.environ, {"YT_REFRESH_TOKEN_TEST": "tok123"}, clear=False):
            self.assertEqual(ch.env("destination.refresh_token_secret"), "tok123")
            self.assertEqual(ch.require_env("destination.refresh_token_secret"), "tok123")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ch.env("destination.refresh_token_secret", "fallback"), "fallback")
            with self.assertRaises(ConfigError):
                ch.require_env("destination.refresh_token_secret")

    def test_missing_config_raises(self):
        with self.assertRaises(ConfigError):
            load_config(self.tmp / "nowhere")


class CaptionTests(unittest.TestCase):
    def test_parse_json3_fixture_has_word_offsets(self):
        raw = (FIXTURES / "sample.json3").read_text(encoding="utf-8")
        tr = captions.parse_json3(raw, video_id="iiYEKPnGQpU", language="en", source="manual")
        self.assertGreater(len(tr.segments), 20)
        self.assertGreater(len(tr.words), 100)
        self.assertIn("squared the series", tr.text)
        # word timings are monotonic and inside the clip
        starts = [w.start for w in tr.words]
        self.assertEqual(starts, sorted(starts))
        self.assertTrue(all(w.end >= w.start for w in tr.words))
        # json3 keeps per-word timings, so words are not just evenly distributed
        self.assertGreater(tr.segments[1].words[0].start, 0.5)

    def test_parse_json3_without_word_offsets_distributes_words(self):
        data = {"events": [
            {"tStartMs": 1000, "dDurationMs": 2000, "segs": [{"utf8": "Hello world this is a test"}]},
            {"tStartMs": 3100, "dDurationMs": 1500, "segs": [{"utf8": "second line"}]},
        ]}
        tr = captions.parse_json3(data, language="en")
        self.assertEqual(len(tr.segments), 2)
        self.assertEqual(len(tr.words), 8)
        self.assertAlmostEqual(tr.words[0].start, 1.0, places=2)
        self.assertAlmostEqual(tr.segments[1].words[-1].end, 4.6, places=2)

    def test_parse_json3_skips_empty_events_and_decodes_entities(self):
        data = {"events": [
            {"tStartMs": 0, "dDurationMs": 100, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 500, "dDurationMs": 1500, "segs": [{"utf8": "A &amp; B"}, {"utf8": " &gt; C", "tOffsetMs": 800}]},
        ]}
        tr = captions.parse_json3(data)
        self.assertEqual(len(tr.segments), 1)
        self.assertEqual(tr.segments[0].text, "A & B > C")
        self.assertEqual([w.text for w in tr.words], ["A", "&", "B", ">", "C"])

    def test_parse_vtt(self):
        vtt = """WEBVTT

00:00:01.000 --> 00:00:03.500
Hello there <c>everyone</c>

00:00:04.000 --> 00:00:06.000 align:start position:0%
second<00:00:04.500><c> cue</c><00:00:05.000><c> here</c>
"""
        tr = captions.parse_vtt(vtt, language="en")
        self.assertEqual(len(tr.segments), 2)
        self.assertEqual(tr.segments[0].text, "Hello there everyone")
        self.assertEqual(tr.segments[1].text, "second cue here")
        self.assertEqual(len(tr.words), 6)
        # rolling cue words get inline timings
        self.assertGreater(tr.segments[1].words[1].start, 4.0)

    def test_parse_srv3(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
<timedtext format="3">
<body>
  <p t="1000" d="2000"><s t="0">Hello</s><s t="600" ac="1">world</s></p>
  <p t="3500" d="1500"><s>second</s><s t="500">cue</s></p>
</body>
</timedtext>"""
        tr = captions.parse_srv3(xml, language="en")
        self.assertEqual(len(tr.segments), 2)
        self.assertEqual(tr.segments[0].text, "Hello world")
        self.assertEqual(len(tr.words), 4)
        self.assertAlmostEqual(tr.words[0].start, 1.0, places=2)
        self.assertAlmostEqual(tr.words[1].start, 1.6, places=2)

    def test_parse_vtt_dedupes_rolling_duplicates(self):
        vtt = """WEBVTT

00:00:01.000 --> 00:00:03.000
same line

00:00:03.000 --> 00:00:05.000
same line

00:00:05.000 --> 00:00:07.000
new line
"""
        tr = captions.parse_vtt(vtt)
        self.assertEqual([s.text for s in tr.segments], ["same line", "new line"])

    def test_parse_caption_payload_dispatch(self):
        tr = captions.parse_caption_payload((FIXTURES / "sample.json3").read_text(encoding="utf-8"), "json3")
        self.assertGreater(len(tr.segments), 5)
        with self.assertRaises(ValueError):
            captions.parse_caption_payload("x", "srt")


class TranscriptTests(unittest.TestCase):
    def test_distribute_words_proportional(self):
        ws = distribute_words("aa bbbb", 0.0, 6.0)
        self.assertEqual([w.text for w in ws], ["aa", "bbbb"])
        self.assertAlmostEqual(ws[0].end, 2.0, places=2)
        self.assertAlmostEqual(ws[1].end, 6.0, places=2)

    def test_words_between_and_rebase(self):
        from tests.helpers import make_transcript

        tr = make_transcript(10.0, 40.0)
        clipped = tr.words_between(20.0, 25.0)
        self.assertTrue(clipped)
        rebased = tr.words_between(20.0, 25.0, rebase=True)
        self.assertAlmostEqual(rebased[0].start, clipped[0].start - 20.0, places=2)
        self.assertTrue(all(0.0 <= w.start < 5.1 for w in rebased))
        self.assertIn("series", tr.text_between(10.0, 20.0) + tr.text_between(20.0, 40.0))

    def test_format_for_prompt_has_exact_sentence_seconds(self):
        from tests.helpers import make_transcript

        tr = make_transcript(10.0, 40.0)
        prompt = tr.format_for_prompt()
        sents = tr.sentences()
        self.assertTrue(sents)
        self.assertIn(f"({sents[0].start:.2f}-{sents[0].end:.2f}s)", prompt)
        self.assertIn(f"({sents[-1].start:.2f}-{sents[-1].end:.2f}s)", prompt)
        self.assertNotIn("...", prompt)

    def test_save_load_roundtrip(self):
        import tempfile

        from tests.helpers import make_transcript

        tr = make_transcript(0.0, 20.0)
        tr.video_id = "abc"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.json"
            tr.save(str(p))
            loaded = Transcript.load(str(p))
        self.assertEqual(loaded.video_id, "abc")
        self.assertEqual(len(loaded.segments), len(tr.segments))
        self.assertEqual(len(loaded.words), len(tr.words))
        self.assertAlmostEqual(loaded.duration, tr.duration, places=2)

    def test_format_for_prompt_trims_long_transcripts(self):
        from tests.helpers import make_transcript

        tr = make_transcript(0.0, 50.0, words_per_seg=2)
        text = tr.format_for_prompt(max_chars=300)
        self.assertLessEqual(len(text), 320)
        self.assertIn("[00:00.0]", text)


class DetectAndDbTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = make_project(self.tmp, channels={"alpha.yaml": minimal_channel_yaml("alpha", "UCalpha00000000000000000")})
        self.app = load_config(self.root)
        self.ch = self.app.channels["alpha"]
        self.db = DB(self.tmp / "state" / "db.sqlite")

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def test_parse_rss(self):
        entries = parse_rss(RSS_XML)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["video_id"], "vidNEW000001")
        self.assertEqual(entries[0]["title"], "New video title & more")
        self.assertEqual(entries[0]["description"], "Description here")
        self.assertEqual(entries[0]["link"], "https://www.youtube.com/watch?v=vidNEW000001")
        self.assertEqual(entries[1]["link"], "https://www.youtube.com/watch?v=vidOLD000002")

    def test_first_run_bootstraps_without_processing_backlog(self):
        entries = parse_rss(RSS_XML)
        det = detect_new_videos(self.db, self.ch, entries)
        self.assertEqual(det["new_videos"], 0)
        self.assertEqual(det["bootstrap_skipped"], 2)
        self.assertTrue(det["first_check"])
        self.assertEqual({v["video_id"] for v in self.db.list_videos("alpha")}, {"vidNEW000001", "vidOLD000002"})
        self.assertTrue(all(v["status"] == "skipped" for v in self.db.list_videos("alpha")))

    def test_second_run_sees_only_new_entries(self):
        detect_new_videos(self.db, self.ch, parse_rss(RSS_XML))
        newer = RSS_XML.replace("vidNEW000001", "vidNEW000003").replace("New video title", "Third video")
        det = detect_new_videos(self.db, self.ch, parse_rss(newer))
        self.assertFalse(det["first_check"])
        self.assertEqual(det["new_videos"], 1)
        pending = self.db.list_videos("alpha", ["new"])
        self.assertEqual([v["video_id"] for v in pending], ["vidNEW000003"])

    def test_process_backlog_flag(self):
        self.ch["process_backlog"] = True
        det = detect_new_videos(self.db, self.ch, parse_rss(RSS_XML))
        self.assertEqual(det["new_videos"], 2)
        self.assertEqual(det["bootstrap_skipped"], 0)

    def test_fetch_channel_entries_merges_and_dedupes_sources(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        ch = {"name": "multi", "sources": [{"channel_id": src_a}, {"channel_id": src_b}]}
        feeds = {
            src_a: [
                {"video_id": "v1", "title": "A1", "published_at": "2026-12-16T10:00:00+00:00"},
                {"video_id": "v3", "title": "A3", "published_at": "2026-12-18T10:00:00+00:00"},
            ],
            src_b: [
                {"video_id": "v2", "title": "B2", "published_at": "2026-12-17T10:00:00+00:00"},
                {"video_id": "v1", "title": "dup", "published_at": "2026-12-16T10:00:00+00:00"},
            ],
        }
        called: list[str] = []

        def fake_rss(cid):
            called.append(cid)
            return feeds[cid]

        entries = fetch_channel_entries(ch, rss_fn=fake_rss)
        self.assertEqual(called, [src_a, src_b])
        self.assertEqual([e["video_id"] for e in entries], ["v3", "v2", "v1"])
        self.assertEqual(entries[2]["title"], "A1")  # first feed wins on duplicates

    def test_fetch_channel_entries_partial_failure_and_total_failure(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        ch = {"name": "multi", "sources": [{"channel_id": src_a}, {"channel_id": src_b}]}

        def partial(cid):
            if cid == src_a:
                raise DetectError("feed down")
            return [{"video_id": "v2", "title": "B", "published_at": "2026-12-17T10:00:00+00:00"}]

        self.assertEqual([e["video_id"] for e in fetch_channel_entries(ch, rss_fn=partial)], ["v2"])

        def broken(_cid):
            raise RuntimeError("network down")

        with self.assertRaises(DetectError):
            fetch_channel_entries(ch, rss_fn=broken)

    def test_detect_new_videos_fetches_all_sources_when_entries_omitted(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        self.ch["sources"] = [{"channel_id": src_a}, {"channel_id": src_b}]
        self.ch["source"] = self.ch["sources"][0]
        self.ch["process_backlog"] = True
        by_channel = {
            src_a: [{"video_id": "vidA1", "title": "A1", "published_at": "2026-12-16T10:00:00+00:00"}],
            src_b: [{"video_id": "vidB1", "title": "B1", "published_at": "2026-12-17T10:00:00+00:00"}],
        }
        with mock.patch.object(detect_mod, "fetch_rss", side_effect=lambda cid: by_channel[cid]):
            det = detect_new_videos(self.db, self.ch)
        self.assertEqual(det["new_videos"], 2)
        self.assertEqual({v["video_id"] for v in self.db.list_videos("alpha")}, {"vidA1", "vidB1"})

    def test_clip_dedupe_and_upload_queries(self):
        kw = dict(channel="alpha", video_id="v1", start_sec=1.0, end_sec=15.0, duration_sec=14.0,
                  quote="q", hook_text="h", format="hook_card", score=1.0, dedupe_hash="hash1")
        cid = self.db.add_clip(**kw)
        self.assertIsNotNone(cid)
        self.assertIsNone(self.db.add_clip(**kw))  # same channel + dedupe hash ignored
        # same hash on another channel is allowed
        self.assertIsNotNone(self.db.add_clip(**{**kw, "channel": "beta"}))
        self.assertEqual(self.db.clip_hashes("alpha"), {"hash1"})
        self.assertEqual(self.db.clip_quotes("alpha"), ["q"])
        self.db.update_clip(cid, status="rendered")

        day = "2026-12-17"
        u1 = self.db.add_upload(clip_id=cid, channel="alpha", video_id="v1", title="t1",
                                publish_at="2026-12-17T06:30:00Z", status="scheduled", quota_units=1600,
                                uploaded_at="2026-12-17T01:00:00Z", youtube_video_id="YT000000001")
        rows = self.db.uploads_on_local_day("alpha", day, "Asia/Kolkata")
        self.assertEqual(len(rows), 1)
        self.assertIn("2026-12-17T06:30:00Z", self.db.booked_publish_times("alpha"))
        self.assertEqual(self.db.uploads_needing_stats("alpha")[0]["id"], u1)
        self.assertEqual(self.db.recent_formats("alpha", datetime.now(UTC) - timedelta(days=7))[0]["format"], "hook_card")

        # promoting due uploads
        self.assertEqual(self.db.promote_due_uploads(datetime(2026, 12, 17, 6, 0, tzinfo=UTC)), 0)
        self.assertEqual(self.db.promote_due_uploads(datetime(2026, 12, 17, 7, 0, tzinfo=UTC)), 1)
        self.assertEqual(self.db.get_upload(u1)["status"], "uploaded")

    def test_failures_union(self):
        self.db.add_seen("alpha", "vbad", "Bad title", None, status="failed")
        self.db.update_video("alpha", "vbad", error="boom")
        fails = self.db.failures()
        self.assertEqual(fails[0]["kind"], "video")
        self.assertEqual(fails[0]["error"], "boom")

    def test_quota_kv_helpers(self):
        self.assertEqual(self.db.add_quota("2026-12-17", "alpha", 1600), 1600)
        self.assertEqual(self.db.add_quota("2026-12-17", "alpha", 50), 1650)
        self.assertEqual(self.db.quota_used("2026-12-17", "alpha"), 1650)
        self.assertEqual(self.db.quota_used("2026-12-17", "beta"), 0)
        self.db.set_kv("k", "v")
        self.assertEqual(self.db.get_kv("k"), "v")
        self.assertEqual(self.db.get_kv("missing", "d"), "d")


if __name__ == "__main__":
    unittest.main()
