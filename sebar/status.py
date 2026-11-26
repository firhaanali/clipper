from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from config.settings import settings
from db.models import JobEvent, Post, PostStatus, Render, Video, VideoStatus
from db.session import get_session


def get_summary() -> dict[str, Any]:
    with get_session() as s:
        videos: dict[str, int] = {st.value: 0 for st in VideoStatus}
        v_rows = s.execute(
            select(Video.status, func.count(Video.id)).group_by(Video.status)
        ).all()
        for status_val, count in v_rows:
            key = status_val.value if hasattr(status_val, "value") else str(status_val)
            if key in videos:
                videos[key] = count

        posts: dict[str, int] = {st.value: 0 for st in PostStatus}
        p_rows = s.execute(
            select(Post.status, func.count(Post.id)).group_by(Post.status)
        ).all()
        for status_val, count in p_rows:
            key = status_val.value if hasattr(status_val, "value") else str(status_val)
            if key in posts:
                posts[key] = count

        earliest_scheduled = s.scalar(
            select(func.min(Post.scheduled_at)).where(
                Post.status == PostStatus.scheduled,
                Post.scheduled_at.is_not(None),
            )
        )
        next_post_at: str | None = None
        if earliest_scheduled is not None:
            if hasattr(earliest_scheduled, "isoformat"):
                next_post_at = earliest_scheduled.isoformat()
            else:
                next_post_at = str(earliest_scheduled)

        return {
            "videos": videos,
            "posts": posts,
            "dry_run": settings.dry_run,
            "next_post_at": next_post_at,
        }


def get_videos(limit: int = 50) -> list[dict[str, Any]]:
    effective_limit = min(max(1, limit), 200)
    with get_session() as s:
        videos = s.scalars(
            select(Video)
            .order_by(Video.updated_at.desc(), Video.id.desc())
            .limit(effective_limit)
        ).all()

        results: list[dict[str, Any]] = []
        for v in videos:
            latest_failed = s.scalars(
                select(JobEvent)
                .where(JobEvent.video_id == v.id, JobEvent.status == "failed")
                .order_by(JobEvent.id.desc())
                .limit(1)
            ).first()

            last_error: str | None = None
            if latest_failed and latest_failed.message is not None:
                last_error = latest_failed.message[:300]

            results.append(
                {
                    "id": v.id,
                    "sku": v.sku,
                    "file_name": v.file_name,
                    "status": (
                        v.status.value
                        if hasattr(v.status, "value")
                        else str(v.status)
                    ),
                    "updated_at": (
                        v.updated_at.isoformat() if v.updated_at else None
                    ),
                    "last_error": last_error,
                }
            )
        return results


def get_video_detail(video_id: int) -> dict[str, Any] | None:
    with get_session() as s:
        video = s.get(Video, video_id)
        if video is None:
            return None

        events = s.scalars(
            select(JobEvent)
            .where(JobEvent.video_id == video_id)
            .order_by(JobEvent.id.desc())
            .limit(50)
        ).all()

        job_events = [
            {
                "step": e.step,
                "status": e.status,
                "message": e.message[:300] if e.message is not None else None,
                "created_at": (
                    e.created_at.isoformat() if e.created_at else None
                ),
            }
            for e in events
        ]

        renders_rows = s.scalars(
            select(Render)
            .where(Render.video_id == video_id)
            .order_by(Render.id.asc())
        ).all()

        renders = [
            {
                "platform": (
                    r.platform.value
                    if hasattr(r.platform, "value")
                    else str(r.platform)
                ),
                "plan_version": r.plan_version,
                "duration_s": r.duration_s,
                "qc_status": (
                    r.qc_status.value
                    if hasattr(r.qc_status, "value")
                    else str(r.qc_status)
                ),
                "qc_report": r.qc_report,
            }
            for r in renders_rows
        ]

        posts_rows = s.scalars(
            select(Post)
            .where(Post.video_id == video_id)
            .order_by(Post.id.asc())
        ).all()

        posts = [
            {
                "platform": (
                    p.platform.value
                    if hasattr(p.platform, "value")
                    else str(p.platform)
                ),
                "status": (
                    p.status.value
                    if hasattr(p.status, "value")
                    else str(p.status)
                ),
                "scheduled_at": (
                    p.scheduled_at.isoformat() if p.scheduled_at else None
                ),
                "published_at": (
                    p.published_at.isoformat() if p.published_at else None
                ),
                "external_id": p.external_id,
                "attempts": p.attempts,
                "last_error": (
                    p.last_error[:300] if p.last_error is not None else None
                ),
            }
            for p in posts_rows
        ]

        return {
            "id": video.id,
            "drive_file_id": video.drive_file_id,
            "checksum": video.checksum,
            "source_type": (
                video.source_type.value
                if hasattr(video.source_type, "value")
                else str(video.source_type)
            ),
            "sku": video.sku,
            "file_name": video.file_name,
            "status": (
                video.status.value
                if hasattr(video.status, "value")
                else str(video.status)
            ),
            "created_at": (
                video.created_at.isoformat() if video.created_at else None
            ),
            "updated_at": (
                video.updated_at.isoformat() if video.updated_at else None
            ),
            "job_events": job_events,
            "renders": renders,
            "posts": posts,
        }


def get_posts(status: PostStatus | str, limit: int = 50) -> list[dict[str, Any]]:
    if isinstance(status, str):
        status = PostStatus(status)
    effective_limit = min(max(1, limit), 200)
    with get_session() as s:
        posts = s.scalars(
            select(Post)
            .where(Post.status == status)
            .order_by(Post.scheduled_at.desc(), Post.id.desc())
            .limit(effective_limit)
        ).all()

        return [
            {
                "id": p.id,
                "video_id": p.video_id,
                "render_id": p.render_id,
                "platform": (
                    p.platform.value
                    if hasattr(p.platform, "value")
                    else str(p.platform)
                ),
                "status": (
                    p.status.value
                    if hasattr(p.status, "value")
                    else str(p.status)
                ),
                "scheduled_at": (
                    p.scheduled_at.isoformat() if p.scheduled_at else None
                ),
                "published_at": (
                    p.published_at.isoformat() if p.published_at else None
                ),
                "external_id": p.external_id,
                "attempts": p.attempts,
                "last_error": (
                    p.last_error[:300] if p.last_error is not None else None
                ),
            }
            for p in posts
        ]

