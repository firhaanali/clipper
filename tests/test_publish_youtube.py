from __future__ import annotations

import json
from pathlib import Path

from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
import httplib2
import httpx
import pytest

from config.settings import settings
from sebar.publish import PermanentPublishError, PublishError
from sebar.publish import youtube


def _make_http_error(status: int, reason: str, details_reason: str | None = None) -> HttpError:
    resp = httplib2.Response({"status": status, "reason": reason})
    err_obj: dict = {"code": status, "message": reason}
    if details_reason:
        err_obj["errors"] = [{"reason": details_reason, "message": reason}]
    content = json.dumps({"error": err_obj}).encode("utf-8")
    return HttpError(resp, content)


@pytest.fixture()
def video_file(tmp_path) -> Path:
    f = tmp_path / "sample.mp4"
    f.write_bytes(b"dummy video data")
    return f


def test_dry_run_never_builds_credentials(video_file, monkeypatch):
    monkeypatch.setattr(settings, "dry_run", True)

    def fail_if_called():
        raise AssertionError("_build_service should never be called when dry_run=True")

    monkeypatch.setattr(youtube, "_build_service", fail_if_called)

    res = youtube.upload_short(
        file_path=video_file,
        title="Test Title",
        description="Test Desc",
        hashtags=["#tag"],
    )
    assert res == "DRYRUN"


def test_missing_file_raises_filenotfound(tmp_path, monkeypatch):
    missing = tmp_path / "nonexistent.mp4"

    monkeypatch.setattr(settings, "dry_run", True)
    with pytest.raises(FileNotFoundError):
        youtube.upload_short(
            file_path=missing,
            title="T",
            description="D",
            hashtags=[],
        )

    monkeypatch.setattr(settings, "dry_run", False)
    with pytest.raises(FileNotFoundError):
        youtube.upload_short(
            file_path=missing,
            title="T",
            description="D",
            hashtags=[],
        )


def test_request_body_formatting(video_file, monkeypatch):
    monkeypatch.setattr(settings, "dry_run", False)
    monkeypatch.setattr(settings, "youtube_privacy", "unlisted")

    captured_body = {}

    class FakeRequest:
        def next_chunk(self):
            return None, {"id": "vid_abc123"}

    class FakeVideosResource:
        def insert(self, part, body, media_body):
            captured_body.update(body)
            assert part == "snippet,status"
            return FakeRequest()

    class FakeService:
        def videos(self):
            return FakeVideosResource()

    monkeypatch.setattr(youtube, "_build_service", lambda: FakeService())

    long_title = "A" * 120
    desc = "Gamis Alya cantik dan modis"
    hashtags = ["#gamis", "#hijab", "OOTD", "#shorts", "#GAMIS"]

    res = youtube.upload_short(
        file_path=video_file,
        title=long_title,
        description=desc,
        hashtags=hashtags,
    )

    assert res == "vid_abc123"
    snippet = captured_body["snippet"]
    status = captured_body["status"]

    assert len(snippet["title"]) == 100
    assert snippet["title"] == "A" * 100

    assert snippet["categoryId"] == "26"
    assert status["privacyStatus"] == "unlisted"
    assert status["selfDeclaredMadeForKids"] is False

    assert snippet["tags"] == ["gamis", "hijab", "OOTD", "shorts"]

    expected_hashtags = "#gamis #hijab #OOTD #shorts"
    assert snippet["description"].endswith(expected_hashtags)
    assert snippet["description"].startswith("Gamis Alya cantik dan modis\n\n")

    lower_desc = snippet["description"].lower()
    assert lower_desc.count("#shorts") == 1


def test_request_body_appends_shorts_if_missing(video_file, monkeypatch):
    monkeypatch.setattr(settings, "dry_run", False)

    captured_body = {}

    class FakeRequest:
        def next_chunk(self):
            return None, {"id": "vid_xyz"}

    class FakeVideosResource:
        def insert(self, part, body, media_body):
            captured_body.update(body)
            return FakeRequest()

    class FakeService:
        def videos(self):
            return FakeVideosResource()

    monkeypatch.setattr(youtube, "_build_service", lambda: FakeService())

    youtube.upload_short(
        file_path=video_file,
        title="Simple Title",
        description="Simple Desc",
        hashtags=["#gamis", "#lebaran"],
    )

    snippet = captured_body["snippet"]
    assert snippet["tags"] == ["gamis", "lebaran", "Shorts"]
    assert snippet["description"].endswith("#gamis #lebaran #Shorts")
    assert "#Shorts" in snippet["description"]


def test_fake_resumable_request_with_2_chunks(video_file, monkeypatch):
    monkeypatch.setattr(settings, "dry_run", False)

    class FakeStatus:
        def progress(self):
            return 0.5

    class FakeRequest:
        def __init__(self):
            self.calls = 0

        def next_chunk(self):
            self.calls += 1
            if self.calls == 1:
                return FakeStatus(), None
            return None, {"id": "chunked_vid_999"}

    fake_req = FakeRequest()

    class FakeVideosResource:
        def insert(self, part, body, media_body):
            return fake_req

    class FakeService:
        def videos(self):
            return FakeVideosResource()

    monkeypatch.setattr(youtube, "_build_service", lambda: FakeService())

    res = youtube.upload_short(
        file_path=video_file,
        title="Title",
        description="Desc",
        hashtags=["#tag"],
    )

    assert res == "chunked_vid_999"
    assert fake_req.calls == 2


@pytest.mark.parametrize(
    "error,expected_type,not_type",
    [
        (
            _make_http_error(500, "Internal Server Error"),
            PublishError,
            PermanentPublishError,
        ),
        (
            _make_http_error(503, "Service Unavailable"),
            PublishError,
            PermanentPublishError,
        ),
        (
            _make_http_error(403, "Quota Exceeded", details_reason="quotaExceeded"),
            PublishError,
            PermanentPublishError,
        ),
        (
            _make_http_error(403, "Rate Limit", details_reason="rateLimitExceeded"),
            PublishError,
            PermanentPublishError,
        ),
        (TimeoutError("Connection timed out"), PublishError, PermanentPublishError),
        (ConnectionError("Connection reset"), PublishError, PermanentPublishError),
        (OSError("Network is unreachable"), PublishError, PermanentPublishError),
        (httpx.ConnectError("Connect error"), PublishError, PermanentPublishError),
        (
            _make_http_error(400, "Bad Request", details_reason="invalidSnippet"),
            PermanentPublishError,
            None,
        ),
        (
            _make_http_error(401, "Unauthorized", details_reason="unauthorized_client"),
            PermanentPublishError,
            None,
        ),
        (
            _make_http_error(403, "Forbidden", details_reason="forbidden"),
            PermanentPublishError,
            None,
        ),
        (
            _make_http_error(403, "Upload limit", details_reason="uploadLimitExceeded"),
            PermanentPublishError,
            None,
        ),
        (
            RefreshError("invalid_grant: Token expired"),
            PermanentPublishError,
            None,
        ),
    ],
)
def test_error_mapping_table(video_file, monkeypatch, error, expected_type, not_type):
    monkeypatch.setattr(settings, "dry_run", False)

    class FailingVideos:
        def insert(self, part, body, media_body):
            raise error

    class FailingService:
        def videos(self):
            return FailingVideos()

    monkeypatch.setattr(youtube, "_build_service", lambda: FailingService())

    with pytest.raises(expected_type) as exc_info:
        youtube.upload_short(
            file_path=video_file,
            title="T",
            description="D",
            hashtags=[],
        )

    if not_type is not None:
        assert not isinstance(exc_info.value, not_type)


def test_secrets_never_appear_in_exception(video_file, monkeypatch):
    monkeypatch.setattr(settings, "dry_run", False)
    monkeypatch.setattr(settings, "youtube_refresh_token", "secret_tok_111")
    monkeypatch.setattr(settings, "youtube_client_secret", "secret_sec_222")
    monkeypatch.setattr(settings, "youtube_client_id", "secret_cid_333")

    class LeakingService:
        def videos(self):
            raise RefreshError(
                "Leaking secret_tok_111 and secret_sec_222 and secret_cid_333 in error"
            )

    monkeypatch.setattr(youtube, "_build_service", lambda: LeakingService())

    with pytest.raises(PermanentPublishError) as exc_info:
        youtube.upload_short(
            file_path=video_file,
            title="T",
            description="D",
            hashtags=[],
        )

    err_str = str(exc_info.value)
    assert "secret_tok_111" not in err_str
    assert "secret_sec_222" not in err_str
    assert "secret_cid_333" not in err_str
    assert "[REDACTED]" in err_str


def test_build_service(monkeypatch):
    monkeypatch.setattr(settings, "youtube_refresh_token", "fake_refresh_token")
    monkeypatch.setattr(settings, "youtube_client_id", "fake_client_id")
    monkeypatch.setattr(settings, "youtube_client_secret", "fake_client_secret")

    refreshed = []
    built = []

    def fake_refresh(self, request):
        refreshed.append((self.refresh_token, self.client_id, self.client_secret))

    def fake_build(service_name, version, credentials=None, cache_discovery=False):
        built.append((service_name, version, credentials, cache_discovery))
        return "fake_built_service"

    from google.oauth2.credentials import Credentials

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)
    monkeypatch.setattr(youtube, "build", fake_build)

    service = youtube._build_service()
    assert service == "fake_built_service"
    assert refreshed == [("fake_refresh_token", "fake_client_id", "fake_client_secret")]
    assert len(built) == 1
    assert built[0][0] == "youtube"
    assert built[0][1] == "v3"
    assert built[0][3] is False


def _failing_request(exc):
    class Req:
        def next_chunk(self):
            raise exc

    class Videos:
        def insert(self, **kwargs):
            return Req()

    class Service:
        def videos(self):
            return Videos()

    return Service()


def _http_error(status, reason="x"):
    resp = type("R", (), {"status": status, "reason": reason})()
    return HttpError(resp, b'{"error": {"errors": [{"reason": "%s"}]}}' % reason.encode())


@pytest.mark.parametrize(
    "exc,expected",
    [
        (ConnectionError("reset"), PermanentPublishError),
        (_http_error(503), PermanentPublishError),
        (_http_error(403, "quotaExceeded"), PublishError),
    ],
)
def test_upload_phase_errors_never_retry_ambiguous(tmp_path, monkeypatch, exc, expected):
    monkeypatch.setattr(settings, "dry_run", False)
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 10)
    monkeypatch.setattr(youtube, "_build_service", lambda: _failing_request(exc))
    with pytest.raises(PublishError) as ei:
        youtube.upload_short(file_path=f, title="t", description="d", hashtags=[])
    assert type(ei.value) is expected
