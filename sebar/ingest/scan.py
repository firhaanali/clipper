from __future__ import annotations

import functools
import re
from pathlib import Path

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import settings
from db.models import SourceType, Video, VideoStatus
from db.session import get_session
from sebar.engine import dispatch_next
from sebar.ingest import drive, url_source, youtube
from sebar.specs import CampaignSpec, load_campaigns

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
    errors: list[str] = []
    for code, spec in load_campaigns().items():
        if not spec.drive_folder_id and not spec.youtube_channels and not spec.source_urls:
            log.warning("campaign %s has no drive_folder_id, youtube_channels or source_urls", code)
        sources = [
            (ch, functools.partial(_scan_channel, ch, code, spec))
            for ch in spec.youtube_channels
        ]
        if spec.source_urls:
            sources.append(("source_urls", functools.partial(_scan_urls, code, spec)))
        if spec.drive_folder_id:
            sources.append(
                (
                    spec.drive_folder_id,
                    functools.partial(_scan, spec.drive_folder_id, campaign=code),
                )
            )
        for label, run in sources:
            try:
                count += run()
            except Exception as exc:
                log.error("scan of %s for campaign %s failed: %s", label, code, exc)
                errors.append(f"{code} {label}: {exc}")
    if errors:
        raise RuntimeError(
            f"ingest encountered {len(errors)} failure(s): {'; '.join(errors)}"
        )
    return count


def _scan_channel(channel: str, campaign: str, spec: CampaignSpec) -> int:
    min_source_s = spec.max_duration_s * 3
    candidates = [
        v
        for v in youtube.latest_videos(channel, spec.channel_recent)
        if v.duration_s is None or v.duration_s >= min_source_s
    ]
    if not candidates:
        return 0

    with get_session() as session:
        keys = [youtube.SOURCE_PREFIX + v.id for v in candidates]
        known = set(
            session.scalars(
                select(Video.drive_file_id).where(Video.drive_file_id.in_(keys))
            )
        )

    incoming_dir = Path(settings.media_dir) / "incoming"
    incoming_dir.mkdir(parents=True, exist_ok=True)
    new_count = 0
    for v in candidates:
        key = youtube.SOURCE_PREFIX + v.id
        if key in known:
            continue
        with get_session() as session:
            video = Video(
                drive_file_id=key,
                checksum=key,
                source_type=SourceType.final,
                campaign=campaign,
                file_name=youtube.file_name(v.title),
                status=VideoStatus.discovered,
            )
            session.add(video)
            session.flush()
            video_id = video.id
            dest = incoming_dir / f"{video_id}.mp4"
            try:
                youtube.download(v.id, dest)
                session.commit()
            except Exception:
                session.rollback()
                for leftover in incoming_dir.glob(f"{video_id}.*"):
                    leftover.unlink(missing_ok=True)
                raise
        log.info(
            "ingested YouTube video %s (%s) for campaign %s as video %s",
            v.id,
            v.title,
            campaign,
            video_id,
        )
        new_count += 1
        dispatch_next(video_id, VideoStatus.discovered)
    return new_count


def _scan_urls(campaign: str, spec: CampaignSpec) -> int:
    keys = {url_source.source_key(url): url for url in spec.source_urls}
    with get_session() as session:
        known = set(
            session.scalars(select(Video.drive_file_id).where(Video.drive_file_id.in_(keys)))
        )

    incoming_dir = Path(settings.media_dir) / "incoming"
    incoming_dir.mkdir(parents=True, exist_ok=True)
    new_count = 0
    errors: list[str] = []
    for key, url in keys.items():
        if key in known:
            continue
        name = url_source.file_name(url)
        with get_session() as session:
            video = Video(
                drive_file_id=key,
                checksum=key,
                source_type=SourceType.final,
                campaign=campaign,
                file_name=name,
                status=VideoStatus.discovered,
            )
            session.add(video)
            session.flush()
            video_id = video.id
            dest = incoming_dir / f"{video_id}{Path(name).suffix}"
            try:
                url_source.download(url, dest)
                session.commit()
            except Exception as exc:
                session.rollback()
                for leftover in incoming_dir.glob(f"{video_id}.*"):
                    leftover.unlink(missing_ok=True)
                log.error("download of %s for campaign %s failed: %s", name, campaign, exc)
                errors.append(f"{name}: {exc}")
                continue
        log.info("ingested %s for campaign %s as video %s", name, campaign, video_id)
        new_count += 1
        dispatch_next(video_id, VideoStatus.discovered)
    if errors:
        raise RuntimeError("; ".join(errors))
    return new_count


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
