from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select

from config.logging_config import get_logger
from config.settings import settings
from db.models import EditPlan, Video, VideoStatus
from db.session import get_session
from sebar.approval.decide import decide
from sebar.publish.schedule import aware, load_peak_times
from sebar.specs import load_campaigns

log = get_logger(__name__)

DECIDED_BY = "auto"


def queue_limit() -> int | None:
    if not settings.youtube_api_upload:
        return None
    return load_peak_times().youtube.slots_per_day() * settings.auto_queue_days


def auto_approve(now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    expire_before = now - dt.timedelta(days=settings.clip_expire_days)
    campaigns = load_campaigns()
    latest = (
        select(EditPlan.video_id, func.max(EditPlan.version).label("version"))
        .group_by(EditPlan.video_id)
        .subquery()
    )
    with get_session() as session:
        clips = session.execute(
            select(
                Video.id,
                Video.campaign,
                Video.clip_score,
                Video.updated_at,
                latest.c.version,
            )
            .join(latest, latest.c.video_id == Video.id)
            .where(
                Video.status == VideoStatus.awaiting_approval,
                Video.parent_id.is_not(None),
            )
            .order_by(Video.clip_score.desc(), Video.id)
        ).all()
        in_queue = session.scalar(
            select(func.count())
            .select_from(Video)
            .where(Video.status == VideoStatus.approved, Video.parent_id.is_not(None))
        )

    limit = queue_limit()
    room = None if limit is None else limit - in_queue
    decided = 0
    for clip_id, campaign, score, updated_at, version in clips:
        spec = campaigns.get(campaign or "")
        threshold = spec.auto_approve_score if spec else None
        score = score or 0
        if threshold is None or score < threshold:
            note = (
                f"score {score:.0f} below {threshold}"
                if threshold is not None
                else "unknown campaign"
            )
            outcome = decide(
                clip_id, version, approved=False, decided_by=DECIDED_BY, note=note
            )
        elif aware(updated_at) < expire_before:
            outcome = decide(
                clip_id,
                version,
                approved=False,
                decided_by=DECIDED_BY,
                note="expired in queue",
            )
        elif room is None or room > 0:
            outcome = decide(
                clip_id,
                version,
                approved=True,
                decided_by=DECIDED_BY,
                note=f"score {score:.0f}",
            )
            if outcome == "ok" and room is not None:
                room -= 1
        else:
            continue
        if outcome == "ok":
            decided += 1
        else:
            log.warning("auto decision for clip %s was %s", clip_id, outcome)
    return decided

