from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import (
    Base,
    JobEvent,
    Platform,
    Post,
    PostStatus,
    SourceType,
    Video,
    VideoStatus,
)
from db.session import get_session
from sebar import alerts


@pytest.fixture()
def env(monkeypatch):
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
    monkeypatch.setattr(settings, "telegram_approver_chat_ids", "101, 202")


def test_failed_event_alerts_and_idempotent(env, monkeypatch):
    sent = []
    monkeypatch.setattr(
        alerts, "send_message", lambda cid, txt: sent.append((cid, txt))
    )

    with get_session() as s:
        s.add(
            Video(
                id=1,
                sku="SKU-100",
                drive_file_id="df_1",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.failed,
            )
        )
        s.flush()
        s.add(
            JobEvent(
                id=10,
                video_id=1,
                step="render",
                status="failed",
                message="FFmpeg OOM",
            )
        )

    count = alerts.send_failure_alerts()
    assert count == 1
    assert len(sent) == 2
    assert sent[0][0] == 101
    assert sent[1][0] == 202
    assert (
        sent[0][1]
        == "⚠️ Video 1 (SKU-100) gagal di step render: FFmpeg OOM"
    )

    with get_session() as s:
        markers = s.scalars(
            select(JobEvent).where(
                JobEvent.step == "alert", JobEvent.status == "sent"
            )
        ).all()
        assert len(markers) == 1
        assert markers[0].video_id == 1
        assert markers[0].message == "10"

    assert alerts.send_failure_alerts() == 0
    assert len(sent) == 2


def test_publish_failure_lists_failed_posts(env, monkeypatch):
    sent = []
    monkeypatch.setattr(
        alerts, "send_message", lambda cid, txt: sent.append((cid, txt))
    )

    with get_session() as s:
        s.add(
            Video(
                id=2,
                sku="SKU-PUB",
                drive_file_id="df_2",
                checksum="c2",
                source_type=SourceType.final,
                file_name="2.mp4",
                status=VideoStatus.failed,
            )
        )
        s.flush()
        s.add(
            Post(
                id=1,
                video_id=2,
                render_id=1,
                platform=Platform.youtube,
                status=PostStatus.failed,
                last_error="QuotaExceeded: 403",
            )
        )
        s.add(
            Post(
                id=2,
                video_id=2,
                render_id=2,
                platform=Platform.instagram,
                status=PostStatus.failed,
                last_error="Invalid OAuth token: code 190",
            )
        )
        s.add(
            Post(
                id=3,
                video_id=2,
                render_id=3,
                platform=Platform.shopee,
                status=PostStatus.published,
            )
        )
        s.add(
            JobEvent(
                id=20,
                video_id=2,
                step="publish",
                status="failed",
                message="Publishing failed on 2 posts",
            )
        )

    count = alerts.send_failure_alerts()
    assert count == 1
    assert len(sent) == 2
    msg = sent[0][1]
    assert "⚠️ Video 2 (SKU-PUB) gagal di step publish: Publishing failed on 2 posts" in msg
    assert "- youtube: QuotaExceeded: 403" in msg
    assert "- instagram: Invalid OAuth token: code 190" in msg
    assert "shopee" not in msg


def test_send_failure_retries_and_does_not_block_others(env, monkeypatch):
    def selective_send(chat_id, text):
        if "Video 1" in text:
            raise RuntimeError("Telegram API timeout")

    monkeypatch.setattr(alerts, "send_message", selective_send)

    with get_session() as s:
        s.add(
            Video(
                id=1,
                sku="SKU-FAIL",
                drive_file_id="df_1",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.failed,
            )
        )
        s.add(
            Video(
                id=2,
                sku="SKU-OK",
                drive_file_id="df_2",
                checksum="c2",
                source_type=SourceType.final,
                file_name="2.mp4",
                status=VideoStatus.failed,
            )
        )
        s.flush()
        s.add(JobEvent(id=1, video_id=1, step="plan", status="failed", message="Err1"))
        s.add(JobEvent(id=2, video_id=2, step="plan", status="failed", message="Err2"))

    with pytest.raises(RuntimeError, match="Telegram API timeout"):
        alerts.send_failure_alerts()

    with get_session() as s:
        m1 = s.scalars(
            select(JobEvent).where(
                JobEvent.step == "alert", JobEvent.message == "1"
            )
        ).first()
        m2 = s.scalars(
            select(JobEvent).where(
                JobEvent.step == "alert", JobEvent.message == "2"
            )
        ).first()
        assert m1 is None
        assert m2 is not None

    sent = []
    monkeypatch.setattr(
        alerts, "send_message", lambda cid, txt: sent.append((cid, txt))
    )
    count2 = alerts.send_failure_alerts()
    assert count2 == 1
    assert "Video 1" in sent[0][1]


def test_no_approvers_does_nothing(env, monkeypatch):
    monkeypatch.setattr(settings, "telegram_approver_chat_ids", "")

    with get_session() as s:
        s.add(
            Video(
                id=1,
                sku="SKU-1",
                drive_file_id="df_1",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.failed,
            )
        )
        s.flush()
        s.add(JobEvent(id=1, video_id=1, step="plan", status="failed", message="Err"))

    assert alerts.send_failure_alerts() == 0

    with get_session() as s:
        markers = s.scalars(
            select(JobEvent).where(JobEvent.step == "alert")
        ).all()
        assert len(markers) == 0


def test_message_length_caps_and_sanitization(env, monkeypatch):
    sent = []
    monkeypatch.setattr(
        alerts, "send_message", lambda cid, txt: sent.append((cid, txt))
    )
    monkeypatch.setattr(settings, "telegram_bot_token", "secret_bot_token_999")

    long_msg = "Error reason " * 50
    long_post_err = "Post error details " * 30
    traceback_err = (
        "ValueError: bad input at /Users/firhan/app/main.py with secret_bot_token_999\n"
        "Traceback (most recent call last):\n"
        "  File \"/Users/firhan/app/main.py\", line 10, in <module>\n"
    )

    with get_session() as s:
        s.add(
            Video(
                id=1,
                sku="SKU-LONG",
                drive_file_id="df_1",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.failed,
            )
        )
        s.flush()
        s.add(
            Post(
                id=1,
                video_id=1,
                render_id=1,
                platform=Platform.youtube,
                status=PostStatus.failed,
                last_error=f"{traceback_err}\n{long_post_err}",
            )
        )
        s.add(
            JobEvent(
                id=1,
                video_id=1,
                step="publish",
                status="failed",
                message=f"{long_msg} /Users/firhan/secret/file.txt secret_bot_token_999",
            )
        )

    alerts.send_failure_alerts()
    assert len(sent) == 2
    msg = sent[0][1]

    assert "secret_bot_token_999" not in msg
    assert "[REDACTED]" in msg

    assert "/Users/firhan" not in msg

    assert "Traceback (most recent call last)" not in msg

    lines = msg.splitlines()
    base_line = lines[0]
    prefix = "⚠️ Video 1 (SKU-LONG) gagal di step publish: "
    event_part = base_line[len(prefix):]
    assert len(event_part) <= 300

    post_line = lines[1]
    post_part = post_line[len("- youtube: "):]
    assert len(post_part) <= 200


def test_non_failed_events_never_alert(env, monkeypatch):
    sent = []
    monkeypatch.setattr(
        alerts, "send_message", lambda cid, txt: sent.append((cid, txt))
    )

    with get_session() as s:
        s.add(
            Video(
                id=1,
                sku="SKU-1",
                drive_file_id="df_1",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.discovered,
            )
        )
        s.flush()
        s.add(JobEvent(id=1, video_id=1, step="plan", status="retry", message="Retry 1"))
        s.add(JobEvent(id=2, video_id=1, step="plan", status="planned", message="OK"))
        s.add(JobEvent(id=3, video_id=1, step="qc", status="awaiting_approval", message="Pass"))
        s.add(JobEvent(id=4, video_id=1, step="approval", status="requested", message="Req"))
        s.add(JobEvent(id=5, video_id=1, step="publish", status="completed", message="Done"))

    assert alerts.send_failure_alerts() == 0
    assert len(sent) == 0

