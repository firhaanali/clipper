import pytest

from config.settings import settings
from sebar import specs


@pytest.fixture(autouse=True)
def _test_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "telegram_bot_token", "123:test-token")
    monkeypatch.setattr(settings, "pack_drive_folder", "")
    monkeypatch.setattr(settings, "transcribe_provider", "local")
    monkeypatch.setattr(settings, "dry_run", True)
    monkeypatch.setattr(specs, "LOCAL_CAMPAIGNS_FILE", tmp_path / "campaigns.local.yaml")
    specs.load_campaigns.cache_clear()
    yield
    specs.load_campaigns.cache_clear()
