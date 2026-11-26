from __future__ import annotations

import datetime as dt
from pathlib import Path
import re
import time
import urllib.parse

import httpx

from config.logging_config import get_logger
from config.settings import settings
from db.models import Platform
from sebar.publish import PermanentPublishError, PublishError
from sebar.security.tokens import load_account, save_account

log = get_logger(__name__)

GRAPH_VERSION = "v26.0"
GRAPH_BASE_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"
RUPLOAD_BASE_URL = f"https://rupload.facebook.com/ig-api-upload/{GRAPH_VERSION}"
TOKEN_REFRESH_URL = "https://graph.instagram.com/refresh_access_token"

MAX_POLL_TIME_S = 300
POLL_INTERVAL_S = 5.0
MAX_CAPTION_LEN = 2200
UPLOAD_HOST = "rupload.facebook.com"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _sanitize(text: str, token: str | None = None) -> str:
    tokens_to_sanitize: set[str] = set()
    if token:
        tokens_to_sanitize.add(token)
    if settings.instagram_app_secret:
        tokens_to_sanitize.add(settings.instagram_app_secret)
    if settings.instagram_app_id:
        tokens_to_sanitize.add(settings.instagram_app_id)

    try:
        _, loaded_tok, _ = load_account(Platform.instagram)
        if loaded_tok:
            tokens_to_sanitize.add(loaded_tok)
    except Exception:
        pass

    for tok in tokens_to_sanitize:
        if tok:
            text = text.replace(tok, "[REDACTED]")
            quoted = urllib.parse.quote(tok)
            if quoted != tok:
                text = text.replace(quoted, "[REDACTED]")
    return text


def format_caption(caption: str, hashtags: list[str]) -> str:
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

    hashtags_str = " ".join(norm_tags)
    caption_clean = caption.strip()

    if not hashtags_str:
        return caption_clean[:MAX_CAPTION_LEN]

    if not caption_clean:
        return hashtags_str[:MAX_CAPTION_LEN]

    needed_tags_len = len(hashtags_str) + 2
    max_caption_len = MAX_CAPTION_LEN - needed_tags_len

    if max_caption_len > 0:
        caption_clean = caption_clean[:max_caption_len].rstrip()
        return f"{caption_clean}\n\n{hashtags_str}"
    else:
        return hashtags_str[:MAX_CAPTION_LEN]


def _map_api_error(exc: Exception, token: str | None = None) -> PublishError:
    msg = _sanitize(str(exc), token)

    if isinstance(exc, (httpx.TimeoutException, TimeoutError, ConnectionError, OSError)):
        return PublishError(msg)

    if isinstance(exc, httpx.HTTPStatusError):
        resp = exc.response
        status_code = resp.status_code if resp is not None else 500

        code = None
        error_msg = ""
        try:
            data = resp.json()
            if isinstance(data, dict):
                error_obj = data.get("error", {})
                if isinstance(error_obj, dict):
                    code = error_obj.get("code")
                    error_msg = error_obj.get("message", "")
        except Exception:
            pass

        clean_error_msg = _sanitize(error_msg, token) if error_msg else msg

        if code in (4, 17, 32, 613) or status_code == 429:
            return PublishError(clean_error_msg)

        if status_code >= 500:
            return PublishError(clean_error_msg)

        if code == 190 or status_code == 401:
            return PermanentPublishError(clean_error_msg)

        if 400 <= status_code < 500:
            return PermanentPublishError(clean_error_msg)

        return PublishError(clean_error_msg)

    return PublishError(msg)


def _outcome_unknown(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response is not None and exc.response.status_code >= 500
    return isinstance(exc, (httpx.TransportError, TimeoutError, ConnectionError, OSError))


def publish_reel(
    *,
    file_path: Path | str,
    caption: str,
    hashtags: list[str],
) -> str:
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Video file not found: {p}")

    if settings.dry_run:
        log.info("[DRY_RUN] Skip Instagram Reel upload of %s", p)
        return "DRYRUN"

    try:
        account_id, access_token, _ = load_account(Platform.instagram)
    except Exception as exc:
        raise PermanentPublishError(_sanitize(str(exc))) from exc

    full_caption = format_caption(caption, hashtags)
    base_url = f"https://graph.facebook.com/{settings.instagram_graph_version or GRAPH_VERSION}"
    rupload_url = (
        f"https://rupload.facebook.com/ig-api-upload/{settings.instagram_graph_version or GRAPH_VERSION}"
    )

    with httpx.Client() as client:
        create_url = f"{base_url}/{account_id}/media"
        create_data = {
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": full_caption,
        }
        create_headers = {"Authorization": f"Bearer {access_token}"}
        try:
            resp = client.post(create_url, data=create_data, headers=create_headers, timeout=30.0)
            resp.raise_for_status()
            create_json = resp.json()
        except Exception as exc:
            mapped = _map_api_error(exc, access_token)
            raise mapped from exc

        container_id = str(create_json.get("id") or "")
        if not _ID_RE.match(container_id):
            raise PermanentPublishError("Container creation did not return a valid id")
        upload_uri = create_json.get("uri") or ""
        parsed = urllib.parse.urlparse(upload_uri)
        if parsed.scheme != "https" or parsed.hostname != UPLOAD_HOST:
            upload_uri = f"{rupload_url}/{container_id}"

        file_bytes = p.read_bytes()
        upload_headers = {
            "Authorization": f"OAuth {access_token}",
            "offset": "0",
            "file_size": str(len(file_bytes)),
            "Content-Type": "application/octet-stream",
        }
        try:
            resp = client.post(
                upload_uri,
                content=file_bytes,
                headers=upload_headers,
                timeout=120.0,
            )
            resp.raise_for_status()
        except Exception as exc:
            mapped = _map_api_error(exc, access_token)
            raise mapped from exc

        start_time = time.monotonic()
        status_url = f"{base_url}/{container_id}"
        poll_headers = {"Authorization": f"Bearer {access_token}"}

        while True:
            try:
                resp = client.get(
                    status_url,
                    params={"fields": "status_code"},
                    headers=poll_headers,
                    timeout=30.0,
                )
                resp.raise_for_status()
                status_data = resp.json()
            except Exception as exc:
                mapped = _map_api_error(exc, access_token)
                raise mapped from exc

            status_code = status_data.get("status_code")
            if status_code == "FINISHED":
                break
            if status_code in ("ERROR", "EXPIRED"):
                raise PermanentPublishError(
                    f"Container {container_id} failed with status: {status_code}"
                )

            if time.monotonic() - start_time >= MAX_POLL_TIME_S:
                raise PublishError(
                    f"Container {container_id} polling timed out after {MAX_POLL_TIME_S}s"
                )
            time.sleep(POLL_INTERVAL_S)

        publish_url = f"{base_url}/{account_id}/media_publish"
        publish_data = {"creation_id": container_id}
        publish_headers = {"Authorization": f"Bearer {access_token}"}
        try:
            resp = client.post(
                publish_url,
                data=publish_data,
                headers=publish_headers,
                timeout=30.0,
            )
            resp.raise_for_status()
            publish_json = resp.json()
        except Exception as exc:
            if _outcome_unknown(exc):
                raise PermanentPublishError(
                    "media_publish outcome unknown: check the Instagram account before re-posting"
                ) from None
            mapped = _map_api_error(exc, access_token)
            raise mapped from exc

        media_id = publish_json.get("id")
        if not media_id:
            raise PermanentPublishError("media_publish did not return an id")

        log.info("Published Instagram Reel: %s", media_id)
        return str(media_id)


def refresh_token_if_needed(now: dt.datetime | None = None) -> bool:
    try:
        account_id, token, expires_at = load_account(Platform.instagram)
    except Exception as exc:
        raise PublishError(_sanitize(str(exc))) from exc
    if expires_at is None:
        return False

    current_time = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=dt.timezone.utc)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=dt.timezone.utc)
        time_left = expires_at - current_time
        if time_left > dt.timedelta(days=10):
            return False

    url = TOKEN_REFRESH_URL
    params = {
        "grant_type": "ig_refresh_token",
        "access_token": token,
    }
    headers = {"Authorization": f"Bearer {token}"}

    try:
        with httpx.Client() as client:
            resp = client.get(url, params=params, headers=headers, timeout=30.0)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        mapped = _map_api_error(exc, token)
        raise PublishError(_sanitize(str(mapped), token)) from None

    new_token = data.get("access_token")
    expires_in = data.get("expires_in")
    if not new_token:
        raise PublishError("Refresh response missing access_token")

    new_expires_at = (
        current_time + dt.timedelta(seconds=int(expires_in))
        if expires_in is not None
        else None
    )
    save_account(Platform.instagram, account_id, new_token, new_expires_at)
    return True
