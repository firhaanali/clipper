from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from config.settings import settings
from db.models import Platform, Post, PostStatus, QcStatus, Render, VideoStatus
from db.session import get_session
from sebar import report
from sebar.approval import auto
from sebar.handlers.segment import build_clip_plan
from sebar.publish import schedule
from sebar.segment.select import Candidate
from tests.test_auto_publish import PEAKS, add_clip, env  # noqa: F401
from tests.test_publish_runner import calls, seed  # noqa: F401

CAND = Candidate(
    start=1.0, end=31.0, score=88, reason="r", hook="h", title="t", caption="c",
    hashtags=["#a", "#b", "#c", "#d", "#e", "#f", "#g"],
)


def test_instagram_plan_only_when_enabled():
    assert build_clip_plan(CAND, 3.0).platforms.instagram is None
    ig = build_clip_plan(CAND, 3.0, instagram=True).platforms.instagram
    assert ig.caption == "c" and ig.trim == [1.0, 31.0] and len(ig.hashtags) == 5


def test_instagram_posts_follow_the_setting(calls, monkeypatch):  # noqa: F811
    seed(platforms=(Platform.instagram,), due=False)
    monkeypatch.setattr(settings, "instagram_api_upload", False)
    assert schedule.schedule_approved() == 0
    monkeypatch.setattr(settings, "instagram_api_upload", True)
    assert schedule.schedule_approved() == 1
    with get_session() as s:
        assert s.scalars(select(Post.platform)).all() == [Platform.instagram]


def test_queue_limit_uses_the_tightest_upload_platform(monkeypatch):
    peaks = PEAKS.model_copy(update={"instagram": PEAKS.instagram.model_validate({"weekday": ["12:00"], "weekend": ["12:00"]})})
    monkeypatch.setattr(auto, "load_peak_times", lambda: peaks)
    monkeypatch.setattr(settings, "auto_queue_days", 3)
    monkeypatch.setattr(settings, "youtube_api_upload", False)
    monkeypatch.setattr(settings, "instagram_api_upload", False)
    assert auto.queue_limit() is None
    monkeypatch.setattr(settings, "instagram_api_upload", True)
    assert auto.queue_limit() == 3
    monkeypatch.setattr(settings, "youtube_api_upload", True)
    assert auto.queue_limit() == 3


@pytest.mark.parametrize(
    "payload, views",
    [
        ({"data": [{"name": "views", "values": [{"value": 1234}]}]}, 1234),
        ({"data": [{"name": "views", "total_value": {"value": 99}}]}, 99),
        ({"data": []}, 0),
    ],
)
def test_insight_views_shapes(payload, views):
    assert report._insight_views(payload) == views


def test_instagram_views_are_synced(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "dry_run", False)
    monkeypatch.setattr(settings, "instagram_api_upload", True)
    clip = add_clip(90, status=VideoStatus.completed)
    with get_session() as s:
        render = Render(video_id=clip, platform=Platform.instagram, plan_version=1, file_path="r.mp4",
                        qc_status=QcStatus.passed)
        s.add(render)
        s.flush()
        s.add(Post(video_id=clip, render_id=render.id, platform=Platform.instagram,
                   status=PostStatus.published, external_id="ig1", ai_label=False))
    monkeypatch.setattr("sebar.security.tokens.load_account", lambda platform: ("acct", "dummy-token", None))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/ig1/insights") and request.url.params["metric"] == "views"
        assert request.headers["Authorization"] == "Bearer dummy-token"
        return httpx.Response(200, json={"data": [{"name": "views", "values": [{"value": 777}]}]})

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    assert report.sync_instagram_views() == 1
    from db.models import ClipView

    with get_session() as s:
        assert s.get(ClipView, (clip, Platform.instagram)).views == 777


def test_daily_sync_keeps_going_when_one_platform_fails(monkeypatch):
    calls_made = []

    def boom():
        raise RuntimeError("youtube down")

    monkeypatch.setattr(report, "sync_youtube_views", boom)
    monkeypatch.setattr(report, "sync_instagram_views", lambda: calls_made.append("ig") or 2)
    with pytest.raises(RuntimeError, match="boom: RuntimeError"):
        report.daily_sync()
    assert calls_made == ["ig"]
