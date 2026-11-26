import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import (
    Base, JobEvent, Platform, Post, Render, SourceType, Video, VideoStatus,
)
from db.states import TRANSITIONS, InvalidTransition, advance


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _video(session, n=1) -> Video:
    v = Video(
        drive_file_id=f"f{n}", checksum=f"c{n}", source_type=SourceType.final,
        file_name="GMS-ALYA-01.mp4", sku="GMS-ALYA",
    )
    session.add(v)
    session.flush()
    return v


def test_valid_transition_logs_event(session):
    v = _video(session)
    assert advance(session, v.id, VideoStatus.analyzed, step="analyze") is True
    assert v.status == VideoStatus.analyzed
    events = session.execute(select(JobEvent)).scalars().all()
    assert [(e.step, e.status) for e in events] == [("analyze", "analyzed")]


def test_repeat_is_noop(session):
    v = _video(session)
    advance(session, v.id, VideoStatus.analyzed, step="analyze")
    assert advance(session, v.id, VideoStatus.analyzed, step="analyze") is False
    assert len(session.execute(select(JobEvent)).scalars().all()) == 1


def test_invalid_transition_raises(session):
    v = _video(session)
    with pytest.raises(InvalidTransition):
        advance(session, v.id, VideoStatus.approved, step="approve")
    assert v.status == VideoStatus.discovered


def test_terminal_states_have_no_exits():
    assert not TRANSITIONS[VideoStatus.completed]
    assert not TRANSITIONS[VideoStatus.closed]


def test_every_status_has_a_transition_entry():
    assert set(TRANSITIONS) == set(VideoStatus)


def test_duplicate_post_per_video_platform_rejected(session):
    v = _video(session)
    r = Render(video_id=v.id, platform=Platform.youtube, plan_version=1, file_path="x.mp4")
    session.add(r)
    session.flush()
    session.add(Post(video_id=v.id, render_id=r.id, platform=Platform.youtube))
    session.flush()
    session.add(Post(video_id=v.id, render_id=r.id, platform=Platform.youtube))
    with pytest.raises(IntegrityError):
        session.flush()


def test_duplicate_checksum_rejected(session):
    _video(session, 1)
    dup = Video(drive_file_id="other", checksum="c1", source_type=SourceType.final, file_name="b.mp4")
    session.add(dup)
    with pytest.raises(IntegrityError):
        session.flush()
