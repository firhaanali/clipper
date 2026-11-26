import pytest
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import Base, Platform, PlatformAccount
from db.session import get_session
from sebar.security import tokens


@pytest.fixture()
def keyed(monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    monkeypatch.setattr(db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False))
    monkeypatch.setattr(settings, "token_encryption_key", Fernet.generate_key().decode())


def test_round_trip_and_stored_value_is_not_plaintext(keyed):
    tokens.save_account(Platform.instagram, "acc1", "dummy-token", None)
    with get_session() as s:
        assert "dummy-token" not in s.get(PlatformAccount, Platform.instagram).token_encrypted
    assert tokens.load_account(Platform.instagram) == ("acc1", "dummy-token", None)


def test_save_twice_updates_the_same_row(keyed):
    tokens.save_account(Platform.instagram, "acc1", "one", None)
    tokens.save_account(Platform.instagram, "acc2", "two", None)
    assert tokens.load_account(Platform.instagram)[:2] == ("acc2", "two")


def test_not_connected_raises_lookup_error(keyed):
    with pytest.raises(LookupError):
        tokens.load_account(Platform.shopee)


def test_missing_key_raises(monkeypatch):
    monkeypatch.setattr(settings, "token_encryption_key", "")
    with pytest.raises(RuntimeError):
        tokens.encrypt("x")


def test_wrong_key_cannot_decrypt(keyed, monkeypatch):
    blob = tokens.encrypt("secret")
    monkeypatch.setattr(settings, "token_encryption_key", Fernet.generate_key().decode())
    with pytest.raises(InvalidToken):
        tokens.decrypt(blob)
