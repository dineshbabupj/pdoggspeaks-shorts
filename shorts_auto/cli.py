"""Command-line entry point: python -m shorts_auto <command>."""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from . import __version__, crosspost, dashboard, styles
from .config import ConfigError, channel_source_ids, load_config, validate_config
from .db import DB
from .detect import detect_new_videos, fetch_channel_entries, fetch_rss
from .pipeline import Pipeline, run_all
from .util import iso, now_utc

log = logging.getLogger("shorts_auto")


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("urllib3", "youtube_dl", "yt_dlp", "faster_whisper", "httpx", "googleapiclient"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _root(arg: str | None) -> Path:
    return Path(arg or os.environ.get("SHORTS_ROOT") or ".").resolve()


def cmd_run(args: argparse.Namespace) -> int:
    app = load_config(_root(args.root))
    issues = validate_config(app)
    for issue in issues:
        log.warning("config: %s", issue)
    if not app.enabled_channels(args.channel):
        log.error("No enabled channels selected.")
        return 1
    style = getattr(args, "style", None)
    if style:
        try:
            styles.get_style(style)
        except ValueError as exc:
            log.error("Unknown --style: %s", exc)
            return 2
    out = run_all(
        app,
        names=args.channel,
        dry_run=args.dry_run,
        force_video=args.video,
        now=now_utc(),
        style=style,
    )
    print("")
    print("=== Run summary ===")
    for r in out["results"]:
        print(
            f"  {r['channel']}: {r['outcome']} | new videos: {r['new_videos']} | "
            f"Shorts made: {r['shorts_made']} | uploaded: {r['shorts_uploaded']}"
            + (f" | errors: {len(r['errors'])}" if r["errors"] else "")
        )
        for c in r.get("clips", []):
            print(f"    - [{c.get('status')}] {c.get('format')} / {c.get('style')}: {c.get('title')} (publish {c.get('publish_at')})")
            if c.get("error"):
                print(f"      error: {c['error']}")
        for e in r.get("errors", [])[:5]:
            print(f"    ! {e}")
    if out.get("stats"):
        print(f"  stats refresh: updated {out['stats']['updated']} uploads")
    if out.get("crossposts"):
        cp = out["crossposts"]
        print(
            f"  cross-posts: posted {cp.get('posted', 0)} | pending {cp.get('pending', 0)} | "
            f"failed {cp.get('failed', 0)}"
        )
        for e in cp.get("errors", [])[:5]:
            print(f"    ! {e}")
    print(f"  dashboard: {app.docs_dir / 'data.json'}")
    return 1 if any(r["outcome"] == "failed" for r in out["results"]) else 0


def cmd_crosspost(args: argparse.Namespace) -> int:
    app = load_config(_root(args.root))
    if getattr(args, "check", False):
        rc = 0
        for ch in app.enabled_channels(args.channel):
            if not crosspost.crosspost_enabled(ch):
                print(f"{ch.name}: cross-post disabled")
                continue
            missing = crosspost.missing_secrets(ch)
            secret_names = crosspost.required_secrets(ch)
            if missing:
                print(
                    f"{ch.name}: missing secrets: {', '.join(missing)} "
                    f"(channel env names: {', '.join(secret_names)}; set them in /data/shorts/secrets.env)"
                )
                rc = 1
                continue
            try:
                info = crosspost.verify_credentials(ch)
            except Exception as exc:
                print(f"{ch.name}: check FAILED: {exc} (channel env names: {', '.join(secret_names)})")
                rc = 1
                continue
            print(
                f"{ch.name}: Page '{info.get('page_name')}' ({info.get('page_id')}) "
                f"page_id_matches={info.get('page_id_matches')} | "
                f"IG @{info.get('ig_username') or '?'} ({info.get('ig_id')}) "
                f"type={info.get('ig_account_type')} linked={info.get('linked')} professional={info.get('professional')} "
                f"[secrets: {', '.join(secret_names)}]"
            )
            if not (info.get("page_id_matches") and info.get("professional") and info.get("linked") is not False):
                rc = 1
        return rc
    db = DB(app.db_path)
    try:
        if args.retry_failed:
            names = args.channel or list(app.channels)
            reset = sum(db.reset_failed_crossposts(name) for name in names)
            print(f"Reset {reset} failed cross-post(s) to pending")
        res = crosspost.run_due(app, db, names=args.channel, now=now_utc())
        for ch in res["channels"]:
            print(f"{ch['channel']}: posted={ch['posted']} failed={ch['failed']} pending={ch['pending']}")
            for e in ch["errors"]:
                print(f"  ! {e}")
        dashboard.write_dashboard(app, db, now_utc())
        return 1 if res["failed"] else 0
    finally:
        db.close()


def cmd_detect(args: argparse.Namespace) -> int:
    app = load_config(_root(args.root))
    db = DB(app.db_path)
    try:
        for ch in app.enabled_channels(args.channel):
            entries = fetch_channel_entries(ch, rss_fn=fetch_rss)
            det = detect_new_videos(db, ch, entries)
            db.mark_checked(ch.name)
            print(f"{ch.name}: {len(entries)} in feed, {det['new_videos']} new, {det['bootstrap_skipped']} bootstrap-skipped")
            for e in entries:
                row = db.get_video(ch.name, e["video_id"])
                if row and row["status"] == "new":
                    print(f"  NEW {e['video_id']} | {e['published_at']} | {e['title']}")
    finally:
        db.close()
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    app = load_config(_root(args.root))
    db = DB(app.db_path)
    try:
        dashboard.write_dashboard(app, db, now_utc())
    finally:
        db.close()
    print(f"Wrote {app.docs_dir / 'data.json'}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    app = load_config(_root(args.root))
    db = DB(app.db_path)
    try:
        pipe = Pipeline(app, db)
        res = pipe.refresh_stats(now=now_utc())
        dashboard.write_dashboard(app, db, now_utc())
    finally:
        db.close()
    print(f"Stats updated: {res['updated']} uploads")
    for e in res["errors"]:
        print(f"  ! {e}")
    return 1 if res["errors"] else 0


def cmd_check_config(args: argparse.Namespace) -> int:
    app = load_config(_root(args.root))
    problems = validate_config(app)
    print(f"Root: {app.root}")
    print(f"Channels: {', '.join(app.channels) or '(none)'}")
    for name, ch in app.channels.items():
        if not ch.enabled:
            print(f"  - {name}: disabled")
            continue
        def present(key: str) -> str:
            env_name = ch.get_path(key)
            return "set" if env_name and os.environ.get(str(env_name)) else f"MISSING ({env_name})"
        cp_status = "off"
        if crosspost.crosspost_enabled(ch):
            missing = crosspost.missing_secrets(ch)
            cp_status = "ready (" + ",".join(crosspost.crosspost_platforms(ch)) + ")" if not missing else "waiting for " + ",".join(missing)
        src_ids = channel_source_ids(ch)
        src_display = ",".join(src_ids) or str(ch.get_path("source.channel_id") or "")
        cap_text = f"cap={ch.max_per_day}/day"
        if ch.max_per_source_per_day:
            cap_text += f" per-source={ch.max_per_source_per_day}/day"
        print(f"  - {name}: source={src_display} slots={ch.slots} {cap_text} "
              f"refresh_token={present('destination.refresh_token_secret')} "
              f"client_id={present('destination.client_id_secret')} client_secret={present('destination.client_secret_secret')} "
              f"crosspost={cp_status}")
    key_env = app.llm.get("api_key_env", "OPENCODE_API_KEY")
    print(f"LLM: {app.llm.get('model')} at {app.llm.get('base_url')} -> {key_env} {'set' if os.environ.get(str(key_env)) else 'MISSING'}")
    import shutil
    for binary in ("ffmpeg", "ffprobe"):
        print(f"  {binary}: {'found' if shutil.which(binary) else 'MISSING'}")
    try:
        import edge_tts  # noqa: F401
        print("  edge-tts: installed")
    except Exception:
        print("  edge-tts: not installed (voice formats will fall back to text cards)")
    for p in problems:
        print(f"  PROBLEM: {p}")
    return 1 if problems else 0


def cmd_list_channels(args: argparse.Namespace) -> int:
    app = load_config(_root(args.root))
    for name, ch in app.channels.items():
        state = "enabled" if ch.enabled else "disabled"
        st = styles.styles_summary(ch)
        rot = ",".join(f"{k}={v}" for k, v in st["slot_rotation"].items())
        src_display = ",".join(channel_source_ids(ch)) or str(ch.get_path("source.channel_id") or "")
        cap_text = f"cap={ch.max_per_day}/day"
        if ch.max_per_source_per_day:
            cap_text += f" per_source={ch.max_per_source_per_day}/day"
        print(f"{name:24} {state:8} lang={ch.language} src={src_display} "
              f"slots={','.join(ch.slots)} {cap_text} layout={ch.get_path('reframe.layout')} "
              f"style={st['default']}{'+rotation' if st['enabled'] else ''}"
              + (f" ({rot})" if rot else ""))
    return 0


def cmd_init_db(args: argparse.Namespace) -> int:
    app = load_config(_root(args.root))
    db = DB(app.db_path)
    db.close()
    print(f"Initialised {app.db_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="shorts-auto", description="Multi-channel YouTube Shorts automation pipeline")
    p.add_argument("--version", action="version", version=f"shorts-auto {__version__}")
    p.add_argument("--root", default=None, help="Project root (default: current directory or SHORTS_ROOT)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="Detect -> analyse -> render -> schedule/upload, then refresh the dashboard")
    r.add_argument("--channel", action="append", help="Channel name from channels/*.yaml (repeatable; default: all enabled)")
    r.add_argument("--dry-run", action="store_true", help="Render Shorts and plan slots without uploading")
    r.add_argument("--video", default=None, help="Force-process one specific main-channel video (ID or URL); useful with --dry-run for a sample")
    r.add_argument("--style", default=None,
                   help="Force one edit style for this run (" + ", ".join(styles.style_names()) + "); overrides config rotation")
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("detect", help="Poll RSS feeds and record new videos (no LLM, no rendering)")
    d.add_argument("--channel", action="append")
    d.set_defaults(func=cmd_detect)

    dash = sub.add_parser("dashboard", help="Rebuild docs/data.json from the state DB")
    dash.set_defaults(func=cmd_dashboard)

    s = sub.add_parser("stats", help="Refresh views/likes for uploaded Shorts from the YouTube Data API")
    s.set_defaults(func=cmd_stats)

    cp = sub.add_parser("crosspost", help="Post due Facebook/Instagram cross-posts from the state DB")
    cp.add_argument("--channel", action="append", help="Channel name from channels/*.yaml (repeatable; default: all enabled)")
    cp.add_argument("--retry-failed", action="store_true", help="Reset failed cross-posts to pending before processing")
    cp.add_argument("--check", action="store_true", help="Only verify the Meta Page token and linked Instagram account (read-only)")
    cp.set_defaults(func=cmd_crosspost)

    c = sub.add_parser("check-config", help="Validate config and report missing env vars / binaries")
    c.set_defaults(func=cmd_check_config)

    sub.add_parser("list-channels", help="List configured channels").set_defaults(func=cmd_list_channels)
    sub.add_parser("init-db", help="Create the SQLite state database").set_defaults(func=cmd_init_db)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(getattr(args, "verbose", False))
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        log.error("Configuration error: %s", exc)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
