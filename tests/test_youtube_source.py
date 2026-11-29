from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import Base, SourceType, Video, VideoStatus
from sebar.ingest import scan, youtube
from sebar.ingest.youtube import ChannelVideo, channel_url, file_name
from sebar.specs import CampaignSpec

CAMPAIGN = CampaignSpec(name="Pod", youtube_channels=["@podcastdemo"], channel_recent=3)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    monkeypatch.setattr(db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False))
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(scan, "load_campaigns", lambda: {"POD": CAMPAIGN})
    dispatched: list[int] = []
    monkeypatch.setattr(scan, "dispatch_next", lambda vid, status: dispatched.append(vid))
    downloads: list[str] = []

    def fake_download(video_id, dest):
        downloads.append(video_id)
        dest.write_bytes(b"video")
        return dest

    monkeypatch.setattr(youtube, "download", fake_download)
    return tmp_path, dispatched, downloads


def test_channel_url_forms():
    assert channel_url("@demo") == "https://www.youtube.com/@demo/videos"
    assert channel_url("UCabc123") == "https://www.youtube.com/channel/UCabc123/videos"
    assert channel_url("https://www.youtube.com/@demo/shorts/") == "https://www.youtube.com/@demo/videos"
    with pytest.raises(ValueError):
        channel_url("demo")


def test_file_name_is_safe():
    assert file_name("Podcast #12: Rahasia/Sukses?") == "Podcast 12 RahasiaSukses.mp4"
    assert file_name("???") == "youtube.mp4"


def test_new_long_videos_are_ingested_once(env, monkeypatch):
    tmp_path, dispatched, downloads = env
    monkeypatch.setattr(
        youtube,
        "latest_videos",
        lambda channel, limit: [
            ChannelVideo("aaa", "Episode 1", 3600.0),
            ChannelVideo("bbb", "Teaser", 45.0),
            ChannelVideo("ccc", "Episode 2", None),
        ],
    )

    assert scan.scan_folder() == 2
    assert scan.scan_folder() == 0
    assert downloads == ["aaa", "ccc"]

    with db.session.get_session() as s:
        videos = s.scalars(select(Video).order_by(Video.id)).all()
    assert [v.drive_file_id for v in videos] == ["yt:aaa", "yt:ccc"]
    assert all(v.campaign == "POD" and v.status == VideoStatus.discovered for v in videos)
    assert dispatched == [v.id for v in videos]
    assert (tmp_path / "incoming" / f"{videos[0].id}.mp4").is_file()


def test_failed_download_leaves_no_row_and_raises(env, monkeypatch):
    tmp_path, dispatched, _ = env
    monkeypatch.setattr(youtube, "latest_videos", lambda channel, limit: [ChannelVideo("aaa", "Episode 1", 3600.0)])

    def broken(video_id, dest):
        dest.with_suffix(".part").write_bytes(b"partial")
        raise RuntimeError("network down")

    monkeypatch.setattr(youtube, "download", broken)

    with pytest.raises(RuntimeError, match="network down"):
        scan.scan_folder()
    with db.session.get_session() as s:
        assert s.scalar(select(Video.id)) is None
    assert not list((tmp_path / "incoming").iterdir())
    assert dispatched == []


def test_channel_failure_does_not_block_drive_scan(env, monkeypatch):
    calls = []
    monkeypatch.setattr(
        scan,
        "load_campaigns",
        lambda: {"POD": CAMPAIGN.model_copy(update={"drive_folder_id": "folder1"})},
    )

    def down(channel, limit):
        raise RuntimeError("youtube unreachable")

    monkeypatch.setattr(youtube, "latest_videos", down)
    monkeypatch.setattr(scan, "_scan", lambda folder, campaign: calls.append(folder) or 1)

    with pytest.raises(RuntimeError, match="youtube unreachable"):
        scan.scan_folder()
    assert calls == ["folder1"]


def test_archive_skips_youtube_sources(env, monkeypatch):
    from sebar.ingest import archive

    monkeypatch.setattr(settings, "drive_done_folder_id", "done")
    moved = []
    monkeypatch.setattr(archive.drive, "move_file", lambda fid, folder: moved.append(fid))
    with db.session.get_session() as s:
        for key in ("yt:aaa", "drive123"):
            s.add(Video(drive_file_id=key, checksum=key, source_type=SourceType.final, campaign="POD",
                        file_name="x.mp4", status=VideoStatus.segmented))
    assert archive.archive_finished() == 1
    assert moved == ["drive123"]
