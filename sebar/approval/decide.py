from __future__ import annotations

from typing import Literal

from sqlalchemy import select

from db.models import Approval, ApprovalStatus, EditPlan, Render, Video, VideoStatus
from db.session import get_session
from db.states import advance
from sebar.engine import dispatch_next

Outcome = Literal["ok", "stale", "already_decided"]


def decide(
    video_id: int, plan_version: int, *, approved: bool, decided_by: str, note: str | None = None
) -> Outcome:
    target = VideoStatus.approved if approved else VideoStatus.rejected
    with get_session() as session:
        video = session.execute(
            select(Video).where(Video.id == video_id).with_for_update()
        ).scalar_one_or_none()
        if video is None or video.status != VideoStatus.awaiting_approval:
            return "already_decided"
        latest = session.scalar(
            select(EditPlan.version).where(EditPlan.video_id == video_id)
            .order_by(EditPlan.version.desc())
        )
        render_ids = session.scalars(
            select(Render.id).where(Render.video_id == video_id, Render.plan_version == plan_version)
        ).all()
        if latest != plan_version or not render_ids:
            return "stale"
        status = ApprovalStatus.approved if approved else ApprovalStatus.rejected
        for render_id in render_ids:
            session.add(Approval(
                render_id=render_id, status=status, decided_by=decided_by[:64], note=note,
            ))
        advance(session, video_id, target, step="approval", message=f"by {decided_by}"[:200])
    dispatch_next(video_id, target)
    return "ok"
