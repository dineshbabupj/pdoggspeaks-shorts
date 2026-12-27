"""Tests for the dashboard data builder and the CLI."""
from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest import mock

from tests.helpers import TempDirMixin, make_project, minimal_channel_yaml

from shorts_auto import cli, dashboard
from shorts_auto.config import load_config
from shorts_auto.db import DB
from shorts_auto.scheduling import QuotaTracker, quota_day

UTC = timezone.utc


class DashboardTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(self.tmp / "proj", channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        self.app = load_config(root)
        self.db = DB(self.app.db_path)
        self.now = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)  # 19:30 IST

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def _add(self, key, fmt, quote, start=0.0, meta=None):
        cid = self.db.add_clip(channel="alpha", video_id="vidMAIN0001", start_sec=start, end_sec=start + 15, duration_sec=15.0,
                               quote=quote, hook_text="Hook", format=fmt, score=12.3,
                               dedupe_hash=f"hash_{key}", status="rendered",
                               meta_json=json.dumps(meta or {"source_title": "Main video title", "search_phrase": "IND vs SL review"}),
                               created_at="2026-12-16T10:00:00Z")
        return cid

    def _upload(self, cid, publish_at, status, **kw):
        base = dict(clip_id=cid, channel="alpha", video_id="vidMAIN0001", title=f"Title {cid}",
                    publish_at=publish_at, status=status, quota_units=1600 if status in ("scheduled", "uploaded") else 0,
                    uploaded_at="2026-12-16T10:05:00Z")
        base.update(kw)
        return self.db.add_upload(**base)

    def test_dashboard_data_and_file(self):
        c1 = self._add("a", "hook_card", "q1", meta={"source_title": "Main video title", "search_phrase": "IND vs SL review",
                                                     "has_synthetic_voice": True, "main_url": "https://www.youtube.com/watch?v=vidMAIN0001"})
        c2 = self._add("b", "question_hook", "q2", 20.0)
        c3 = self._add("c", "stat_card", "q3", 40.0)
        c4 = self._add("d", "hook_card", "q4", 60.0)
        self._upload(c1, "2026-12-17T06:30:00Z", "scheduled", youtube_video_id="YTAAA1111111")
        self._upload(c2, "2026-12-17T13:30:00Z", "dry_run")
        self._upload(c3, "2026-12-16T06:30:00Z", "uploaded", youtube_video_id="YTBBB2222222", views=500, likes=25)
        self._upload(c4, "2026-12-17T19:00:00Z", "failed", youtube_video_id=None, error="UploadFailed: boom")
        self.db.update_clip(c1, status="scheduled")
        self.db.add_seen("alpha", "vbad", "Bad video", "2026-12-15T10:00:00+00:00", status="failed")
        self.db.update_video("alpha", "vbad", error="NoCaptionsError: none")
        self.db.promote_due_uploads(self.now)
        QuotaTracker(self.db, "alpha").spend(1650, self.now)
        self.db.mark_checked("alpha")
        rid = self.db.start_run("alpha", False)
        self.db.finish_run(rid, started_at="2026-12-17T13:55:00Z", finished_at="2026-12-17T14:00:00Z", outcome="ok",
                           new_videos=1, shorts_made=1, shorts_uploaded=1,
                           details_json=json.dumps({"clips": [{"title": "clip", "status": "scheduled"}]}))

        data = dashboard.build_dashboard_data(self.app, self.db, self.now)
        self.assertEqual(data["timezone"], "Asia/Kolkata")
        self.assertEqual(data["today"], "2026-12-17")
        self.assertEqual(data["generated_at"], "2026-12-17T14:00:00Z")
        self.assertIsNotNone(data["latest_run"])
        t = data["totals"]
        self.assertEqual((t["channels"], t["enabled_channels"]), (1, 1))
        self.assertEqual(t["uploads"], 2)  # scheduled + uploaded (dry_run and failed excluded)
        self.assertEqual(t["clips"], 4)
        self.assertEqual(t["clips_7d"], 4)
        self.assertEqual((t["views"], t["likes"]), (500, 25))
        self.assertEqual((t["short_today"], t["cap_today"]), (1, 2))
        self.assertEqual(t["runs_today"], 1)

        ch = data["channels"][0]
        self.assertEqual(ch["name"], "alpha")
        self.assertEqual(ch["display_name"], "Test Channel")
        self.assertEqual(len(ch["sources"]), 1)
        for key, val in ch["source"].items():
            self.assertEqual(ch["sources"][0][key], val)
        self.assertEqual(ch["sources"][0]["shorts_today"], 1)
        self.assertEqual(ch["sources"][0]["cap_today"], 0)
        self.assertEqual(ch["shorts_today"], 1)
        self.assertEqual(ch["cap_today"], 2)
        self.assertEqual(ch["source_cap_today"], 0)
        self.assertEqual(ch["slots"], ["12:00", "19:00"])
        self.assertEqual(ch["totals"], {"uploads": 2, "clips": 4, "clips_7d": 4, "views": 500, "likes": 25})
        self.assertEqual(ch["quota"]["used"], 1650)
        self.assertEqual(ch["quota"]["remaining"], 8350)
        self.assertEqual(len(ch["planned_today"]), 1)
        self.assertEqual(ch["planned_today"][0]["format"], "question_hook")
        self.assertEqual(len(ch["recent"]), 4)
        by_id = {r["id"]: r for r in ch["recent"]}
        self.assertEqual(by_id[c1]["status_label"], "Published")  # publishAt 06:30Z has passed at 14:00Z -> promote? no: status still 'scheduled'
        self.assertEqual(by_id[c1]["youtube_url"], "https://youtube.com/shorts/YTAAA1111111")
        self.assertTrue(by_id[c1]["has_synthetic_voice"])
        self.assertEqual(by_id[c1]["main_url"], "https://www.youtube.com/watch?v=vidMAIN0001")
        self.assertEqual(by_id[c2]["status_label"], "Dry run - not uploaded")
        self.assertEqual(by_id[c3]["status_label"], "Published")
        self.assertEqual(by_id[c3]["views"], 500)
        self.assertEqual(by_id[c4]["status_label"], "Failed")
        self.assertIn("boom", by_id[c4]["error"])
        self.assertEqual(by_id[c4]["format"], "hook_card")
        # failures list contains both the failed upload and the failed video
        kinds = {f["kind"] for f in data["failures"]}
        self.assertEqual(kinds, {"upload", "video"})
        self.assertEqual(len(ch["failures"]), 2)
        # 7-day chart ends today, yesterday has the published upload with 500 views, today has the scheduled one
        self.assertEqual(len(data["chart_7d"]), 7)
        self.assertEqual(data["chart_7d"][-1]["date"], "2026-12-17")
        self.assertEqual(data["chart_7d"][-1]["uploads"], 1)
        self.assertEqual(data["chart_7d"][-2]["date"], "2026-12-16")
        self.assertEqual((data["chart_7d"][-2]["uploads"], data["chart_7d"][-2]["views"]), (1, 500))
        self.assertEqual(data["chart_7d"][-2]["label"], "Wed")
        # next slots after 19:30 IST start tomorrow (today's cap is reached and slots passed)
        self.assertEqual(len(ch["next_slots"]), 4)
        self.assertTrue(ch["next_slots"][0]["local"].startswith("2026-12-18"), ch["next_slots"])
        # runs
        self.assertEqual(len(data["runs"]), 1)
        run = data["runs"][0]
        self.assertEqual((run["channel"], run["outcome"], run["shorts_made"], run["shorts_uploaded"]), ("alpha", "ok", 1, 1))
        self.assertAlmostEqual(run["duration_sec"], 300.0, delta=1.0)
        self.assertEqual(run["clips"], [{"title": "clip", "status": "scheduled"}])
        self.assertFalse(run["dry_run"])
        # quota list
        self.assertEqual(len(data["quota"]), 1)
        self.assertEqual(data["quota"][0]["project"], "alpha")
        # policy text mentions AI disclosure
        self.assertIn("AI voice", data["policy"]["ai_disclosure"])

        written = dashboard.write_dashboard(self.app, self.db, self.now)
        on_disk = json.loads((self.app.docs_dir / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["generated_at"], written["generated_at"])
        self.assertEqual(on_disk["totals"]["uploads"], 2)

    def test_empty_dashboard_is_valid(self):
        data = dashboard.build_dashboard_data(self.app, self.db, self.now)
        self.assertEqual(data["totals"]["uploads"], 0)
        self.assertEqual(data["totals"]["clips"], 0)
        self.assertEqual(data["failures"], [])
        self.assertIsNone(data["latest_run"])
        self.assertEqual(len(data["channels"]), 1)
        self.assertEqual(len(data["chart_7d"]), 7)
        self.assertTrue(all(c["uploads"] == 0 for c in data["chart_7d"]))
        self.assertEqual(data["channels"][0]["next_slots"][0]["local"], "2026-12-18 12:00")

    def test_dashboard_lists_all_sources_for_multi_source_channel(self):
        src_a = "UCsrcA" + "0" * 18
        src_b = "UCsrcB" + "0" * 18
        root = make_project(self.tmp / "multi", channels={
            "multi.yaml": minimal_channel_yaml("multi", sources=[(src_a, "@source_a"), (src_b, "@source_b")]),
        })
        app = load_config(root)
        db = DB(":memory:")
        try:
            data = dashboard.build_dashboard_data(app, db, self.now)
        finally:
            db.close()
        ch = data["channels"][0]
        self.assertEqual(ch["source"]["channel_id"], src_a)
        self.assertEqual([s["channel_id"] for s in ch["sources"]], [src_a, src_b])
        self.assertEqual(ch["sources"][1]["handle"], "@source_b")
        self.assertEqual(ch["sources"][1]["url"], f"https://www.youtube.com/channel/{src_b}")

    def test_promote_due_uploads_reflected(self):
        c1 = self._add("a", "hook_card", "q1")
        self._upload(c1, "2026-12-17T06:30:00Z", "scheduled", youtube_video_id="YTAAA1111111")
        self.assertEqual(self.db.promote_due_uploads(self.now), 1)
        ch = dashboard.build_dashboard_data(self.app, self.db, self.now)["channels"][0]
        self.assertEqual(ch["recent"][0]["status"], "uploaded")
        self.assertEqual(ch["recent"][0]["status_label"], "Published")
        # promote_due_uploads does not double count: now booked slots still exclude the taken slot
        self.assertIn("2026-12-17T06:30:00Z", self.db.booked_publish_times("alpha"))


class CliTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = make_project(self.tmp / "proj")  # real config.yaml + pdoggspeaks.yaml
        self._env = mock.patch.dict(os.environ, {
            "OPENCODE_API_KEY": "oc_sk_test", "YT_REFRESH_TOKEN_PDOGGSPEAKS": "tok",
            "YT_CLIENT_ID": "cid", "YT_CLIENT_SECRET": "sec",
        })
        self._env.start()

    def tearDown(self):
        self._env.stop()
        super().tearDown()

    def _run(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--root", str(self.root), *argv])
        return code, buf.getvalue()

    def test_check_config_ok_with_env(self):
        code, out = self._run("check-config")
        self.assertEqual(code, 0)
        self.assertIn("pdoggspeaks", out)
        self.assertIn("deepseek-v4.1-flash-free", out)
        self.assertIn("refresh_token=set", out)
        self.assertIn("ffmpeg: found", out)
        self.assertNotIn("PROBLEM", out)

    def test_check_config_reports_missing_env(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code, out = self._run("check-config")
        self.assertEqual(code, 0)  # problems list only covers config file issues
        self.assertIn("MISSING (YT_REFRESH_TOKEN_PDOGGSPEAKS)", out)
        self.assertIn("OPENCODE_API_KEY MISSING", out)

    def test_check_config_and_list_channels_show_all_sources(self):
        code, out = self._run("check-config")
        self.assertEqual(code, 0)
        joined = "UCGupctr_Cwu_fRgJFHBcmcw,UCuJmg9Gw1uO-JGVLk9iACDw,UCOYIUzi3QFBhxKWBQL-NbBA"
        self.assertIn(f"trichy360students: source={joined}", out)
        self.assertIn("MISSING (YT_REFRESH_TOKEN_TRICHY360STUDENTS)", out)
        code, out = self._run("list-channels")
        self.assertEqual(code, 0)
        self.assertIn(f"src={joined}", out)

    def test_detect_uses_all_sources_of_trichy_channel(self):
        entries_by_src = {
            "UCGupctr_Cwu_fRgJFHBcmcw": [{"video_id": "vidA", "title": "A", "published_at": "2026-12-16T10:00:00+00:00"}],
            "UCuJmg9Gw1uO-JGVLk9iACDw": [{"video_id": "vidB", "title": "B", "published_at": "2026-12-17T10:00:00+00:00"}],
            "UCOYIUzi3QFBhxKWBQL-NbBA": [{"video_id": "vidC", "title": "C", "published_at": "2026-12-18T10:00:00+00:00"}],
        }
        seen: list[str] = []

        def fake_rss(cid):
            seen.append(cid)
            return entries_by_src[cid]

        with mock.patch.object(cli, "fetch_rss", side_effect=fake_rss):
            code, out = self._run("detect", "--channel", "trichy360students")
        self.assertEqual(code, 0)
        self.assertEqual(seen, list(entries_by_src))
        self.assertIn("3 in feed, 3 new, 0 bootstrap-skipped", out)
        self.assertIn("NEW vidC", out)
        self.assertEqual(out.count("NEW "), 3)

    def test_list_channels_and_init_db_and_dashboard(self):
        code, out = self._run("list-channels")
        self.assertEqual(code, 0)
        self.assertIn("pdoggspeaks", out)
        self.assertIn("enabled", out)
        self.assertIn("UCDA9RcW2ftEWIh5wS6dkhJA", out)
        code, out = self._run("init-db")
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "state" / "db.sqlite").exists())
        code, out = self._run("dashboard")
        self.assertEqual(code, 0)
        data = json.loads((self.root / "docs" / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(data["channels"][0]["name"], "pdoggspeaks")
        self.assertEqual(data["channels"][0]["source"]["channel_id"], "UCDA9RcW2ftEWIh5wS6dkhJA")

    def test_run_passes_arguments_and_reports_summary(self):
        captured = {}

        def fake_run_all(app, **kw):
            captured.update(kw)
            captured["app"] = app
            return {
                "results": [{"channel": "pdoggspeaks", "outcome": "ok", "new_videos": 1, "shorts_made": 1,
                             "shorts_uploaded": 0, "errors": [], "clips": [
                                 {"status": "dry_run", "format": "hook_card", "title": "T", "publish_at": "2026-12-17T06:30:00Z"}]}],
                "stats": None,
            }

        with mock.patch.object(cli, "run_all", side_effect=fake_run_all):
            code, out = self._run("run", "--dry-run", "--channel", "pdoggspeaks", "--video", "iiYEKPnGQpU")
        self.assertEqual(code, 0)
        self.assertTrue(captured["dry_run"])
        self.assertEqual(captured["names"], ["pdoggspeaks"])
        self.assertEqual(captured["force_video"], "iiYEKPnGQpU")
        self.assertIn("pdoggspeaks: ok", out)
        self.assertIn("[dry_run] hook_card", out)

    def test_run_returns_error_code_on_failed_channel_and_unknown_channel(self):
        def fake_run_all(app, **kw):
            return {"results": [{"channel": "pdoggspeaks", "outcome": "failed", "new_videos": 0, "shorts_made": 0,
                                 "shorts_uploaded": 0, "errors": ["x"], "clips": []}], "stats": None}

        with mock.patch.object(cli, "run_all", side_effect=fake_run_all):
            code, out = self._run("run", "--dry-run")
        self.assertEqual(code, 1)
        code, out = self._run("run", "--channel", "nope", "--dry-run")
        self.assertEqual(code, 2)

    def test_detect_prints_new_videos(self):
        entries = [
            {"video_id": "vid1", "title": "First", "published_at": "2026-12-16T10:00:00+00:00"},
            {"video_id": "vid2", "title": "Second", "published_at": "2026-12-15T10:00:00+00:00"},
        ]
        with mock.patch.object(cli, "fetch_rss", return_value=entries):
            code, out = self._run("detect")
        self.assertEqual(code, 0)
        self.assertIn("2 in feed", out)
        self.assertIn("0 new", out)  # first check bootstraps the backlog
        entries.insert(0, {"video_id": "vid3", "title": "Third", "published_at": "2026-12-17T10:00:00+00:00"})
        with mock.patch.object(cli, "fetch_rss", return_value=entries):
            code, out = self._run("detect")
        self.assertIn("1 new", out)
        self.assertIn("NEW vid3", out)


class CrosspostCliCheckTests(TempDirMixin, unittest.TestCase):
    def _yaml(self, name: str, suffix: str) -> str:
        return minimal_channel_yaml(
            name,
            source_id=f"UCsrc{name}",
            extra=(
                "crosspost:\n"
                "  enabled: true\n"
                "  facebook:\n"
                f"    page_id_secret: META_PAGE_ID_{suffix}\n"
                f"    token_secret: META_PAGE_ACCESS_TOKEN_{suffix}\n"
                "  instagram:\n"
                f"    user_id_secret: META_IG_USER_ID_{suffix}\n"
                f"    token_secret: META_PAGE_ACCESS_TOKEN_{suffix}\n"
            ),
        )

    def _info(self, suffix: str) -> dict:
        return {
            "page_name": f"Page {suffix}", "page_id": f"page{suffix}", "page_id_matches": True,
            "ig_username": f"ig_{suffix.lower()}", "ig_id": f"ig{suffix}", "ig_account_type": "BUSINESS",
            "linked": True, "professional": True,
        }

    def test_check_reports_each_channels_secret_names_and_missing_does_not_block_other(self):
        root = make_project(self.tmp / "proj", channels={
            "alpha_missing.yaml": self._yaml("alpha_missing", "ALPHA"),
            "beta_ready.yaml": self._yaml("beta_ready", "BETA"),
        })
        env = {
            "META_PAGE_ID_BETA": "pageBETA",
            "META_PAGE_ACCESS_TOKEN_BETA": "tokBETA",
            "META_IG_USER_ID_BETA": "igBETA",
        }
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(cli.crosspost, "verify_credentials", return_value=self._info("BETA")) as verify:
            with redirect_stdout(buf):
                code = cli.main(["--root", str(root), "crosspost", "--check"])
        out = buf.getvalue()
        self.assertEqual(code, 1)
        self.assertIn(
            "alpha_missing: missing secrets: META_PAGE_ID_ALPHA, META_PAGE_ACCESS_TOKEN_ALPHA, META_IG_USER_ID_ALPHA",
            out,
        )
        self.assertIn("/data/shorts/secrets.env", out)
        self.assertIn(
            "beta_ready: Page 'Page BETA' (pageBETA) page_id_matches=True | "
            "IG @ig_beta (igBETA) type=BUSINESS linked=True professional=True "
            "[secrets: META_PAGE_ID_BETA, META_PAGE_ACCESS_TOKEN_BETA, META_IG_USER_ID_BETA]",
            out,
        )
        verify.assert_called_once()
        self.assertEqual(verify.call_args.args[0].name, "beta_ready")

    def test_check_passes_when_both_channels_ready(self):
        root = make_project(self.tmp / "proj", channels={
            "alpha.yaml": self._yaml("alpha", "ALPHA"),
            "beta.yaml": self._yaml("beta", "BETA"),
        })
        env = {}
        for suffix in ("ALPHA", "BETA"):
            env[f"META_PAGE_ID_{suffix}"] = f"page{suffix}"
            env[f"META_PAGE_ACCESS_TOKEN_{suffix}"] = f"tok{suffix}"
            env[f"META_IG_USER_ID_{suffix}"] = f"ig{suffix}"
        infos = [self._info("ALPHA"), self._info("BETA")]
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(cli.crosspost, "verify_credentials", side_effect=infos) as verify:
            with redirect_stdout(buf):
                code = cli.main(["--root", str(root), "crosspost", "--check"])
        out = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertEqual(verify.call_count, 2)
        self.assertIn("alpha: Page 'Page ALPHA'", out)
        self.assertIn("beta: Page 'Page BETA'", out)

    def test_dashboard_uses_per_channel_secret_names(self):
        root = make_project(self.tmp / "proj", channels={
            "savukku.yaml": self._yaml("savukku", "SAVUKKU"),
            "pdoggspeaks.yaml": self._yaml("pdoggspeaks", "PDOGGSPEAKS"),
        })
        app = load_config(root)
        db = DB(":memory:")
        try:
            with mock.patch.dict(os.environ, {"META_PAGE_ID_SAVUKKU": "pS"}, clear=True):
                data = dashboard.build_dashboard_data(app, db, datetime(2026, 12, 18, 7, 0, tzinfo=UTC))
        finally:
            db.close()
        by_name = {c["name"]: c["crosspost"] for c in data["channels"]}
        self.assertEqual(
            by_name["savukku"]["missing_secrets"],
            ["META_PAGE_ACCESS_TOKEN_SAVUKKU", "META_IG_USER_ID_SAVUKKU"],
        )
        self.assertEqual(
            by_name["savukku"]["required_secrets"],
            ["META_PAGE_ID_SAVUKKU", "META_PAGE_ACCESS_TOKEN_SAVUKKU", "META_IG_USER_ID_SAVUKKU"],
        )
        self.assertEqual(
            by_name["pdoggspeaks"]["required_secrets"],
            ["META_PAGE_ID_PDOGGSPEAKS", "META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS", "META_IG_USER_ID_PDOGGSPEAKS"],
        )
        self.assertEqual(len(by_name["pdoggspeaks"]["missing_secrets"]), 3)


if __name__ == "__main__":
    unittest.main()
