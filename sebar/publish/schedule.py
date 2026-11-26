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
    weekday: str
    weekend: str

    @field_validator("weekday", "weekend")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        if not _TIME_RE.match(v):
            raise ValueError(f"peak time must be 'HH:MM', got {v!r}")
        return v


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
    platform: Platform, now: dt.datetime, taken_days: set[dt.date], peaks: PeakTimes | None = None
) -> dt.datetime:
    peaks = peaks or load_peak_times()
    tz = ZoneInfo(settings.timezone)
    peak = getattr(peaks, platform.value)
    today = now.astimezone(tz).date()
    for offset in range(LOOKAHEAD_DAYS + 1):
        day = today + dt.timedelta(days=offset)
        hhmm = peak.weekend if day.weekday() >= 5 else peak.weekday
        hour, minute = map(int, hhmm.split(":"))
        slot = dt.datetime.combine(day, dt.time(hour, minute), tzinfo=tz) - dt.timedelta(
            minutes=peaks.lead_minutes
        )
        if slot > now + MIN_GAP and slot.astimezone(tz).date() not in taken_days:
            return slot.astimezone(dt.timezone.utc)
    raise RuntimeError(f"no free {platform.value} slot in the next {LOOKAHEAD_DAYS} days")


def schedule_approved(now: dt.datetime | None = None) -> int:
    from sebar.publish.runner import PUBLISHERS

    now = now or dt.datetime.now(dt.timezone.utc)
    tz = ZoneInfo(settings.timezone)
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
                    if render.platform == Platform.youtube and not settings.youtube_api_upload:
                        continue
                    if render.platform not in PUBLISHERS:
                        log.info("video %s: no publisher for %s yet", video_id, render.platform.value)
                        continue
                    taken = {
                        aware(t).astimezone(tz).date()
                        for t in session.scalars(
                            select(Post.scheduled_at).where(
                                Post.platform == render.platform,
                                Post.status != PostStatus.failed,
                                Post.scheduled_at.is_not(None),
                            )
                        )
                    }
                    session.add(Post(
                        video_id=video_id, render_id=render.id, platform=render.platform,
                        scheduled_at=next_slot(render.platform, now, taken), ai_label=False,
                    ))
                    session.flush()
                    created += 1
        except IntegrityError:
            log.warning("video %s: posts already exist", video_id)
    return created
