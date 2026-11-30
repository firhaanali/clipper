from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import (
    Approval, Base, ClipView, EditPlan, JobEvent, Platform, Post, PostStatus, Render, SourceType, Video, VideoStatus,
)
from db.session import get_session
from sebar import celery_app, report
from sebar.approval import auto, decide as decide_module, telegram
from sebar.publish import runner, shopee_pack
from sebar.publish.schedule import PeakTimes
from sebar.specs import CampaignSpec

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 11, 30, 3, 0, tzinfo=UTC)
CAMPAIGNS = {"POD": CampaignSpec(name="Pod", auto_approve_score=70, required_text="#podcamp @creator")}
PEAKS = PeakTimes.model_validate({
    "lead_minutes": 60,
    "youtube": {"weekday": ["12:00", "20:00"], "weekend": ["12:00", "20:00"]},
    "instagram": {"weekday": "19:00", "weekend": "11:00"},
    "shopee": {"weekday": "20:00", "weekend": "10:00"},
})


@pytest.fixture()
def env(monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    monkeypatch.setattr(db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False))
    monkeypatch.setattr(auto, "load_campaigns", lambda: CAMPAIGNS)
    monkeypatch.setattr(runner, "load_campaigns", lambda: CAMPAIGNS)
    monkeypatch.setattr(auto, "load_peak_times", lambda: PEAKS)
    monkeypatch.setattr(decide_module, "dispatch_next", lambda vid, status: None)
    with get_session() as s:
        s.add(Video(drive_file_id="yt:src", checksum="yt:src", source_type=SourceType.final, campaign="POD",
                    file_name="src.mp4", status=VideoStatus.segmented))


def add_clip(score: float, *, status=VideoStatus.awaiting_approval, age_days: float = 0) -> int:
    with get_session() as s:
        clip = Video(
            drive_file_id=f"yt:src#{score}-{age_days}-{status.value}", checksum=f"c{score}-{age_days}-{status.value}",
            source_type=SourceType.clip, campaign="POD", file_name="src.mp4", parent_id=1,
            clip_start=0, clip_end=30, clip_score=score, status=status,
        )
        s.add(clip)
        s.flush()
        clip.updated_at = NOW - dt.timedelta(days=age_days)
        s.add(EditPlan(video_id=clip.id, version=1, plan_json={}, llm_provider="x", llm_model="y"))
        s.flush()
        s.add(Render(video_id=clip.id, platform=Platform.youtube, plan_version=1, file_path="r.mp4"))
        return clip.id


def statuses() -> dict[int, VideoStatus]:
    with get_session() as s:
        return {v.id: v.status for v in s.scalars(select(Video).where(Video.parent_id.is_not(None)))}


def test_scores_decide_and_low_scores_are_rejected(env, monkeypatch):
    monkeypatch.setattr(settings, "youtube_api_upload", False)
    good, low = add_clip(85), add_clip(40)
    assert auto.auto_approve(NOW) == 2
    assert statuses() == {good: VideoStatus.approved, low: VideoStatus.rejected}
    with get_session() as s:
        assert {a.decided_by for a in s.scalars(select(Approval))} == {"auto"}
    assert auto.auto_approve(NOW) == 0


def test_youtube_queue_caps_approvals_best_first(env, monkeypatch):
    monkeypatch.setattr(settings, "youtube_api_upload", True)
    monkeypatch.setattr(settings, "auto_queue_days", 1)
    add_clip(90, status=VideoStatus.approved)
    mid, best, also_good = add_clip(75), add_clip(95), add_clip(80)

    assert auto.queue_limit() == 2
    assert auto.auto_approve(NOW) == 1
    s = statuses()
    assert s[best] == VideoStatus.approved
    assert s[mid] == s[also_good] == VideoStatus.awaiting_approval


def test_clips_waiting_too_long_expire(env, monkeypatch):
    monkeypatch.setattr(settings, "youtube_api_upload", False)
    monkeypatch.setattr(settings, "clip_expire_days", 3)
    old = add_clip(90, age_days=4)
    assert auto.auto_approve(NOW) == 1
    assert statuses()[old] == VideoStatus.rejected


def test_approvals_task_follows_mode(env, monkeypatch):
    calls = []
    monkeypatch.setattr(auto, "auto_approve", lambda: calls.append("auto") or 0)
    monkeypatch.setattr("sebar.approval.notify.send_pending_approvals", lambda: calls.append("tg") or 0)
    for mode in ("auto", "telegram"):
        monkeypatch.setattr(settings, "approval_mode", mode)
        celery_app.send_approvals()
    monkeypatch.setattr(settings, "approval_mode", "email")
    with pytest.raises(ValueError):
        celery_app.send_approvals()
    assert calls == ["auto", "tg"]


def test_telegram_is_off_without_token(monkeypatch):
    monkeypatch.setattr(settings, "telegram_approver_chat_ids", "77,88")
    assert telegram.approver_ids() == {77, 88}
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    assert telegram.approver_ids() == set()


def test_youtube_upload_gets_campaign_text(env):
    plan = {"title": "t", "description": "Cerita lucu", "hashtags": ["#a"]}
    out = runner._with_required_text(Platform.youtube, plan, "POD")
    assert out["description"] == "Cerita lucu\n\n#podcamp @creator"
    assert plan["description"] == "Cerita lucu"
    assert runner._with_required_text(Platform.youtube, plan, "OTHER") is plan


def test_packs_go_to_drive_when_configured(env, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "pack_drive_folder", "Clipper Paket")
    uploads = []

    class FakeDrive:
        @staticmethod
        def upload_file(path, name, mime):
            uploads.append((path.name, name, mime))

    import sebar.publish

    monkeypatch.setattr(sebar.publish, "gdrive", FakeDrive, raising=False)
    target = tmp_path / "v1.mp4"
    target.write_bytes(b"x")
    target.with_suffix(".txt").write_text("caption")

    shopee_pack._to_drive(target, "tiktok-POD-clip-2-v1")
    assert uploads == []

    monkeypatch.setattr(settings, "dry_run", False)
    shopee_pack._to_drive(target, "tiktok-POD-clip-2-v1")
    assert uploads == [
        ("v1.mp4", "tiktok-POD-clip-2-v1.mp4", "video/mp4"),
        ("v1.txt", "tiktok-POD-clip-2-v1.txt", "text/plain"),
    ]


def test_youtube_views_are_synced(env, monkeypatch):
    monkeypatch.setattr(settings, "dry_run", False)
    monkeypatch.setattr(settings, "youtube_refresh_token", "dummy")
    clip = add_clip(90, status=VideoStatus.completed)
    with get_session() as s:
        render_id = s.scalar(select(Render.id).where(Render.video_id == clip))
        s.add(Post(video_id=clip, render_id=render_id, platform=Platform.youtube,
                   status=PostStatus.published, external_id="abc123", ai_label=False))

    class Videos:
        def list(self, part, id):
            assert part == "statistics" and id == "abc123"
            return self

        def execute(self):
            return {"items": [{"id": "abc123", "statistics": {"viewCount": "4321"}}]}

    class Service:
        def videos(self):
            return Videos()

    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **k: Service())
    monkeypatch.setattr("sebar.google_oauth.user_credentials", lambda: object())

    assert report.sync_youtube_views() == 1
    assert report.sync_youtube_views() == 1
    with get_session() as s:
        assert s.get(ClipView, (clip, Platform.youtube)).views == 4321


def test_submit_list_has_links_per_campaign(env, monkeypatch):
    monkeypatch.setattr(report, "load_campaigns", lambda: {
        "POD": CampaignSpec(name="Pod", whop_url="https://whop.com/example/pod"),
    })
    yt, ig, tt, old = (add_clip(s, status=VideoStatus.completed) for s in (90, 85, 80, 75))
    with get_session() as s:
        render_id = s.scalar(select(Render.id).where(Render.video_id == yt))
        s.add_all([
            Post(video_id=yt, render_id=render_id, platform=Platform.youtube, status=PostStatus.published,
                 external_id="abc123", published_at=NOW - dt.timedelta(hours=2)),
            Post(video_id=ig, render_id=render_id, platform=Platform.instagram, status=PostStatus.published,
                 external_id="1789", published_at=NOW - dt.timedelta(hours=1)),
            Post(video_id=old, render_id=render_id, platform=Platform.youtube, status=PostStatus.published,
                 external_id="old1", published_at=NOW - dt.timedelta(days=4)),
            JobEvent(video_id=tt, step="tiktok_pack", status="done", message="v1",
                     created_at=NOW - dt.timedelta(hours=3)),
        ])
    monkeypatch.setattr(report, "_instagram_permalinks", lambda ids: {"1789": "https://www.instagram.com/reel/XYZ/"})

    text = report.build_submit_list(NOW)

    assert "Setor di: https://whop.com/example/pod" in text
    assert f"klip {yt} youtube" in text and "https://youtube.com/shorts/abc123" in text
    assert f"klip {ig} instagram" in text and "https://www.instagram.com/reel/XYZ/" in text
    assert f"tiktok-POD-clip-{tt}-v1.mp4" in text
    assert "old1" not in text


def test_submit_list_survives_instagram_failure(env, monkeypatch):
    monkeypatch.setattr(report, "load_campaigns", lambda: CAMPAIGNS)
    clip = add_clip(90, status=VideoStatus.completed)
    with get_session() as s:
        render_id = s.scalar(select(Render.id).where(Render.video_id == clip))
        s.add(Post(video_id=clip, render_id=render_id, platform=Platform.instagram, status=PostStatus.published,
                   external_id="1789", published_at=NOW))

    def boom(ids):
        raise RuntimeError("graph down")

    monkeypatch.setattr(report, "_instagram_permalinks", boom)
    assert "link belum tersedia, media 1789" in report.build_submit_list(NOW)


def test_submit_list_goes_to_drive(env, monkeypatch):
    monkeypatch.setattr(report, "load_campaigns", lambda: CAMPAIGNS)
    written = {}
    monkeypatch.setattr("sebar.publish.gdrive.put_text", lambda name, text: written.update({name: text}))
    assert report.refresh_submit_list() is False
    monkeypatch.setattr(settings, "dry_run", False)
    monkeypatch.setattr(settings, "pack_drive_folder", "Clipper Paket")
    assert report.refresh_submit_list() is True
    assert "Belum ada klip tayang" in written[report.SUBMIT_FILE]
