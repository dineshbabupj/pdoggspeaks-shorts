"""Pipeline tests: orchestration with fakes, live upload flow, and a real-FFmpeg sample run."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from tests.helpers import (
    FIXTURES,
    HAVE_FFMPEG,
    TempDirMixin,
    default_pipeline_llm,
    make_project,
    make_synthetic_video,
    make_synthetic_voice,
    minimal_channel_yaml,
    span_for_sentences,
)
from tests.test_youtube import FakeYouTube, FakeUploadRequest

from shorts_auto import dashboard, pipeline as pipeline_mod
from shorts_auto.captions import parse_json3
from shorts_auto.config import load_config
from shorts_auto.db import DB
from shorts_auto.pipeline import Pipeline, extract_video_id
from shorts_auto.probe import format_check_report, probe_media
from shorts_auto.scheduling import quota_day
from shorts_auto.scoring import quote_dedupe_hash
from shorts_auto.tts import TTSError

UTC = timezone.utc
REAL_TR = parse_json3((FIXTURES / "sample.json3").read_text(encoding="utf-8"), video_id="iiYEKPnGQpU", language="en", source="manual")
WINDOWS = [(12, 17), (18, 32), (24, 35)]  # sentence spans, each a valid 30-60 s clip
MAIN_CHANNEL_ID = "UCalpha00000000000000000"


class SeqYouTube(FakeYouTube):
    """FakeYouTube returning a new video id for each insert."""

    def __init__(self, ids):
        super().__init__()
        self.ids = list(ids)
        self._n = 0

    def videos(self):
        outer = self
        base = super().videos()

        class Videos:
            def insert(self, **kw):
                outer.insert_calls.append(kw)
                vid = outer.ids[outer._n]
                outer._n += 1
                return FakeUploadRequest([(None, None), (None, {"id": vid})])

            def list(self, **kw):
                return base.list(**kw)

        return Videos()


class WindowedLLM:
    """Wraps default_pipeline_llm; each candidate-moment reply carries exact-quote
    moments for every configured sentence span (mutually distinct for dedupe)."""

    def __init__(self, windows=WINDOWS):
        self.base = default_pipeline_llm()
        self.windows = list(windows)
        self.calls = self.base.calls

    def chat_json(self, messages, **kw):
        out = self.base.chat_json(messages, **kw)
        system = messages[0]["content"]
        if "candidate moments" in system:
            moments = []
            for i, j in self.windows:
                start, end, quote = span_for_sentences(REAL_TR, i, j)
                moments.append({
                    "start": start,
                    "end": end,
                    "first_line": quote.split(".")[0],
                    "quote": quote,
                    "hook": "Six bowlers and no depth? When will you all learn?",
                    "on_screen_hook": "Six bowlers. Zero depth?",
                    "hook_alt": "Is six bowlers the big mistake?",
                    "on_screen_hook_alt": "No depth?",
                    "why": "Bold claim, conflict and a question payoff.",
                    "category": "opinion",
                    "conflict": True,
                    "dedupe_key": f"span {i}-{j}",
                    "payoff_start": None,
                    "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2},
                })
            out["moments"] = moments
        return out


class PipelineUnitTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(
            self.tmp / "proj",
            channels={"alpha.yaml": minimal_channel_yaml("alpha", MAIN_CHANNEL_ID, max_clips_per_run=1)},
        )
        self.app = load_config(root)
        self.ch = self.app.channels["alpha"]
        self.db = DB(self.app.db_path)
        self.db.set_kv("bootstrapped:alpha", "1")
        self.now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)  # 06:30 IST
        self.entries: list[dict] = []
        self.render_calls: list[dict] = []
        self.tts_calls: list[tuple] = []
        self.alert_calls: list[tuple] = []
        self.info_channel_id = MAIN_CHANNEL_ID
        self.info_channels: dict[str, str] = {}
        self.source_video = self.tmp / "source.mp4"
        self.source_video.write_bytes(b"0" * 2048)
        self.yt = SeqYouTube(["YT1", "YT2", "YT3"])

    def tearDown(self):
        self.db.close()
        super().tearDown()

    # ------------------------------------------------------------ fakes
    def fake_rss(self, channel_id):
        if any(e.get("source_channel_id") for e in self.entries):
            return [e for e in self.entries if e.get("source_channel_id") == channel_id]
        return list(self.entries)

    def fake_info(self, url, cache_dir=None, **_kw):
        vid = extract_video_id(url)
        return {
            "video_id": vid,
            "title": f"INDIA SQUARE THE SERIES | 2nd ODI Review {vid}",
            "description": "Review of the second ODI between India and Sri Lanka.",
            "channel_id": self.info_channels.get(vid, self.info_channel_id),
            "tags": ["cricket", "IND vs SL", "Pdoggspeaks", "ODI review", "Team India"],
            "webpage_url": f"https://www.youtube.com/watch?v={vid}",
            "duration": 1777,
        }

    def fake_transcript(self, url, langs, prefer, cache_dir, info=None, channel_id=None):
        return REAL_TR

    def fake_download_audio(self, url, cache_dir):
        raise AssertionError("whisper fallback should not be used in these tests")

    def fake_clip(self, url, start, end, out_path, cache_dir, max_height=1080):
        return self.source_video, 0.0

    def fake_tts(self, text, out_path, voice, rate, pitch):
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"mp3" * 400)
        self.tts_calls.append((text, voice, rate, pitch))
        return p

    def fake_render(self, **kw):
        out = Path(kw["output_path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x" * 4096)
        self.render_calls.append(kw)
        fmt = kw["format_name"]
        intro = 4.0 if (fmt == "commentary_intro" and kw.get("intro_voice_path")) else 0.0
        return {
            "path": str(out), "duration": kw["duration"] + intro, "clip_duration": kw["duration"],
            "intro_duration": intro, "format": fmt, "shots": [{"start": 0, "end": 4}], "qc": {"passed": True},
        }

    def fake_qc(self, path, **kw):
        return {"passed": True, "rows": [], "media": {"width": 1080, "height": 1920, "duration": 32.4}}

    def fake_alert(self, subject, text):
        self.alert_calls.append((subject, text))
        return True

    def make_pipe(self, llm=None, tts_fn=None, real_render=False, **over):
        kwargs = dict(
            llm=llm or WindowedLLM(),
            tts_fn=tts_fn or self.fake_tts,
            fetch_info_fn=self.fake_info,
            transcript_fn=self.fake_transcript,
            download_audio_fn=self.fake_download_audio,
            fetch_clip_fn=self.fake_clip,
            render_fn=None if real_render else self.fake_render,
            yt_client_factory=lambda ch: self.yt,
            rss_fn=self.fake_rss,
            alert_fn=self.fake_alert,
            qc_fn=None if real_render else self.fake_qc,
        )
        kwargs.update(over)
        return Pipeline(self.app, self.db, **kwargs)

    def add_video(self, vid: str, title: str = "New video", source_channel_id: str | None = None) -> None:
        entry = {"video_id": vid, "title": title, "published_at": "2026-12-16T10:00:00+00:00"}
        if source_channel_id:
            entry["source_channel_id"] = source_channel_id
        self.entries.append(entry)

    # ------------------------------------------------------------ tests
    def test_helpers(self):
        self.assertEqual(extract_video_id("https://www.youtube.com/watch?v=abc12345678"), "abc12345678")
        self.assertEqual(extract_video_id("https://youtu.be/abc12345678"), "abc12345678")
        self.assertEqual(extract_video_id("abc12345678"), "abc12345678")

    def test_idle_run_without_new_videos(self):
        self.add_video("vidOLD00001")
        self.db.add_seen("alpha", "vidOLD00001", "old", None, status="skipped")
        res = self.make_pipe().run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "idle")
        self.assertEqual(res["new_videos"], 0)
        self.assertEqual(res["shorts_made"], 0)
        self.assertEqual(self.render_calls, [])
        self.assertEqual(self.db.recent_runs(1)[0]["outcome"], "idle")
        self.assertIsNotNone(self.db.last_checked("alpha"))

    def test_dry_run_pipeline_and_preview_slot_booking(self):
        self.add_video("vidA0000001")
        llm = WindowedLLM()  # shared so each video sees a different transcript window
        res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["shorts_made"], 1)
        self.assertEqual(res["shorts_uploaded"], 0)
        clip = res["clips"][0]
        self.assertEqual(clip["status"], "dry_run")
        self.assertEqual(clip["format"], "hook_card")
        self.assertEqual(clip["publish_at"], "2026-12-17T06:30:00Z")
        self.assertIn("IND vs SL", clip["title"])
        # TTS ran with the channel's voice and settings
        self.assertEqual(len(self.tts_calls), 1)
        self.assertEqual(self.tts_calls[0][1], "en-IN-PrabhatNeural")
        self.assertEqual(self.tts_calls[0][2], "+8%")
        self.assertIn("bowlers", self.tts_calls[0][0])
        self.assertIn("depth", self.tts_calls[0][0])
        # render received the hook voice and blur_frame layout
        rc = self.render_calls[0]
        self.assertEqual(rc["format_name"], "hook_card")
        self.assertEqual(rc["layout"], "blur_frame")
        self.assertIsNotNone(rc["voice_path"])
        self.assertIsNone(rc["intro_voice_path"])
        self.assertEqual(rc["language"], "en")
        self.assertGreater(len(rc["words"]), 10)
        self.assertEqual(rc["words"][0].start < 1.0, True)
        # DB state
        self.assertEqual(self.db.get_video("alpha", "vidA0000001")["status"], "done")
        uploads = self.db.uploads_with_clips("alpha")
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0]["status"], "dry_run")
        self.assertEqual(self.db.quota_used(quota_day(self.now), "alpha"), 0)
        self.assertEqual(self.yt.insert_calls, [])
        # metadata sidecar written next to the render
        sidecar = Path(clip["file"]).with_suffix(".json")
        self.assertTrue(sidecar.exists())
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertIn("▶ Watch the full video: https://www.youtube.com/watch?v=vidA0000001", data["description"])
        self.assertIn("Credit: @test", data["description"])
        self.assertIn("AI voice", data["description"])
        self.assertIn("https://www.youtube.com/watch?v=vidA0000001", data["pinned_comment"])
        self.assertGreaterEqual(len(data["tags"]), 10)
        self.assertIn("width", data["qc"])
        # the clip's metadata JSON records voice usage and format
        meta = json.loads(uploads[0]["meta_json"])
        self.assertTrue(meta["has_synthetic_voice"])
        self.assertEqual(meta["render"]["format"], "hook_card")

        # second new video the same day: dry-run previews the 19:00 slot, real cap untouched
        self.add_video("vidB0000002")
        res2 = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res2["shorts_made"], 1, res2)
        self.assertEqual(res2["clips"][0]["publish_at"], "2026-12-17T13:30:00Z")
        # third: both slots of today are previewed -> next day's 12:00 slot
        self.add_video("vidC0000003")
        res3 = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res3["shorts_made"], 1, res3)
        self.assertEqual(res3["clips"][0]["publish_at"], "2026-12-18T06:30:00Z")
        # real uploads and real quota remain untouched
        self.assertEqual(self.db.uploads_on_local_day("alpha", "2026-12-17", "Asia/Kolkata"), [])
        self.assertEqual(self.db.uploads_on_local_day("alpha", "2026-12-17", "Asia/Kolkata", ("dry_run",)).__len__(), 2)
        self.assertEqual(self.db.quota_used(quota_day(self.now), "alpha"), 0)
        self.assertEqual(len(self.db.uploads_with_clips("alpha")), 3)

    def test_live_upload_schedules_and_enforces_daily_cap(self):
        self.add_video("vidA0000001")
        pipe = self.make_pipe()
        res = pipe.run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["shorts_made"], 1)
        self.assertEqual(res["shorts_uploaded"], 1)
        clip = res["clips"][0]
        self.assertEqual(clip["status"], "scheduled")
        self.assertEqual(clip["youtube_video_id"], "YT1")
        self.assertEqual(clip["publish_at"], "2026-12-17T06:30:00Z")
        # API called with private + publishAt body
        self.assertEqual(len(self.yt.insert_calls), 1)
        body = self.yt.insert_calls[0]["body"]
        self.assertEqual(body["status"]["privacyStatus"], "private")
        self.assertEqual(body["status"]["publishAt"], "2026-12-17T06:30:00Z")
        self.assertIn("▶ Watch the full video: https://www.youtube.com/watch?v=vidA0000001", body["snippet"]["description"])
        # top-level comment with the full-video link was posted
        self.assertEqual(len(self.yt.comment_calls), 1)
        comment_text = self.yt.comment_calls[0]["body"]["snippet"]["topLevelComment"]["snippet"]["textOriginal"]
        self.assertIn("https://www.youtube.com/watch?v=vidA0000001", comment_text)
        # DB + quota
        uploads = self.db.uploads_with_clips("alpha")
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0]["status"], "scheduled")
        self.assertEqual(uploads[0]["quota_units"], 1600)
        self.assertEqual(uploads[0]["youtube_video_id"], "YT1")
        meta = json.loads(uploads[0]["meta_json"])
        self.assertEqual(meta["comment_id"], "COMMENT1")
        used = self.db.quota_used(quota_day(self.now), "alpha")
        self.assertGreaterEqual(used, 1650)
        self.assertEqual(self.db.get_clip(clip["clip_id"])["status"], "scheduled")

        # second video -> 19:00 slot
        self.add_video("vidB0000002")
        res2 = pipe.run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res2["shorts_uploaded"], 1)
        self.assertEqual(res2["clips"][0]["publish_at"], "2026-12-17T13:30:00Z")
        self.assertEqual(res2["clips"][0]["youtube_video_id"], "YT2")

        # third video same day -> daily cap reached, nothing processed or uploaded
        self.add_video("vidC0000003")
        res3 = pipe.run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res3["outcome"], "daily_cap_reached")
        self.assertEqual(res3["shorts_uploaded"], 0)
        self.assertEqual(len(self.yt.insert_calls), 2)
        self.assertEqual(len(self.render_calls), 2)
        self.assertEqual(self.db.get_video("alpha", "vidC0000003")["status"], "new")
        self.assertEqual(len(self.db.uploads_on_local_day("alpha", "2026-12-17", "Asia/Kolkata")), 2)

        # next day: the pending third video gets processed
        tomorrow = datetime(2026, 12, 18, 1, 0, tzinfo=UTC)
        res4 = pipe.run_channel(self.ch, dry_run=False, now=tomorrow)
        self.assertEqual(res4["outcome"], "ok", res4)
        self.assertEqual(res4["clips"][0]["publish_at"], "2026-12-18T06:30:00Z")
        self.assertEqual(res4["clips"][0]["youtube_video_id"], "YT3")

    def test_multi_source_five_per_day_and_per_source_cap(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        src_c = "UCsrcC" + "0" * 18
        root = make_project(self.tmp / "multi", channels={
            "trichy.yaml": minimal_channel_yaml(
                "trichy", max_per_day=5, max_per_source_per_day=2, max_clips_per_run=5,
                slots='["09:00", "11:30", "14:00", "17:00", "20:00"]',
                sources=[(src_a, "@a"), (src_b, "@b"), (src_c, "@c")],
            ),
        })
        app = load_config(root)
        db = DB(app.db_path)
        db.set_kv("bootstrapped:trichy", "1")
        old = (self.app, self.db, self.ch, self.yt, self.info_channels)
        self.app, self.db, self.ch = app, db, app.channels["trichy"]
        self.yt = SeqYouTube(["YTE1", "YTE2", "YTE3", "YTE4", "YTE5"])
        self.info_channels = {
            "vidA0000001": src_a, "vidA0000002": src_a,
            "vidB0000001": src_b, "vidB0000002": src_b,
            "vidC0000001": src_c,
        }
        try:
            for vid, sid in [("vidA0000001", src_a), ("vidA0000002", src_a),
                             ("vidB0000001", src_b), ("vidB0000002", src_b),
                             ("vidC0000001", src_c)]:
                self.add_video(vid, source_channel_id=sid)
            windows = [(10, 15), (17, 28), (1, 11), (24, 34), (14, 20)]
            res = self.make_pipe(llm=WindowedLLM(windows)).run_channel(self.ch, dry_run=False, now=self.now)
            self.assertEqual(res["outcome"], "ok", res)
            self.assertEqual(res["shorts_uploaded"], 5, res)
            counts: dict[str, int] = {}
            for u in self.db.uploads_with_clips("trichy"):
                counts[u["source_channel_id"]] = counts.get(u["source_channel_id"], 0) + 1
            self.assertEqual(counts, {src_a: 2, src_b: 2, src_c: 1})
            # The second A video was deferred without burning an attempt.
            row = self.db.get_video("trichy", "vidA0000002")
            self.assertEqual(row["status"], "new")
            self.assertEqual(row["attempts"], 0)
            # Same-day run stops at the 5/day total cap.
            self.add_video("vidC0000002", source_channel_id=src_c)
            res2 = self.make_pipe(llm=WindowedLLM(windows)).run_channel(self.ch, dry_run=False, now=self.now)
            self.assertEqual(res2["outcome"], "daily_cap_reached")
            self.assertEqual(res2["shorts_uploaded"], 0)
        finally:
            self.db.close()
            self.app, self.db, self.ch, self.yt, self.info_channels = old

    def test_quota_exhausted_blocks_processing_before_download_or_llm(self):
        self.db.add_quota(quota_day(self.now), "alpha", 9000)
        self.add_video("vidA0000001")
        llm = WindowedLLM()
        res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res["outcome"], "failed")
        self.assertEqual(res["shorts_made"], 0)
        self.assertEqual(res["shorts_uploaded"], 0)
        self.assertEqual(llm.calls, [])  # never reached the LLM
        self.assertEqual(self.render_calls, [])
        self.assertEqual(self.yt.insert_calls, [])
        row = self.db.get_video("alpha", "vidA0000001")
        self.assertEqual(row["status"], "failed")
        self.assertIn("quota", row["error"].lower())
        self.assertEqual(self.db.quota_used(quota_day(self.now), "alpha"), 9000)
        # alert was sent for the failed run
        self.assertTrue(any("alpha" in s for s, _ in self.alert_calls))
        # next run retries the video (attempts < 3)
        self.assertEqual(row["attempts"], 1)

    def test_source_channel_guard_refuses_foreign_video(self):
        self.info_channel_id = "UCsomeotherchannel00000000"
        self.add_video("vidA0000001")
        llm = WindowedLLM()
        res = self.make_pipe(llm=llm).run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res["outcome"], "failed")
        self.assertEqual(llm.calls, [])  # transcript/LLM never touched
        row = self.db.get_video("alpha", "vidA0000001")
        self.assertEqual(row["status"], "failed")
        self.assertIn("refusing to clip", row["error"])
        self.assertEqual(self.render_calls, [])

    def test_multi_source_channel_aggregates_feeds_and_accepts_owned_source(self):
        source_b = "UCbeta" + "0" * 18
        self.ch["sources"] = [
            {"channel_id": MAIN_CHANNEL_ID, "handle": "@alpha_src"},
            {"channel_id": source_b, "handle": "@beta_src"},
        ]
        self.ch["source"] = self.ch["sources"][0]
        feeds = {
            MAIN_CHANNEL_ID: [],
            source_b: [{"video_id": "vidA0000001", "title": "B video", "published_at": "2026-12-16T10:00:00+00:00"}],
        }
        requested: list[str] = []

        def rss_fn(cid):
            requested.append(cid)
            return feeds[cid]

        self.info_channel_id = source_b  # video belongs to the second source
        transcript_ids: list[str | None] = []

        def transcript_fn(url, langs, prefer, cache_dir, info=None, channel_id=None):
            transcript_ids.append(channel_id)
            return REAL_TR

        res = self.make_pipe(rss_fn=rss_fn, transcript_fn=transcript_fn).run_channel(
            self.ch, dry_run=True, now=self.now
        )
        self.assertEqual(requested, [MAIN_CHANNEL_ID, source_b])
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["new_videos"], 1)
        self.assertEqual(res["shorts_made"], 1)
        self.assertEqual(transcript_ids, [source_b])
        self.assertEqual(len(self.render_calls), 1)

    def test_multi_source_channel_refuses_unlisted_source(self):
        self.ch["sources"] = [
            {"channel_id": MAIN_CHANNEL_ID, "handle": "@alpha_src"},
            {"channel_id": "UCbeta" + "0" * 18, "handle": "@beta_src"},
        ]
        self.ch["source"] = self.ch["sources"][0]
        self.info_channel_id = "UCgamma" + "0" * 17
        self.add_video("vidA0000001")
        res = self.make_pipe().run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res["outcome"], "failed")
        self.assertIn("refusing to clip", self.db.get_video("alpha", "vidA0000001")["error"])
        self.assertEqual(self.render_calls, [])

    def test_tts_failure_falls_back_to_text_only_format(self):
        def broken_tts(*_a, **_kw):
            raise TTSError("voice service down")

        self.add_video("vidA0000001")
        with mock.patch.object(pipeline_mod, "tts_available", return_value=True):
            res = self.make_pipe(tts_fn=broken_tts).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["outcome"], "ok", res)
        clip = res["clips"][0]
        self.assertEqual(clip["format"], "question_hook")
        rc = self.render_calls[0]
        self.assertEqual(rc["format_name"], "question_hook")
        self.assertIsNone(rc["voice_path"])
        data = json.loads(Path(clip["file"]).with_suffix(".json").read_text(encoding="utf-8"))
        self.assertNotIn("AI voice", data["description"])
        uploads = self.db.uploads_with_clips("alpha")
        meta = json.loads(uploads[0]["meta_json"])
        self.assertFalse(meta["has_synthetic_voice"])

    def test_tts_unavailable_skips_voice_formats(self):
        self.add_video("vidA0000001")
        with mock.patch.object(pipeline_mod, "tts_available", return_value=False):
            res = self.make_pipe(tts_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("TTS must not be called"))).run_channel(
                self.ch, dry_run=True, now=self.now
            )
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["clips"][0]["format"], "question_hook")
        self.assertEqual(self.tts_calls, [])

    def test_comment_failure_does_not_fail_upload(self):
        self.yt.comment_id = ""
        self.yt.commentThreads = lambda: (_ for _ in ()).throw(RuntimeError("comments disabled"))
        self.add_video("vidA0000001")
        res = self.make_pipe().run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res["outcome"], "ok", res)
        uploads = self.db.uploads_with_clips("alpha")
        self.assertEqual(uploads[0]["status"], "scheduled")
        self.assertEqual(uploads[0]["youtube_video_id"], "YT1")
        meta = json.loads(uploads[0]["meta_json"])
        self.assertIn("comment_error", meta)

    def test_retry_never_reuses_an_already_clipped_quote(self):
        self.add_video("vidA0000001")
        first = self.make_pipe(llm=WindowedLLM([(12, 17), (18, 32)])).run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(first["shorts_made"], 1)
        first_quote = self.db.uploads_with_clips("alpha")[0]["quote"]
        # pretend the video was queued again (e.g. a second Short is wanted later): the already-used
        # moment must not be picked again; the next distinct moment is used instead.
        self.db.update_video("alpha", "vidA0000001", status="new")
        now2 = datetime(2026, 12, 17, 2, 0, tzinfo=UTC)
        second = self.make_pipe(llm=WindowedLLM([(12, 17), (18, 32)])).run_channel(self.ch, dry_run=True, now=now2)
        self.assertEqual(second["shorts_made"], 1, second)
        rows = self.db.uploads_with_clips("alpha")
        self.assertEqual(len(rows), 2)
        quotes = [r["quote"] for r in rows]
        self.assertNotEqual(quotes[0], quotes[1])
        self.assertEqual(quotes.count(first_quote), 1)
        self.assertEqual(len(self.db.clip_hashes("alpha")), 2)

    def test_clip_dedupe_hash_blocks_reinsert(self):
        # direct DB contract: same quote on the same channel can only be inserted once
        from shorts_auto.scoring import quote_dedupe_hash

        h = quote_dedupe_hash("India picked six bowlers and lost their depth.")
        kw = dict(channel="alpha", video_id="v1", start_sec=1.0, end_sec=15.0, duration_sec=14.0,
                  quote="India picked six bowlers and lost their depth.", format="hook_card", dedupe_hash=h)
        self.assertIsNotNone(self.db.add_clip(**kw))
        self.assertIsNone(self.db.add_clip(**{**kw, "start_sec": 2.0}))

    def test_force_video_bypasses_rss_and_failures_alert(self):
        # empty RSS feed, force one video directly by URL/ID
        self.entries = []
        res = self.make_pipe().run_channel(self.ch, dry_run=True, force_video="https://youtu.be/vidFORCE001", now=self.now)
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(res["new_videos"], 0)
        self.assertEqual(res["shorts_made"], 1)
        self.assertEqual(self.db.get_video("alpha", "vidFORCE001")["status"], "done")

    def test_video_attempts_cap_marks_failed(self):
        self.add_video("vidBAD00001")
        self.db.add_seen("alpha", "vidBAD00001", "Bad", None, status="failed")
        self.db.update_video("alpha", "vidBAD00001", attempts=3, error="boom")
        # make it pending again to exercise the attempts guard
        self.db.update_video("alpha", "vidBAD00001", status="new")
        res = self.make_pipe().run_channel(self.ch, dry_run=True, now=self.now)
        self.assertEqual(res["shorts_made"], 0)
        row = self.db.get_video("alpha", "vidBAD00001")
        self.assertEqual(row["status"], "failed")
        self.assertIn("too many failed attempts", row["error"])
        self.assertEqual(self.render_calls, [])

    def test_refresh_stats_updates_views_and_spends_one_unit(self):
        self.add_video("vidA0000001")
        pipe = self.make_pipe()
        res = pipe.run_channel(self.ch, dry_run=False, now=self.now)
        self.assertEqual(res["shorts_uploaded"], 1)
        self.yt.stats = {"YT1": {"views": 1234, "likes": 56}}
        before = self.db.quota_used(quota_day(self.now), "alpha")
        out = pipe.refresh_stats(now=self.now)
        self.assertEqual(out["updated"], 1)
        self.assertEqual(out["errors"], [])
        row = self.db.uploads_with_clips("alpha")[0]
        self.assertEqual((row["views"], row["likes"]), (1234, 56))
        self.assertEqual(self.db.quota_used(quota_day(self.now), "alpha"), before + 1)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class PipelineRealRenderTests(unittest.TestCase):
    """End-to-end pipeline on a 15 s sample section: fake network/LLM, real TTS asset, real FFmpeg."""

    @classmethod
    def setUpClass(cls):
        import tempfile

        cls._tmp = tempfile.TemporaryDirectory(prefix="shorts_pipe_real_")
        cls.tmp = Path(cls._tmp.name)
        cls.root = make_project(
            cls.tmp / "proj",
            channels={"alpha.yaml": minimal_channel_yaml("alpha", MAIN_CHANNEL_ID, max_clips_per_run=1)},
        )
        cls.app = load_config(cls.root)
        cls.ch = cls.app.channels["alpha"]
        cls.video = make_synthetic_video(cls.tmp / "sample.mp4", duration=45.0, width=1280, height=720)
        cls.voice = make_synthetic_voice(cls.tmp / "voice.mp3", duration=1.8)
        cls.now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_full_pipeline_on_sample_video(self):
        db = DB(self.app.db_path)
        yt = SeqYouTube(["YTREAL00001"])
        entries = [{"video_id": "vidSAMPLE001", "title": "Sample", "published_at": "2026-12-16T10:00:00+00:00"}]
        db.set_kv("bootstrapped:alpha", "1")
        tts_calls = []

        def tts_fn(text, out_path, voice, rate, pitch):
            tts_calls.append((text, voice))
            return self.voice

        def info_fn(url, cache_dir=None, **_kw):
            return {
                "video_id": "vidSAMPLE001",
                "title": "INDIA SQUARE THE SERIES | 2nd ODI Review | Pdoggspeaks",
                "description": "Review of the second ODI between India and Sri Lanka.",
                "channel_id": MAIN_CHANNEL_ID,
                "tags": ["cricket", "IND vs SL", "Pdoggspeaks", "ODI review", "Team India"],
                "webpage_url": "https://www.youtube.com/watch?v=vidSAMPLE001",
                "duration": 1777,
            }

        pipe = Pipeline(
            self.app, db,
            llm=WindowedLLM([(12, 17)]),
            tts_fn=tts_fn,
            fetch_info_fn=info_fn,
            transcript_fn=lambda *a, **k: REAL_TR,
            download_audio_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no whisper")),
            fetch_clip_fn=lambda *a, **k: (self.video, 0.0),
            render_fn=None,  # real render_short
            qc_fn=None,  # real check_short with loudness
            yt_client_factory=lambda ch: yt,
            rss_fn=lambda cid: entries,
            alert_fn=lambda s, t: True,
        )
        try:
            with mock.patch.object(pipeline_mod, "tts_available", return_value=True):
                res = pipe.run_channel(self.ch, dry_run=False, now=self.now)
            self.assertEqual(res["outcome"], "ok", f"{res.get('errors')} {res.get('clips')}")
            self.assertEqual(res["shorts_uploaded"], 1, res)
            self.assertEqual(len(tts_calls), 1)
            clip = res["clips"][0]
            out = Path(clip["file"])
            self.assertTrue(out.exists(), out)
            self.assertGreater(out.stat().st_size, 100_000)
            media = probe_media(out)
            self.assertEqual((media["width"], media["height"]), (1080, 1920))
            self.assertEqual(media["vcodec"], "h264")
            self.assertEqual(media["acodec"], "aac")
            self.assertGreaterEqual(media["duration"], 30.0)
            self.assertLessEqual(media["duration"], 60.0)
            # upload body carried the metadata, private + publishAt
            self.assertEqual(len(yt.insert_calls), 1)
            body = yt.insert_calls[0]["body"]
            self.assertEqual(body["status"]["privacyStatus"], "private")
            self.assertTrue(body["status"]["publishAt"].endswith("Z"))
            self.assertIn("▶ Watch the full video: https://www.youtube.com/watch?v=vidSAMPLE001", body["snippet"]["description"])
            self.assertIn("AI voice", body["snippet"]["description"])
            self.assertLessEqual(len(body["snippet"]["title"]), 60)
            self.assertTrue(body["snippet"]["tags"])
            # deliverable sidecar + DB + dashboard
            sidecar = out.with_suffix(".json")
            self.assertTrue(sidecar.exists())
            side = json.loads(sidecar.read_text(encoding="utf-8"))
            self.assertEqual(side["format"], "hook_card")
            self.assertGreater(side["qc"]["duration"], 30.0)
            uploads = db.uploads_with_clips("alpha")
            self.assertEqual(uploads[0]["status"], "scheduled")
            self.assertEqual(uploads[0]["youtube_video_id"], "YTREAL00001")
            data = dashboard.write_dashboard(self.app, db, self.now)
            on_disk = json.loads((self.app.docs_dir / "data.json").read_text(encoding="utf-8"))
            self.assertEqual(on_disk["totals"]["uploads"], 1)
            self.assertEqual(on_disk["channels"][0]["recent"][0]["youtube_video_id"], "YTREAL00001")
            self.assertIn("AI voice", on_disk["policy"]["ai_disclosure"])
            self.assertEqual(len(data["chart_7d"]), 7)
            self.assertEqual(data["today"], "2026-12-17")
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
