from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy import create_engine

import db.session
from config.settings import settings
from db.models import Base, EditPlan, JobEvent, Platform, Product, Render, SourceType, Video, VideoStatus
from db.session import get_session
from sebar.publish import shopee_pack


@pytest.fixture()
def env(tmp_path, monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    monkeypatch.setattr(db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False))
    monkeypatch.setattr(settings, "media_dir", str(tmp_path / "media"))
    monkeypatch.setattr(settings, "telegram_approver_chat_ids", "123")
    sent = []
    monkeypatch.setattr(shopee_pack, "send_video", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(shopee_pack, "send_message", lambda *a, **k: sent.append(a))

    render = tmp_path / "shopee.mp4"
    render.write_bytes(b"video")
    with get_session() as s:
        s.add(Product(sku="NIKI-1", name="Niki Dress", price=177000, product_url="https://shopee.example/p"))
        s.add(Video(id=1, drive_file_id="d", checksum="c", source_type=SourceType.final, sku="NIKI-1",
                    file_name="NIKI-1.mp4", status=VideoStatus.approved))
        s.flush()
        s.add(EditPlan(video_id=1, version=1, llm_provider="t", llm_model="t", plan_json={
            "platforms": {"shopee": {"caption": "Adem seharian", "hashtags": ["#dress"]}}}))
        s.add(Render(video_id=1, platform=Platform.shopee, plan_version=1, file_path=str(render), duration_s=20.0))
    return {"tmp_path": tmp_path, "sent": sent}


def test_exports_pack_once(env):
    assert shopee_pack.export_shopee_packs() == 1
    folder = env["tmp_path"] / "media" / "shopee_ready" / "NIKI-1"
    assert (folder / "v1.mp4").read_bytes() == b"video"
    text = (folder / "v1.txt").read_text()
    assert "Adem seharian" in text and "#dress" in text and "Rp177.000" in text and "https://shopee.example/p" in text
    assert len(env["sent"]) == 1

    assert shopee_pack.export_shopee_packs() == 0
    with get_session() as s:
        assert s.scalar(select(JobEvent.id).where(JobEvent.step == "shopee_pack")) is not None


def test_tiktok_pack_has_sound_hint_and_no_shopee_side_effects(env):
    with get_session() as s:
        plan = s.scalars(select(EditPlan)).first()
        plan.plan_json = {"platforms": {"tiktok": {
            "caption": "Siapa mau?", "hashtags": ["#fyp"], "sound_hint": "santai tempo sedang"}}}
        s.add(Render(video_id=1, platform=Platform.tiktok, plan_version=1,
                     file_path=str(env["tmp_path"] / "shopee.mp4"), duration_s=20.0))
        for r in s.scalars(select(Render).where(Render.platform == Platform.shopee)):
            s.delete(r)
    assert shopee_pack.export_shopee_packs() == 1
    text = (env["tmp_path"] / "media" / "tiktok_ready" / "NIKI-1" / "v1.txt").read_text()
    assert "Siapa mau?" in text and "#fyp" in text and "santai tempo sedang" in text
    assert shopee_pack.export_shopee_packs() == 0


def test_skips_unapproved_videos(env):
    with get_session() as s:
        s.get(Video, 1).status = VideoStatus.awaiting_approval
    assert shopee_pack.export_shopee_packs() == 0
