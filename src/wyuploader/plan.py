"""Load a weekly plan file (YAML) and turn it into one upload job per video per platform."""
from __future__ import annotations

import copy
import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

PLATFORMS = ("youtube", "bilibili")
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".flv", ".webm", ".m4v", ".avi"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}

# Keys shared by both platforms. Everything else in a platform block is a
# platform-specific option (privacy, playlist, tid, season, ...).
COMMON_KEYS = ("title", "description", "description_suffix", "tags", "cover", "publish_at")


class PlanError(Exception):
    pass


class _Loader(yaml.SafeLoader):
    """SafeLoader that keeps dates/times as strings, so we control time zones."""


_Loader.yaml_implicit_resolvers = {
    k: [r for r in v if r[0] != "tag:yaml.org,2002:timestamp"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


@dataclass
class Job:
    vid: str                       # id of the video inside the plan
    platform: str                  # "youtube" or "bilibili"
    file: Path
    title: str
    description: str
    tags: List[str]
    cover: Optional[Path]
    publish_at: Optional[dt.datetime]   # timezone-aware, or None = publish right away
    options: Dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.vid}/{self.platform}"


@dataclass
class Plan:
    path: Path
    tz: ZoneInfo
    jobs: List[Job]

    @property
    def state_path(self) -> Path:
        return self.path.with_name(self.path.stem + ".state.json")


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _zone(name: Any) -> ZoneInfo:
    try:
        return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise PlanError(f"Unknown timezone {name!r}. Use e.g. America/New_York or Asia/Shanghai.")


def parse_time(value: Any, tz: ZoneInfo) -> Optional[dt.datetime]:
    if value in (None, "", "now"):
        return None
    s = str(value).strip().replace("/", "-")
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        raise PlanError(
            f"Can't read time {value!r}. Use e.g. '2026-12-21 18:00' or '2026-12-21T18:00:00+08:00'."
        )
    if t.tzinfo is None:
        t = t.replace(tzinfo=tz)
    return t


def _tags(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.replace("，", ",").split(",")
    else:
        parts = [str(x) for x in value]
    seen, out = set(), []
    for p in (x.strip() for x in parts):
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _resolve(base_dir: Path, value: Any) -> Optional[Path]:
    if not value:
        return None
    p = Path(str(value)).expanduser()
    return p if p.is_absolute() else (base_dir / p).resolve()


def load_plan(path: str | Path) -> Plan:
    path = Path(path).expanduser().resolve()
    if not path.exists():
        raise PlanError(f"Plan file not found: {path}")
    with open(path, encoding="utf-8") as f:
        raw = yaml.load(f, Loader=_Loader) or {}

    tz = _zone(raw.get("timezone", "Asia/Shanghai"))
    base_dir = _resolve(path.parent, raw.get("base_dir", ".")) or path.parent
    defaults = raw.get("defaults") or {}
    videos = raw.get("videos") or []
    if not isinstance(videos, list) or not videos:
        raise PlanError("The plan has no 'videos:' list.")

    jobs: List[Job] = []
    seen_ids = set()
    for i, v in enumerate(videos, 1):
        if not isinstance(v, dict):
            raise PlanError(f"Video #{i} is not a mapping.")
        vid = str(v.get("id") or Path(str(v.get("file", f"video{i}"))).stem)
        if vid in seen_ids:
            raise PlanError(f"Two videos share the id {vid!r}; give them different 'id:' values.")
        seen_ids.add(vid)
        if not v.get("file"):
            raise PlanError(f"Video {vid!r} has no 'file:'.")

        platforms = v.get("platforms", defaults.get("platforms", list(PLATFORMS)))
        if isinstance(platforms, str):
            platforms = [platforms]
        for platform in platforms:
            if platform not in PLATFORMS:
                raise PlanError(f"Video {vid!r}: unknown platform {platform!r}.")
            # Order of precedence (later wins):
            # defaults -> defaults.<platform> -> video -> video.<platform>
            common_defaults = {k: defaults[k] for k in COMMON_KEYS if k in defaults}
            common_video = {k: v[k] for k in COMMON_KEYS if k in v}
            merged = deep_merge(common_defaults, defaults.get(platform) or {})
            merged = deep_merge(merged, common_video)
            merged = deep_merge(merged, v.get(platform) or {})

            desc = str(merged.pop("description", "") or "").rstrip()
            suffix = merged.pop("description_suffix", None)
            if suffix:
                desc = (desc + "\n\n" + str(suffix).strip()).strip()
            title = str(merged.pop("title", "") or "").strip()
            tags = _tags(merged.pop("tags", None))
            cover = _resolve(base_dir, merged.pop("cover", None))
            # A platform block may set its own timezone; otherwise the plan's applies.
            job_tz = _zone(merged.pop("timezone", None) or tz.key)
            publish_at = parse_time(merged.pop("publish_at", None), job_tz)
            jobs.append(Job(
                vid=vid, platform=platform,
                file=_resolve(base_dir, v["file"]),  # type: ignore[arg-type]
                title=title, description=desc, tags=tags, cover=cover,
                publish_at=publish_at, options=merged,
            ))
    return Plan(path=path, tz=tz, jobs=jobs)


# ---------------------------------------------------------------- validation

BILIBILI_MAX_AHEAD = dt.timedelta(days=15)


def too_far_ahead(job: Job, now: Optional[dt.datetime] = None) -> bool:
    """True if Bilibili can't schedule this video yet (it allows 15 days at most)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    return (job.platform == "bilibili" and job.publish_at is not None
            and job.publish_at - now > BILIBILI_MAX_AHEAD)


YOUTUBE_PRIVACY = {"public", "unlisted", "private"}


def validate(job: Job, now: Optional[dt.datetime] = None) -> Tuple[List[str], List[str]]:
    """Return (errors, warnings) for one job. Errors block the upload."""
    now = now or dt.datetime.now(dt.timezone.utc)
    errors: List[str] = []
    warns: List[str] = []

    if not job.file.exists():
        errors.append(f"video file not found: {job.file}")
    elif job.file.suffix.lower() not in VIDEO_EXTS:
        warns.append(f"unusual video extension {job.file.suffix}")
    if not job.title:
        errors.append("title is empty")
    if job.cover is not None:
        if not job.cover.exists():
            errors.append(f"cover not found: {job.cover}")
        elif job.cover.suffix.lower() not in IMAGE_EXTS:
            errors.append(f"cover must be jpg/png/webp: {job.cover.name}")
    if job.publish_at is not None and job.publish_at <= now:
        errors.append(f"publish_at {job.publish_at:%Y-%m-%d %H:%M %Z} is in the past")

    o = job.options
    if job.platform == "youtube":
        if len(job.title) > 100:
            errors.append(f"YouTube title is {len(job.title)} chars (max 100)")
        if "<" in job.title + job.description or ">" in job.title + job.description:
            errors.append("YouTube does not allow '<' or '>' in title/description")
        if len(job.description.encode("utf-8")) > 5000:
            errors.append("YouTube description is over 5000 bytes")
        if sum(len(t) + (2 if " " in t else 0) for t in job.tags) + max(len(job.tags) - 1, 0) > 500:
            errors.append("YouTube tags are over 500 characters in total")
        privacy = o.get("privacy", "public")
        if privacy not in YOUTUBE_PRIVACY:
            errors.append(f"privacy must be one of {sorted(YOUTUBE_PRIVACY)}")
        if job.publish_at is not None and privacy != "public":
            warns.append("publish_at is set, so the video goes PUBLIC at that time (privacy is ignored)")
        if job.cover is not None and job.cover.exists() and job.cover.stat().st_size > 50 * 1024 * 1024:
            errors.append("YouTube thumbnail must be 50 MB or smaller")
        if job.cover is not None and job.cover.suffix.lower() == ".webp":
            errors.append("YouTube thumbnail must be jpg or png")
    else:  # bilibili
        if len(job.title) > 80:
            errors.append(f"Bilibili title is {len(job.title)} chars (max 80)")
        if len(job.description) > 2000:
            errors.append(f"Bilibili description is {len(job.description)} chars (max 2000)")
        if not job.tags:
            errors.append("Bilibili needs at least 1 tag")
        if len(job.tags) > 10:
            errors.append(f"Bilibili allows at most 10 tags (has {len(job.tags)})")
        long_tags = [t for t in job.tags if len(t) > 20]
        if long_tags:
            errors.append(f"Bilibili tags must be 20 chars or less: {long_tags}")
        if job.cover is None:
            errors.append("Bilibili needs a cover image")
        if not isinstance(o.get("tid"), int):
            errors.append("Bilibili needs 'tid' (zone id, a number). Run: wyuploader bilibili-zones")
        if not o.get("original", True) and not o.get("source"):
            errors.append("Bilibili reposts (original: false) need a 'source'")
        if len(str(o.get("dynamic", ""))) > 233:
            errors.append("Bilibili 'dynamic' is over 233 chars")
        if job.publish_at is not None:
            delta = job.publish_at - now
            if delta < dt.timedelta(hours=2, minutes=15):
                errors.append("Bilibili scheduled time must be at least 2 hours after the upload finishes")
    return errors, warns
