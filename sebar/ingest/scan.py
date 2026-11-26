from __future__ import annotations

from pathlib import Path
import re

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import settings
from db.models import SourceType, Video, VideoStatus
from db.session import get_session
from sebar.engine import dispatch_next
from sebar.ingest import drive
from sebar.specs import load_campaigns

log = get_logger(__name__)

SKU_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def parse_sku(file_name: str) -> str | None:
    stem = Path(file_name).stem.strip().upper()
    if not SKU_PATTERN.match(stem):
        return None
    return stem


def scan_folder(folder_id: str | None = None, campaign: str | None = None) -> int:
    if folder_id:
        return _scan(folder_id, campaign=campaign)
    count = 0
    for code, spec in load_campaigns().items():
        if spec.drive_folder_id:
            count += _scan(spec.drive_folder_id, campaign=code)
        else:
            log.warning("campaign %s has no drive_folder_id", code)
    return count


def _scan(target_folder: str, *, campaign: str | None) -> int:
    if not target_folder:
        return 0

    drive_files = drive.list_videos(target_folder)
    if not drive_files:
        return 0

    with get_session() as session:
        existing_drive_ids = set(session.scalars(select(Video.drive_file_id)).all())
        existing_checksums = set(session.scalars(select(Video.checksum)).all())

    seen_drive_ids = set(existing_drive_ids)
    seen_checksums = set(existing_checksums)

    incoming_dir = Path(settings.media_dir) / "incoming"
    incoming_dir.mkdir(parents=True, exist_ok=True)

    new_count = 0
    failed_count = 0

    for f in drive_files:
        if not f.md5:
            log.warning("Skipping %r: Drive returned no md5 checksum", f.name)
            continue
        if f.id in seen_drive_ids or f.md5 in seen_checksums:
            log.debug("Skipping already ingested file %s (md5=%s)", f.name, f.md5)
            continue

        suffix = Path(f.name).suffix

        with get_session() as session:
            video = Video(
                drive_file_id=f.id,
                checksum=f.md5,
                source_type=SourceType.final,
                campaign=campaign,
                file_name=f.name,
                status=VideoStatus.discovered,
            )
            session.add(video)
            session.flush()
            video_id = video.id

            dest_path = incoming_dir / f"{video_id}{suffix}"

            try:
                drive.download(f.id, dest_path)
                session.commit()
            except Exception as exc:
                session.rollback()
                failed_count += 1
                log.error("Failed to download video %s (%s): %s", video_id, f.name, exc)
                if dest_path.exists():
                    try:
                        dest_path.unlink()
                    except OSError:
                        pass
                continue

        seen_drive_ids.add(f.id)
        seen_checksums.add(f.md5)
        new_count += 1
        dispatch_next(video_id, VideoStatus.discovered)

    if failed_count > 0:
        raise RuntimeError(
            f"Drive ingest encountered {failed_count} failure(s) during scan"
        )

    return new_count
