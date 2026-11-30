from __future__ import annotations

import shutil
import sys

from sqlalchemy import func, select, text

from config.settings import settings
from db.models import Video
from db.session import get_session
from sebar.approval.telegram import approver_ids
from sebar.specs import load_campaigns


def _db() -> str:
    with get_session() as session:
        session.execute(text("select 1"))
        count = session.scalar(select(func.count()).select_from(Video))
    return f"{count} videos"


def _redis() -> str:
    import redis

    redis.Redis.from_url(settings.redis_url).ping()
    return "ping ok"


def _campaigns() -> str:
    campaigns = load_campaigns()
    if not campaigns:
        raise RuntimeError("config/campaigns.yaml is empty")
    if "DEMO" in campaigns:
        raise RuntimeError("replace the DEMO entry in config/campaigns.yaml with a real campaign")
    missing = [
        code for code, c in campaigns.items()
        if not c.drive_folder_id and not c.youtube_channels and not c.source_urls
    ]
    if missing:
        raise RuntimeError(f"no drive_folder_id, youtube_channels or source_urls for {', '.join(missing)}")
    return ", ".join(campaigns)


def _drive() -> str:
    from sebar.ingest.drive import list_videos

    counts = {code: len(list_videos(c.drive_folder_id)) for code, c in load_campaigns().items() if c.drive_folder_id}
    if not counts:
        raise RuntimeError("no campaign folder to list")
    return ", ".join(f"{code}: {n} file(s)" for code, n in counts.items())


def _channels() -> str:
    from sebar.ingest.youtube import latest_videos

    _binary("deno")
    found = []
    for code, c in load_campaigns().items():
        for channel in c.youtube_channels:
            videos = latest_videos(channel, 1)
            if not videos:
                raise RuntimeError(f"{code}: no videos found on {channel}")
            found.append(f"{channel}: {videos[0].title[:40]}")
    return "; ".join(found)


def _source_urls() -> str:
    import httpx

    from sebar.ingest.url_source import direct_url, file_name

    found = []
    for code, c in load_campaigns().items():
        for url in c.source_urls:
            with httpx.stream("GET", direct_url(url), follow_redirects=True, timeout=30.0) as resp:
                resp.raise_for_status()
                if resp.headers.get("content-type", "").startswith("text/"):
                    raise RuntimeError(f"{code}: {file_name(url)} is not a direct file link")
                size = int(resp.headers.get("content-length") or 0)
            found.append(f"{file_name(url)} ({size / 1e6:.0f} MB)")
    return "; ".join(found)


def _opencv() -> str:
    import cv2

    return cv2.__version__


def _youtube() -> str:
    from sebar.google_oauth import SCOPES, user_credentials

    for label, value in (
        ("YOUTUBE_CLIENT_ID", settings.youtube_client_id),
        ("YOUTUBE_CLIENT_SECRET", settings.youtube_client_secret),
        ("YOUTUBE_REFRESH_TOKEN", settings.youtube_refresh_token),
    ):
        _require(value, label)
    granted = set(user_credentials().granted_scopes or [])
    missing = [s.rsplit("/", 1)[-1] for s in SCOPES if granted and s not in granted]
    if missing:
        raise RuntimeError(f"token lacks {', '.join(missing)}: run python -m scripts.youtube_oauth again")
    return f"token valid, privacy={settings.youtube_privacy}"


def _pack_folder() -> str:
    from sebar.publish.gdrive import folder_id

    return f"'{settings.pack_drive_folder}' ({folder_id()})"


def _instagram() -> str:
    import httpx

    from db.models import Platform
    from sebar.security.tokens import load_account

    account_id, token, _ = load_account(Platform.instagram)
    resp = httpx.get(
        f"https://graph.facebook.com/{settings.instagram_graph_version}/{account_id}",
        params={"fields": "username"},
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )
    resp.raise_for_status()
    return f"@{resp.json()['username']}"


def _fail(message: str) -> str:
    raise RuntimeError(message)


def _require(value: object, label: str) -> str:
    if not value:
        raise RuntimeError(f"{label} is empty")
    return "set"


def _approvers() -> str:
    ids = approver_ids()
    if not ids:
        raise RuntimeError("no approver chat ids")
    return f"{len(ids)} chat id(s)"


def _binary(name: str) -> str:
    if not shutil.which(name):
        raise RuntimeError(f"{name} not found on PATH")
    return "found"


CHECKS = [
    ("database", _db),
    ("redis", _redis),
    ("ffmpeg", lambda: _binary("ffmpeg")),
    ("opencv", _opencv),
    ("llm key", lambda: _require(
        settings.anthropic_api_key if settings.llm_provider == "anthropic" else settings.openrouter_api_key,
        f"{settings.llm_provider} api key")),
    ("campaigns", _campaigns),
]
if any(c.drive_folder_id for c in load_campaigns().values()):
    CHECKS.append(("drive", _drive))
if any(c.youtube_channels for c in load_campaigns().values()):
    CHECKS.append(("youtube channels", _channels))
if any(c.source_urls for c in load_campaigns().values()):
    CHECKS.append(("source urls", _source_urls))
if settings.transcribe_provider == "groq":
    CHECKS.append(("groq key", lambda: _require(settings.groq_api_key, "GROQ_API_KEY")))
if settings.approval_mode not in ("auto", "telegram"):
    CHECKS.append(("approval mode", lambda: _fail(f"APPROVAL_MODE must be auto or telegram, got {settings.approval_mode!r}")))
if settings.approval_mode == "telegram" or settings.telegram_bot_token:
    CHECKS.append(("telegram token", lambda: _require(settings.telegram_bot_token, "TELEGRAM_BOT_TOKEN")))
    CHECKS.append(("telegram approvers", _approvers))
if settings.youtube_api_upload or settings.pack_drive_folder:
    CHECKS.append(("google account", _youtube))
if settings.pack_drive_folder:
    CHECKS.append(("drive pack folder", _pack_folder))
if settings.instagram_api_upload:
    CHECKS.append(("instagram account", _instagram))


def main() -> int:
    failed = 0
    for name, check in CHECKS:
        try:
            print(f"OK    {name}: {check()}")
        except Exception as exc:
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}"[:200])
    print(f"DRY_RUN={settings.dry_run}" + ("" if settings.dry_run else "  (live publishing is ON)"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
