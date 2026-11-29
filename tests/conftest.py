import pytest

from config.settings import settings


@pytest.fixture(autouse=True)
def _test_settings(monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", "123:test-token")
    monkeypatch.setattr(settings, "pack_drive_folder", "")
    monkeypatch.setattr(settings, "transcribe_provider", "local")
    monkeypatch.setattr(settings, "dry_run", True)
