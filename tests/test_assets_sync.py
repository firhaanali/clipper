import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from db.models import Asset, AssetType, Base
from db.session import get_session
from sebar import assets_sync


@pytest.fixture()
def root(tmp_path, monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    monkeypatch.setattr(db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False))
    monkeypatch.setattr(assets_sync, "BASE_DIR", tmp_path)
    (tmp_path / "assets" / "luts").mkdir(parents=True)
    (tmp_path / "assets" / "music" / "calm").mkdir(parents=True)
    (tmp_path / "assets" / "luts" / "dbusana-natural.cube").write_text("LUT_3D_SIZE 2\n")
    (tmp_path / "assets" / "music" / "calm" / "a.mp3").write_bytes(b"x")
    (tmp_path / "assets" / "music" / "calm" / "a.mp3.license.txt").write_text("CC0 - dummy source\n")
    (tmp_path / "assets" / "music" / "calm" / "notes.txt").write_text("ignored")
    return tmp_path / "assets"


def rows():
    with get_session() as s:
        return {a.path: (a.type, a.tags, a.license_ref) for a in s.scalars(select(Asset))}


def test_registers_lut_and_music(root):
    assert assets_sync.sync_assets(root) == {"inserted": 2, "updated": 0, "removed": 0}
    assert rows() == {
        "assets/luts/dbusana-natural.cube": (AssetType.lut, ["dbusana-natural"], None),
        "assets/music/calm/a.mp3": (AssetType.music, ["calm"], "CC0 - dummy source"),
    }


def test_is_idempotent_and_removes_missing_files(root):
    assets_sync.sync_assets(root)
    assert assets_sync.sync_assets(root) == {"inserted": 0, "updated": 0, "removed": 0}
    (root / "music" / "calm" / "a.mp3").unlink()
    assert assets_sync.sync_assets(root)["removed"] == 1
    assert list(rows()) == ["assets/luts/dbusana-natural.cube"]


def test_license_change_updates_row(root):
    assets_sync.sync_assets(root)
    (root / "music" / "calm" / "a.mp3.license.txt").write_text("Licensed 2026\n")
    assert assets_sync.sync_assets(root)["updated"] == 1
