from __future__ import annotations

import functools
import io
from pathlib import Path
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseUpload

from config.settings import settings
from sebar.google_oauth import user_credentials

FOLDER_MIME = "application/vnd.google-apps.folder"


def _service() -> Any:
    return build("drive", "v3", credentials=user_credentials(), cache_discovery=False)


def _quote(name: str) -> str:
    return name.replace("\\", "\\\\").replace("'", "\\'")


def _find(service: Any, name: str, parent: str | None = None, folder: bool = False) -> str | None:
    q = [f"name = '{_quote(name)}'", "trashed = false"]
    if folder:
        q.append(f"mimeType = '{FOLDER_MIME}'")
    if parent:
        q.append(f"'{parent}' in parents")
    files = service.files().list(q=" and ".join(q), fields="files(id)", pageSize=1).execute().get("files")
    return files[0]["id"] if files else None


@functools.lru_cache(maxsize=4)
def folder_id(name: str | None = None) -> str:
    name = name or settings.pack_drive_folder
    service = _service()
    found = _find(service, name, folder=True)
    if found:
        return found
    return service.files().create(body={"name": name, "mimeType": FOLDER_MIME}, fields="id").execute()["id"]


def upload_file(path: Path, name: str, mime: str) -> str:
    service = _service()
    parent = folder_id()
    existing = _find(service, name, parent)
    if existing:
        return existing
    media = MediaFileUpload(str(path), mimetype=mime, resumable=True)
    return service.files().create(
        body={"name": name, "parents": [parent]}, media_body=media, fields="id"
    ).execute()["id"]


def put_text(name: str, text: str) -> str:
    service = _service()
    parent = folder_id()
    media = MediaIoBaseUpload(io.BytesIO(text.encode("utf-8")), mimetype="text/plain")
    existing = _find(service, name, parent)
    if existing:
        service.files().update(fileId=existing, media_body=media).execute()
        return existing
    return service.files().create(
        body={"name": name, "parents": [parent]}, media_body=media, fields="id"
    ).execute()["id"]
