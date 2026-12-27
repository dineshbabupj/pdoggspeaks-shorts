"""Build docs/data.json for the static GitHub Pages dashboard."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from . import crosspost as crosspost_mod
from . import styles as styles_mod
from .config import channel_sources
from .db import DB, REAL_UPLOAD_STATUSES
from .scheduling import QuotaTracker, upcoming_slots
from .util import (
    atomic_write_json,
    get_tz,
    iso,
    local_date,
    local_day_bounds_utc,
    now_utc,
    parse_iso,
    to_utc,
)


def fmt_local(dt: datetime | str | None, tz_name: str) -> str:
    if isinstance(dt, str) or dt is None:
        dt = parse_iso(dt) if isinstance(dt, str) else None
    if dt is None:
        return ""
    return to_utc(dt).astimezone(get_tz(tz_name)).strftime("%d %b %Y, %I:%M %p").replace(" 0", " ")


def _row_style(row: dict[str, Any], meta: dict[str, Any] | None = None) -> str:
    """Edit style for an upload row (legacy rows without one display news_clean)."""
    style = str(row.get("style") or "").strip()
    if not style:
        if meta is None:
            try:
                meta = json.loads(row.get("meta_json") or "{}")
            except ValueError:
                meta = {}
        render = meta.get("render") if isinstance(meta, dict) else None
        if isinstance(render, dict):
            style = str(render.get("style") or "").strip()
    style = style or styles_mod.DEFAULT_STYLE
    try:
        styles_mod.get_style(style)
    except ValueError:
        style = styles_mod.DEFAULT_STYLE
    return style


def _public_upload(
    row: dict[str, Any],
    now: datetime,
    tz_name: str,
    main_handle: str = "",
    crossposts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta = {}
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError:
        meta = {}
    style = _row_style(row, meta if isinstance(meta, dict) else {})
    style_label = str(styles_mod.get_style(style).get("label") or style)
    status = row.get("status")
    publish_at = parse_iso(row.get("publish_at"))
    if status == "dry_run":
        status_label = "Dry run - not uploaded"
    elif status == "scheduled" and publish_at and publish_at <= now:
        status_label = "Publishing now"
    elif status == "scheduled":
        status_label = "Scheduled"
    elif status == "uploaded":
        status_label = "Published"
    elif status == "failed":
        status_label = "Failed"
    else:
        status_label = str(status)
    yt_id = row.get("youtube_video_id") or ""
    src_id = row.get("source_video_id") or row.get("video_id") or ""
    return {
        "id": row.get("id"),
        "title": row.get("title") or "",
        "youtube_video_id": yt_id,
        "youtube_url": f"https://youtube.com/shorts/{yt_id}" if yt_id else "",
        "status": status,
        "status_label": status_label,
        "publish_at": row.get("publish_at"),
        "publish_at_local": fmt_local(row.get("publish_at"), tz_name),
        "uploaded_at_local": fmt_local(row.get("uploaded_at"), tz_name),
        "format": row.get("format") or "",
        "style": style,
        "style_label": style_label,
        "source_title": meta.get("source_title") or "",
        "source_video_id": src_id,
        "source_channel_id": row.get("source_channel_id") or "",
        "source_url": f"https://www.youtube.com/watch?v={src_id}" if src_id else "",
        "quote": row.get("quote") or "",
        "hook": row.get("hook_text") or "",
        "search_phrase": meta.get("search_phrase") or "",
        "views": row.get("views"),
        "likes": row.get("likes"),
        "error": row.get("error"),
        "has_synthetic_voice": bool(meta.get("has_synthetic_voice")),
        "main_url": meta.get("main_url") or (f"https://www.youtube.com/watch?v={src_id}" if src_id else ""),
        "crossposts": crossposts or {},
    }


def _run_public(row: dict[str, Any], tz_name: str) -> dict[str, Any]:
    start, end = parse_iso(row.get("started_at")), parse_iso(row.get("finished_at"))
    dur = round((end - start).total_seconds(), 1) if start and end else None
    details = {}
    try:
        details = json.loads(row.get("details_json") or "{}")
    except ValueError:
        details = {}
    return {
        "id": row.get("id"),
        "channel": row.get("channel"),
        "dry_run": bool(row.get("dry_run")),
        "started_at": row.get("started_at"),
        "started_local": fmt_local(row.get("started_at"), tz_name),
        "duration_sec": dur,
        "outcome": row.get("outcome") or "running",
        "new_videos": row.get("new_videos") or 0,
        "shorts_made": row.get("shorts_made") or 0,
        "shorts_uploaded": row.get("shorts_uploaded") or 0,
        "error": row.get("error"),
        "clips": details.get("clips", []),
    }


def _run_minutes(rows: list[dict[str, Any]]) -> float:
    total = 0.0
    for r in rows:
        a, b = parse_iso(r.get("started_at")), parse_iso(r.get("finished_at"))
        if a and b:
            total += max(0.0, (b - a).total_seconds())
    return round(total / 60.0, 1)


def build_weekly_report(app: Any, db: DB, now: datetime | None = None) -> dict[str, Any]:
    """Last-7-days report: uploads, failures, views/likes and GitHub Actions minutes used."""
    now = to_utc(now or now_utc())
    since = now - timedelta(days=7)
    channels_out: list[dict[str, Any]] = []
    fails_all = db.failures(200)
    runs_all = db.runs_since(since)
    for ch in app.channels.values():
        name = ch.name
        rows = db.uploads_between(name, since, now + timedelta(seconds=1), REAL_UPLOAD_STATUSES)
        fails = [
            f for f in fails_all
            if f.get("channel") == name and (parse_iso(f.get("at")) or now) >= since
        ]
        runs = [r for r in runs_all if r.get("channel") == name]
        channels_out.append(
            {
                "name": name,
                "display_name": ch.get("display_name") or name,
                "uploads": len(rows),
                "views": sum(int(r.get("views") or 0) for r in rows),
                "likes": sum(int(r.get("likes") or 0) for r in rows),
                "failures": len(fails),
                "runs": len(runs),
                "actions_minutes": _run_minutes(runs),
                "top": [
                    {"title": r.get("title") or "", "views": int(r.get("views") or 0),
                     "youtube_url": f"https://youtube.com/shorts/{r['youtube_video_id']}" if r.get("youtube_video_id") else "",
                     "publish_at": r.get("publish_at")}
                    for r in sorted(rows, key=lambda x: -int(x.get("views") or 0))[:3]
                ],
            }
        )
    return {
        "period_start": iso(since),
        "period_end": iso(now),
        "uploads": sum(c["uploads"] for c in channels_out),
        "views": sum(c["views"] for c in channels_out),
        "likes": sum(c["likes"] for c in channels_out),
        "failures": sum(c["failures"] for c in channels_out),
        "runs": len(runs_all),
        "actions_minutes": _run_minutes(runs_all),
        "channels": channels_out,
        "failure_items": [
            {"kind": f.get("kind"), "channel": f.get("channel"), "subject": f.get("subject") or "",
             "error": f.get("error") or "", "at": f.get("at")}
            for f in fails_all if (parse_iso(f.get("at")) or now) >= since
        ][:15],
    }


def weekly_report_markdown(report: dict[str, Any], app: Any = None) -> str:
    lines = [
        "# Weekly report - Auto Shorts",
        "",
        f"Period: {report['period_start']} -> {report['period_end']}",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Shorts uploaded | {report['uploads']} |",
        f"| Views | {report['views']} |",
        f"| Likes | {report['likes']} |",
        f"| Failures | {report['failures']} |",
        f"| Workflow runs | {report['runs']} |",
        f"| GitHub Actions minutes used | {report['actions_minutes']} |",
        "",
        "## Channels",
        "",
        "| Channel | Uploads | Views | Likes | Failures | Runs | Actions minutes |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for c in report["channels"]:
        lines.append(
            f"| {c['display_name']} (`{c['name']}`) | {c['uploads']} | {c['views']} | {c['likes']} | "
            f"{c['failures']} | {c['runs']} | {c['actions_minutes']} |"
        )
    tops = [(c["name"], t) for c in report["channels"] for t in c.get("top", []) if t.get("title")]
    if tops:
        lines += ["", "## Top Shorts this week", ""]
        for name, t in tops:
            link = f" - {t['youtube_url']}" if t.get("youtube_url") else ""
            lines.append(f"- `{name}` {t['title']} - {t['views']} views{link}")
    if report.get("failure_items"):
        lines += ["", "## Failures this week", ""]
        for f in report["failure_items"]:
            lines.append(f"- [{f['at']}] `{f['channel']}` {f['kind']}: {f['subject']} - {str(f['error'])[:200]}")
    if app is not None:
        cap = app.raw.get("limits") or {}
        lines += ["", f"_Daily caps are per channel (default {cap.get('max_shorts_per_day', 2)} Shorts, plus optional "
                      f"limits.max_per_source_per_day per source); quota budget: "
                      f"{cap.get('daily_quota_units', 10000)} units per Google Cloud project per day._"]
    return "\n".join(lines).strip() + "\n"


def build_dashboard_data(app: Any, db: DB, now: datetime | None = None) -> dict[str, Any]:
    now = to_utc(now or now_utc())
    tz_default = app.timezone
    today_default = local_date(now, tz_default)
    channels_out: list[dict[str, Any]] = []
    all_real: list[dict[str, Any]] = []
    failures_out: list[dict[str, Any]] = []
    quota_out: list[dict[str, Any]] = []

    for ch in app.channels.values():
        name = ch.name
        tz = ch.timezone
        today = local_date(now, tz)
        all_uploads = db.uploads_with_clips(name)
        real_rows = [r for r in all_uploads if r.get("status") in REAL_UPLOAD_STATUSES]
        all_real.extend(real_rows)
        today_real = db.uploads_on_local_day(name, today, tz, REAL_UPLOAD_STATUSES)
        today_planned = [
            r for r in all_uploads
            if r.get("status") == "dry_run" and r.get("publish_at")
            and local_date(parse_iso(r["publish_at"]), tz) == today  # type: ignore[arg-type]
        ]
        since_7d = now - timedelta(days=7)
        clips_7d = db.clips_since(name, since_7d)
        cp_map = db.crossposts_for_clips([int(r["clip_id"]) for r in all_uploads if r.get("clip_id")])
        cp_cfg_on = crosspost_mod.crosspost_enabled(ch)
        cp_missing = crosspost_mod.missing_secrets(ch) if cp_cfg_on else []
        cp_counts = db.crosspost_summary(name)
        quota = QuotaTracker(db, ch.quota_project, int(app.limits.get("daily_quota_units", 10000)))
        q_snap = quota.snapshot(now)
        quota_out.append(q_snap)
        sources_out: list[dict[str, Any]] = []
        for source_cfg in channel_sources(ch):
            if not isinstance(source_cfg, dict):
                continue
            source_id = str(source_cfg.get("channel_id") or "")
            sources_out.append(
                {
                    "channel_id": source_id,
                    "handle": source_cfg.get("handle") or "",
                    "url": source_cfg.get("url") or (f"https://www.youtube.com/channel/{source_id}" if source_id else ""),
                }
            )
        src = sources_out[0] if sources_out else {
            "channel_id": str(ch.get_path("source.channel_id") or ""),
            "handle": str(ch.get_path("source.handle") or ""),
            "url": str(ch.get_path("source.url") or ""),
        }
        per_source_cap = ch.max_per_source_per_day
        source_counts_today: dict[str, int] = {}
        for row in today_real:
            sid = str(row.get("source_channel_id") or "").strip()
            if not sid and len(sources_out) == 1:
                sid = str(sources_out[0].get("channel_id") or "")
            if sid:
                source_counts_today[sid] = source_counts_today.get(sid, 0) + 1
        for item in sources_out:
            item["shorts_today"] = source_counts_today.get(item["channel_id"], 0)
            item["cap_today"] = per_source_cap
        dest = ch.get("destination") or {}
        dest_id = dest.get("channel_id") or ""
        runs = db.recent_runs(8, name)
        fails = [f for f in db.failures(20) if f.get("channel") == name]
        for f in fails:
            failures_out.append(
                {
                    "kind": f.get("kind"),
                    "channel": name,
                    "subject": f.get("subject") or "",
                    "error": f.get("error") or "",
                    "at": f.get("at"),
                    "at_local": fmt_local(f.get("at"), tz),
                }
            )
        # uploads that failed are not in REAL; include them in recent list for visibility
        recent_public = [
            _public_upload(
                r, now, tz,
                crossposts={
                    platform: {
                        "status": info.get("status"),
                        "remote_id": info.get("remote_id"),
                        "error": info.get("error"),
                        "posted_at": info.get("posted_at"),
                    }
                    for platform, info in cp_map.get(int(r.get("clip_id") or 0), {}).items()
                },
            )
            for r in all_uploads[:12]
        ]
        source_handles = {s["channel_id"]: s.get("handle") or "" for s in sources_out}
        for row in recent_public:
            row["source_handle"] = source_handles.get(str(row.get("source_channel_id") or ""), "")
        totals_uploads = len(real_rows)
        totals_views = sum(int(r.get("views") or 0) for r in real_rows)
        totals_likes = sum(int(r.get("likes") or 0) for r in real_rows)
        channels_out.append(
            {
                "name": name,
                "display_name": ch.get("display_name") or name,
                "enabled": bool(ch.enabled),
                "language": ch.language,
                "source": {
                    "channel_id": src.get("channel_id") or "",
                    "handle": src.get("handle") or "",
                    "url": src.get("url") or f"https://www.youtube.com/channel/{src.get('channel_id', '')}",
                },
                "sources": sources_out,
                "destination": {
                    "channel_id": dest_id,
                    "handle": dest.get("handle") or "",
                    "url": f"https://www.youtube.com/channel/{dest_id}" if dest_id else "",
                },
                "shorts_today": len(today_real),
                "cap_today": ch.max_per_day,
                "source_cap_today": per_source_cap,
                "planned_today": [
                    {"title": r.get("title") or "", "publish_at": r.get("publish_at"), "format": r.get("format") or "",
                     "style": _row_style(r)}
                    for r in today_planned
                ],
                "slots": ch.slots,
                "styles": styles_mod.styles_summary(ch),
                "next_slots": upcoming_slots(db, ch, now, count=4),
                "totals": {
                    "uploads": totals_uploads,
                    "clips": db.count_clips(name),
                    "clips_7d": len(clips_7d),
                    "views": totals_views,
                    "likes": totals_likes,
                },
                "quota": q_snap,
                "last_checked": db.last_checked(name),
                "last_checked_local": fmt_local(db.last_checked(name), tz),
                "last_run_local": fmt_local(runs[0].get("started_at"), tz) if runs else "",
                "recent": recent_public,
                "crosspost": {
                    "enabled": cp_cfg_on,
                    "platforms": crosspost_mod.crosspost_platforms(ch) if cp_cfg_on else [],
                    "ready": cp_cfg_on and not cp_missing,
                    "missing_secrets": cp_missing,
                    "required_secrets": crosspost_mod.required_secrets(ch) if cp_cfg_on else [],
                    "summary": {
                        "posted": cp_counts.get("posted", 0),
                        "pending": cp_counts.get("pending", 0),
                        "failed": cp_counts.get("failed", 0),
                    },
                },
                "failures": [
                    {"kind": f.get("kind"), "subject": f.get("subject") or "", "error": f.get("error") or "", "at_local": fmt_local(f.get("at"), tz)}
                    for f in fails
                ],
            }
        )

    # 7-day chart (across all channels, bucketed by each channel's local calendar day)
    chart: list[dict[str, Any]] = []
    for offset in range(6, -1, -1):
        day = (now.astimezone(get_tz(tz_default)) - timedelta(days=offset)).strftime("%Y-%m-%d")
        uploads = 0
        views = 0
        for ch in app.channels.values():
            start, end = local_day_bounds_utc(day, ch.timezone)
            rows = db.uploads_between(ch.name, start, end, REAL_UPLOAD_STATUSES)
            uploads += len(rows)
            views += sum(int(r.get("views") or 0) for r in rows)
        d = datetime.strptime(day, "%Y-%m-%d")
        chart.append({"date": day, "label": d.strftime("%a"), "uploads": uploads, "views": views})

    runs_public = [_run_public(r, tz_default) for r in db.recent_runs(25)]
    latest_run = runs_public[0] if runs_public else None

    data = {
        "generated_at": iso(now),
        "generated_at_local": fmt_local(now, tz_default),
        "timezone": tz_default,
        "today": today_default,
        "app": {
            "name": str(app.raw.get_path("app.name", "shorts-auto")),
            "llm_model": str(app.llm.get("model", "")),
            "dry_run": bool(latest_run and latest_run.get("dry_run")),
        },
        "totals": {
            "channels": len(channels_out),
            "enabled_channels": sum(1 for c in channels_out if c["enabled"]),
            "uploads": sum(c["totals"]["uploads"] for c in channels_out),
            "clips": sum(c["totals"]["clips"] for c in channels_out),
            "clips_7d": sum(c["totals"]["clips_7d"] for c in channels_out),
            "views": sum(c["totals"]["views"] for c in channels_out),
            "likes": sum(c["totals"]["likes"] for c in channels_out),
            "short_today": sum(c["shorts_today"] for c in channels_out),
            "cap_today": sum(c["cap_today"] for c in channels_out),
            "actions_minutes_month": db.run_minutes_in_month(now),
            "runs_today": sum(1 for r in db.runs_since(local_day_bounds_utc(today_default, tz_default)[0])),
        },
        "channels": channels_out,
        "chart_7d": chart,
        "runs": runs_public,
        "failures": failures_out[:20],
        "quota": quota_out,
        "next_slots": channels_out[0]["next_slots"] if channels_out else [],
        "latest_run": latest_run,
        "weekly": build_weekly_report(app, db, now),
        "policy": {
            "source": "Only the owner's own channels are clipped; every Short adds a new hook, captions, edits and (for some formats) an AI voice.",
            "max_per_day": (
                "Daily caps are enforced per channel in code (default 2); channels that set "
                "limits.max_per_source_per_day also cap each source channel per local publish day."
            ),
            "ai_disclosure": "Formats that use an AI voice carry a synthetic-voice disclosure line in the description; the dashboard badges those Shorts as AI voice.",
        },
    }
    return data


def write_dashboard(app: Any, db: DB, now: datetime | None = None) -> dict[str, Any]:
    data = build_dashboard_data(app, db, now)
    out = app.docs_dir / "data.json"
    atomic_write_json(out, data)
    try:
        app.docs_dir.mkdir(parents=True, exist_ok=True)
        (app.docs_dir / "weekly-report.md").write_text(
            weekly_report_markdown(data["weekly"], app), encoding="utf-8"
        )
    except OSError:
        pass
    return data
