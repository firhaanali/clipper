import shutil
import subprocess

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import (
    Base,
    EditPlan,
    JobEvent,
    Platform,
    QcStatus,
    Render,
    SourceType,
    Transcript,
    Video,
    VideoStatus,
)
from db.session import get_session
from sebar.approval.notify import format_clip_caption
from sebar.handlers import render as render_module
from sebar.handlers.segment import build_clip_plan
from sebar.publish import shopee_pack
from sebar.render.graph import build_command, build_filter_graph
from sebar.render.reframe import face_center_x
from sebar.segment.select import Candidate
from sebar.specs import CampaignSpec, load_brand, load_platforms
from tests.test_overlays import find_system_font

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg missing"
)

CAND = Candidate(
    start=6.0,
    end=12.0,
    score=88,
    reason="hook kuat",
    hook="Ini rahasianya",
    title="Rahasia bangun pagi",
    caption="Coba cara ini besok pagi",
    hashtags=["#tips", "#pagi"],
)
SRT = "1\n00:00:06,500 --> 00:00:07,500\nini rahasianya\n\n2\n00:00:08,000 --> 00:00:09,000\nbangun pagi\n\n"
PLAN = build_clip_plan(CAND, hook_window_s=3.0)


def test_graph_without_lut_and_with_face_crop():
    spec, brand = load_platforms()[Platform.tiktok], load_brand()
    g = build_filter_graph(
        trim=(0, 6),
        spec=spec,
        look=PLAN.look,
        audio=PLAN.audio,
        brand=brand,
        lut_path=None,
        has_bgm=False,
        crop_x=0.3,
    )
    assert "lut3d" not in g and "blend" not in g
    assert "'max(0,min(iw-ow,0.3*iw-ow/2))'" in g
    center = build_filter_graph(
        trim=(0, 6),
        spec=spec,
        look=PLAN.look,
        audio=PLAN.audio,
        brand=brand,
        lut_path=None,
        has_bgm=False,
    )
    assert "iw-ow" not in center


def test_command_seeks_before_input():
    cmd = build_command(
        src="in.mp4", out="out.mp4", graph="g", bgm=None, seek=1800.5, duration=30
    )
    assert cmd[cmd.index("-ss") + 1] == "1800.500" and cmd.index("-ss") < cmd.index(
        "-i"
    )
    assert "-ss" not in build_command(src="in.mp4", out="out.mp4", graph="g", bgm=None)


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
    monkeypatch.setattr(settings, "media_dir", str(tmp_path / "media"))
    monkeypatch.setattr(settings, "telegram_approver_chat_ids", "123")
    brand = load_brand().model_copy(update={"font": str(find_system_font())})
    monkeypatch.setattr(render_module, "load_brand", lambda: brand)
    with get_session() as s:
        s.add(
            Video(
                drive_file_id="d1",
                checksum="c1",
                source_type=SourceType.final,
                campaign="DEMO",
                file_name="podcast.mp4",
                status=VideoStatus.segmented,
            )
        )
        s.add(
            Video(
                drive_file_id="d1#1",
                checksum="c1#1",
                source_type=SourceType.clip,
                campaign="DEMO",
                file_name="podcast.mp4",
                parent_id=1,
                clip_start=6.0,
                clip_end=12.0,
                clip_score=88,
                clip_reason="hook kuat",
                status=VideoStatus.planned,
            )
        )
        s.flush()
        s.add(
            Transcript(
                video_id=2,
                language="id",
                srt=SRT,
                words_json={"duration_s": 20.0, "words": []},
            )
        )
        s.add(
            EditPlan(
                video_id=2,
                version=1,
                plan_json=PLAN.model_dump(mode="json"),
                llm_provider="x",
                llm_model="y",
            )
        )
    return tmp_path


@needs_ffmpeg
@pytest.mark.slow
def test_clip_renders_once_from_parent_source(env, monkeypatch):
    incoming = env / "media" / "incoming"
    incoming.mkdir(parents=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=960x540:rate=30:duration=20",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=20",
            "-shortest",
            str(incoming / "1.mp4"),
        ],
        check=True,
    )
    calls = []
    real = render_module.render_graph
    monkeypatch.setattr(
        render_module, "render_graph", lambda **kw: calls.append(kw) or real(**kw)
    )

    assert render_module.render(2) is None
    assert (
        len(calls) == 1 and calls[0]["lut"] is None and calls[0]["trim"] == (6.0, 12.0)
    )
    assert (
        calls[0]["src"].name == "1.mp4" and calls[0]["crop_x"] is None
    )
    with get_session() as s:
        rows = {r.platform: r for r in s.scalars(select(Render))}
    assert set(rows) == {Platform.youtube, Platform.tiktok}
    assert all(r.duration_s == pytest.approx(6.0, abs=0.3) for r in rows.values())
    assert (
        env / "media" / "work" / "2" / "tiktok" / "tiktok_sub_0.png"
    ).is_file()


@needs_ffmpeg
def test_face_center_is_none_without_faces(tmp_path):
    src = tmp_path / "plain.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:size=640x360:rate=10:duration=3",
            str(src),
        ],
        check=True,
    )
    assert face_center_x(src, 0.0, 3.0) is None


def test_clip_caption_shows_score_reason_and_text():
    video = Video(
        id=2,
        campaign="DEMO",
        parent_id=1,
        clip_start=6.0,
        clip_end=12.0,
        clip_score=88,
        clip_reason="hook kuat",
    )
    text = format_clip_caption(video, PLAN.model_dump(mode="json"), 6.0)
    for part in (
        "Kampanye: DEMO",
        "Skor: 88/100",
        "Alasan: hook kuat",
        "Judul: Rahasia bangun pagi",
        "Caption: Coba cara ini besok pagi",
        "#tips #pagi",
    ):
        assert part in text


def test_packs_add_campaign_text_and_complete_the_clip(env, monkeypatch):
    sent = []
    monkeypatch.setattr(shopee_pack, "send_video", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(shopee_pack, "send_message", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(
        shopee_pack,
        "load_campaigns",
        lambda: {
            "DEMO": CampaignSpec(name="Demo", required_text="#democampaign @creator")
        },
    )
    out = env / "r.mp4"
    out.write_bytes(b"video")
    with get_session() as s:
        s.get(Video, 2).status = VideoStatus.approved
        for platform in (Platform.youtube, Platform.tiktok):
            s.add(
                Render(
                    video_id=2,
                    platform=platform,
                    plan_version=1,
                    file_path=str(out),
                    duration_s=6.0,
                    qc_status=QcStatus.passed,
                )
            )

    assert shopee_pack.export_shopee_packs() == 2
    assert shopee_pack.export_shopee_packs() == 0
    yt = (env / "media" / "youtube_ready" / "DEMO-clip-2" / "v1.txt").read_text()
    tt = (env / "media" / "tiktok_ready" / "DEMO-clip-2" / "v1.txt").read_text()
    assert (
        yt.startswith("Judul: Rahasia bangun pagi") and "Coba cara ini besok pagi" in yt
    )
    assert tt.startswith("Coba cara ini besok pagi")
    assert yt.rstrip().endswith("#democampaign @creator") and tt.rstrip().endswith(
        "#democampaign @creator"
    )
    with get_session() as s:
        assert s.get(Video, 2).status == VideoStatus.completed
        assert s.scalar(
            select(JobEvent.id).where(
                JobEvent.step == "pack", JobEvent.status == "completed"
            )
        )
    assert len(sent) == 2


def test_youtube_pack_skipped_when_api_upload_is_on(env, monkeypatch):
    monkeypatch.setattr(settings, "youtube_api_upload", True)
    monkeypatch.setattr(shopee_pack, "send_video", lambda *a, **k: None)
    out = env / "r.mp4"
    out.write_bytes(b"video")
    with get_session() as s:
        s.get(Video, 2).status = VideoStatus.approved
        for platform in (Platform.youtube, Platform.tiktok):
            s.add(
                Render(
                    video_id=2,
                    platform=platform,
                    plan_version=1,
                    file_path=str(out),
                    duration_s=6.0,
                )
            )
    assert shopee_pack.export_shopee_packs() == 1
    assert not (env / "media" / "youtube_ready").exists()


def test_speaker_is_the_face_whose_mouth_moves():
    from sebar.render.reframe import FaceTrack, pick_speaker, track_faces

    tracks: list[FaceTrack] = []
    for _ in range(10):
        track_faces(tracks, 0.17, 2.0)
        track_faces(tracks, 0.55, 20.0)
        track_faces(tracks, 0.90, 1.0)
    track_faces(tracks, 0.30, 50.0)
    assert pick_speaker(tracks, 16) == 0.55
    assert pick_speaker([], 16) is None


def test_crop_stays_inside_the_speakers_panel():
    import numpy as np

    from sebar.render.reframe import find_seams, fit_in_panel

    profile = np.full(640, 3.0)
    profile[::7] += 0.5
    profile[[219, 433]] = 60.0
    seams = find_seams(profile)
    assert [round(s, 2) for s in seams] == [0.34, 0.68]
    assert fit_in_panel(0.62, seams, 0.24) == round(seams[1] - 0.012 - 0.12, 4)
    assert fit_in_panel(0.55, [], 0.24) == 0.55
    assert fit_in_panel(0.5, [0.45, 0.55], 0.24) == 0.5
