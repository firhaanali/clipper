from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

from config.logging_config import get_logger
from config.settings import settings

log = get_logger(__name__)

SCOPES = ["https://www.googleapis.com/auth/drive"]


@dataclass(frozen=True)
class DriveFile:
    id: str
    name: str
    md5: str
    size: int


def get_drive_service() -> Any:
    creds_file = settings.drive_service_account_file
    if not creds_file or not Path(creds_file).is_file():
        raise FileNotFoundError(f"Drive service account file not found: {creds_file}")
    credentials = service_account.Credentials.from_service_account_file(
        creds_file, scopes=SCOPES
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def list_videos(folder_id: str | None = None) -> list[DriveFile]:
    target_folder = folder_id or settings.drive_final_folder_id
    if not target_folder:
        log.warning("drive_final_folder_id is not set")
        return []

    service = get_drive_service()
    q = f"'{target_folder}' in parents and trashed = false and mimeType contains 'video/'"
    page_token = None
    files: list[DriveFile] = []

    while True:
        response = (
            service.files()
            .list(
                q=q,
                spaces="drive",
                fields="nextPageToken, files(id, name, md5Checksum, size)",
                pageToken=page_token,
                pageSize=100,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        for item in response.get("files", []):
            files.append(
                DriveFile(
                    id=item["id"],
                    name=item["name"],
                    md5=item.get("md5Checksum", "") or "",
                    size=int(item.get("size", 0)),
                )
            )
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return files


def download(file_id: str, dest: Path) -> None:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_file = dest.with_suffix(dest.suffix + ".part")

    service = get_drive_service()
    request = service.files().get_media(fileId=file_id, supportsAllDrives=True)

    try:
        with open(part_file, "wb") as f:
            downloader = MediaIoBaseDownload(f, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()
        os.replace(part_file, dest)
    except Exception:
        if part_file.exists():
            try:
                part_file.unlink()
            except OSError:
                pass
        raise


def move_file(file_id: str, to_folder_id: str) -> None:
    service = get_drive_service()
    file_info = (
        service.files()
        .get(fileId=file_id, fields="parents", supportsAllDrives=True)
        .execute()
    )
    parents = file_info.get("parents", [])
    if parents == [to_folder_id]:
        return

    remove_parents = ",".join(parents)
    update_kwargs: dict[str, Any] = {
        "fileId": file_id,
        "addParents": to_folder_id,
        "supportsAllDrives": True,
        "fields": "id",
    }
    if remove_parents:
        update_kwargs["removeParents"] = remove_parents

    service.files().update(**update_kwargs).execute()
