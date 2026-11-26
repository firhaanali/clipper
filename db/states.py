from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import JobEvent, Video, VideoStatus

S = VideoStatus

TRANSITIONS: dict[VideoStatus, frozenset[VideoStatus]] = {
    S.discovered: frozenset({S.analyzed, S.failed}),
    S.analyzed: frozenset({S.segmented, S.failed}),
    S.planned: frozenset({S.rendered, S.failed}),
    S.rendered: frozenset({S.awaiting_approval, S.qc_failed, S.failed}),
    S.qc_failed: frozenset({S.rendered, S.failed}),
    S.awaiting_approval: frozenset({S.approved, S.rejected, S.failed}),
    S.rejected: frozenset({S.planned, S.closed}),
    S.approved: frozenset({S.completed, S.failed}),
    S.segmented: frozenset(),
    S.completed: frozenset(),
    S.closed: frozenset(),
    S.failed: frozenset({S.discovered, S.analyzed, S.planned, S.rendered}),
}


class InvalidTransition(Exception):
    pass


def advance(
    session: Session, video_id: int, to: VideoStatus, *, step: str, message: str | None = None
) -> bool:
    video = session.execute(
        select(Video).where(Video.id == video_id).with_for_update()
    ).scalar_one()

    if video.status == to:
        return False
    if to not in TRANSITIONS[video.status]:
        raise InvalidTransition(f"video {video_id}: {video.status.value} -> {to.value}")

    video.status = to
    session.add(JobEvent(video_id=video_id, step=step, status=to.value, message=message))
    session.flush()
    return True


def log_event(session: Session, video_id: int, step: str, status: str, message: str | None = None) -> None:
    session.add(JobEvent(video_id=video_id, step=step, status=status, message=message))
