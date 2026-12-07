import datetime as dt

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import Base, ClipView, Platform, SourceType, Video, VideoStatus
from db.session import get_session
from sebar import report
from sebar.approval import telegram
from sebar.specs import CampaignSpec


@pytest.fixture()
def env(monkeypatch):
    eng = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    monkeypatch.setattr(
        db.session,
        "SessionLocal",
        sessionmaker(bind=eng, autoflush=False, expire_on_commit=False),
    )
    monkeypatch.setattr(
        report,
        "load_campaigns",
        lambda: {"PODCAST": CampaignSpec(name="P", cpm_usd=1.5)},
    )
    monkeypatch.setattr(settings, "telegram_approver_chat_ids", "77")
    sent = []
    monkeypatch.setattr(
        telegram,
        "send_message",
        lambda chat_id, text, **k: sent.append((chat_id, text)),
    )
    monkeypatch.setattr(
        report, "send_message", lambda chat_id, text, **k: sent.append((chat_id, text))
    )
    old = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    with get_session() as s:
        s.add(
            Video(
                drive_file_id="src",
                checksum="src",
                source_type=SourceType.final,
                campaign="PODCAST",
                file_name="a.mp4",
                status=VideoStatus.segmented,
            )
        )
        s.flush()
        for n, status in enumerate(
            (
                VideoStatus.completed,
                VideoStatus.completed,
                VideoStatus.closed,
                VideoStatus.awaiting_approval,
            ),
            start=1,
        ):
            s.add(
                Video(
                    drive_file_id=f"src#{n}",
                    checksum=f"c{n}",
                    source_type=SourceType.clip,
                    campaign="PODCAST",
                    file_name="a.mp4",
                    parent_id=1,
                    status=status,
                    created_at=old if n == 1 else None,
                )
            )
    return sent


def test_record_views_upserts_and_validates(env):
    assert "Tercatat" in report.record_views(2, "tiktok", 12000)
    assert "Tercatat" in report.record_views(2, "tiktok", 15000)
    assert "Tercatat" in report.record_views(2, "youtube", 500)
    with get_session() as s:
        assert s.get(ClipView, (2, Platform.tiktok)).views == 15000
    assert "Tercatat" in report.record_views(2, "instagram", 1)
    assert "Platform" in report.record_views(2, "shopee", 1)
    assert "tidak ditemukan" in report.record_views(1, "tiktok", 1)
    assert "belum disetujui" in report.record_views(5, "tiktok", 1)
    assert "negatif" in report.record_views(2, "tiktok", -1)


def test_report_totals_and_commission(env):
    report.record_views(2, "tiktok", 15000)
    report.record_views(3, "youtube", 5000)
    text = report.build_report(dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc))
    assert "PODCAST: 3 klip baru 7 hari terakhir" in text
    assert "Disetujui 2, ditolak 1, menunggu 1" in text
    assert "View 20.000, estimasi $30.00 (CPM $1.5)" in text
    assert "Total estimasi: $30.00" in text


def test_telegram_commands(env):
    def msg(text, chat=77):
        telegram.handle_update({"message": {"chat": {"id": chat}, "text": text}})
        return env[-1][1] if env else None

    assert msg("/views 2 TikTok 1.500").startswith("Tercatat: klip 2 tiktok 1.500")
    assert msg("/views 2 tiktok").startswith("Format")
    assert msg("/report").startswith("Laporan klip")
    before = len(env)
    msg("/report", chat=999)
    assert len(env) == before
    assert report.send_weekly_report() == 1 and env[-1][0] == 77
