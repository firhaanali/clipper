import pytest

from config.settings import settings
from scripts import smoke_publish
from sebar.publish import instagram, youtube


@pytest.fixture
def video(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    return str(f)


@pytest.fixture
def real(monkeypatch):
    monkeypatch.setattr(settings, "dry_run", False)
    monkeypatch.setattr(settings, "youtube_privacy", "private")
    calls = []
    monkeypatch.setattr(youtube, "upload_short", lambda **k: calls.append(("yt", k)) or "YT1")
    monkeypatch.setattr(instagram, "publish_reel", lambda **k: calls.append(("ig", k)) or "IG1")
    return calls


def test_refuses_while_dry_run_is_on(monkeypatch, video, real):
    monkeypatch.setattr(settings, "dry_run", True)
    assert smoke_publish.run(["youtube", video, "--confirm-real-upload"]) == 2
    assert real == []


def test_refuses_without_confirm_flag(video, real):
    assert smoke_publish.run(["youtube", video]) == 2
    assert real == []


def test_refuses_youtube_unless_private(monkeypatch, video, real):
    monkeypatch.setattr(settings, "youtube_privacy", "public")
    assert smoke_publish.run(["youtube", video, "--confirm-real-upload"]) == 2
    assert real == []


def test_instagram_needs_public_acknowledgement(video, real):
    assert smoke_publish.run(["instagram", video, "--confirm-real-upload"]) == 2
    assert real == []


def test_uploads_when_every_guard_passes(video, real, capsys):
    assert smoke_publish.run(["youtube", video, "--confirm-real-upload"]) == 0
    assert smoke_publish.run(["instagram", video, "--confirm-real-upload", "--instagram-is-public"]) == 0
    assert [c[0] for c in real] == ["yt", "ig"]
    assert "YT1" in capsys.readouterr().out
