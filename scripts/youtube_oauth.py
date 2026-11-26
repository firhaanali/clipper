from __future__ import annotations

import json
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

from config.settings import settings

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
CLIENT_FILE = Path("credentials/client_secret.json")


def _client_config() -> dict:
    if CLIENT_FILE.exists():
        return json.loads(CLIENT_FILE.read_text())
    if not (settings.youtube_client_id and settings.youtube_client_secret):
        raise SystemExit(
            "Provide credentials/client_secret.json OR set YOUTUBE_CLIENT_ID/SECRET in .env"
        )
    return {
        "installed": {
            "client_id": settings.youtube_client_id,
            "client_secret": settings.youtube_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def main() -> None:
    flow = InstalledAppFlow.from_client_config(_client_config(), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    print("\n=== SUCCESS ===")
    print("Add this line to your .env:\n")
    print(f"YOUTUBE_REFRESH_TOKEN={creds.refresh_token}")


if __name__ == "__main__":
    main()
