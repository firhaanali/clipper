import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from db.models import (
    Approval, Base, EditPlan, Platform, Render, SourceType, Video, VideoStatus,
)
from db.session import get_session
from sebar.approval import decide as decide_module
from sebar.approval.decide import decide


@pytest.fixture()
def seeded(monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    monkeypatch.setattr(db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False))
    dispatched = []
    monkeypatch.setattr(decide_module, "dispatch_next", lambda *a: dispatched.append(a))
    with get_session() as s:
        s.add(Video(drive_file_id="d", checksum="c", source_type=SourceType.final,
                    sku="DEMO-001", file_name="DEMO-001.mp4", status=VideoStatus.awaiting_approval))
        s.flush()
        s.add(EditPlan(video_id=1, version=1, plan_json={}, llm_provider="x", llm_model="y"))
        for p in (Platform.youtube, Platform.instagram):
            s.add(Render(video_id=1, platform=p, plan_version=1, file_path=f"{p.value}.mp4"))
    return dispatched


def _status():
    with get_session() as s:
        return s.get(Video, 1).status


def test_approve_records_one_row_per_render(seeded):
    assert decide(1, 1, approved=True, decided_by="123") == "ok"
    assert _status() == VideoStatus.approved
    with get_session() as s:
        rows = s.scalars(select(Approval)).all()
        assert len(rows) == 2 and {r.decided_by for r in rows} == {"123"}
    assert seeded == [(1, VideoStatus.approved)]


def test_reject(seeded):
    assert decide(1, 1, approved=False, decided_by="123", note="too dark") == "ok"
    assert _status() == VideoStatus.rejected


def test_second_decision_is_ignored(seeded):
    decide(1, 1, approved=True, decided_by="123")
    assert decide(1, 1, approved=False, decided_by="456") == "already_decided"
    assert _status() == VideoStatus.approved
    with get_session() as s:
        assert len(s.scalars(select(Approval)).all()) == 2


def test_stale_plan_version(seeded):
    with get_session() as s:
        s.add(EditPlan(video_id=1, version=2, plan_json={}, llm_provider="x", llm_model="y"))
    assert decide(1, 1, approved=True, decided_by="123") == "stale"
    assert _status() == VideoStatus.awaiting_approval


def test_unknown_video(seeded):
    assert decide(99, 1, approved=True, decided_by="123") == "already_decided"
