from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import Base, JobEvent, SourceType, Video, VideoStatus
from db.session import get_session
from sebar.ingest import archive, drive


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
    monkeypatch.setattr(settings, "drive_done_folder_id", "folder_done_111")
    monkeypatch.setattr(settings, "drive_failed_folder_id", "folder_failed_222")


def test_archive_finished_moves_and_idempotent(env, monkeypatch):
    moved = []
    monkeypatch.setattr(
        drive, "move_file", lambda fid, to_id: moved.append((fid, to_id))
    )

    with get_session() as s:
        s.add(
            Video(
                id=1,
                drive_file_id="df_1",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.completed,
            )
        )
        s.add(
            Video(
                id=2,
                drive_file_id="df_2",
                checksum="c2",
                source_type=SourceType.final,
                file_name="2.mp4",
                status=VideoStatus.failed,
            )
        )
        s.add(
            Video(
                id=3,
                drive_file_id="df_3",
                checksum="c3",
                source_type=SourceType.final,
                file_name="3.mp4",
                status=VideoStatus.closed,
            )
        )
        s.add(
            Video(
                id=4,
                drive_file_id="df_4",
                checksum="c4",
                source_type=SourceType.final,
                file_name="4.mp4",
                status=VideoStatus.discovered,
            )
        )
        s.add(
            Video(
                id=5,
                drive_file_id="df_5",
                checksum="c5",
                source_type=SourceType.final,
                file_name="5.mp4",
                status=VideoStatus.awaiting_approval,
            )
        )
        s.add(
            Video(
                id=6,
                drive_file_id="df_6",
                checksum="c6",
                source_type=SourceType.raw,
                file_name="6.mp4",
                status=VideoStatus.completed,
            )
        )

    count = archive.archive_finished()
    assert count == 3
    assert moved == [
        ("df_1", "folder_done_111"),
        ("df_2", "folder_failed_222"),
        ("df_3", "folder_failed_222"),
    ]

    with get_session() as s:
        events = s.scalars(
            select(JobEvent).where(
                JobEvent.step == "drive", JobEvent.status == "moved"
            )
        ).all()
        assert len(events) == 3
        msg_map = {e.video_id: e.message for e in events}
        assert msg_map[1] == "folder_done_111"
        assert msg_map[2] == "folder_failed_222"
        assert msg_map[3] == "folder_failed_222"

    count2 = archive.archive_finished()
    assert count2 == 0
    assert len(moved) == 3


def test_failed_then_completed_moves_again(env, monkeypatch):
    moved = []
    monkeypatch.setattr(
        drive, "move_file", lambda fid, to_id: moved.append((fid, to_id))
    )

    with get_session() as s:
        s.add(
            Video(
                id=1,
                drive_file_id="df_1",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.failed,
            )
        )

    count1 = archive.archive_finished()
    assert count1 == 1
    assert moved == [("df_1", "folder_failed_222")]

    with get_session() as s:
        v = s.get(Video, 1)
        v.status = VideoStatus.completed

    count2 = archive.archive_finished()
    assert count2 == 1
    assert moved == [
        ("df_1", "folder_failed_222"),
        ("df_1", "folder_done_111"),
    ]

    assert archive.archive_finished() == 0


def test_empty_folder_setting_skips(env, monkeypatch):
    moved = []
    monkeypatch.setattr(
        drive, "move_file", lambda fid, to_id: moved.append((fid, to_id))
    )
    monkeypatch.setattr(settings, "drive_done_folder_id", "")
    monkeypatch.setattr(settings, "drive_failed_folder_id", "")

    with get_session() as s:
        s.add(
            Video(
                id=1,
                drive_file_id="df_1",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.completed,
            )
        )
        s.add(
            Video(
                id=2,
                drive_file_id="df_2",
                checksum="c2",
                source_type=SourceType.final,
                file_name="2.mp4",
                status=VideoStatus.failed,
            )
        )

    assert archive.archive_finished() == 0
    assert len(moved) == 0

    with get_session() as s:
        events = s.scalars(select(JobEvent)).all()
        assert len(events) == 0


def test_one_failure_does_not_block_others(env, monkeypatch):
    def fake_move(fid, to_id):
        if fid == "df_fail":
            raise RuntimeError("Drive quota exceeded")

    monkeypatch.setattr(drive, "move_file", fake_move)

    with get_session() as s:
        s.add(
            Video(
                id=1,
                drive_file_id="df_fail",
                checksum="c1",
                source_type=SourceType.final,
                file_name="1.mp4",
                status=VideoStatus.completed,
            )
        )
        s.add(
            Video(
                id=2,
                drive_file_id="df_ok",
                checksum="c2",
                source_type=SourceType.final,
                file_name="2.mp4",
                status=VideoStatus.completed,
            )
        )

    with pytest.raises(RuntimeError, match="Drive quota exceeded"):
        archive.archive_finished()

    with get_session() as s:
        v1_event = s.scalars(
            select(JobEvent).where(JobEvent.video_id == 1)
        ).first()
        assert v1_event is None

        v2_event = s.scalars(
            select(JobEvent).where(JobEvent.video_id == 2)
        ).first()
        assert v2_event is not None
        assert v2_event.message == "folder_done_111"


def test_move_file_google_drive_client(monkeypatch):
    calls = []

    class FakeRequest:
        def __init__(self, action, kwargs):
            self.action = action
            self.kwargs = kwargs

        def execute(self):
            calls.append((self.action, self.kwargs))
            if self.action == "get":
                return {"parents": self.kwargs.get("_mock_parents", [])}
            return {"id": self.kwargs.get("fileId")}

    class FakeFiles:
        def get(self, **kw):
            return FakeRequest("get", {**kw, "_mock_parents": current_parents})

        def update(self, **kw):
            return FakeRequest("update", kw)

    class FakeService:
        def files(self):
            return FakeFiles()

    monkeypatch.setattr(drive, "get_drive_service", lambda: FakeService())

    current_parents = ["old_p1", "old_p2"]
    drive.move_file("file_123", "target_folder")

    assert len(calls) == 2
    assert calls[0][0] == "get"
    assert calls[0][1]["fileId"] == "file_123"
    assert calls[1][0] == "update"
    assert calls[1][1]["fileId"] == "file_123"
    assert calls[1][1]["addParents"] == "target_folder"
    assert calls[1][1]["removeParents"] == "old_p1,old_p2"

    calls.clear()
    current_parents = ["target_folder"]
    drive.move_file("file_123", "target_folder")
    assert len(calls) == 1
    assert calls[0][0] == "get"

