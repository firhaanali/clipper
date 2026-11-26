from __future__ import annotations

from pathlib import Path
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config.settings import settings
import db.session
from db.models import Base, SourceType, Transcript, Video, VideoStatus
from sebar import engine
from sebar.analysis.transcribe import (
    TranscriptResult,
    format_srt_time,
    transcribe,
)
from sebar.handlers.analyze import analyze


class FakeWord:
    def __init__(self, word: str, start: float, end: float):
        self.word = word
        self.start = start
        self.end = end


class FakeSegment:
    def __init__(
        self, start: float, end: float, text: str, words: list[FakeWord] | None = None
    ):
        self.start = start
        self.end = end
        self.text = text
        self.words = words or []


class FakeInfo:
    def __init__(self, language: str = "id", duration: float = 10.5):
        self.language = language
        self.duration = duration


class FakeWhisperModel:
    def __init__(self, segments: list[FakeSegment], info: FakeInfo | None = None):
        self._segments = segments
        self._info = info or FakeInfo()

    def transcribe(self, path: str, **kwargs):
        return iter(self._segments), self._info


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


def test_format_srt_time_edge_cases():
    assert format_srt_time(0) == "00:00:00,000"
    assert format_srt_time(61.5) == "00:01:01,500"
    assert format_srt_time(3661.007) == "01:01:01,007"
    assert format_srt_time(0.0) == "00:00:00,000"
    assert format_srt_time(59.999) == "00:00:59,999"


def test_srt_output_for_two_segments(monkeypatch):
    seg1 = FakeSegment(
        0.0,
        2.5,
        "  Halo semuanya ",
        [FakeWord("Halo", 0.0, 1.0), FakeWord("semuanya", 1.0, 2.5)],
    )
    seg2 = FakeSegment(
        3.0,
        5.0,
        "Selamat datang di D'Busana",
        [FakeWord("Selamat", 3.0, 4.0), FakeWord("datang", 4.0, 5.0)],
    )
    fake_model = FakeWhisperModel([seg1, seg2], FakeInfo(language="id", duration=5.5))
    monkeypatch.setattr("sebar.analysis.transcribe._model", lambda: fake_model)

    result = transcribe(Path("/fake/video.mp4"))
    assert result.language == "id"
    assert result.duration_s == 5.5

    expected_srt = (
        "1\n00:00:00,000 --> 00:00:02,500\nHalo semuanya\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\nSelamat datang di D'Busana\n\n"
    )
    assert result.srt == expected_srt


def test_words_list_shape(monkeypatch):
    seg = FakeSegment(
        0.0,
        2.0,
        "Gamis Alya",
        [FakeWord(" Gamis ", 0.0, 0.8), FakeWord("Alya", 0.9, 2.0)],
    )
    fake_model = FakeWhisperModel([seg])
    monkeypatch.setattr("sebar.analysis.transcribe._model", lambda: fake_model)

    result = transcribe(Path("/fake/video.mp4"))
    assert len(result.words) == 2
    assert result.words[0] == {"word": "Gamis", "start": 0.0, "end": 0.8}
    assert result.words[1] == {"word": "Alya", "start": 0.9, "end": 2.0}
    for w in result.words:
        assert isinstance(w["word"], str)
        assert isinstance(w["start"], float)
        assert isinstance(w["end"], float)


def test_empty_speech(monkeypatch):
    fake_model = FakeWhisperModel([], FakeInfo(language="id", duration=12.0))
    monkeypatch.setattr("sebar.analysis.transcribe._model", lambda: fake_model)

    result = transcribe(Path("/fake/silent.mp4"))
    assert result.srt == ""
    assert result.words == []
    assert result.duration_s == 12.0
    assert result.language == "id"


def test_handler_stores_and_replaces_transcript(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))

    incoming_dir = tmp_path / "incoming"
    incoming_dir.mkdir(parents=True)
    video_file = incoming_dir / "1.mp4"
    video_file.write_bytes(b"dummy video data")

    with db.session.get_session() as s:
        v = Video(
            id=1,
            drive_file_id="drv_001",
            checksum="chk_001",
            source_type=SourceType.final,
            campaign="DEMO",
            file_name="GMS-ALYA-01.mp4",
            status=VideoStatus.discovered,
        )
        s.add(v)

    fake_res_1 = TranscriptResult(
        language="id",
        srt="1\n00:00:00,000 --> 00:00:01,000\nVersi 1\n\n",
        words=[{"word": "Versi", "start": 0.0, "end": 0.5}],
        duration_s=15.0,
    )
    monkeypatch.setattr("sebar.handlers.analyze.transcribe", lambda path, language: fake_res_1)

    assert analyze(1) is None

    with db.session.get_session() as s:
        rows = s.execute(select(Transcript)).scalars().all()
        assert len(rows) == 1
        t = rows[0]
        assert t.video_id == 1
        assert t.language == "id"
        assert t.srt == "1\n00:00:00,000 --> 00:00:01,000\nVersi 1\n\n"
        assert t.words_json["duration_s"] == 15.0
        assert t.words_json["words"] == [{"word": "Versi", "start": 0.0, "end": 0.5}]

    fake_res_2 = TranscriptResult(
        language="id",
        srt="1\n00:00:00,000 --> 00:00:02,000\nVersi 2\n\n",
        words=[
            {"word": "Versi", "start": 0.0, "end": 0.5},
            {"word": "Dua", "start": 0.6, "end": 1.2},
        ],
        duration_s=15.5,
    )
    monkeypatch.setattr("sebar.handlers.analyze.transcribe", lambda path, language: fake_res_2)

    assert analyze(1) is None

    with db.session.get_session() as s:
        rows = s.execute(select(Transcript)).scalars().all()
        assert len(rows) == 1
        t = rows[0]
        assert t.video_id == 1
        assert t.srt == "1\n00:00:00,000 --> 00:00:02,000\nVersi 2\n\n"
        assert t.words_json["duration_s"] == 15.5
        assert len(t.words_json["words"]) == 2


def test_missing_file_raises_file_not_found(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))

    with db.session.get_session() as s:
        v = Video(
            id=2,
            drive_file_id="drv_002",
            checksum="chk_002",
            source_type=SourceType.final,
            campaign="DEMO",
            file_name="missing.mp4",
            status=VideoStatus.discovered,
        )
        s.add(v)

    with pytest.raises(FileNotFoundError, match="not found at"):
        analyze(2)


def test_engine_executes_analyze_step(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    incoming_dir = tmp_path / "incoming"
    incoming_dir.mkdir(parents=True)
    (incoming_dir / "3.mp4").write_bytes(b"data")

    with db.session.get_session() as s:
        v = Video(
            id=3,
            drive_file_id="drv_003",
            checksum="chk_003",
            source_type=SourceType.final,
            campaign="DEMO",
            file_name="product.mp4",
            status=VideoStatus.discovered,
        )
        s.add(v)

    fake_res = TranscriptResult(
        language="id",
        srt="1\n00:00:00,000 --> 00:00:01,000\nHalo\n\n",
        words=[{"word": "Halo", "start": 0.0, "end": 1.0}],
        duration_s=5.0,
    )
    monkeypatch.setattr("sebar.handlers.analyze.transcribe", lambda path, language: fake_res)
    monkeypatch.setattr(engine, "dispatch_next", lambda vid, status: True)

    status_out = engine.execute_step(3, "analyze")
    assert status_out == "done"

    with db.session.get_session() as s:
        updated_v = s.get(Video, 3)
        assert updated_v.status == VideoStatus.analyzed
