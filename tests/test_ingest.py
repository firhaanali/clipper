from __future__ import annotations

from unittest.mock import MagicMock
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config.settings import settings
import db.session
from db.models import Base, Product, SourceType, Video, VideoStatus
from sebar.celery_app import scan_drive
from sebar.ingest.drive import DriveFile, download
from sebar.ingest.scan import parse_sku, scan_folder
from sebar.specs import CampaignSpec


@pytest.fixture()
def db_session(monkeypatch):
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
        "sebar.ingest.scan.load_campaigns",
        lambda: {"DEMO": CampaignSpec(name="Demo", drive_folder_id="folder_test")},
    )


def test_parse_sku_cases():
    assert parse_sku("GMS-ALYA-01.mp4") == "GMS-ALYA-01"
    assert parse_sku("gms-alya-01.mp4") == "GMS-ALYA-01"
    assert parse_sku("  gms-alya-01.mp4  ") == "GMS-ALYA-01"
    assert parse_sku("GMS ALYA.mp4") is None
    assert parse_sku("A" * 65 + ".mp4") is None
    assert parse_sku("A" * 64 + ".mp4") == "A" * 64
    assert parse_sku(".mp4") is None
    assert parse_sku("") is None
    assert parse_sku("-GMS.mp4") is None
    assert parse_sku("_GMS.mp4") is None
    assert parse_sku("GMS_ALYA-01.MP4") == "GMS_ALYA-01"


def test_new_file_creates_one_video_and_dispatches(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(settings, "drive_final_folder_id", "folder_test")

    with db.session.get_session() as s:
        s.add(Product(sku="GMS-ALYA-01", name="Gamis Alya", price=189000))

    fake_file = DriveFile(
        id="drive_id_1",
        name="GMS-ALYA-01.mp4",
        md5="md5_checksum_1",
        size=1024,
    )
    monkeypatch.setattr("sebar.ingest.drive.list_videos", lambda folder_id: [fake_file])

    def fake_download(file_id, dest):
        dest.write_bytes(b"sample video bytes")

    monkeypatch.setattr("sebar.ingest.drive.download", fake_download)

    dispatched = []
    monkeypatch.setattr(
        "sebar.ingest.scan.dispatch_next",
        lambda vid, status: dispatched.append((vid, status)),
    )

    count = scan_folder()
    assert count == 1

    with db.session.get_session() as s:
        videos = s.scalars(select(Video)).all()
        assert len(videos) == 1
        v = videos[0]
        assert v.drive_file_id == "drive_id_1"
        assert v.checksum == "md5_checksum_1"
        assert v.sku is None and v.campaign == "DEMO"
        assert v.file_name == "GMS-ALYA-01.mp4"
        assert v.source_type == SourceType.final
        assert v.status == VideoStatus.discovered
        vid = v.id

    expected_path = tmp_path / "incoming" / f"{vid}.mp4"
    assert expected_path.exists()
    assert expected_path.read_bytes() == b"sample video bytes"
    assert dispatched == [(vid, VideoStatus.discovered)]


def test_second_scan_creates_nothing(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(settings, "drive_final_folder_id", "folder_test")

    fake_file = DriveFile(
        id="drive_id_1",
        name="GMS-ALYA-01.mp4",
        md5="md5_checksum_1",
        size=1024,
    )
    monkeypatch.setattr("sebar.ingest.drive.list_videos", lambda folder_id: [fake_file])
    monkeypatch.setattr(
        "sebar.ingest.drive.download",
        lambda file_id, dest: dest.write_bytes(b"content"),
    )

    dispatched = []
    monkeypatch.setattr(
        "sebar.ingest.scan.dispatch_next",
        lambda vid, status: dispatched.append((vid, status)),
    )

    first_count = scan_folder()
    assert first_count == 1
    assert len(dispatched) == 1

    second_count = scan_folder()
    assert second_count == 0
    assert len(dispatched) == 1

    with db.session.get_session() as s:
        assert len(s.scalars(select(Video)).all()) == 1


def test_same_md5_under_different_drive_id_is_skipped(
    db_session, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(settings, "drive_final_folder_id", "folder_test")

    file1 = DriveFile(id="drive_1", name="ORIGINAL.mp4", md5="md5_duplicate", size=500)
    file2 = DriveFile(id="drive_2", name="REUPLOAD.mp4", md5="md5_duplicate", size=500)

    monkeypatch.setattr(
        "sebar.ingest.drive.list_videos", lambda folder_id: [file1, file2]
    )
    monkeypatch.setattr(
        "sebar.ingest.drive.download",
        lambda file_id, dest: dest.write_bytes(b"video"),
    )
    monkeypatch.setattr("sebar.ingest.scan.dispatch_next", lambda vid, st: True)

    count = scan_folder()
    assert count == 1

    with db.session.get_session() as s:
        videos = s.scalars(select(Video)).all()
        assert len(videos) == 1
        assert videos[0].drive_file_id == "drive_1"


def test_failed_download_leaves_no_video_and_no_part_file(
    db_session, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(settings, "drive_final_folder_id", "folder_test")

    file_fail = DriveFile(id="f_fail", name="FAIL.mp4", md5="md5_fail", size=100)
    file_ok = DriveFile(id="f_ok", name="OK.mp4", md5="md5_ok", size=200)

    monkeypatch.setattr(
        "sebar.ingest.drive.list_videos", lambda folder_id: [file_fail, file_ok]
    )

    def simulated_download(file_id, dest):
        part = dest.with_suffix(dest.suffix + ".part")
        part.write_bytes(b"partial content")
        if file_id == "f_fail":
            part.unlink()
            raise IOError("connection reset mid-download")
        part.replace(dest)

    monkeypatch.setattr("sebar.ingest.drive.download", simulated_download)
    dispatched = []
    monkeypatch.setattr(
        "sebar.ingest.scan.dispatch_next",
        lambda vid, st: dispatched.append((vid, st)),
    )

    with pytest.raises(RuntimeError, match="1 failure"):
        scan_folder()

    incoming_dir = tmp_path / "incoming"
    part_files = list(incoming_dir.glob("*.part"))
    assert part_files == []

    with db.session.get_session() as s:
        videos = s.scalars(select(Video)).all()
        assert len(videos) == 1
        assert videos[0].drive_file_id == "f_ok"
        ok_id = videos[0].id

    assert (incoming_dir / f"{ok_id}.mp4").exists()
    assert dispatched == [(ok_id, VideoStatus.discovered)]


def test_part_is_never_visible_at_final_path(tmp_path, monkeypatch):
    dest = tmp_path / "incoming" / "output.mp4"
    part = dest.with_suffix(".mp4.part")

    mock_service = MagicMock()
    monkeypatch.setattr("sebar.ingest.drive.get_drive_service", lambda: mock_service)

    class FakeDownloader:
        def __init__(self, fd):
            self.fd = fd
            self.step = 0

        def next_chunk(self):
            self.step += 1
            self.fd.write(b"chunk")
            assert not dest.exists()
            assert part.exists()
            return MagicMock(), (self.step >= 2)

    monkeypatch.setattr(
        "sebar.ingest.drive.MediaIoBaseDownload",
        lambda fd, req: FakeDownloader(fd),
    )

    download("file_abc", dest)

    assert dest.exists()
    assert not part.exists()
    assert dest.read_bytes() == b"chunkchunk"

    dest_fail = tmp_path / "incoming" / "output_fail.mp4"
    part_fail = dest_fail.with_suffix(".mp4.part")

    class FailingDownloader:
        def __init__(self, fd):
            self.fd = fd

        def next_chunk(self):
            self.fd.write(b"corrupt")
            raise RuntimeError("disk full")

    monkeypatch.setattr(
        "sebar.ingest.drive.MediaIoBaseDownload",
        lambda fd, req: FailingDownloader(fd),
    )

    with pytest.raises(RuntimeError, match="disk full"):
        download("file_fail", dest_fail)

    assert not dest_fail.exists()
    assert not part_fail.exists()


def test_scan_drive_celery_task(monkeypatch):
    monkeypatch.setattr("sebar.ingest.scan.scan_folder", lambda: 3)
    assert scan_drive() == 3


def test_every_campaign_folder_is_scanned_and_tagged(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr("sebar.ingest.scan.load_campaigns", lambda: {
        "AAA": CampaignSpec(name="A", drive_folder_id="fa"),
        "BBB": CampaignSpec(name="B", drive_folder_id="fb"),
        "OFF": CampaignSpec(name="no folder"),
    })
    files = {
        "fa": DriveFile(id="d1", name="episode 1.mp4", md5="m1", size=1),
        "fb": DriveFile(id="d2", name="podcast.mp4", md5="m2", size=1),
    }
    monkeypatch.setattr("sebar.ingest.drive.list_videos", lambda folder_id: [files[folder_id]])
    monkeypatch.setattr("sebar.ingest.drive.download", lambda file_id, dest: dest.write_bytes(b"x"))
    monkeypatch.setattr("sebar.ingest.scan.dispatch_next", lambda vid, status: True)

    assert scan_folder() == 2
    with db.session.get_session() as s:
        by_file = {v.file_name: v.campaign for v in s.scalars(select(Video))}
    assert by_file == {"episode 1.mp4": "AAA", "podcast.mp4": "BBB"}
