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

STUCK_AFTER = dt.timedelta(minutes=45)


class PermanentError(Exception):
    pass


@dataclass(frozen=True)
class Step:
    name: str
    requires: VideoStatus
    produces: VideoStatus
    handler: Callable[[int], VideoStatus | None]
    max_runs: int | None = None


STEPS: dict[str, Step] = {}
_BY_STATUS: dict[VideoStatus, Step] = {}


def register_step(
    name: str, *, requires: VideoStatus, produces: VideoStatus, max_runs: int | None = None
):

    def deco(handler: Callable[[int], VideoStatus | None]):
        if name in STEPS or requires in _BY_STATUS:
            raise ValueError(f"step {name!r} or status {requires.value!r} already registered")
        step = Step(name, requires, produces, handler, max_runs)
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

    run_step.delay(video_id, step.name)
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
    cutoff = dt.datetime.now(dt.timezone.utc) - STUCK_AFTER
    with get_session() as session:
        rows = session.execute(
            select(Video.id, Video.status).where(
                Video.status.in_(list(_BY_STATUS)), Video.updated_at < cutoff
            )
        ).all()
    for video_id, status in rows:
        dispatch_next(video_id, status)
    return len(rows)
