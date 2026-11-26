from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Callable

from sqlalchemy import func, select

from config.logging_config import get_logger
from db.models import JobEvent, Video, VideoStatus
from db.session import get_session
from db.states import InvalidTransition, advance, log_event

log = get_logger(__name__)

DEFAULT_TIME_LIMIT_S = 30 * 60
MAX_TIME_LIMIT_S = 4 * 60 * 60
SOFT_LIMIT_MARGIN_S = 5 * 60
STUCK_MARGIN = dt.timedelta(minutes=15)


class PermanentError(Exception):
    pass


@dataclass(frozen=True)
class Step:
    name: str
    requires: VideoStatus
    produces: VideoStatus
    handler: Callable[[int], VideoStatus | None]
    max_runs: int | None = None
    time_limit_s: int = DEFAULT_TIME_LIMIT_S

    @property
    def stuck_after(self) -> dt.timedelta:
        return dt.timedelta(seconds=self.time_limit_s) + STUCK_MARGIN


STEPS: dict[str, Step] = {}
_BY_STATUS: dict[VideoStatus, Step] = {}


def register_step(
    name: str,
    *,
    requires: VideoStatus,
    produces: VideoStatus,
    max_runs: int | None = None,
    time_limit_s: int = DEFAULT_TIME_LIMIT_S,
):
    if not SOFT_LIMIT_MARGIN_S < time_limit_s <= MAX_TIME_LIMIT_S:
        raise ValueError(f"time_limit_s must be in {SOFT_LIMIT_MARGIN_S}..{MAX_TIME_LIMIT_S}")

    def deco(handler: Callable[[int], VideoStatus | None]):
        if name in STEPS or requires in _BY_STATUS:
            raise ValueError(f"step {name!r} or status {requires.value!r} already registered")
        step = Step(name, requires, produces, handler, max_runs, time_limit_s)
        STEPS[name] = step
        _BY_STATUS[requires] = step
        return handler

    return deco


def execute_step(video_id: int, step_name: str) -> str:
    step = STEPS[step_name]

    with get_session() as session:
        video = session.get(Video, video_id)
        if video.status != step.requires:
            log.info("video %s: skip %s (status %s)", video_id, step_name, video.status.value)
            return "skipped"
        if step.max_runs is not None:
            runs = session.scalar(
                select(func.count()).select_from(JobEvent).where(
                    JobEvent.video_id == video_id, JobEvent.step == step_name
                )
            )
            if runs >= step.max_runs:
                advance(session, video_id, VideoStatus.failed, step=step_name,
                        message=f"{step_name} exceeded {step.max_runs} run(s)")
                return "done"

    result = step.handler(video_id) or step.produces

    with get_session() as session:
        video = session.execute(
            select(Video).where(Video.id == video_id).with_for_update()
        ).scalar_one()
        if video.status != step.requires:
            return "skipped"
        advance(session, video_id, result, step=step_name)

    dispatch_next(video_id, result)
    return "done"


def dispatch_next(video_id: int, status: VideoStatus) -> bool:
    step = _BY_STATUS.get(status)
    if step is None:
        return False
    from sebar.celery_app import run_step

    run_step.apply_async(
        (video_id, step.name),
        time_limit=step.time_limit_s,
        soft_time_limit=step.time_limit_s - SOFT_LIMIT_MARGIN_S,
    )
    return True


def fail_step(video_id: int, step_name: str, error: BaseException) -> None:
    message = f"{type(error).__name__}: {error}"[:2000]
    with get_session() as session:
        try:
            advance(session, video_id, VideoStatus.failed, step=step_name, message=message)
        except InvalidTransition:
            log_event(session, video_id, step_name, "error", message)
    log.error("video %s failed in %s: %s", video_id, step_name, message)


def sweep_stuck() -> int:
    now = dt.datetime.now(dt.timezone.utc)
    shortest = min((step.stuck_after for step in _BY_STATUS.values()), default=STUCK_MARGIN)
    with get_session() as session:
        rows = session.execute(
            select(Video.id, Video.status, Video.updated_at).where(
                Video.status.in_(list(_BY_STATUS)), Video.updated_at < now - shortest
            )
        ).all()
    stuck = [
        (video_id, status)
        for video_id, status, updated_at in rows
        if (updated_at if updated_at.tzinfo else updated_at.replace(tzinfo=dt.timezone.utc))
        < now - _BY_STATUS[status].stuck_after
    ]
    for video_id, status in stuck:
        dispatch_next(video_id, status)
    return len(stuck)
