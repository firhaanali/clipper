from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import (
    Base,
    EditPlan,
    JobEvent,
    Platform,
    Product,
    Render,
    SourceType,
    Video,
    VideoStatus,
)
from db.session import get_session
from sebar.approval import notify


@pytest.fixture()
def db_env(tmp_path, monkeypatch):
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
    monkeypatch.setattr(settings, "telegram_approver_chat_ids", "123, 456")

    yt_file = tmp_path / "yt.mp4"
    yt_file.write_bytes(b"dummy yt")
    ig_file = tmp_path / "ig.mp4"
    ig_file.write_bytes(b"dummy ig")

    with get_session() as s:
        s.add(
            Product(
                sku="SKU-001",
                name="Gamis Modern Alya",
                price=150000,
            )
        )
        s.add(
            Video(
                id=1,
                drive_file_id="drive-1",
                checksum="cs-1",
                source_type=SourceType.final,
                sku="SKU-001",
                file_name="SKU-001.mp4",
                status=VideoStatus.awaiting_approval,
            )
        )
        s.flush()
        s.add(
            EditPlan(
                video_id=1,
                version=1,
                plan_json={
                    "platforms": {
                        "youtube": {
                            "title": "Gamis Alya Cantik",
                            "hashtags": ["#gamis", "#lebaran"],
                        },
                        "instagram": {
                            "caption": "Gamis adem seharian",
                            "hashtags": ["#ootd", "#fashion"],
                        },
                    }
                },
                llm_provider="test",
                llm_model="test",
            )
        )
        s.add(
            Render(
                id=1,
                video_id=1,
                platform=Platform.youtube,
                plan_version=1,
                file_path=str(yt_file),
                duration_s=45.0,
            )
        )
        s.add(
            Render(
                id=2,
                video_id=1,
                platform=Platform.instagram,
                plan_version=1,
                file_path=str(ig_file),
                duration_s=30.0,
            )
        )

    return {"tmp_path": tmp_path, "yt_file": yt_file, "ig_file": ig_file}


def test_send_pending_approvals_success(db_env, monkeypatch):
    video_calls = []
    message_calls = []

    monkeypatch.setattr(
        notify,
        "send_video",
        lambda chat_id, path, caption, reply_markup=None, **_: (
            video_calls.append(
                {
                    "chat_id": chat_id,
                    "path": path,
                    "caption": caption,
                    "reply_markup": reply_markup,
                }
            )
            or 101
        ),
    )
    monkeypatch.setattr(
        notify,
        "send_message",
        lambda chat_id, text, reply_markup=None: (
            message_calls.append(
                {
                    "chat_id": chat_id,
                    "text": text,
                    "reply_markup": reply_markup,
                }
            )
            or 102
        ),
    )

    count = notify.send_pending_approvals()
    assert count == 1
    assert len(message_calls) == 0
    assert len(video_calls) == 4

    calls_123 = [c for c in video_calls if c["chat_id"] == 123]
    calls_456 = [c for c in video_calls if c["chat_id"] == 456]
    assert len(calls_123) == 2
    assert len(calls_456) == 2

    for approver_calls in (calls_123, calls_456):
        first_call = approver_calls[0]
        second_call = approver_calls[1]

        assert first_call["reply_markup"] is None
        assert "Keputusan berlaku untuk semua platform." not in first_call["caption"]
        assert "Platform: youtube" in first_call["caption"]
        assert "Gamis Modern Alya" in first_call["caption"]
        assert "SKU-001" in first_call["caption"]
        assert "45.0s" in first_call["caption"]
        assert "Gamis Alya Cantik" in first_call["caption"]
        assert "#gamis" in first_call["caption"]

        assert second_call["reply_markup"] is not None
        kb = second_call["reply_markup"]["inline_keyboard"]
        assert kb == [
            [
                {"text": "✅ Setujui", "callback_data": "a:1:1"},
                {"text": "❌ Tolak", "callback_data": "r:1:1"},
            ]
        ]
        assert "Keputusan berlaku untuk semua platform." in second_call["caption"]
        assert "Platform: instagram" in second_call["caption"]
        assert "30.0s" in second_call["caption"]
        assert "Gamis adem seharian" in second_call["caption"]
        assert "#ootd" in second_call["caption"]

    with get_session() as s:
        events = s.scalars(select(JobEvent).where(JobEvent.video_id == 1)).all()
        assert len(events) == 1
        assert events[0].step == "approval"
        assert events[0].status == "requested"

    count_second = notify.send_pending_approvals()
    assert count_second == 0
    assert len(video_calls) == 4


def test_send_failure_retries(db_env, monkeypatch):
    call_count = 0

    def failing_send(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        raise RuntimeError("Simulated network drop")

    monkeypatch.setattr(notify, "send_video", failing_send)

    with pytest.raises(RuntimeError, match="Simulated network drop"):
        notify.send_pending_approvals()

    with get_session() as s:
        events = s.scalars(
            select(JobEvent).where(
                JobEvent.video_id == 1,
                JobEvent.step == "approval",
                JobEvent.status == "requested",
            )
        ).all()
        assert len(events) == 0
        video = s.get(Video, 1)
        assert video.status == VideoStatus.awaiting_approval

    monkeypatch.setattr(
        notify,
        "send_video",
        lambda *args, **kwargs: 200,
    )
    count = notify.send_pending_approvals()
    assert count == 1

    with get_session() as s:
        events = s.scalars(
            select(JobEvent).where(
                JobEvent.video_id == 1,
                JobEvent.step == "approval",
                JobEvent.status == "requested",
            )
        ).all()
        assert len(events) == 1


def test_oversized_file_fallback(db_env, monkeypatch):
    video_calls = []
    message_calls = []

    monkeypatch.setattr(
        notify,
        "send_video",
        lambda chat_id, path, caption, reply_markup=None, **_: (
            video_calls.append(locals()) or 101
        ),
    )
    monkeypatch.setattr(
        notify,
        "send_message",
        lambda chat_id, text, reply_markup=None: (
            message_calls.append(
                {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
            )
            or 102
        ),
    )

    import stat

    class FakeStat:
        st_size = 50 * 1024 * 1024
        st_mode = stat.S_IFREG | 0o644

    with patch.object(Path, "stat", return_value=FakeStat()):
        count = notify.send_pending_approvals()

    assert count == 1
    assert len(video_calls) == 0
    assert len(message_calls) == 4

    calls_123 = [c for c in message_calls if c["chat_id"] == 123]
    assert len(calls_123) == 2

    assert "File terlalu besar untuk Telegram (>49 MB):" in calls_123[0]["text"]
    assert calls_123[0]["reply_markup"] is None

    assert calls_123[1]["reply_markup"] is not None
    assert "Keputusan berlaku untuk semua platform." in calls_123[1]["text"]

    with get_session() as s:
        events = s.scalars(select(JobEvent).where(JobEvent.video_id == 1)).all()
        assert len(events) == 1
        assert events[0].status == "requested"


def test_no_approvers_does_nothing(db_env, monkeypatch):
    monkeypatch.setattr(settings, "telegram_approver_chat_ids", "")
    assert notify.send_pending_approvals() == 0

    with get_session() as s:
        events = s.scalars(select(JobEvent)).all()
        assert len(events) == 0


def test_multiple_videos_partial_failure(db_env, monkeypatch, tmp_path):
    f2 = tmp_path / "v2.mp4"
    f2.write_bytes(b"v2")
    with get_session() as s:
        s.add(
            Video(
                id=2,
                drive_file_id="drive-2",
                checksum="cs-2",
                source_type=SourceType.final,
                sku="SKU-001",
                file_name="SKU-002.mp4",
                status=VideoStatus.awaiting_approval,
            )
        )
        s.flush()
        s.add(
            EditPlan(
                video_id=2,
                version=1,
                plan_json={"platforms": {"youtube": {"title": "V2"}}},
                llm_provider="test",
                llm_model="test",
            )
        )
        s.add(
            Render(
                id=3,
                video_id=2,
                platform=Platform.youtube,
                plan_version=1,
                file_path=str(f2),
                duration_s=20.0,
            )
        )

    def selective_send(chat_id, path, caption, reply_markup=None, **_):
        if "SKU-002" in path or "v2.mp4" in path:
            raise RuntimeError("Failed on video 2")
        return 101

    monkeypatch.setattr(notify, "send_video", selective_send)

    with pytest.raises(RuntimeError, match="Failed on video 2"):
        notify.send_pending_approvals()

    with get_session() as s:
        v1_events = s.scalars(
            select(JobEvent).where(
                JobEvent.video_id == 1,
                JobEvent.step == "approval",
                JobEvent.status == "requested",
            )
        ).all()
        assert len(v1_events) == 1

        v2_events = s.scalars(
            select(JobEvent).where(
                JobEvent.video_id == 2,
                JobEvent.step == "approval",
                JobEvent.status == "requested",
            )
        ).all()
        assert len(v2_events) == 0


def test_new_plan_version_is_notified_again(db_env, monkeypatch):
    monkeypatch.setattr(notify, "send_video", lambda *args, **kwargs: 200)
    assert notify.send_pending_approvals() == 1
    assert notify.send_pending_approvals() == 0

    with get_session() as s:
        s.add(EditPlan(video_id=1, version=2, plan_json={}, llm_provider="test", llm_model="test"))
        for render_id, platform in ((3, Platform.youtube), (4, Platform.instagram)):
            s.add(Render(
                id=render_id, video_id=1, platform=platform, plan_version=2,
                file_path=str(db_env["yt_file"]), duration_s=10.0,
            ))
    assert notify.send_pending_approvals() == 1
    assert notify.send_pending_approvals() == 0
