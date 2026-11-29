from __future__ import annotations

import datetime as dt
import functools
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from config.logging_config import get_logger
from config.settings import BASE_DIR, settings
from db.models import EditPlan, Platform, Post, PostStatus, QcStatus, Render, Video, VideoStatus
from db.session import get_session
from sebar.specs import _TIME_RE

log = get_logger(__name__)

MIN_GAP = dt.timedelta(minutes=5)
LOOKAHEAD_DAYS = 14


class _Peak(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weekday: list[str]
    weekend: list[str]

    @field_validator("weekday", "weekend", mode="before")
    @classmethod
    def _as_list(cls, v: object) -> object:
        return [v] if isinstance(v, str) else v

    @field_validator("weekday", "weekend")
    @classmethod
    def _hhmm(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("at least one peak time is required")
        for item in v:
            if not _TIME_RE.match(item):
                raise ValueError(f"peak time must be 'HH:MM', got {item!r}")
        return sorted(set(v))

    def slots_per_day(self) -> int:
        return min(len(self.weekday), len(self.weekend))


class PeakTimes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lead_minutes: int
    youtube: _Peak
    instagram: _Peak
    shopee: _Peak


@functools.lru_cache
def load_peak_times(path: Path | str | None = None) -> PeakTimes:
    file_path = Path(path) if path is not None else BASE_DIR / "config" / "peak_times.yaml"
    with open(file_path, "r", encoding="utf-8") as f:
        return PeakTimes.model_validate(yaml.safe_load(f))


def aware(value: dt.datetime) -> dt.datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def next_slot(
    platform: Platform, now: dt.datetime, taken: set[dt.datetime], peaks: PeakTimes | None = None
) -> dt.datetime:
    peaks = peaks or load_peak_times()
    tz = ZoneInfo(settings.timezone)
    peak = getattr(peaks, platform.value)
    taken_utc = {aware(t).astimezone(dt.timezone.utc).replace(second=0, microsecond=0) for t in taken}
    today = now.astimezone(tz).date()
    for offset in range(LOOKAHEAD_DAYS + 1):
        day = today + dt.timedelta(days=offset)
        for hhmm in peak.weekend if day.weekday() >= 5 else peak.weekday:
            hour, minute = map(int, hhmm.split(":"))
            slot = dt.datetime.combine(day, dt.time(hour, minute), tzinfo=tz) - dt.timedelta(
                minutes=peaks.lead_minutes
            )
            slot = slot.astimezone(dt.timezone.utc)
            if slot > now + MIN_GAP and slot not in taken_utc:
                return slot
    raise RuntimeError(f"no free {platform.value} slot in the next {LOOKAHEAD_DAYS} days")


def api_upload_enabled(platform: Platform) -> bool:
    if platform == Platform.youtube:
        return settings.youtube_api_upload
    if platform == Platform.instagram:
        return settings.instagram_api_upload
    return True


def schedule_approved(now: dt.datetime | None = None) -> int:
    from sebar.publish.runner import PUBLISHERS

    now = now or dt.datetime.now(dt.timezone.utc)
    created = 0
    with get_session() as session:
        video_ids = session.scalars(
            select(Video.id).where(Video.status == VideoStatus.approved).order_by(Video.id)
        ).all()
    for video_id in video_ids:
        try:
            with get_session() as session:
                if session.scalar(select(Post.id).where(Post.video_id == video_id)) is not None:
                    continue
                version = session.scalar(
                    select(EditPlan.version).where(EditPlan.video_id == video_id)
                    .order_by(EditPlan.version.desc())
                )
                renders = session.scalars(
                    select(Render).where(
                        Render.video_id == video_id,
                        Render.plan_version == version,
                        Render.qc_status == QcStatus.passed,
                    )
                ).all()
                for render in renders:
                    if not api_upload_enabled(render.platform):
                        continue
                    if render.platform not in PUBLISHERS:
                        log.info("video %s: no publisher for %s yet", video_id, render.platform.value)
                        continue
                    taken = set(
                        session.scalars(
                            select(Post.scheduled_at).where(
                                Post.platform == render.platform,
                                Post.status != PostStatus.failed,
                                Post.scheduled_at.is_not(None),
                            )
                        )
                    )
                    session.add(Post(
                        video_id=video_id, render_id=render.id, platform=render.platform,
                        scheduled_at=next_slot(render.platform, now, taken), ai_label=False,
                    ))
                    session.flush()
                    created += 1
        except IntegrityError:
            log.warning("video %s: posts already exist", video_id)
    return created
