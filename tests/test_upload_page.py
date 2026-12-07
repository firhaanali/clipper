import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from app import app
from config.settings import settings
from db.models import (
    Base,
    ClipView,
    EditPlan,
    Platform,
    Post,
    PostStatus,
    Render,
    SourceType,
    Video,
    VideoStatus,
)
from db.session import get_session
from sebar import report, upload_page
from sebar.specs import CampaignSpec

TOKEN = "test-upload-token"
PLAN = {
    "platforms": {
        "youtube": {
            "title": "Big Idea",
            "description": "Long description.",
            "hashtags": ["#a", "#b"],
        },
        "tiktok": {
            "caption": "Short caption.",
            "hashtags": ["#a", "#b", "#c", "#d", "#e", "#f"],
            "sound_hint": "calm",
        },
        "instagram": None,
    }
}


@pytest.fixture()
def client(monkeypatch, tmp_path):
    eng = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    monkeypatch.setattr(
        db.session,
        "SessionLocal",
        sessionmaker(bind=eng, autoflush=False, expire_on_commit=False),
    )
    monkeypatch.setattr(settings, "status_token", TOKEN)
    spec = CampaignSpec(
        name="Demo Podcast",
        cpm_usd=1.0,
        required_text="Full episode on Demo",
        platform_text={"tiktok": "@demo_tt", "instagram": "@demo.ig"},
        whop_url="https://example.com/campaign",
    )
    monkeypatch.setattr(upload_page, "load_campaigns", lambda: {"DEMO": spec})
    monkeypatch.setattr(report, "load_campaigns", lambda: {"DEMO": spec})
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00" * 2048)
    with get_session() as s:
        s.add(
            Video(
                drive_file_id="src",
                checksum="src",
                source_type=SourceType.final,
                file_name="a.mp4",
                campaign="DEMO",
                status=VideoStatus.segmented,
            )
        )
        s.flush()
        for n, score in ((2, 60.0), (3, 90.0)):
            s.add(
                Video(
                    drive_file_id=f"src#{n}",
                    checksum=f"c{n}",
                    source_type=SourceType.clip,
                    file_name="a.mp4",
                    campaign="DEMO",
                    parent_id=1,
                    clip_score=score,
                    status=VideoStatus.completed,
                )
            )
            s.flush()
            s.add(
                EditPlan(
                    video_id=n,
                    version=1,
                    plan_json=PLAN,
                    llm_provider="x",
                    llm_model="x",
                )
            )
            for platform in (Platform.tiktok, Platform.youtube):
                s.add(
                    Render(
                        video_id=n,
                        platform=platform,
                        plan_version=1,
                        file_path=str(video),
                        duration_s=37.4,
                    )
                )
        s.add(
            Video(
                drive_file_id="src#4",
                checksum="c4",
                source_type=SourceType.clip,
                file_name="a.mp4",
                campaign="DEMO",
                parent_id=1,
                status=VideoStatus.closed,
            )
        )
    return TestClient(app, base_url="https://testserver")


def login(client):
    assert client.post("/upload/login", json={"token": TOKEN}).status_code == 204


def test_requires_login(client, monkeypatch):
    monkeypatch.setattr(upload_page, "_login_failures", {})
    res = client.get("/upload", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/upload/login"
    assert client.post("/upload/login", json={"token": "wrong"}).status_code == 403
    assert client.get("/upload/video/1").status_code == 403
    assert (
        client.post(
            "/upload/api/post", json={"video_id": 2, "platform": "tiktok", "url": "x"}
        ).status_code
        == 403
    )


def test_queue_lists_approved_clips_best_first_with_captions(client):
    login(client)
    html = client.get("/upload?p=tiktok").text
    assert html.index("clip-3") < html.index("clip-2")
    assert "clip-4" not in html
    assert (
        "Short caption.\n\n#a #b #c #d #e #f\n\nFull episode on Demo @demo_tt" in html
    )
    assert "Saran gaya lagu: calm" in html

    youtube = upload_page.build_queue("youtube")[0]["caption"]
    assert youtube["title"] == "Big Idea" and youtube["text"].startswith(
        "Long description."
    )
    instagram = upload_page.build_queue("instagram")[0]["caption"]
    assert (
        instagram["text"]
        == "Short caption.\n\n#a #b #c #d #e\n\nFull episode on Demo @demo.ig"
    )


def test_video_download(client):
    login(client)
    res = client.get("/upload/video/1?download=1&p=instagram")
    assert res.status_code == 200 and len(res.content) == 2048
    assert 'filename="instagram-clip-2.mp4"' in res.headers["content-disposition"]
    assert (
        client.get("/upload/video/1", headers={"Range": "bytes=0-99"}).status_code
        == 206
    )


@pytest.mark.parametrize(
    "platform, raw, url, external_id",
    [
        (
            "youtube",
            "https://youtube.com/shorts/abcDEF123_-?feature=share",
            "https://youtube.com/shorts/abcDEF123_-",
            "abcDEF123_-",
        ),
        (
            "youtube",
            "youtu.be/abcDEF123_-",
            "https://youtube.com/shorts/abcDEF123_-",
            "abcDEF123_-",
        ),
        (
            "youtube",
            "https://www.youtube.com/watch?v=abcDEF123_-",
            "https://youtube.com/shorts/abcDEF123_-",
            "abcDEF123_-",
        ),
        (
            "tiktok",
            " https://www.tiktok.com/@demo/video/123?is_from_webapp=1 ",
            "https://www.tiktok.com/@demo/video/123",
            None,
        ),
        ("tiktok", "https://vt.tiktok.com/ZSabc/", "https://vt.tiktok.com/ZSabc", None),
        (
            "instagram",
            "https://www.instagram.com/reel/ABC_1/?igsh=xyz",
            "https://www.instagram.com/reel/ABC_1/",
            None,
        ),
    ],
)
def test_parse_post_url(platform, raw, url, external_id):
    assert upload_page.parse_post_url(platform, raw) == (url, external_id)


@pytest.mark.parametrize(
    "platform, raw",
    [
        ("youtube", "https://youtube.com/@demo"),
        ("tiktok", "https://example.com/video/1"),
        ("instagram", "https://www.instagram.com/demo/"),
    ],
)
def test_parse_post_url_rejects(platform, raw):
    with pytest.raises(ValueError):
        upload_page.parse_post_url(platform, raw)


def test_manual_post_flow(client):
    login(client)
    url = "https://www.tiktok.com/@demo/video/123"
    assert (
        client.post(
            "/upload/api/post",
            json={"video_id": 3, "platform": "tiktok", "url": "nope"},
        ).status_code
        == 400
    )
    assert client.post(
        "/upload/api/post", json={"video_id": 3, "platform": "tiktok", "url": url}
    ).json() == {"url": url}
    with get_session() as s:
        post = s.query(Post).one()
        assert (post.status, post.platform, post.url, post.render_id) == (
            PostStatus.published,
            Platform.tiktok,
            url,
            3,
        )

    clash = client.post(
        "/upload/api/post", json={"video_id": 2, "platform": "tiktok", "url": url}
    )
    assert clash.status_code == 400 and "klip 3" in clash.json()["detail"]
    assert (
        client.post(
            "/upload/api/post",
            json={"video_id": 4, "platform": "tiktok", "url": url + "9"},
        ).status_code
        == 400
    )

    assert (
        client.post(
            "/upload/api/views",
            json={"video_id": 3, "platform": "tiktok", "views": 1500},
        ).status_code
        == 200
    )
    with get_session() as s:
        assert s.get(ClipView, (3, Platform.tiktok)).views == 1500

    setor = client.get("/upload?p=setor").text
    assert (
        url in setor
        and "https://example.com/campaign" in setor
        and "Setor · 1" in setor
    )
    assert url in report.build_submit_list()
    assert (
        client.post(
            "/upload/api/submitted",
            json={"video_id": 3, "platform": "tiktok", "done": True},
        ).status_code
        == 200
    )
    assert "Setor · 0" in client.get("/upload?p=setor").text
    assert url not in report.build_submit_list()

    assert (
        client.post(
            "/upload/api/post/delete", json={"video_id": 3, "platform": "tiktok"}
        ).status_code
        == 200
    )
    with get_session() as s:
        assert s.query(Post).count() == 0


def test_automatic_posts_are_left_alone(client):
    login(client)
    with get_session() as s:
        s.add(
            Post(
                video_id=2,
                render_id=2,
                platform=Platform.youtube,
                external_id="abcDEF123_-",
                status=PostStatus.published,
                published_at=dt.datetime.now(dt.timezone.utc),
            )
        )
    body = {"video_id": 2, "platform": "youtube", "url": "https://youtu.be/zzzDEF123_-"}
    assert client.post("/upload/api/post", json=body).status_code == 400
    assert client.post("/upload/api/post/delete", json=body).status_code == 400
    assert (
        "https://youtube.com/shorts/abcDEF123_-" in client.get("/upload?p=setor").text
    )
    assert (
        client.post(
            "/upload/api/post", json={**body, "platform": "facebook"}
        ).status_code
        == 400
    )


def test_login_is_throttled(client, monkeypatch):
    monkeypatch.setattr(upload_page, "_login_failures", {})
    for _ in range(upload_page.LOGIN_MAX_FAILURES):
        assert client.post("/upload/login", json={"token": "wrong"}).status_code == 403
    assert client.post("/upload/login", json={"token": TOKEN}).status_code == 429

    monkeypatch.setattr(upload_page, "_login_failures", {"old": [-10_000.0]})
    login(client)
    assert upload_page._login_failures == {}
