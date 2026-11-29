from __future__ import annotations

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from config.settings import settings

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/drive.file",
]
TOKEN_URI = "https://oauth2.googleapis.com/token"


def user_credentials() -> Credentials:
    if not settings.youtube_refresh_token:
        raise RuntimeError("YOUTUBE_REFRESH_TOKEN is empty: run python -m scripts.youtube_oauth")
    creds = Credentials(
        token=None,
        refresh_token=settings.youtube_refresh_token,
        client_id=settings.youtube_client_id,
        client_secret=settings.youtube_client_secret,
        token_uri=TOKEN_URI,
    )
    creds.refresh(Request())
    return creds
