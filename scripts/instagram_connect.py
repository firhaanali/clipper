from __future__ import annotations

import sys

import httpx

from config.settings import settings
from db.models import Platform
from sebar.security.tokens import save_account


def _get(client: httpx.Client, path: str, token: str, **params: str) -> dict:
    base = f"https://graph.facebook.com/{settings.instagram_graph_version}"
    resp = client.get(f"{base}/{path}", params=params, headers={"Authorization": f"Bearer {token}"})
    resp.raise_for_status()
    return resp.json()


def find_instagram_id(client: httpx.Client, token: str) -> str:
    pages = _get(client, "me/accounts", token, fields="instagram_business_account{id,username}")
    found = [p["instagram_business_account"] for p in pages.get("data", []) if p.get("instagram_business_account")]
    if len(found) != 1:
        raise SystemExit(f"Expected one Instagram account on the Pages, found {len(found)}; pass the id as an argument")
    return str(found[0]["id"])


def main() -> None:
    token = settings.instagram_access_token
    if not token:
        raise SystemExit("Set INSTAGRAM_ACCESS_TOKEN in .env first")
    with httpx.Client(timeout=30.0) as client:
        ig_id = sys.argv[1] if len(sys.argv) == 2 else find_instagram_id(client, token)
        username = _get(client, ig_id, token, fields="username")["username"]
    save_account(Platform.instagram, ig_id, token, None)
    print(f"Connected Instagram account @{username} ({ig_id}); the token does not expire.")


if __name__ == "__main__":
    main()
