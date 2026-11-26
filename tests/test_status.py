import datetime as dt

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import app
from config.settings import settings
import db.session
from db.models import (
    Base,
    JobEvent,
    Platform,
    Post,
    PostStatus,
    QcStatus,
    Render,
    SourceType,
    Video,
    VideoStatus,
)
from db.session import get_session

TEST_TOKEN = "test-status-secret-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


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
    monkeypatch.setattr(settings, "status_token", TEST_TOKEN)
    return eng


@pytest.fixture()
def client(db_session):
    return TestClient(app)


def test_health_remains_public(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


@pytest.mark.parametrize(
    "path",
    [
        "/status/summary",
        "/status/videos",
        "/status/videos/1",
        "/status/posts?status=scheduled",
    ],
)
def test_status_auth_missing_header_forbidden(client, path):
    res = client.get(path)
    assert res.status_code == 403


@pytest.mark.parametrize(
    "path",
    [
        "/status/summary",
        "/status/videos",
        "/status/videos/1",
        "/status/posts?status=scheduled",
    ],
)
def test_status_auth_wrong_token_forbidden(client, path):
    res = client.get(path, headers={"Authorization": "Bearer wrong-token"})
    assert res.status_code == 403

    res_basic = client.get(path, headers={"Authorization": f"Basic {TEST_TOKEN}"})
    assert res_basic.status_code == 403


@pytest.mark.parametrize(
    "path",
    [
        "/status/summary",
        "/status/videos",
        "/status/videos/1",
        "/status/posts?status=scheduled",
    ],
)
def test_status_auth_empty_configured_token_forbidden(client, monkeypatch, path):
    monkeypatch.setattr(settings, "status_token", "")
    res = client.get(path, headers=AUTH_HEADERS)
    assert res.status_code == 403


def test_status_summary_empty_db(client):
    res = client.get("/status/summary", headers=AUTH_HEADERS)
    assert res.status_code == 200
    data = res.json()

    assert data["dry_run"] == settings.dry_run
    assert data["next_post_at"] is None

    for st in VideoStatus:
        assert st.value in data["videos"]
        assert data["videos"][st.value] == 0

    for pst in PostStatus:
        assert pst.value in data["posts"]
        assert data["posts"][pst.value] == 0


def test_status_summary_populated(client):
    now = dt.datetime(2026, 11, 1, 12, 0, 0, tzinfo=dt.timezone.utc)
    t1 = now + dt.timedelta(hours=2)
    t2 = now + dt.timedelta(hours=5)
    t_past = now - dt.timedelta(hours=1)

    with get_session() as s:
        v1 = Video(
            drive_file_id="d1",
            checksum="c1",
            source_type=SourceType.final,
            sku="SKU-1",
            file_name="SKU-1.mp4",
            status=VideoStatus.discovered,
        )
        v2 = Video(
            drive_file_id="d2",
            checksum="c2",
            source_type=SourceType.final,
            sku="SKU-2",
            file_name="SKU-2.mp4",
            status=VideoStatus.analyzed,
        )
        v3 = Video(
            drive_file_id="d3",
            checksum="c3",
            source_type=SourceType.final,
            sku="SKU-3",
            file_name="SKU-3.mp4",
            status=VideoStatus.completed,
        )
        s.add_all([v1, v2, v3])
        s.flush()

        r1 = Render(
            video_id=v1.id,
            platform=Platform.youtube,
            plan_version=1,
            file_path="/tmp/v1.mp4",
            duration_s=30.0,
            qc_status=QcStatus.passed,
        )
        s.add(r1)
        s.flush()

        p1 = Post(
            video_id=v1.id,
            render_id=r1.id,
            platform=Platform.youtube,
            status=PostStatus.scheduled,
            scheduled_at=t2,
        )
        p2 = Post(
            video_id=v2.id,
            render_id=r1.id,
            platform=Platform.instagram,
            status=PostStatus.scheduled,
            scheduled_at=t1,
        )
        p3 = Post(
            video_id=v3.id,
            render_id=r1.id,
            platform=Platform.youtube,
            status=PostStatus.published,
            scheduled_at=t_past,
            published_at=t_past,
        )
        p4 = Post(
            video_id=v3.id,
            render_id=r1.id,
            platform=Platform.instagram,
            status=PostStatus.failed,
            scheduled_at=t_past,
        )
        s.add_all([p1, p2, p3, p4])

    res = client.get("/status/summary", headers=AUTH_HEADERS)
    assert res.status_code == 200
    data = res.json()

    assert data["videos"][VideoStatus.discovered.value] == 1
    assert data["videos"][VideoStatus.analyzed.value] == 1
    assert data["videos"][VideoStatus.completed.value] == 1
    assert data["videos"][VideoStatus.planned.value] == 0

    assert data["posts"][PostStatus.scheduled.value] == 2
    assert data["posts"][PostStatus.published.value] == 1
    assert data["posts"][PostStatus.failed.value] == 1

    assert data["next_post_at"].startswith("2026-11-01T14:00:00")


def test_status_videos_ordering_and_last_error(client):
    base_time = dt.datetime(2026, 11, 1, 10, 0, 0, tzinfo=dt.timezone.utc)

    with get_session() as s:
        v1 = Video(
            drive_file_id="d1",
            checksum="c1",
            source_type=SourceType.final,
            sku="SKU-OLD",
            file_name="old.mp4",
            status=VideoStatus.analyzed,
            updated_at=base_time,
        )
        v2 = Video(
            drive_file_id="d2",
            checksum="c2",
            source_type=SourceType.final,
            sku="SKU-NEW",
            file_name="new.mp4",
            status=VideoStatus.failed,
            updated_at=base_time + dt.timedelta(hours=2),
        )
        v3 = Video(
            drive_file_id="d3",
            checksum="c3",
            source_type=SourceType.final,
            sku="SKU-MID",
            file_name="mid.mp4",
            status=VideoStatus.rendered,
            updated_at=base_time + dt.timedelta(hours=1),
        )
        s.add_all([v1, v2, v3])
        s.flush()

        long_msg = "Error: " + ("x" * 350)
        e1 = JobEvent(
            video_id=v2.id,
            step="whisper",
            status="failed",
            message="first failure",
        )
        e2 = JobEvent(
            video_id=v2.id,
            step="render",
            status="ok",
            message="rendered ok",
        )
        e3 = JobEvent(
            video_id=v2.id,
            step="publish",
            status="failed",
            message=long_msg,
        )
        e4 = JobEvent(
            video_id=v3.id,
            step="ingest",
            status="ok",
            message="ingest ok",
        )
        s.add_all([e1, e2, e3, e4])

    res = client.get("/status/videos", headers=AUTH_HEADERS)
    assert res.status_code == 200
    videos = res.json()

    assert len(videos) == 3
    assert videos[0]["sku"] == "SKU-NEW"
    assert videos[1]["sku"] == "SKU-MID"
    assert videos[2]["sku"] == "SKU-OLD"

    assert videos[0]["last_error"] == long_msg[:300]
    assert len(videos[0]["last_error"]) == 300

    assert videos[1]["last_error"] is None

    assert videos[2]["last_error"] is None


def test_status_videos_limit_cap_at_200(client):
    with get_session() as s:
        videos = [
            Video(
                drive_file_id=f"d_bulk_{i}",
                checksum=f"c_bulk_{i}",
                source_type=SourceType.final,
                sku=f"SKU-{i}",
                file_name=f"file_{i}.mp4",
                status=VideoStatus.discovered,
            )
            for i in range(215)
        ]
        s.add_all(videos)

    res = client.get("/status/videos?limit=250", headers=AUTH_HEADERS)
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 200

    res_low = client.get("/status/videos?limit=10", headers=AUTH_HEADERS)
    assert res_low.status_code == 200
    assert len(res_low.json()) == 10


def test_status_video_detail(client):
    with get_session() as s:
        v = Video(
            drive_file_id="drive_det_1",
            checksum="chk_det_1",
            source_type=SourceType.final,
            sku="SKU-DET",
            file_name="det.mp4",
            status=VideoStatus.awaiting_approval,
        )
        s.add(v)
        s.flush()

        events = [
            JobEvent(
                video_id=v.id,
                step=f"step_{i}",
                status="ok" if i % 2 == 0 else "failed",
                message=f"msg_{i}" * 10,
            )
            for i in range(55)
        ]
        s.add_all(events)

        r = Render(
            video_id=v.id,
            platform=Platform.youtube,
            plan_version=1,
            file_path="/secret/internal/path/det_yt.mp4",
            duration_s=45.2,
            qc_status=QcStatus.passed,
            qc_report={"loudness": -14.0},
        )
        s.add(r)
        s.flush()

        p = Post(
            video_id=v.id,
            render_id=r.id,
            platform=Platform.youtube,
            status=PostStatus.scheduled,
            scheduled_at=dt.datetime(2026, 11, 2, 10, 0, tzinfo=dt.timezone.utc),
            attempts=1,
            last_error="Transient error " * 30,
        )
        s.add(p)

    res_404 = client.get("/status/videos/999999", headers=AUTH_HEADERS)
    assert res_404.status_code == 404

    res = client.get(f"/status/videos/{v.id}", headers=AUTH_HEADERS)
    assert res.status_code == 200
    data = res.json()

    assert data["id"] == v.id
    assert data["sku"] == "SKU-DET"
    assert data["file_name"] == "det.mp4"
    assert data["status"] == VideoStatus.awaiting_approval.value

    assert len(data["job_events"]) == 50
    assert data["job_events"][0]["step"] == "step_54"

    assert len(data["renders"]) == 1
    render_item = data["renders"][0]
    assert "file_path" not in render_item
    assert render_item["platform"] == Platform.youtube.value
    assert render_item["plan_version"] == 1
    assert render_item["duration_s"] == 45.2
    assert render_item["qc_status"] == QcStatus.passed.value
    assert render_item["qc_report"] == {"loudness": -14.0}

    assert len(data["posts"]) == 1
    post_item = data["posts"][0]
    assert post_item["platform"] == Platform.youtube.value
    assert post_item["status"] == PostStatus.scheduled.value
    assert len(post_item["last_error"]) <= 300


def test_status_posts_filter_and_validation(client):
    t_base = dt.datetime(2026, 11, 1, 10, 0, 0, tzinfo=dt.timezone.utc)

    with get_session() as s:
        v1 = Video(
            drive_file_id="d_post1",
            checksum="c_post1",
            source_type=SourceType.final,
            sku="SKU-POST1",
            file_name="post1.mp4",
            status=VideoStatus.completed,
        )
        v2 = Video(
            drive_file_id="d_post2",
            checksum="c_post2",
            source_type=SourceType.final,
            sku="SKU-POST2",
            file_name="post2.mp4",
            status=VideoStatus.completed,
        )
        s.add_all([v1, v2])
        s.flush()

        r1 = Render(
            video_id=v1.id,
            platform=Platform.youtube,
            plan_version=1,
            file_path="/tmp/r1.mp4",
            qc_status=QcStatus.passed,
        )
        r2 = Render(
            video_id=v2.id,
            platform=Platform.youtube,
            plan_version=1,
            file_path="/tmp/r2.mp4",
            qc_status=QcStatus.passed,
        )
        s.add_all([r1, r2])
        s.flush()

        p_sched1 = Post(
            video_id=v1.id,
            render_id=r1.id,
            platform=Platform.youtube,
            status=PostStatus.scheduled,
            scheduled_at=t_base + dt.timedelta(hours=1),
        )
        p_sched2 = Post(
            video_id=v1.id,
            render_id=r1.id,
            platform=Platform.instagram,
            status=PostStatus.scheduled,
            scheduled_at=t_base + dt.timedelta(hours=2),
        )
        p_pub = Post(
            video_id=v1.id,
            render_id=r1.id,
            platform=Platform.shopee,
            status=PostStatus.published,
            scheduled_at=t_base,
            published_at=t_base,
        )
        p_fail = Post(
            video_id=v2.id,
            render_id=r2.id,
            platform=Platform.youtube,
            status=PostStatus.failed,
            scheduled_at=t_base - dt.timedelta(hours=1),
            last_error="Upload error",
        )
        s.add_all([p_sched1, p_sched2, p_pub, p_fail])

    res_sched = client.get("/status/posts?status=scheduled", headers=AUTH_HEADERS)
    assert res_sched.status_code == 200
    sched_data = res_sched.json()
    assert len(sched_data) == 2
    assert sched_data[0]["platform"] == Platform.instagram.value
    assert sched_data[1]["platform"] == Platform.youtube.value

    res_pub = client.get("/status/posts?status=published", headers=AUTH_HEADERS)
    assert res_pub.status_code == 200
    pub_data = res_pub.json()
    assert len(pub_data) == 1
    assert pub_data[0]["platform"] == Platform.shopee.value

    res_fail = client.get("/status/posts?status=failed", headers=AUTH_HEADERS)
    assert res_fail.status_code == 200
    fail_data = res_fail.json()
    assert len(fail_data) == 1
    assert fail_data[0]["last_error"] == "Upload error"

    res_inv = client.get("/status/posts?status=invalid_status", headers=AUTH_HEADERS)
    assert res_inv.status_code == 422

    res_missing = client.get("/status/posts", headers=AUTH_HEADERS)
    assert res_missing.status_code == 422
