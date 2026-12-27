"""Publish-slot planning and YouTube API quota accounting."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable

from .db import DB, REAL_UPLOAD_STATUSES
from .util import UTC, get_tz, iso, now_utc, parse_iso, to_utc


def _ch_get(channel, key: str, default=None):
    """Read a channel setting from a ChannelConfig (property) or a plain dict."""
    if hasattr(channel, key) and not isinstance(getattr(type(channel), key, None), property):
        try:
            return channel[key]
        except (KeyError, TypeError):
            pass
    if hasattr(channel, key):
        try:
            return getattr(channel, key)
        except AttributeError:
            pass
    if isinstance(channel, dict):
        return channel.get(key, default)
    return default


def slot_datetime_utc(day: str, hhmm: str, tz_name: str) -> datetime:
    """Convert a local calendar day + HH:MM slot into a UTC datetime."""
    hh, mm = (int(x) for x in hhmm.split(":"))
    tz = get_tz(tz_name)
    local = datetime.strptime(day, "%Y-%m-%d").replace(hour=hh, minute=mm, tzinfo=tz)  # type: ignore[arg-type]
    return local.astimezone(UTC)


def slot_datetime_local(day: str, hhmm: str, tz_name: str) -> datetime:
    hh, mm = (int(x) for x in hhmm.split(":"))
    return datetime.strptime(day, "%Y-%m-%d").replace(hour=hh, minute=mm, tzinfo=get_tz(tz_name))  # type: ignore[arg-type]


def choose_publish_slot(
    db: DB,
    channel: dict,
    now: datetime | None = None,
    extra_booked: Iterable[str] = (),
    horizon_days: int = 14,
    source_id: str | None = None,
    extra_source_booked: Iterable[str] = (),
) -> datetime | None:
    """Return the next free slot as a UTC datetime, or None if the horizon is full.

    Respects: configured local slots, the publish lead time, already-booked
    slots (scheduled/uploaded), the per-channel daily cap (counted on the
    slot's local calendar day), and the optional per-source daily cap
    (``limits.max_per_source_per_day``) for *source_id*. ``extra_source_booked``
    holds preview times (e.g. dry-run rows) that should count toward the
    source cap; include them in ``extra_booked`` as well so the slot itself is
    treated as taken.
    """
    now = to_utc(now or now_utc())
    name = _ch_get(channel, "name")
    tz_name = _ch_get(channel, "timezone", "Asia/Kolkata")
    tz = get_tz(tz_name)
    lead = timedelta(minutes=int(_ch_get(channel, "publish_lead_minutes", 15) or 0))
    booked = db.booked_publish_times(name, REAL_UPLOAD_STATUSES) | set(extra_booked)
    slots = sorted(_ch_get(channel, "slots", ["12:00", "19:00"]))
    cap = int(_ch_get(channel, "max_per_day", 2))
    source_cap = int(_ch_get(channel, "max_per_source_per_day", 0) or 0)
    enforce_source = source_cap > 0 and bool(source_id)
    extra_source = set(extra_source_booked)
    start_local_day = now.astimezone(tz).date()

    for offset in range(horizon_days + 1):
        day = (start_local_day + timedelta(days=offset)).strftime("%Y-%m-%d")
        existing_today = db.uploads_on_local_day(name, day, tz_name, REAL_UPLOAD_STATUSES)
        existing_times = {e["publish_at"] for e in existing_today}
        count_today = len(existing_today) + sum(
            1
            for t in booked
            if t not in existing_times
            and parse_iso(t)
            and parse_iso(t).astimezone(tz).strftime("%Y-%m-%d") == day  # type: ignore[union-attr]
        )
        if count_today >= cap:
            continue
        if enforce_source:
            source_today = sum(1 for e in existing_today if e.get("source_channel_id") == source_id)
            source_today += sum(
                1
                for t in extra_source
                if t not in existing_times
                and parse_iso(t)
                and parse_iso(t).astimezone(tz).strftime("%Y-%m-%d") == day  # type: ignore[union-attr]
            )
            if source_today >= source_cap:
                continue
        for hhmm in slots:
            slot_utc = slot_datetime_utc(day, hhmm, tz_name)
            if slot_utc <= now + lead:
                continue
            if iso(slot_utc) in booked:
                continue
            return slot_utc
    return None


def upcoming_slots(
    db: DB, channel: dict, now: datetime | None = None, count: int = 4
) -> list[dict]:
    """Next slots for the dashboard, marked booked/free (ignores daily cap for display)."""
    now = to_utc(now or now_utc())
    name = _ch_get(channel, "name")
    tz_name = _ch_get(channel, "timezone", "Asia/Kolkata")
    lead = timedelta(minutes=int(_ch_get(channel, "publish_lead_minutes", 15) or 0))
    booked = db.booked_publish_times(name, REAL_UPLOAD_STATUSES)
    planned = db.booked_publish_times(name, ("dry_run",))
    out: list[dict] = []
    start_local_day = now.astimezone(get_tz(tz_name)).date()
    for offset in range(0, 7):
        day = (start_local_day + timedelta(days=offset)).strftime("%Y-%m-%d")
        for hhmm in sorted(_ch_get(channel, "slots", ["12:00", "19:00"])):
            slot_utc = slot_datetime_utc(day, hhmm, tz_name)
            if slot_utc <= now + lead:
                continue
            key = iso(slot_utc)
            state = "booked" if key in booked else ("dry_run" if key in planned else "free")
            out.append({"at": key, "local": f"{day} {hhmm}", "state": state})
            if len(out) >= count:
                return out
    return out


# ---------------------------------------------------------------- quota
class QuotaExceeded(Exception):
    pass


class NoPublishSlot(RuntimeError):
    """No free publish slot exists within the planning horizon for this source."""


def quota_day(now: datetime | None = None) -> str:
    """YouTube quota resets at midnight Pacific Time."""
    now = to_utc(now or now_utc())
    try:
        from zoneinfo import ZoneInfo

        return now.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    except Exception:
        return now.astimezone(timezone(timedelta(hours=-8))).strftime("%Y-%m-%d")


class QuotaTracker:
    def __init__(self, db: DB, project: str, daily_limit: int = 10000):
        self.db = db
        self.project = project
        self.daily_limit = int(daily_limit)

    def used(self, now: datetime | None = None) -> int:
        return self.db.quota_used(quota_day(now), self.project)

    def remaining(self, now: datetime | None = None) -> int:
        return max(0, self.daily_limit - self.used(now))

    def can_spend(self, units: int, now: datetime | None = None) -> bool:
        return self.remaining(now) >= int(units)

    def spend(self, units: int, now: datetime | None = None) -> int:
        units = int(units)
        if not self.can_spend(units, now):
            raise QuotaExceeded(
                f"Quota project '{self.project}': need {units} units but only "
                f"{self.remaining(now)} left today (limit {self.daily_limit})"
            )
        return self.db.add_quota(quota_day(now), self.project, units)

    def snapshot(self, now: datetime | None = None) -> dict:
        used = self.used(now)
        return {
            "day": quota_day(now),
            "project": self.project,
            "used": used,
            "limit": self.daily_limit,
            "remaining": max(0, self.daily_limit - used),
        }
