from __future__ import annotations

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import settings
from db.models import JobEvent, SourceType, Video, VideoStatus
from db.session import get_session
from db.states import log_event
from sebar.ingest import drive, url_source, youtube

log = get_logger(__name__)


def archive_finished() -> int:
    errors: list[Exception] = []
    moved_count = 0

    with get_session() as session:
        videos = session.scalars(
            select(Video)
            .where(
                Video.source_type == SourceType.final,
                Video.drive_file_id.not_like(f"{youtube.SOURCE_PREFIX}%"),
                Video.drive_file_id.not_like(f"{url_source.SOURCE_PREFIX}%"),
                Video.status.in_(
                    (VideoStatus.completed, VideoStatus.segmented, VideoStatus.failed, VideoStatus.closed)
                ),
            )
            .order_by(Video.id.asc())
        ).all()

        for video in videos:
            if video.status in (VideoStatus.completed, VideoStatus.segmented):
                target_folder_id = settings.drive_done_folder_id
            elif video.status in (VideoStatus.failed, VideoStatus.closed):
                target_folder_id = settings.drive_failed_folder_id
            else:
                continue

            if not target_folder_id:
                log.debug(
                    "Target folder for video %s (%s) is empty, skipping",
                    video.id,
                    video.status,
                )
                continue

            latest_move = session.scalars(
                select(JobEvent)
                .where(
                    JobEvent.video_id == video.id,
                    JobEvent.step == "drive",
                    JobEvent.status == "moved",
                )
                .order_by(JobEvent.id.desc())
            ).first()

            if latest_move and latest_move.message == target_folder_id:
                continue

            try:
                drive.move_file(video.drive_file_id, target_folder_id)
                log_event(session, video.id, "drive", "moved", target_folder_id)
                session.commit()
                moved_count += 1
                log.info(
                    "Moved video %s (%s) to folder %s",
                    video.id,
                    video.status,
                    target_folder_id,
                )
            except Exception as exc:
                session.rollback()
                log.error(
                    "Failed moving video %s to folder %s: %s",
                    video.id,
                    target_folder_id,
                    exc,
                )
                errors.append(exc)

    if errors:
        if len(errors) == 1:
            raise RuntimeError(f"Archive failed: {errors[0]}") from errors[0]
        raise RuntimeError(f"Archive failed with {len(errors)} errors: {errors}")

    return moved_count

