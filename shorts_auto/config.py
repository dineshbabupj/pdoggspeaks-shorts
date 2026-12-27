"""Configuration loading: root config.yaml + channels/*.yaml.

Adding a channel = dropping a new YAML file in channels/. No code changes.
Secrets are never read from YAML values directly; fields hold the *name* of the
environment variable / GitHub secret (e.g. YT_REFRESH_TOKEN_PDOGGSPEAKS).
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

from . import styles as styles_mod


class ConfigError(Exception):
    pass


class AttrDict(dict):
    """dict with attribute access, recursively wrapping nested dicts."""

    def __getattr__(self, item: str) -> Any:
        try:
            return self[item]
        except KeyError as exc:
            raise AttributeError(item) from exc

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value

    def get_path(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self
        for part in dotted.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur


def _wrap(value: Any) -> Any:
    if isinstance(value, dict):
        return AttrDict({k: _wrap(v) for k, v in value.items()})
    if isinstance(value, list):
        return [_wrap(v) for v in value]
    return value


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def channel_sources(channel: Any) -> list[Any]:
    """Return a channel's configured sources.

    Supports the original single ``source:`` mapping and a multi-source
    ``sources:`` list. The loader normalises every channel to ``sources`` and
    keeps ``source`` as the primary (first) source for backwards compatibility.
    """
    if not hasattr(channel, "get"):
        return []
    srcs = channel.get("sources")
    if isinstance(srcs, list):
        return list(srcs)
    if "sources" in channel and srcs is not None:
        return []  # malformed sources declaration; validate_config reports it
    src = channel.get("source")
    return [src] if isinstance(src, dict) else []


def channel_source_ids(channel: Any) -> list[str]:
    """Valid source channel IDs for a channel, in declaration order (deduped)."""
    ids: list[str] = []
    for src in channel_sources(channel):
        if not isinstance(src, dict):
            continue
        cid = str(src.get("channel_id") or "").strip()
        if cid and cid not in ids:
            ids.append(cid)
    return ids


def _valid_channel_id(value: Any) -> bool:
    cid = str(value or "")
    return cid.startswith("UC") and len(cid) == 24


class ChannelConfig(AttrDict):
    """Merged per-channel config (root defaults + channels/<name>.yaml)."""

    @property
    def name(self) -> str:
        return self["name"]

    @property
    def enabled(self) -> bool:
        return bool(self.get("enabled", True))

    @property
    def language(self) -> str:
        return str(self.get("language", "en"))

    @property
    def slots(self) -> list[str]:
        return list(self.get_path("schedule.slots", ["12:00", "19:00"]))

    @property
    def timezone(self) -> str:
        return str(self.get_path("schedule.timezone", "Asia/Kolkata"))

    @property
    def max_per_day(self) -> int:
        return int(self.get_path("limits.max_shorts_per_day", 2))

    @property
    def max_per_source_per_day(self) -> int:
        """Optional per-source daily cap (0 = disabled; total cap still applies)."""
        return int(self.get_path("limits.max_per_source_per_day", 0) or 0)

    @property
    def max_duration(self) -> int:
        return int(self.get_path("limits.max_duration_sec", 60))

    @property
    def min_duration(self) -> int:
        return int(self.get_path("limits.min_duration_sec", 30))

    @property
    def publish_lead_minutes(self) -> int:
        return int(self.get_path("schedule.publish_lead_minutes", 15))

    @property
    def quota_project(self) -> str:
        return str(self.get_path("destination.quota_project", self.name))

    def env(self, dotted_key: str, default: str = "") -> str:
        """Resolve the environment variable *named* by a config field.

        Example: `channel.env("destination.refresh_token_secret")` reads the
        env var named in that field (e.g. YT_REFRESH_TOKEN_PDOGGSPEAKS).
        """
        name = self.get_path(dotted_key)
        if not name:
            return default
        return os.environ.get(str(name), default)

    def require_env(self, dotted_key: str) -> str:
        val = self.env(dotted_key)
        if not val:
            raise ConfigError(
                f"Channel '{self.name}': environment variable '{self.get_path(dotted_key)}' "
                f"(from '{dotted_key}') is not set"
            )
        return val


class AppConfig:
    def __init__(self, root: Path, raw: dict, channels: dict[str, ChannelConfig]):
        self.root = Path(root).resolve()
        self.raw = _wrap(raw)
        self.channels = channels

    # --- convenience accessors -------------------------------------------------
    @property
    def timezone(self) -> str:
        return str(self.raw.get_path("app.timezone", "Asia/Kolkata"))

    def path(self, key: str, default: str) -> Path:
        p = Path(str(self.raw.get_path(key, default)))
        return p if p.is_absolute() else (self.root / p)

    @property
    def db_path(self) -> Path:
        return self.path("app.db_path", "state/db.sqlite")

    @property
    def cache_dir(self) -> Path:
        return self.path("app.cache_dir", "cache")

    @property
    def output_dir(self) -> Path:
        return self.path("app.output_dir", "output")

    @property
    def docs_dir(self) -> Path:
        return self.path("app.docs_dir", "docs")

    @property
    def limits(self) -> AttrDict:
        return self.raw.limits

    @property
    def llm(self) -> AttrDict:
        return self.raw.llm

    @property
    def render(self) -> AttrDict:
        return self.raw.render

    @property
    def tts(self) -> AttrDict:
        return self.raw.tts

    @property
    def alerts(self) -> AttrDict:
        return self.raw.get("alerts", AttrDict())

    def enabled_channels(self, names: list[str] | None = None) -> list[ChannelConfig]:
        out = []
        for name, ch in self.channels.items():
            if names and name not in names:
                continue
            if ch.enabled:
                out.append(ch)
        if names:
            missing = [n for n in names if n not in self.channels]
            if missing:
                raise ConfigError(f"Unknown channel(s): {', '.join(missing)}")
        return out


def _read_yaml(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def load_config(root: str | os.PathLike) -> AppConfig:
    root = Path(root).resolve()
    cfg_file = root / "config.yaml"
    if not cfg_file.exists():
        raise ConfigError(f"Missing {cfg_file}")
    raw = _read_yaml(cfg_file)
    base_channel = raw.pop("channel_defaults", {}) or {}
    channels_dir = root / str(raw.get("app", {}).get("channels_dir", "channels"))
    channels: dict[str, ChannelConfig] = {}
    if channels_dir.is_dir():
        for path in sorted(channels_dir.glob("*.yaml")):
            if path.name.startswith("_"):
                continue  # _template.yaml and other partials
            cdata = _read_yaml(path)
            name = str(cdata.get("name") or path.stem)
            merged = deep_merge(deep_merge(base_channel, cdata), {"name": name})
            # Normalise single-source and multi-source declarations. A channel
            # YAML may keep using `source:` (one source) or declare `sources:`
            # (a list). `source` always mirrors the first source for legacy
            # callers/tests; runtime code reads the full list via helpers.
            if "sources" in cdata:
                declared = copy.deepcopy(cdata.get("sources"))
                merged["sources"] = declared
                merged["source"] = (
                    copy.deepcopy(declared[0])
                    if isinstance(declared, list) and declared and isinstance(declared[0], dict)
                    else {}
                )
            else:
                src = merged.get("source")
                merged["sources"] = [copy.deepcopy(src)] if isinstance(src, dict) else []
            ch = ChannelConfig(_wrap(merged))
            ch["_path"] = str(path)
            channels[name] = ch
    return AppConfig(root, raw, channels)


def validate_config(app: AppConfig) -> list[str]:
    """Return a list of human-readable problems (empty list = OK)."""
    issues: list[str] = []
    if not app.channels:
        issues.append("No channels found in channels/*.yaml")
    seen_ids: dict[str, str] = {}
    projects: dict[str, dict[str, Any]] = {}
    daily_quota = int(app.limits.get("daily_quota_units", 10000) or 10000)
    upload_cost = int(app.limits.get("upload_quota_units", 1600) or 1600)
    comment_cost = int(app.limits.get("comment_quota_units", 50) or 0)
    for name, ch in app.channels.items():
        if not ch.enabled:
            continue
        raw_sources = ch.get("sources")
        malformed_sources = "sources" in ch and not isinstance(raw_sources, list)
        if malformed_sources:
            issues.append(f"{name}: sources must be a list of source channels")
            srcs: list[Any] = []
        else:
            srcs = list(raw_sources) if isinstance(raw_sources, list) else []
        if not srcs and not malformed_sources:
            issues.append(f"{name}: no source channels configured (set source.channel_id or sources)")
        for idx, src_cfg in enumerate(srcs):
            label = "source.channel_id" if len(srcs) == 1 else f"sources[{idx}].channel_id"
            src = str(src_cfg.get("channel_id") or "").strip() if isinstance(src_cfg, dict) else ""
            if not _valid_channel_id(src):
                issues.append(f"{name}: {label} looks invalid ({src!r})")
                continue
            if src in seen_ids:
                if seen_ids[src] == name:
                    issues.append(f"{name}: duplicate source channel {src}")
                else:
                    issues.append(f"{name}: source channel {src} also used by {seen_ids[src]} (duplicate content risk)")
            else:
                seen_ids[src] = name
        if not ch.get_path("destination.refresh_token_secret"):
            issues.append(f"{name}: destination.refresh_token_secret is missing")
        slots_list = ch.slots
        if not slots_list:
            issues.append(f"{name}: schedule.slots is empty")
        for s in slots_list:
            try:
                hh, mm = s.split(":")
                if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
                    raise ValueError
            except Exception:
                issues.append(f"{name}: bad slot time {s!r} (expected HH:MM)")
        if len(slots_list) > ch.max_per_day:
            pass  # fine: extra slots just wait in line
        try:
            min_d = int(ch.get_path("limits.min_duration_sec", 30))
            max_d = int(ch.get_path("limits.max_duration_sec", 60))
            if min_d < 1:
                issues.append(f"{name}: limits.min_duration_sec must be >= 1 (got {min_d})")
            if max_d < min_d:
                issues.append(f"{name}: limits.max_duration_sec ({max_d}) is below min_duration_sec ({min_d})")
            if max_d > 180:
                issues.append(f"{name}: limits.max_duration_sec ({max_d}) exceeds YouTube's 180 s Shorts limit")
        except (TypeError, ValueError):
            issues.append(f"{name}: limits.min_duration_sec / max_duration_sec must be integers")
        try:
            per_source = int(ch.get_path("limits.max_per_source_per_day", 0) or 0)
            if per_source < 0:
                issues.append(f"{name}: limits.max_per_source_per_day must be >= 0 (got {per_source})")
        except (TypeError, ValueError):
            issues.append(f"{name}: limits.max_per_source_per_day must be an integer")
        issues.extend(styles_mod.validate_style_config(name, ch.get("styles")))
        proj = ch.quota_project
        # One Google Cloud project = 10,000 quota units/day shared by every
        # channel that uploads through it. Sharing is fine while the worst-case
        # daily spend (uploads + best-effort comments) fits inside the quota.
        entry = projects.setdefault(proj, {"channels": [], "units": 0})
        entry["channels"].append(name)
        entry["units"] += max(0, ch.max_per_day) * (upload_cost + comment_cost)
    for proj, entry in projects.items():
        if entry["units"] <= daily_quota:
            continue
        if len(entry["channels"]) > 1:
            later = entry["channels"][1:]
            for name in later:
                issues.append(
                    f"{name}: quota_project '{proj}' also used by {entry['channels'][0]} "
                    f"(worst-case {entry['units']} units/day > {daily_quota}; "
                    f"lower limits.max_shorts_per_day or give each channel its own Google Cloud project)"
                )
        else:
            for name in entry["channels"]:
                issues.append(
                    f"{name}: quota_project '{proj}' worst-case {entry['units']} units/day exceeds "
                    f"{daily_quota} daily quota (lower limits.max_shorts_per_day or add slots/another project)"
                )
    llm = app.llm
    if not llm.get("model"):
        issues.append("llm.model is empty")
    return issues


def get_channel(app: AppConfig, name: str) -> ChannelConfig:
    if name not in app.channels:
        raise ConfigError(f"Unknown channel '{name}'. Known: {', '.join(app.channels)}")
    return app.channels[name]
