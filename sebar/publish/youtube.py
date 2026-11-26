from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import urllib.parse

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from config.logging_config import get_logger
from config.settings import settings
from sebar.publish import PermanentPublishError, PublishError

log = get_logger(__name__)

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
TOKEN_URI = "https://oauth2.googleapis.com/token"
CATEGORY_HOWTO = "26"
CHUNK_SIZE = 8 * 1024 * 1024


def _sanitize(text: str) -> str:
    for secret in (
        settings.youtube_refresh_token,
        settings.youtube_client_secret,
        settings.youtube_client_id,
    ):
        if secret:
            text = text.replace(secret, "[REDACTED]")
            quoted = urllib.parse.quote(secret)
            if quoted != secret:
                text = text.replace(quoted, "[REDACTED]")
    return text


def _extract_reasons(exc: HttpError) -> list[str]:
    reasons: list[str] = []
    if hasattr(exc, "error_details") and exc.error_details:
        for detail in exc.error_details:
            if isinstance(detail, dict):
                if "reason" in detail:
                    reasons.append(str(detail["reason"]))
                if "message" in detail:
                    reasons.append(str(detail["message"]))
    if hasattr(exc, "reason") and exc.reason:
        reasons.append(str(exc.reason))
    if hasattr(exc, "content") and exc.content:
        content_str = (
            exc.content.decode("utf-8")
            if isinstance(exc.content, bytes)
            else str(exc.content)
        )
        try:
            data = json.loads(content_str)
            if isinstance(data, dict):
                error_obj = data.get("error", {})
                if isinstance(error_obj, dict):
                    for item in error_obj.get("errors", []):
                        if isinstance(item, dict):
                            if "reason" in item:
                                reasons.append(str(item["reason"]))
                            if "message" in item:
                                reasons.append(str(item["message"]))
                    if "status" in error_obj:
                        reasons.append(str(error_obj["status"]))
                    if "message" in error_obj:
                        reasons.append(str(error_obj["message"]))
        except Exception:
            reasons.append(content_str)
    return reasons


def _map_error(exc: Exception) -> PublishError:
    msg = _sanitize(str(exc))

    if isinstance(exc, RefreshError):
        return PermanentPublishError(msg)

    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return PublishError(msg)

    try:
        import httpx

        if isinstance(exc, httpx.TransportError):
            return PublishError(msg)
    except ImportError:
        pass

    if isinstance(exc, HttpError):
        status = getattr(exc.resp, "status", None)
        reasons = _extract_reasons(exc)
        reasons_lower = [r.lower() for r in reasons]

        is_quota = any(
            "quotaexceeded" in r or "ratelimitexceeded" in r
            for r in reasons_lower
        )

        if is_quota or (status is not None and status >= 500) or status == 429:
            return PublishError(msg)

        if status in (400, 401, 403) or (
            status is not None and 400 <= status < 500
        ):
            return PermanentPublishError(msg)

        return PublishError(msg)

    return PublishError(msg)


def _build_service() -> Any:
    creds = Credentials(
        token=None,
        refresh_token=settings.youtube_refresh_token,
        client_id=settings.youtube_client_id,
        client_secret=settings.youtube_client_secret,
        token_uri=TOKEN_URI,
        scopes=SCOPES,
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload_short(
    *,
    file_path: Path | str,
    title: str,
    description: str,
    hashtags: list[str],
) -> str:
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Video file not found: {p}")

    if settings.dry_run:
        log.info("[DRY_RUN] Skip upload of %s (title=%s)", p, title)
        return "DRYRUN"

    seen: set[str] = set()
    norm_tags: list[str] = []
    for h in hashtags:
        cleaned = h.strip()
        if not cleaned:
            continue
        with_hash = f"#{cleaned.lstrip('#')}"
        if with_hash.lower() not in seen:
            seen.add(with_hash.lower())
            norm_tags.append(with_hash)

    if "#shorts" not in seen:
        seen.add("#shorts")
        norm_tags.append("#Shorts")

    tags = [t.lstrip("#") for t in norm_tags]
    hashtags_str = " ".join(norm_tags)

    desc_clean = description.strip()
    if desc_clean:
        max_desc_len = 4900 - len(hashtags_str) - 2
        if max_desc_len > 0:
            desc_clean = desc_clean[:max_desc_len].rstrip()
            final_desc = f"{desc_clean}\n\n{hashtags_str}"
        else:
            final_desc = hashtags_str[:4900]
    else:
        final_desc = hashtags_str[:4900]

    body = {
        "snippet": {
            "title": title[:100],
            "description": final_desc,
            "tags": tags,
            "categoryId": CATEGORY_HOWTO,
        },
        "status": {
            "privacyStatus": settings.youtube_privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    try:
        service = _build_service()
        media = MediaFileUpload(str(p), chunksize=CHUNK_SIZE, resumable=True)
        request = service.videos().insert(
            part="snippet,status", body=body, media_body=media
        )
    except (PublishError, FileNotFoundError):
        raise
    except Exception as exc:
        raise _map_error(exc) from exc

    try:
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                log.info("Upload progress: %d%%", int(status.progress() * 100))
    except Exception as exc:
        mapped = _map_error(exc)
        definitive = isinstance(exc, HttpError) and exc.resp.status < 500
        if not isinstance(mapped, PermanentPublishError) and not definitive:
            raise PermanentPublishError(
                f"upload outcome unknown, check the channel before retrying: {mapped}"
            ) from exc
        raise mapped from exc

    video_id = str(response["id"])
    log.info("Uploaded to YouTube: https://youtu.be/%s", video_id)
    return video_id
