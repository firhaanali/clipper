from __future__ import annotations

import datetime as dt

from cryptography.fernet import Fernet

from config.settings import settings
from db.models import Platform, PlatformAccount
from db.session import get_session


def _fernet() -> Fernet:
    if not settings.token_encryption_key:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY is not set")
    return Fernet(settings.token_encryption_key.encode())


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


def save_account(
    platform: Platform, account_id: str, token: str, expires_at: dt.datetime | None
) -> None:
    with get_session() as session:
        row = session.get(PlatformAccount, platform)
        if row is None:
            row = PlatformAccount(platform=platform)
            session.add(row)
        row.account_id, row.token_encrypted, row.expires_at = account_id, encrypt(token), expires_at


def load_account(platform: Platform) -> tuple[str, str, dt.datetime | None]:
    with get_session() as session:
        row = session.get(PlatformAccount, platform)
        if row is None:
            raise LookupError(f"{platform.value} is not connected")
        return row.account_id, decrypt(row.token_encrypted), row.expires_at
