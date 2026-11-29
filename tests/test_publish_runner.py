import datetime as dt

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config.settings import settings
import db.session
from db.models import (
    Base, EditPlan, Platform, Post, PostStatus, QcStatus, Render, SourceType, Video, VideoStatus,
)
from db.session import get_session
from sebar.publish import PermanentPublishError, PublishError
from sebar.publish import runner, schedule
from sebar.publish.runner import BACKOFF, publish_due
from sebar.publish.schedule import PeakTimes, aware, next_slot, schedule_approved

UTC = dt.timezone.utc
MON_07_WIB = dt.datetime(2026, 11, 2, 0, 0, tzinfo=UTC)
PEAKS = PeakTimes.model_validate({
    "lead_minutes": 60,
    "youtube": {"weekday": "20:00", "weekend": "10:00"},
    "instagram": {"weekday": "19:00", "weekend": "11:00"},
    "shopee": {"weekday": "20:00", "weekend": "10:00"},
})
PLAN = {"platforms": {"youtube": {"title": "t", "description": "d", "hashtags": ["#a"]}}}


def test_weekday_slot_is_an_hour_before_peak():
    assert next_slot(Platform.youtube, MON_07_WIB, set(), PEAKS) == dt.datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


def test_slot_moves_to_next_day_when_today_has_passed():
    now = dt.datetime(2026, 11, 2, 14, 0, tzinfo=UTC)
    assert next_slot(Platform.youtube, now, set(), PEAKS) == dt.datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


def test_slot_needs_a_minimum_gap():
    now = dt.datetime(2026, 11, 2, 11, 58, tzinfo=UTC)
    assert next_slot(Platform.youtube, now, set(), PEAKS).day == 3


def test_weekend_uses_weekend_peak():
    now = dt.datetime(2026, 11, 6, 14, 0, tzinfo=UTC)
    assert next_slot(Platform.youtube, now, set(), PEAKS) == dt.datetime(2026, 11, 7, 2, 0, tzinfo=UTC)


def test_taken_day_is_skipped():
    taken = {dt.datetime(2026, 11, 2, 12, 0, tzinfo=UTC)}
    assert next_slot(Platform.youtube, MON_07_WIB, taken, PEAKS).day == 3


def test_several_slots_per_day_fill_in_order():
    peaks = PEAKS.model_copy(
        update={"youtube": PEAKS.youtube.model_validate({"weekday": ["12:00", "20:00", "17:00"], "weekend": "10:00"})}
    )
    first = next_slot(Platform.youtube, MON_07_WIB, set(), peaks)
    second = next_slot(Platform.youtube, MON_07_WIB, {first}, peaks)
    third = next_slot(Platform.youtube, MON_07_WIB, {first, second}, peaks)
    fourth = next_slot(Platform.youtube, MON_07_WIB, {first, second, third}, peaks)
    assert [first.hour, second.hour, third.hour] == [4, 9, 12]
    assert fourth.day == 3 and peaks.youtube.slots_per_day() == 1


class Calls(list):
    exc = None


@pytest.fixture()
def calls(monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    monkeypatch.setattr(db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False))
    log = Calls()

    def fake(path, plan):
        log.append(plan["title"])
        if log.exc:
            raise log.exc
        return "yt123"

    monkeypatch.setitem(runner.PUBLISHERS, Platform.youtube, fake)
    monkeypatch.setattr(schedule, "load_peak_times", lambda path=None: PEAKS)
    return log


def seed(platforms=(Platform.youtube,), qc=QcStatus.passed, status=VideoStatus.approved, due=True):
    with get_session() as s:
        s.add(Video(drive_file_id="d", checksum="c", source_type=SourceType.final, sku="DEMO-001",
                    file_name="DEMO-001.mp4", status=status))
        s.flush()
        s.add(EditPlan(video_id=1, version=1, plan_json=PLAN, llm_provider="x", llm_model="y"))
        for p in platforms:
            s.add(Render(video_id=1, platform=p, plan_version=1, file_path=f"{p.value}.mp4", qc_status=qc))
        s.flush()
        if due:
            s.add(Post(video_id=1, render_id=1, platform=Platform.youtube,
                       scheduled_at=dt.datetime.now(UTC) - dt.timedelta(minutes=1)))


def post():
    with get_session() as s:
        return s.scalars(select(Post)).one(), s.get(Video, 1).status


def test_success_publishes_and_completes_video(calls):
    seed()
    assert publish_due() == 1
    p, video = post()
    assert (p.status, p.external_id, p.attempts, p.last_error) == (PostStatus.published, "yt123", 1, None)
    assert video == VideoStatus.completed


def test_never_published_twice(calls):
    seed()
    publish_due()
    publish_due()
    assert calls == ["t"]


def test_not_due_is_left_alone(calls):
    seed(due=False)
    with get_session() as s:
        s.add(Post(video_id=1, render_id=1, platform=Platform.youtube,
                   scheduled_at=dt.datetime.now(UTC) + dt.timedelta(hours=1)))
    assert publish_due() == 0 and calls == []


def test_retryable_error_backs_off_then_fails_after_three(calls):
    seed()
    calls.exc = PublishError("quota")
    now = dt.datetime.now(UTC)
    for attempt in range(1, 4):
        publish_due(now)
        p, video = post()
        assert p.attempts == attempt
        if attempt < 3:
            assert p.status == PostStatus.scheduled and p.last_error == "PublishError: quota"
            assert aware(p.scheduled_at) == now + BACKOFF[attempt - 1]
            now = aware(p.scheduled_at) + dt.timedelta(seconds=1)
    assert p.status == PostStatus.failed and video == VideoStatus.failed
    assert len(calls) == 3


def test_permanent_error_fails_immediately(calls):
    seed()
    calls.exc = PermanentPublishError("bad token")
    publish_due()
    p, video = post()
    assert (p.status, p.attempts) == (PostStatus.failed, 1) and video == VideoStatus.failed


def test_crash_after_claim_is_not_retried(calls):
    seed()
    with get_session() as s:
        row = s.scalars(select(Post)).one()
        row.last_error, row.attempts = runner.IN_FLIGHT, 1
    publish_due()
    p, video = post()
    assert calls == [] and p.status == PostStatus.failed and "check the platform" in p.last_error
    assert video == VideoStatus.failed


def test_schedule_approved_creates_posts_only_for_passed_renders_with_a_publisher(calls, monkeypatch):
    monkeypatch.setattr(settings, "youtube_api_upload", True)
    seed(platforms=(Platform.youtube, Platform.shopee), due=False)
    assert schedule_approved(MON_07_WIB) == 1
    assert schedule_approved(MON_07_WIB) == 0
    p, _ = post()
    assert p.platform == Platform.youtube and aware(p.scheduled_at) == dt.datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


def test_instagram_gets_its_own_slot(calls, monkeypatch):
    monkeypatch.setattr(settings, "instagram_api_upload", True)
    seed(platforms=(Platform.instagram,), due=False)
    assert schedule_approved(MON_07_WIB) == 1
    p, _ = post()
    assert p.platform == Platform.instagram and aware(p.scheduled_at) == dt.datetime(2026, 11, 2, 11, 0, tzinfo=UTC)


def test_schedule_approved_skips_failed_qc_and_unapproved(calls):
    seed(qc=QcStatus.failed, due=False)
    assert schedule_approved(MON_07_WIB) == 0


def test_instagram_publisher_is_registered_and_maps_plan_fields(monkeypatch):
    seen = {}
    monkeypatch.setattr(runner, "publish_reel", lambda **kw: seen.update(kw) or "ig1")
    out = runner.PUBLISHERS[Platform.instagram]("a.mp4", {"caption": "c", "hashtags": ["#x"]})
    assert out == "ig1" and seen == {"file_path": "a.mp4", "caption": "c", "hashtags": ["#x"]}


def test_video_completes_when_posts_publish_in_separate_runs(calls, monkeypatch):
    monkeypatch.setitem(PLAN["platforms"], "instagram", {"caption": "c", "hashtags": []})
    seed(platforms=(Platform.youtube, Platform.instagram))
    monkeypatch.setitem(runner.PUBLISHERS, Platform.instagram, lambda path, plan: "ig123")
    with get_session() as s:
        s.add(Post(video_id=1, render_id=2, platform=Platform.instagram,
                   scheduled_at=dt.datetime.now(UTC) + dt.timedelta(hours=1)))
    assert publish_due() == 1
    with get_session() as s:
        late = s.scalars(select(Post).where(Post.platform == Platform.instagram)).one()
        late.scheduled_at = dt.datetime.now(UTC) - dt.timedelta(minutes=1)
    assert publish_due() == 1
    with get_session() as s:
        assert s.get(Video, 1).status == VideoStatus.completed
