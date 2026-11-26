from __future__ import annotations

import datetime as dt
import urllib.parse

from cryptography.fernet import Fernet
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import Base, Platform
from sebar.publish import PermanentPublishError, PublishError
from sebar.publish import instagram
from sebar.security import tokens


_OrigClient = httpx.Client


def _mock_client(fake_transport):
    return lambda **kw: _OrigClient(transport=fake_transport, **kw)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    eng = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)
    monkeypatch.setattr(
        db.session,
        "SessionLocal",
        sessionmaker(bind=eng, autoflush=False, expire_on_commit=False),
    )
    monkeypatch.setattr(
        settings, "token_encryption_key", Fernet.generate_key().decode()
    )
    monkeypatch.setattr(settings, "dry_run", False)
    monkeypatch.setattr(settings, "instagram_graph_version", "v26.0")

    tokens.save_account(
        Platform.instagram,
        "ig_user_123",
        "secret_access_token_abc",
        dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30),
    )

    vid = tmp_path / "sample_reel.mp4"
    vid.write_bytes(b"dummy mp4 video bytes")
    return {"vid": vid, "tmp_path": tmp_path}


def test_dry_run_returns_dryrun_no_token_load(env, monkeypatch):
    monkeypatch.setattr(settings, "dry_run", True)

    def fail_load(*args, **kwargs):
        raise AssertionError("load_account should not be called in DRY_RUN")

    monkeypatch.setattr(tokens, "load_account", fail_load)
    res = instagram.publish_reel(
        file_path=env["vid"],
        caption="My Reel",
        hashtags=["#reels"],
    )
    assert res == "DRYRUN"


def test_missing_file_raises_filenotfound(tmp_path, monkeypatch):
    missing = tmp_path / "nonexistent.mp4"
    monkeypatch.setattr(settings, "dry_run", True)
    with pytest.raises(FileNotFoundError):
        instagram.publish_reel(
            file_path=missing,
            caption="C",
            hashtags=[],
        )

    monkeypatch.setattr(settings, "dry_run", False)
    with pytest.raises(FileNotFoundError):
        instagram.publish_reel(
            file_path=missing,
            caption="C",
            hashtags=[],
        )


def test_happy_path_sequence_and_caption(env, monkeypatch):
    recorded_requests = []
    poll_count = 0

    def fake_handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        recorded_requests.append(request)
        url_str = str(request.url)

        if url_str.endswith("/ig_user_123/media") and request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "id": "container_456",
                    "uri": "https://rupload.facebook.com/ig-api-upload/v26.0/container_456",
                },
            )

        if "rupload.facebook.com" in url_str and request.method == "POST":
            return httpx.Response(200, json={"success": True})

        if "/container_456" in url_str and request.method == "GET":
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(200, json={"status_code": "IN_PROGRESS"})
            return httpx.Response(200, json={"status_code": "FINISHED"})

        if url_str.endswith("/ig_user_123/media_publish") and request.method == "POST":
            return httpx.Response(200, json={"id": "media_published_789"})

        return httpx.Response(404, json={"error": "Not Found"})

    fake_transport = httpx.MockTransport(fake_handler)
    monkeypatch.setattr(httpx, "Client", _mock_client(fake_transport))
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)

    res = instagram.publish_reel(
        file_path=env["vid"],
        caption="Gamis Alya Premium",
        hashtags=["#gamis", "#hijab", "OOTD", "#GAMIS"],
    )

    assert res == "media_published_789"
    assert len(recorded_requests) == 5

    req1 = recorded_requests[0]
    data1 = urllib.parse.parse_qs(req1.content.decode("utf-8"))
    assert data1["media_type"] == ["REELS"]
    assert data1["upload_type"] == ["resumable"]
    caption_sent = data1["caption"][0]
    assert caption_sent.startswith("Gamis Alya Premium\n\n")
    assert caption_sent.endswith("#gamis #hijab #OOTD")
    assert caption_sent.count("#gamis") == 1
    assert req1.headers["Authorization"] == "Bearer secret_access_token_abc"

    req2 = recorded_requests[1]
    assert req2.headers["Authorization"] == "OAuth secret_access_token_abc"
    assert req2.headers["offset"] == "0"
    assert req2.headers["file_size"] == str(len(b"dummy mp4 video bytes"))
    assert req2.content == b"dummy mp4 video bytes"

    req5 = recorded_requests[4]
    data5 = urllib.parse.parse_qs(req5.content.decode("utf-8"))
    assert data5["creation_id"] == ["container_456"]


@pytest.mark.parametrize("status_code", ["ERROR", "EXPIRED"])
def test_container_error_status_raises_permanent(env, monkeypatch, status_code):
    def fake_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "/media" in url_str and request.method == "POST":
            return httpx.Response(200, json={"id": "c_err", "uri": "https://rupload.facebook.com/c_err"})
        if "rupload" in url_str:
            return httpx.Response(200, json={"success": True})
        if "/c_err" in url_str:
            return httpx.Response(200, json={"status_code": status_code})
        return httpx.Response(404)

    fake_transport = httpx.MockTransport(fake_handler)
    monkeypatch.setattr(httpx, "Client", _mock_client(fake_transport))

    with pytest.raises(PermanentPublishError) as exc_info:
        instagram.publish_reel(
            file_path=env["vid"],
            caption="C",
            hashtags=[],
        )
    assert status_code in str(exc_info.value)


@pytest.mark.parametrize(
    "status_code,err_code,expected_type,not_type",
    [
        (
            400,
            190,
            PermanentPublishError,
            None,
        ),
        (
            401,
            None,
            PermanentPublishError,
            None,
        ),
        (
            500,
            None,
            PublishError,
            PermanentPublishError,
        ),
        (
            503,
            None,
            PublishError,
            PermanentPublishError,
        ),
        (
            400,
            4,
            PublishError,
            PermanentPublishError,
        ),
        (
            400,
            17,
            PublishError,
            PermanentPublishError,
        ),
    ],
)
def test_error_mapping_table(env, monkeypatch, status_code, err_code, expected_type, not_type):
    def fake_handler(request: httpx.Request) -> httpx.Response:
        err_body: dict = {"error": {"message": f"Error {err_code or status_code}"}}
        if err_code:
            err_body["error"]["code"] = err_code
        return httpx.Response(status_code, json=err_body)

    fake_transport = httpx.MockTransport(fake_handler)
    monkeypatch.setattr(httpx, "Client", _mock_client(fake_transport))

    with pytest.raises(expected_type) as exc_info:
        instagram.publish_reel(
            file_path=env["vid"],
            caption="C",
            hashtags=[],
        )

    if not_type is not None:
        assert not isinstance(exc_info.value, not_type)


def test_timeout_raises_retryable_publish_error(env, monkeypatch):
    def fake_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("Connection timed out")

    fake_transport = httpx.MockTransport(fake_handler)
    monkeypatch.setattr(httpx, "Client", _mock_client(fake_transport))

    with pytest.raises(PublishError) as exc_info:
        instagram.publish_reel(
            file_path=env["vid"],
            caption="C",
            hashtags=[],
        )
    assert not isinstance(exc_info.value, PermanentPublishError)


def test_polling_timeout_raises_publish_error(env, monkeypatch):
    def fake_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "/media" in url_str and request.method == "POST":
            return httpx.Response(200, json={"id": "c_timeout", "uri": "https://rupload.facebook.com/c"})
        if "rupload" in url_str:
            return httpx.Response(200, json={"success": True})
        if "/c_timeout" in url_str:
            return httpx.Response(200, json={"status_code": "IN_PROGRESS"})
        return httpx.Response(404)

    fake_transport = httpx.MockTransport(fake_handler)
    monkeypatch.setattr(httpx, "Client", _mock_client(fake_transport))
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)

    clock = [0.0]

    def fake_monotonic():
        clock[0] += 100.0
        return clock[0]

    monkeypatch.setattr(instagram.time, "monotonic", fake_monotonic)

    with pytest.raises(PublishError) as exc_info:
        instagram.publish_reel(
            file_path=env["vid"],
            caption="C",
            hashtags=[],
        )
    assert not isinstance(exc_info.value, PermanentPublishError)
    assert "polling timed out" in str(exc_info.value)


def test_token_never_appears_in_exception(env, monkeypatch):
    token = "secret_leaked_token_999888"
    tokens.save_account(Platform.instagram, "ig_user_123", token, None)

    def fake_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": f"Invalid token: {token} for user ig_user_123"}},
        )

    fake_transport = httpx.MockTransport(fake_handler)
    monkeypatch.setattr(httpx, "Client", _mock_client(fake_transport))

    with pytest.raises(PublishError) as exc_info:
        instagram.publish_reel(
            file_path=env["vid"],
            caption="C",
            hashtags=[],
        )

    err_str = str(exc_info.value)
    assert token not in err_str
    assert "[REDACTED]" in err_str


def test_token_refresh(env, monkeypatch):
    now = dt.datetime(2026, 11, 1, 12, 0, tzinfo=dt.timezone.utc)

    tokens.save_account(
        Platform.instagram,
        "ig_user_123",
        "current_token",
        now + dt.timedelta(days=25),
    )

    called = False

    def fake_handler_far(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        httpx,
        "Client",
        _mock_client(httpx.MockTransport(fake_handler_far)),
    )

    assert instagram.refresh_token_if_needed(now=now) is False
    assert called is False

    tokens.save_account(
        Platform.instagram,
        "ig_user_123",
        "near_expiry_token",
        now + dt.timedelta(days=5),
    )

    def fake_handler_refresh(request: httpx.Request) -> httpx.Response:
        assert "graph.instagram.com/refresh_access_token" in str(request.url)
        return httpx.Response(
            200,
            json={
                "access_token": "brand_new_token_12345",
                "token_type": "bearer",
                "expires_in": 5184000,
            },
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        _mock_client(httpx.MockTransport(fake_handler_refresh)),
    )

    assert instagram.refresh_token_if_needed(now=now) is True
    acc_id, loaded_token, new_exp = tokens.load_account(Platform.instagram)
    assert acc_id == "ig_user_123"
    assert loaded_token == "brand_new_token_12345"
    expected_exp = now + dt.timedelta(seconds=5184000)
    assert new_exp is not None
    if new_exp.tzinfo is None:
        assert new_exp == expected_exp.replace(tzinfo=None)
    else:
        assert new_exp == expected_exp

    tokens.save_account(
        Platform.instagram,
        "ig_user_123",
        "no_exp_token",
        None,
    )
    assert instagram.refresh_token_if_needed(now=now) is False

    def failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "Server error"})

    monkeypatch.setattr(
        httpx,
        "Client",
        _mock_client(httpx.MockTransport(failing_handler)),
    )
    tokens.save_account(
        Platform.instagram,
        "ig_user_123",
        "token_to_fail",
        now + dt.timedelta(days=2),
    )
    with pytest.raises(PublishError):
        instagram.refresh_token_if_needed(now=now)


def test_caption_longer_than_2200_keeps_all_hashtags():
    hashtags = ["#gamis", "#hijabootd", "#busanamuslimah", "#lebaran2026"]
    hashtags_str = "#gamis #hijabootd #busanamuslimah #lebaran2026"
    long_caption = "Baju ini sangat adem dan nyaman digunakan sepanjang hari. " * 60

    result = instagram.format_caption(long_caption, hashtags)

    assert len(result) <= 2200
    assert result.endswith(hashtags_str)
    for tag in hashtags:
        assert tag in result


def test_untrusted_upload_uri_is_ignored_and_token_not_sent_there(env, monkeypatch):
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.path.endswith("/ig_user_123/media"):
            return httpx.Response(200, json={"id": "c1", "uri": "https://evil.example.com/steal"})
        if request.method == "GET":
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if request.url.path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "m1"})
        return httpx.Response(200, json={"success": True})

    monkeypatch.setattr(httpx, "Client", _mock_client(httpx.MockTransport(handler)))
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)
    assert instagram.publish_reel(file_path=env["vid"], caption="c", hashtags=[]) == "m1"
    assert "evil.example.com" not in hosts
    assert "rupload.facebook.com" in hosts


def test_invalid_container_id_is_permanent(env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "../../x?y=1"})

    monkeypatch.setattr(httpx, "Client", _mock_client(httpx.MockTransport(handler)))
    with pytest.raises(PermanentPublishError):
        instagram.publish_reel(file_path=env["vid"], caption="c", hashtags=[])


@pytest.mark.parametrize("failure", ["timeout", "connect", "http500"])
def test_publish_step_ambiguous_failure_is_permanent_not_retried(env, monkeypatch, failure):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/ig_user_123/media"):
            return httpx.Response(200, json={"id": "c1"})
        if request.method == "GET":
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if request.url.path.endswith("/media_publish"):
            if failure == "timeout":
                raise httpx.ReadTimeout("slow", request=request)
            if failure == "connect":
                raise httpx.ConnectError("down", request=request)
            return httpx.Response(502, json={})
        return httpx.Response(200, json={"success": True})

    monkeypatch.setattr(httpx, "Client", _mock_client(httpx.MockTransport(handler)))
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)
    with pytest.raises(PermanentPublishError, match="outcome unknown"):
        instagram.publish_reel(file_path=env["vid"], caption="c", hashtags=[])


def test_refresh_failure_does_not_chain_the_token_url(env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(httpx, "Client", _mock_client(httpx.MockTransport(handler)))
    with pytest.raises(PublishError) as info:
        instagram.refresh_token_if_needed(now=dt.datetime(2099, 1, 1, tzinfo=dt.timezone.utc))
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert "secret_access_token_abc" not in str(info.value)


def test_refresh_task_alerts_on_failure_and_skips_when_not_connected(env, monkeypatch):
    from sebar import alerts, celery_app

    sent = []
    monkeypatch.setattr(alerts, "notify_approvers", sent.append)

    assert celery_app.refresh_instagram_token() is False
    assert sent == []

    tokens.save_account(Platform.instagram, "ig_user_123", "tok", dt.datetime.now(dt.timezone.utc))

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(httpx, "Client", _mock_client(httpx.MockTransport(boom)))
    assert celery_app.refresh_instagram_token() is False
    assert len(sent) == 1 and "Instagram" in sent[0]
