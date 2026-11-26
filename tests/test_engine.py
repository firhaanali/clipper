import datetime as dt

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from db.models import Base, JobEvent, SourceType, Video, VideoStatus
from sebar import engine

S = VideoStatus


@pytest.fixture()
def env(monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    monkeypatch.setattr(db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False))
    monkeypatch.setattr(engine, "STEPS", {})
    monkeypatch.setattr(engine, "_BY_STATUS", {})
    queued = []
    monkeypatch.setattr(engine, "dispatch_next", lambda vid, st: queued.append((vid, st)) or True)
    return queued


def _video(status=S.discovered) -> int:
    with db.session.get_session() as s:
        v = Video(drive_file_id="f1", checksum="c1", source_type=SourceType.final,
                  file_name="a.mp4", status=status)
        s.add(v)
        s.flush()
        return v.id


def _status(vid) -> VideoStatus:
    with db.session.get_session() as s:
        return s.get(Video, vid).status


def test_step_advances_and_dispatches_next(env):
    calls = []
    engine.register_step("analyze", requires=S.discovered, produces=S.analyzed)(calls.append)
    vid = _video()
    assert engine.execute_step(vid, "analyze") == "done"
    assert calls == [vid]
    assert _status(vid) == S.analyzed
    assert env == [(vid, S.analyzed)]


def test_rerun_after_completion_is_skipped(env):
    calls = []
    engine.register_step("analyze", requires=S.discovered, produces=S.analyzed)(calls.append)
    vid = _video()
    engine.execute_step(vid, "analyze")
    assert engine.execute_step(vid, "analyze") == "skipped"
    assert calls == [vid]
    assert len(env) == 1


def test_handler_can_choose_branch_outcome(env):
    engine.register_step("qc", requires=S.rendered, produces=S.awaiting_approval)(
        lambda vid: S.qc_failed
    )
    vid = _video(S.rendered)
    engine.execute_step(vid, "qc")
    assert _status(vid) == S.qc_failed


def test_handler_failure_leaves_status_unchanged(env):
    def boom(vid):
        raise RuntimeError("ffmpeg crashed")

    engine.register_step("render", requires=S.planned, produces=S.rendered)(boom)
    vid = _video(S.planned)
    with pytest.raises(RuntimeError):
        engine.execute_step(vid, "render")
    assert _status(vid) == S.planned
    assert env == []


def test_max_runs_fails_video_instead_of_looping(env):
    engine.register_step("rerender", requires=S.qc_failed, produces=S.rendered, max_runs=1)(
        lambda vid: None
    )
    vid = _video(S.qc_failed)
    engine.execute_step(vid, "rerender")
    assert _status(vid) == S.rendered
    with db.session.get_session() as s:
        s.get(Video, vid).status = S.qc_failed
    engine.execute_step(vid, "rerender")
    assert _status(vid) == S.failed


def test_fail_step_records_error_and_tolerates_terminal(env):
    vid = _video(S.planned)
    engine.fail_step(vid, "render", ValueError("bad plan"))
    assert _status(vid) == S.failed
    with db.session.get_session() as s:
        ev = s.execute(select(JobEvent).where(JobEvent.video_id == vid)).scalar_one()
    assert ev.status == "failed" and "bad plan" in ev.message

    engine.fail_step(vid, "render", ValueError("again"))
    with db.session.get_session() as s:
        assert len(s.execute(select(JobEvent).where(JobEvent.video_id == vid)).scalars().all()) == 1


def test_fail_step_on_terminal_video_logs_error_only(env):
    vid = _video(S.completed)
    engine.fail_step(vid, "render", ValueError("late"))
    assert _status(vid) == S.completed
    with db.session.get_session() as s:
        ev = s.execute(select(JobEvent).where(JobEvent.video_id == vid)).scalar_one()
    assert ev.status == "error"


def test_sweep_redispatches_only_stale_actionable_videos(env):
    engine.register_step("analyze", requires=S.discovered, produces=S.analyzed)(lambda v: None)
    stale = _video()
    with db.session.get_session() as s:
        s.get(Video, stale).updated_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
        s.add(Video(drive_file_id="f2", checksum="c2", source_type=SourceType.final, file_name="b.mp4"))
        s.add(Video(drive_file_id="f3", checksum="c3", source_type=SourceType.final, file_name="c.mp4",
                    status=S.awaiting_approval,
                    updated_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)))
    assert engine.sweep_stuck() == 1
    assert env == [(stale, S.discovered)]


def test_duplicate_registration_rejected(env):
    engine.register_step("a", requires=S.discovered, produces=S.analyzed)(lambda v: None)
    with pytest.raises(ValueError):
        engine.register_step("b", requires=S.discovered, produces=S.analyzed)(lambda v: None)


def test_pipeline_steps_use_the_heavy_queue_and_periodic_tasks_the_light_one():
    from sebar.celery_app import celery_app

    assert celery_app.conf.task_routes["sebar.run_step"] == {"queue": "heavy"}
    assert celery_app.conf.task_default_queue == "light"


def test_sweep_waits_for_each_step_time_limit(env):
    engine.register_step("analyze", requires=S.discovered, produces=S.analyzed, time_limit_s=3 * 3600)(lambda v: None)
    engine.register_step("render", requires=S.planned, produces=S.rendered)(lambda v: None)
    long_running = _video()
    with db.session.get_session() as s:
        s.get(Video, long_running).updated_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
        s.add(Video(drive_file_id="f2", checksum="c2", source_type=SourceType.final, file_name="b.mp4",
                    status=S.planned, updated_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)))
    assert engine.sweep_stuck() == 1
    assert [st for _, st in env] == [S.planned]


def test_time_limit_must_fit_the_broker_visibility_window():
    with pytest.raises(ValueError):
        engine.register_step("x", requires=S.discovered, produces=S.analyzed, time_limit_s=engine.MAX_TIME_LIMIT_S + 1)


def test_dispatch_passes_step_time_limit(monkeypatch):
    from sebar import celery_app
    from sebar.handlers import analyze  # noqa: F401

    calls = []
    monkeypatch.setattr(celery_app.run_step, "apply_async", lambda args, **kw: calls.append((args, kw)))
    assert engine.dispatch_next(7, S.discovered) is True
    assert calls == [((7, "analyze"), {"time_limit": 3 * 3600, "soft_time_limit": 3 * 3600 - 300})]
    assert celery_app.celery_app.conf.broker_transport_options["visibility_timeout"] > engine.MAX_TIME_LIMIT_S
