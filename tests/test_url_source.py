from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import Base, Platform, SourceType, Video, VideoStatus
from sebar.ingest import archive, scan, url_source
from sebar.publish import runner
from sebar.specs import CampaignSpec

URL_A = (
    "https://www.dropbox.com/scl/fo/abc/AAA/Guest%20One%20Episode.mp4?rlkey=demo&dl=0"
)
URL_B = (
    "https://www.dropbox.com/scl/fo/abc/BBB/Guest%20Two%20Episode.mp4?rlkey=demo&dl=0"
)
CAMPAIGN = CampaignSpec(
    name="Pod",
    source_urls=[URL_A, URL_B],
    required_text="Full episode on our channel",
    platform_text={"youtube": "@pod-yt", "instagram": "@pod.ig", "tiktok": "@pod_tt"},
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    eng = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    monkeypatch.setattr(
        db.session,
        "SessionLocal",
        sessionmaker(bind=eng, autoflush=False, expire_on_commit=False),
    )
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(scan, "load_campaigns", lambda: {"POD": CAMPAIGN})
    dispatched: list[int] = []
    monkeypatch.setattr(
        scan, "dispatch_next", lambda vid, status: dispatched.append(vid)
    )
    downloads: list[str] = []

    def fake_download(url, dest):
        downloads.append(url)
        dest.write_bytes(b"video")
        return dest

    monkeypatch.setattr(url_source, "download", fake_download)
    return tmp_path, dispatched, downloads


def test_dropbox_links_become_direct_downloads():
    direct = url_source.direct_url(URL_A)
    assert "dl=1" in direct and "dl=0" not in direct and "rlkey=demo" in direct
    assert (
        url_source.direct_url("https://example.com/a.mp4?x=1")
        == "https://example.com/a.mp4?x=1"
    )
    assert url_source.file_name(URL_A) == "Guest One Episode.mp4"
    assert url_source.file_name("https://example.com/download") == "video.mp4"
    assert url_source.source_key(URL_A) != url_source.source_key(URL_B)
    assert len(url_source.source_key(URL_A)) <= 64


def test_source_urls_are_ingested_once(env):
    tmp_path, dispatched, downloads = env
    assert scan.scan_folder() == 2
    assert scan.scan_folder() == 0
    assert downloads == [URL_A, URL_B]
    with db.session.get_session() as s:
        videos = s.scalars(select(Video).order_by(Video.id)).all()
    assert [v.file_name for v in videos] == [
        "Guest One Episode.mp4",
        "Guest Two Episode.mp4",
    ]
    assert all(
        v.campaign == "POD" and v.status == VideoStatus.discovered for v in videos
    )
    assert dispatched == [v.id for v in videos]
    assert (tmp_path / "incoming" / f"{videos[0].id}.mp4").is_file()


def test_one_failed_link_does_not_block_the_others(env, monkeypatch):
    tmp_path, dispatched, downloads = env

    def flaky(url, dest):
        if url == URL_A:
            dest.write_bytes(b"partial")
            raise RuntimeError("link expired")
        dest.write_bytes(b"video")
        return dest

    monkeypatch.setattr(url_source, "download", flaky)
    with pytest.raises(RuntimeError, match="link expired"):
        scan.scan_folder()
    with db.session.get_session() as s:
        names = s.scalars(select(Video.file_name)).all()
    assert names == ["Guest Two Episode.mp4"]
    assert len(list((tmp_path / "incoming").iterdir())) == 1
    assert len(dispatched) == 1


def test_archive_skips_url_sources(env, monkeypatch):
    with db.session.get_session() as s:
        s.add(
            Video(
                drive_file_id=url_source.source_key(URL_A),
                checksum=url_source.source_key(URL_A),
                source_type=SourceType.final,
                campaign="POD",
                file_name="a.mp4",
                status=VideoStatus.completed,
            )
        )
    monkeypatch.setattr(settings, "drive_done_folder_id", "done")
    moved = []
    monkeypatch.setattr(
        archive.drive, "move_file", lambda fid, folder: moved.append(fid)
    )
    archive.archive_finished()
    assert moved == []


def test_required_text_per_platform(monkeypatch):
    assert CAMPAIGN.required_for("youtube") == "Full episode on our channel @pod-yt"
    assert CAMPAIGN.required_for("tiktok") == "Full episode on our channel @pod_tt"
    assert (
        CampaignSpec(name="x", platform_text={"instagram": "@a"}).required_for(
            "youtube"
        )
        == ""
    )
    with pytest.raises(ValidationError, match="unknown platforms"):
        CampaignSpec(name="x", platform_text={"twitter": "@a"})

    monkeypatch.setattr(runner, "load_campaigns", lambda: {"POD": CAMPAIGN})
    plan = {"caption": "One lesson on pricing.", "hashtags": []}
    out = runner._with_required_text(Platform.instagram, plan, "POD")
    assert (
        out["caption"]
        == "One lesson on pricing.\n\nFull episode on our channel @pod.ig"
    )


def test_scan_task_skips_while_another_scan_runs(monkeypatch):
    import redis

    from sebar import celery_app

    held = {"taken": False}

    class Lock:
        def acquire(self, blocking):
            if held["taken"]:
                return False
            held["taken"] = True
            return True

        def release(self):
            held["taken"] = False

    monkeypatch.setattr(redis.Redis, "from_url", lambda url: type("R", (), {"lock": lambda self, name, timeout: Lock()})())
    monkeypatch.setattr(scan, "scan_folder", lambda: 3)
    assert celery_app.scan_drive() == 3
    held["taken"] = True
    assert celery_app.scan_drive() == 0
