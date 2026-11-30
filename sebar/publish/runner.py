from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Callable

from sqlalchemy import select

from config.logging_config import get_logger
from db.models import EditPlan, Platform, Post, PostStatus, Render, Video, VideoStatus
from db.session import get_session
from db.states import advance
from sebar.publish import PermanentPublishError
from sebar.publish.instagram import publish_reel
from sebar.publish.schedule import aware
from sebar.publish.youtube import upload_short
from sebar.specs import load_campaigns

log = get_logger(__name__)

IN_FLIGHT = "in_flight"
LEASE = dt.timedelta(minutes=45)
BACKOFF = (dt.timedelta(minutes=1), dt.timedelta(minutes=5), dt.timedelta(minutes=30))
MAX_ATTEMPTS = len(BACKOFF)
BATCH = 10


def _youtube(file_path: Path, plan: dict) -> str:
    return upload_short(
        file_path=file_path, title=plan["title"], description=plan["description"],
        hashtags=plan["hashtags"],
    )


def _instagram(file_path: Path, plan: dict) -> str:
    return publish_reel(file_path=file_path, caption=plan["caption"], hashtags=plan["hashtags"])


PUBLISHERS: dict[Platform, Callable[[Path, dict], str]] = {
    Platform.youtube: _youtube,
    Platform.instagram: _instagram,
}
TEXT_FIELD = {Platform.youtube: "description", Platform.instagram: "caption"}


def _with_required_text(platform: Platform, plan: dict, campaign: str | None) -> dict:
    spec = load_campaigns().get(campaign or "")
    required = spec.required_for(platform.value) if spec else ""
    if not required or platform not in TEXT_FIELD:
        return plan
    field = TEXT_FIELD[platform]
    text = "\n\n".join(part for part in (plan.get(field, "").strip(), required) if part)
    return {**plan, field: text}


def _finalize_video(session, video_id: int) -> None:
    session.flush()
    statuses = set(session.scalars(select(Post.status).where(Post.video_id == video_id)))
    if PostStatus.scheduled in statuses:
        return
    video = session.get(Video, video_id)
    if video.status != VideoStatus.approved:
        return
    if statuses == {PostStatus.published}:
        advance(session, video_id, VideoStatus.completed, step="publish")
    else:
        advance(session, video_id, VideoStatus.failed, step="publish", message="a post failed")


def publish_due(now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    with get_session() as session:
        ids = session.scalars(
            select(Post.id)
            .where(Post.status == PostStatus.scheduled, Post.scheduled_at <= now)
            .order_by(Post.scheduled_at).limit(BATCH)
        ).all()
    return sum(_publish_one(post_id, now) for post_id in ids)


def _publish_one(post_id: int, now: dt.datetime) -> bool:
    with get_session() as session:
        post = session.execute(
            select(Post).where(Post.id == post_id).with_for_update()
        ).scalar_one()
        if post.status != PostStatus.scheduled or post.external_id or aware(post.scheduled_at) > now:
            return False
        if post.last_error == IN_FLIGHT:
            post.status = PostStatus.failed
            post.last_error = "outcome unknown after a crash: check the platform before re-posting"
            log.error("post %s needs manual check: upload outcome unknown", post_id)
            _finalize_video(session, post.video_id)
            return False
        post.attempts += 1
        post.last_error = IN_FLIGHT
        post.scheduled_at = now + LEASE
        attempts, platform, video_id = post.attempts, post.platform, post.video_id
        render_path = Path(session.get(Render, post.render_id).file_path)
        campaign = session.get(Video, video_id).campaign
        plan_json = session.scalars(
            select(EditPlan.plan_json).where(EditPlan.video_id == video_id)
            .order_by(EditPlan.version.desc())
        ).first()
    plan = _with_required_text(platform, plan_json["platforms"][platform.value], campaign)

    error: str | None = None
    permanent = False
    external_id = None
    try:
        external_id = PUBLISHERS[platform](render_path, plan)
    except PermanentPublishError as exc:
        error, permanent = str(exc), True
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"[:2000]

    with get_session() as session:
        post = session.execute(
            select(Post).where(Post.id == post_id).with_for_update()
        ).scalar_one()
        if error is None:
            post.status, post.external_id, post.last_error = PostStatus.published, external_id, None
            post.published_at = dt.datetime.now(dt.timezone.utc)
        elif permanent or attempts >= MAX_ATTEMPTS:
            post.status, post.last_error = PostStatus.failed, error
            log.error("post %s failed: %s", post_id, error)
        else:
            post.last_error = error
            post.scheduled_at = now + BACKOFF[attempts - 1]
        _finalize_video(session, video_id)
    return error is None
