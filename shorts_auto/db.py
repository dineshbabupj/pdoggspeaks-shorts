"""SQLite state: seen videos, produced clips, uploads, quota and run log.

One DB file holds rows for every channel; every query is scoped by `channel`.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .util import iso, local_date, local_day_bounds_utc, now_utc, parse_iso, to_utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    video_id TEXT NOT NULL,
    source_channel_id TEXT,
    title TEXT,
    published_at TEXT,
    first_seen_at TEXT NOT NULL,
    processed_at TEXT,
    status TEXT NOT NULL DEFAULT 'new',   -- new|processing|done|skipped|failed
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    UNIQUE(channel, video_id)
);

CREATE TABLE IF NOT EXISTS clips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    video_id TEXT NOT NULL,
    source_channel_id TEXT,
    start_sec REAL NOT NULL,
    end_sec REAL NOT NULL,
    duration_sec REAL NOT NULL,
    quote TEXT,
    hook_text TEXT,
    hook_voice TEXT,
    on_screen_hook TEXT,
    format TEXT,
    style TEXT,
    score REAL,
    dedupe_hash TEXT NOT NULL,
    file_path TEXT,
    status TEXT NOT NULL DEFAULT 'rendered',  -- rendered|uploaded|scheduled|failed
    meta_json TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(channel, dedupe_hash)
);
CREATE INDEX IF NOT EXISTS idx_clips_channel_created ON clips(channel, created_at);

CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clip_id INTEGER NOT NULL,
    channel TEXT NOT NULL,
    video_id TEXT,
    youtube_video_id TEXT,
    title TEXT,
    publish_at TEXT,
    status TEXT NOT NULL,                 -- scheduled|uploaded|dry_run|failed|deleted
    quota_units INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    uploaded_at TEXT,
    views INTEGER,
    likes INTEGER,
    stats_updated_at TEXT,
    FOREIGN KEY(clip_id) REFERENCES clips(id)
);
CREATE INDEX IF NOT EXISTS idx_uploads_channel_publish ON uploads(channel, publish_at);

CREATE TABLE IF NOT EXISTS crossposts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    clip_id INTEGER NOT NULL,
    upload_id INTEGER,
    platform TEXT NOT NULL,                 -- facebook|instagram
    status TEXT NOT NULL DEFAULT 'pending', -- pending|posted|failed
    due_at TEXT,
    remote_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT,
    posted_at TEXT,
    UNIQUE(channel, clip_id, platform),
    FOREIGN KEY(clip_id) REFERENCES clips(id)
);
CREATE INDEX IF NOT EXISTS idx_crossposts_due ON crossposts(channel, status, due_at);

CREATE TABLE IF NOT EXISTS quota (
    day TEXT NOT NULL,
    project TEXT NOT NULL,
    units INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY(day, project)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT,
    dry_run INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT,
    new_videos INTEGER NOT NULL DEFAULT 0,
    shorts_made INTEGER NOT NULL DEFAULT 0,
    shorts_uploaded INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    details_json TEXT
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

REAL_UPLOAD_STATUSES = ("scheduled", "uploaded")


class DB:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Additive migrations for databases created by older versions."""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(clips)").fetchall()}
        if "style" not in cols:
            self.conn.execute("ALTER TABLE clips ADD COLUMN style TEXT")
        if "source_channel_id" not in cols:
            self.conn.execute("ALTER TABLE clips ADD COLUMN source_channel_id TEXT")
        seen_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(seen_videos)").fetchall()}
        if "source_channel_id" not in seen_cols:
            self.conn.execute("ALTER TABLE seen_videos ADD COLUMN source_channel_id TEXT")

    def close(self) -> None:
        try:
            self.conn.commit()
            self.conn.close()
        except Exception:
            pass

    @contextmanager
    def tx(self):
        try:
            yield self.conn
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    # ------------------------------------------------------------------ kv
    def get_kv(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_kv(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    # ---------------------------------------------------------- seen videos
    def add_seen(
        self,
        channel: str,
        video_id: str,
        title: str = "",
        published_at: str | None = None,
        status: str = "new",
        source_channel_id: str | None = None,
    ) -> bool:
        """Insert a video row. Returns True if it was new."""
        source = (source_channel_id or "").strip() or None
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO seen_videos
               (channel, video_id, source_channel_id, title, published_at, first_seen_at, status)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (channel, video_id, source, title, published_at, iso(now_utc()), status),
        )
        self.conn.commit()
        if cur.rowcount > 0:
            return True
        if source:
            # Backfill source attribution for rows recorded before multi-source tracking.
            self.conn.execute(
                """UPDATE seen_videos SET source_channel_id=?
                   WHERE channel=? AND video_id=? AND (source_channel_id IS NULL OR source_channel_id='')""",
                (source, channel, video_id),
            )
            self.conn.commit()
        return False

    def get_video(self, channel: str, video_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM seen_videos WHERE channel=? AND video_id=?", (channel, video_id)
        ).fetchone()
        return dict(row) if row else None

    def list_videos(self, channel: str, statuses: Iterable[str] | None = None) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM seen_videos WHERE channel=? ORDER BY COALESCE(published_at, first_seen_at), id",
            (channel,),
        ).fetchall()
        out = [dict(r) for r in rows]
        if statuses:
            wanted = set(statuses)
            out = [r for r in out if r["status"] in wanted]
        return out

    def update_video(self, channel: str, video_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [channel, video_id]
        self.conn.execute(f"UPDATE seen_videos SET {cols} WHERE channel=? AND video_id=?", vals)
        self.conn.commit()

    def backfill_source_for_video(self, channel: str, video_id: str, source_channel_id: str) -> None:
        """Fill source attribution on old clips of this video once its source is known."""
        self.conn.execute(
            """UPDATE clips SET source_channel_id=?
               WHERE channel=? AND video_id=? AND (source_channel_id IS NULL OR source_channel_id='')""",
            (source_channel_id, channel, video_id),
        )
        self.conn.commit()

    def mark_checked(self, channel: str) -> None:
        self.set_kv(f"last_checked:{channel}", iso(now_utc()))

    def last_checked(self, channel: str) -> str | None:
        return self.get_kv(f"last_checked:{channel}")

    # ---------------------------------------------------------------- clips
    def add_clip(self, **kw: Any) -> int | None:
        """Insert a clip; returns id, or None if this channel already has that dedupe_hash."""
        kw.setdefault("created_at", iso(now_utc()))
        cols = ", ".join(kw.keys())
        qs = ", ".join("?" for _ in kw)
        cur = self.conn.execute(
            f"INSERT OR IGNORE INTO clips ({cols}) VALUES ({qs})", list(kw.values())
        )
        self.conn.commit()
        return cur.lastrowid if cur.rowcount else None

    def update_clip(self, clip_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE clips SET {cols} WHERE id=?", list(fields.values()) + [clip_id])
        self.conn.commit()

    def get_clip(self, clip_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone()
        return dict(row) if row else None

    def clip_hashes(self, channel: str) -> set[str]:
        rows = self.conn.execute("SELECT dedupe_hash FROM clips WHERE channel=?", (channel,)).fetchall()
        return {r["dedupe_hash"] for r in rows}

    def clip_quotes(self, channel: str, limit: int = 200) -> list[str]:
        rows = self.conn.execute(
            "SELECT quote FROM clips WHERE channel=? ORDER BY id DESC LIMIT ?", (channel, limit)
        ).fetchall()
        return [r["quote"] or "" for r in rows]

    def clips_since(self, channel: str, since: datetime) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM clips WHERE channel=? AND created_at >= ? ORDER BY id DESC",
            (channel, iso(since)),
        ).fetchall()
        return [dict(r) for r in rows]

    def count_clips(self, channel: str | None = None) -> int:
        if channel:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM clips WHERE channel=?", (channel,)).fetchone()
        else:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM clips").fetchone()
        return int(row["n"]) if row else 0

    def promote_due_uploads(self, now: datetime | None = None) -> int:
        """Scheduled uploads whose publishAt has passed are treated as published."""
        cur = self.conn.execute(
            "UPDATE uploads SET status='uploaded' WHERE status='scheduled' AND publish_at IS NOT NULL AND publish_at <= ?",
            (iso(now or now_utc()),),
        )
        self.conn.commit()
        return cur.rowcount

    def recent_formats(self, channel: str, since: datetime) -> list[dict]:
        rows = self.conn.execute(
            """SELECT c.format AS format, c.created_at AS created_at, u.publish_at AS publish_at
               FROM clips c LEFT JOIN uploads u ON u.clip_id = c.id
               WHERE c.channel=? AND c.created_at >= ?
               ORDER BY c.id DESC""",
            (channel, iso(since)),
        ).fetchall()
        return [dict(r) for r in rows]

    # -------------------------------------------------------------- uploads
    def add_upload(self, **kw: Any) -> int:
        cols = ", ".join(kw.keys())
        qs = ", ".join("?" for _ in kw)
        cur = self.conn.execute(f"INSERT INTO uploads ({cols}) VALUES ({qs})", list(kw.values()))
        self.conn.commit()
        return int(cur.lastrowid)

    def update_upload(self, upload_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE uploads SET {cols} WHERE id=?", list(fields.values()) + [upload_id])
        self.conn.commit()

    def get_upload(self, upload_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
        return dict(row) if row else None

    def uploads_between(
        self,
        channel: str,
        start: datetime,
        end: datetime,
        statuses: Iterable[str] = REAL_UPLOAD_STATUSES,
    ) -> list[dict]:
        marks = ",".join("?" for _ in statuses)
        rows = self.conn.execute(
            f"""SELECT u.*, c.source_channel_id AS source_channel_id
                FROM uploads u LEFT JOIN clips c ON c.id = u.clip_id
                WHERE u.channel=? AND u.status IN ({marks})
                AND u.publish_at >= ? AND u.publish_at < ? ORDER BY u.publish_at""",
            [channel, *statuses, iso(start), iso(end)],
        ).fetchall()
        return [dict(r) for r in rows]

    def uploads_on_local_day(
        self, channel: str, day: str, tz_name: str, statuses: Iterable[str] = REAL_UPLOAD_STATUSES
    ) -> list[dict]:
        start, end = local_day_bounds_utc(day, tz_name)
        return self.uploads_between(channel, start, end, statuses)

    def booked_publish_times(
        self,
        channel: str,
        statuses: Iterable[str] = REAL_UPLOAD_STATUSES,
        source_id: str | None = None,
    ) -> set[str]:
        marks = ",".join("?" for _ in statuses)
        if source_id is not None:
            rows = self.conn.execute(
                f"""SELECT u.publish_at FROM uploads u JOIN clips c ON c.id = u.clip_id
                    WHERE u.channel=? AND u.status IN ({marks}) AND u.publish_at IS NOT NULL
                    AND c.source_channel_id=?""",
                [channel, *statuses, source_id],
            ).fetchall()
        else:
            rows = self.conn.execute(
                f"SELECT publish_at FROM uploads WHERE channel=? AND status IN ({marks}) AND publish_at IS NOT NULL",
                [channel, *statuses],
            ).fetchall()
        return {r["publish_at"] for r in rows}

    def real_upload_counts_by_day(self, channel: str, since: datetime) -> dict[str, int]:
        """Counts keyed by publish date in UTC (caller buckets by local day if needed)."""
        rows = self.conn.execute(
            """SELECT publish_at FROM uploads WHERE channel=? AND status IN ('scheduled','uploaded')
               AND publish_at >= ?""",
            (channel, iso(since)),
        ).fetchall()
        out: dict[str, int] = {}
        for r in rows:
            dt = parse_iso(r["publish_at"])
            if dt:
                out[iso(dt)[:10]] = out.get(iso(dt)[:10], 0) + 1
        return out

    def uploads_with_clips(self, channel: str | None = None, limit: int | None = None) -> list[dict]:
        sql = """
            SELECT u.*, c.video_id AS source_video_id, c.source_channel_id AS source_channel_id,
                   c.start_sec, c.end_sec, c.quote,
                   c.hook_text, c.on_screen_hook, c.format, c.style, c.score, c.meta_json, c.file_path
            FROM uploads u JOIN clips c ON c.id = u.clip_id
        """
        params: list[Any] = []
        if channel:
            sql += " WHERE u.channel=?"
            params.append(channel)
        sql += " ORDER BY COALESCE(u.publish_at, u.uploaded_at) DESC, u.id DESC"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def uploads_needing_stats(self, channel: str | None = None) -> list[dict]:
        sql = """SELECT * FROM uploads WHERE youtube_video_id IS NOT NULL AND youtube_video_id != ''
                 AND status IN ('scheduled','uploaded')"""
        params: list[Any] = []
        if channel:
            sql += " AND channel=?"
            params.append(channel)
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    # ------------------------------------------------------------ crossposts
    def add_crosspost(self, **kw: Any) -> int | None:
        """Insert a queued cross-post; returns id, or None if it already exists."""
        kw.setdefault("created_at", iso(now_utc()))
        kw.setdefault("updated_at", kw["created_at"])
        cols = ", ".join(kw.keys())
        qs = ", ".join("?" for _ in kw)
        cur = self.conn.execute(f"INSERT OR IGNORE INTO crossposts ({cols}) VALUES ({qs})", list(kw.values()))
        self.conn.commit()
        return int(cur.lastrowid) if cur.rowcount else None

    def update_crosspost(self, crosspost_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields.setdefault("updated_at", iso(now_utc()))
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE crossposts SET {cols} WHERE id=?", list(fields.values()) + [crosspost_id])
        self.conn.commit()

    def due_crossposts(
        self, channel: str, now: datetime | None = None, limit: int = 4, max_attempts: int = 3
    ) -> list[dict]:
        rows = self.conn.execute(
            """SELECT * FROM crossposts
               WHERE channel=? AND status='pending' AND due_at IS NOT NULL AND due_at <= ?
                 AND attempts < ?
               ORDER BY due_at, id LIMIT ?""",
            (channel, iso(now or now_utc()), int(max_attempts), int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def crossposts_for_clips(self, clip_ids: Iterable[int]) -> dict[int, dict[str, dict]]:
        ids = [int(x) for x in clip_ids]
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        rows = self.conn.execute(
            f"SELECT * FROM crossposts WHERE clip_id IN ({marks}) ORDER BY id", ids
        ).fetchall()
        out: dict[int, dict[str, dict]] = {}
        for r in rows:
            out.setdefault(int(r["clip_id"]), {})[r["platform"]] = dict(r)
        return out

    def crossposts_recent(self, channel: str | None = None, limit: int = 100) -> list[dict]:
        sql = "SELECT * FROM crossposts"
        params: list[Any] = []
        if channel:
            sql += " WHERE channel=?"
            params.append(channel)
        sql += " ORDER BY COALESCE(posted_at, due_at, created_at) DESC, id DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def crosspost_summary(self, channel: str | None = None) -> dict[str, int]:
        sql = "SELECT status, COUNT(*) AS n FROM crossposts"
        params: list[Any] = []
        if channel:
            sql += " WHERE channel=?"
            params.append(channel)
        sql += " GROUP BY status"
        return {r["status"]: int(r["n"]) for r in self.conn.execute(sql, params).fetchall()}

    def reset_failed_crossposts(self, channel: str | None = None) -> int:
        sql = "UPDATE crossposts SET status='pending', attempts=0, error=NULL, updated_at=? WHERE status='failed'"
        params: list[Any] = [iso(now_utc())]
        if channel:
            sql += " AND channel=?"
            params.append(channel)
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur.rowcount

    def failures(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            """SELECT 'upload' AS kind, channel, title AS subject, error, uploaded_at AS at FROM uploads
               WHERE status='failed' AND error IS NOT NULL
               UNION ALL
               SELECT 'video' AS kind, channel, title AS subject, error, first_seen_at AS at FROM seen_videos
               WHERE status='failed' AND error IS NOT NULL
               ORDER BY at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- quota
    def quota_used(self, day: str, project: str) -> int:
        row = self.conn.execute(
            "SELECT units FROM quota WHERE day=? AND project=?", (day, project)
        ).fetchone()
        return int(row["units"]) if row else 0

    def add_quota(self, day: str, project: str, units: int) -> int:
        self.conn.execute(
            """INSERT INTO quota(day, project, units, updated_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(day, project) DO UPDATE SET units = units + excluded.units,
                                                      updated_at = excluded.updated_at""",
            (day, project, int(units), iso(now_utc())),
        )
        self.conn.commit()
        return self.quota_used(day, project)

    # ----------------------------------------------------------------- runs
    def start_run(self, channel: str, dry_run: bool) -> int:
        cur = self.conn.execute(
            "INSERT INTO runs(channel, dry_run, started_at) VALUES (?, ?, ?)",
            (channel, 1 if dry_run else 0, iso(now_utc())),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, **fields: Any) -> None:
        fields.setdefault("finished_at", iso(now_utc()))
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE runs SET {cols} WHERE id=?", list(fields.values()) + [run_id])
        self.conn.commit()

    def recent_runs(self, limit: int = 30, channel: str | None = None) -> list[dict]:
        sql = "SELECT * FROM runs"
        params: list[Any] = []
        if channel:
            sql += " WHERE channel=?"
            params.append(channel)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def runs_since(self, since: datetime) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM runs WHERE started_at >= ? ORDER BY id", (iso(since),)
        ).fetchall()
        return [dict(r) for r in rows]

    def run_minutes_in_month(self, now: datetime | None = None) -> float:
        now = now or now_utc()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        total = 0.0
        for r in self.runs_since(start):
            a, b = parse_iso(r["started_at"]), parse_iso(r["finished_at"])
            if a and b:
                total += max(0.0, (b - a).total_seconds())
        return round(total / 60.0, 1)
