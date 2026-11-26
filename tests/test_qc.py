import copy
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config.settings import settings
import db.session
from db.models import (
    Base,
    EditPlan,
    Platform,
    Product,
    QcStatus,
    Render,
    SourceType,
    Transcript,
    Video,
    VideoStatus,
)
from db.session import get_session
import sebar.handlers  # noqa: F401
from sebar.handlers import render as render_handler_module
from sebar.qc.checks import (
    LOUDNESS_TOLERANCE_LU,
    check_render,
    integrated_loudness,
    probe,
)
from sebar.specs import load_brand, load_platforms
from tests.test_planner import VALID

qc_module = sys.modules["sebar.handlers.qc"]

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg missing"
)

SPEC_YT = load_platforms()[Platform.youtube]
BRAND = load_brand()


def make_test_video(
    path: Path,
    *,
    width: int = 1080,
    height: int = 1920,
    duration: float = 3.0,
    has_audio: bool = True,
    target_lufs: float = -14.0,
) -> Path:
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=size={width}x{height}:rate=30:duration={duration}",
    ]
    if has_audio:
        cmd += [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration}",
            "-af",
            f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11",
            "-shortest",
        ]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", str(path)]
    subprocess.run(cmd, check=True)
    return path


def test_probe_and_integrated_loudness(tmp_path):
    vid = tmp_path / "sample.mp4"
    make_test_video(vid, width=1080, height=1920, duration=3.0, target_lufs=-14.0)

    info = probe(vid)
    assert "streams" in info and "format" in info
    video_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (video_stream["width"], video_stream["height"]) == (1080, 1920)

    loudness = integrated_loudness(vid)
    assert abs(loudness - (-14.0)) <= LOUDNESS_TOLERANCE_LU


def test_integrated_loudness_missing_audio_raises(tmp_path):
    vid = tmp_path / "no_audio.mp4"
    make_test_video(vid, has_audio=False)
    with pytest.raises(RuntimeError, match="Could not parse integrated loudness"):
        integrated_loudness(vid)


def test_good_file_passes_all_checks(tmp_path):
    vid = tmp_path / "good.mp4"
    make_test_video(vid, width=1080, height=1920, duration=3.0, target_lufs=-14.0)
    measured_lufs = integrated_loudness(vid)

    brand = BRAND.model_copy(update={"loudness_lufs": round(measured_lufs, 1)})
    spec = SPEC_YT.model_copy(update={"min_duration_s": 2, "max_duration_s": 10})

    sub_png = tmp_path / "sub_0.png"
    sub_png.write_bytes(b"dummy png content")

    problems = check_render(
        vid,
        spec=spec,
        brand=brand,
        expected_len_s=3.0,
        has_speech=True,
        sub_png=sub_png,
    )
    assert problems == []


def test_individual_qc_failures(tmp_path):
    brand = BRAND.model_copy(update={"loudness_lufs": -14.0})
    spec = SPEC_YT.model_copy(update={"min_duration_s": 2, "max_duration_s": 10})

    sub_png = tmp_path / "sub.png"
    sub_png.write_bytes(b"dummy")

    assert "file not found" in check_render(
        tmp_path / "nonexistent.mp4",
        spec=spec,
        brand=brand,
        expected_len_s=3.0,
        has_speech=False,
        sub_png=None,
    )[0]

    empty_file = tmp_path / "empty.mp4"
    empty_file.write_bytes(b"")
    assert "file is empty" in check_render(
        empty_file,
        spec=spec,
        brand=brand,
        expected_len_s=3.0,
        has_speech=False,
        sub_png=None,
    )[0]

    bad_res = tmp_path / "bad_res.mp4"
    make_test_video(bad_res, width=720, height=1280, duration=3.0)
    probs_res = check_render(
        bad_res,
        spec=spec,
        brand=brand,
        expected_len_s=3.0,
        has_speech=False,
        sub_png=None,
    )
    assert any("resolution 720x1280 != expected 1080x1920" in p for p in probs_res)

    no_audio = tmp_path / "no_audio.mp4"
    make_test_video(no_audio, has_audio=False)
    probs_audio = check_render(
        no_audio,
        spec=spec,
        brand=brand,
        expected_len_s=3.0,
        has_speech=False,
        sub_png=None,
    )
    assert any("no audio stream found" in p for p in probs_audio)

    short_vid = tmp_path / "short.mp4"
    make_test_video(short_vid, duration=1.0)
    probs_short = check_render(
        short_vid,
        spec=spec.model_copy(update={"min_duration_s": 5}),
        brand=brand,
        expected_len_s=1.0,
        has_speech=False,
        sub_png=None,
    )
    assert any("outside spec range" in p for p in probs_short)

    long_vid = tmp_path / "long.mp4"
    make_test_video(long_vid, duration=4.0)
    probs_long = check_render(
        long_vid,
        spec=spec.model_copy(update={"max_duration_s": 2}),
        brand=brand,
        expected_len_s=4.0,
        has_speech=False,
        sub_png=None,
    )
    assert any("outside spec range" in p for p in probs_long)

    probs_len = check_render(
        long_vid,
        spec=spec.model_copy(update={"max_duration_s": 10}),
        brand=brand,
        expected_len_s=2.0,
        has_speech=False,
        sub_png=None,
    )
    assert any("differs from expected 2.00s by >0.6s" in p for p in probs_len)

    bad_loudness = tmp_path / "bad_loudness.mp4"
    make_test_video(bad_loudness, duration=3.0, target_lufs=-25.0)
    probs_loud = check_render(
        bad_loudness,
        spec=spec,
        brand=brand,
        expected_len_s=3.0,
        has_speech=False,
        sub_png=None,
    )
    assert any("integrated loudness" in p for p in probs_loud)

    good_vid = tmp_path / "for_sub_check.mp4"
    make_test_video(good_vid, duration=3.0, target_lufs=-14.0)
    probs_sub = check_render(
        good_vid,
        spec=spec,
        brand=brand,
        expected_len_s=3.0,
        has_speech=True,
        sub_png=tmp_path / "missing_sub.png",
    )
    assert any("subtitle overlay PNG missing" in p for p in probs_sub)


@pytest.fixture()
def seeded_db(tmp_path, monkeypatch):
    eng = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    monkeypatch.setattr(
        db.session, "SessionLocal", sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    )
    monkeypatch.setattr(settings, "media_dir", str(tmp_path / "media"))

    plan = copy.deepcopy(VALID)
    plan["platforms"]["youtube"]["trim"] = [0.0, 3.0]
    plan["platforms"]["instagram"]["trim"] = [0.0, 3.0]

    with get_session() as s:
        s.add(Product(sku="DEMO-001", name="Demo Gamis", price=189000))
        s.add(
            Video(
                drive_file_id="d1",
                checksum="c1",
                source_type=SourceType.final,
                sku="DEMO-001",
                file_name="DEMO-001.mp4",
                status=VideoStatus.rendered,
            )
        )
        s.flush()
        s.add(
            Transcript(
                video_id=1,
                language="id",
                srt="1\n00:00:00,500 --> 00:00:02,000\nhalo\n",
                words_json={"duration_s": 3.0, "words": []},
            )
        )
        s.add(
            EditPlan(
                video_id=1,
                version=1,
                plan_json=plan,
                llm_provider="x",
                llm_model="y",
            )
        )


def test_qc_handler_all_pass_and_idempotent(seeded_db, tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    work_dir_yt = media_dir / "work" / "1" / "youtube"
    work_dir_ig = media_dir / "work" / "1" / "instagram"
    work_dir_yt.mkdir(parents=True)
    work_dir_ig.mkdir(parents=True)
    (work_dir_yt / "youtube_sub_0.png").write_bytes(b"dummy")
    (work_dir_ig / "instagram_sub_0.png").write_bytes(b"dummy")

    renders_dir = media_dir / "renders" / "1" / "v1"
    renders_dir.mkdir(parents=True)
    yt_vid = renders_dir / "youtube.mp4"
    ig_vid = renders_dir / "instagram.mp4"
    make_test_video(yt_vid, duration=3.0, target_lufs=-14.0)
    make_test_video(ig_vid, duration=3.0, target_lufs=-14.0)

    specs = dict(load_platforms())
    specs[Platform.instagram] = specs[Platform.instagram].model_copy(
        update={"min_duration_s": 2, "max_duration_s": 10}
    )
    specs[Platform.youtube] = specs[Platform.youtube].model_copy(
        update={"min_duration_s": 2, "max_duration_s": 10}
    )
    monkeypatch.setattr(qc_module, "load_platforms", lambda: specs)

    with get_session() as s:
        s.add(
            Render(
                video_id=1,
                platform=Platform.youtube,
                plan_version=1,
                file_path=str(yt_vid),
                duration_s=3.0,
                qc_status=QcStatus.pending,
            )
        )
        s.add(
            Render(
                video_id=1,
                platform=Platform.instagram,
                plan_version=1,
                file_path=str(ig_vid),
                duration_s=3.0,
                qc_status=QcStatus.pending,
            )
        )

    res = qc_module.qc(1)
    assert res is None

    with get_session() as s:
        renders = s.scalars(select(Render).where(Render.video_id == 1)).all()
        assert len(renders) == 2
        for r in renders:
            assert r.qc_status == QcStatus.passed
            assert r.qc_report["problems"] == []
            assert r.qc_report["loudness_lufs"] == pytest.approx(-14.0, abs=LOUDNESS_TOLERANCE_LU)

    res2 = qc_module.qc(1)
    assert res2 is None


def test_qc_handler_fails_when_one_render_fails(seeded_db, tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    renders_dir = media_dir / "renders" / "1" / "v1"
    renders_dir.mkdir(parents=True)
    yt_vid = renders_dir / "youtube.mp4"
    ig_vid = renders_dir / "instagram.mp4"
    make_test_video(yt_vid, duration=3.0, target_lufs=-14.0)
    make_test_video(ig_vid, width=720, height=720, duration=3.0)

    work_dir_yt = media_dir / "work" / "1" / "youtube"
    work_dir_yt.mkdir(parents=True)
    (work_dir_yt / "youtube_sub_0.png").write_bytes(b"dummy")

    specs = dict(load_platforms())
    specs[Platform.youtube] = specs[Platform.youtube].model_copy(
        update={"min_duration_s": 2, "max_duration_s": 10}
    )
    specs[Platform.instagram] = specs[Platform.instagram].model_copy(
        update={"min_duration_s": 2, "max_duration_s": 10}
    )
    monkeypatch.setattr(qc_module, "load_platforms", lambda: specs)

    with get_session() as s:
        s.add(
            Render(
                video_id=1,
                platform=Platform.youtube,
                plan_version=1,
                file_path=str(yt_vid),
                duration_s=3.0,
                qc_status=QcStatus.pending,
            )
        )
        s.add(
            Render(
                video_id=1,
                platform=Platform.instagram,
                plan_version=1,
                file_path=str(ig_vid),
                duration_s=3.0,
                qc_status=QcStatus.pending,
            )
        )

    res = qc_module.qc(1)
    assert res == VideoStatus.qc_failed

    with get_session() as s:
        yt_render = s.scalars(
            select(Render).where(Render.video_id == 1, Render.platform == Platform.youtube)
        ).one()
        ig_render = s.scalars(
            select(Render).where(Render.video_id == 1, Render.platform == Platform.instagram)
        ).one()

        assert yt_render.qc_status == QcStatus.passed
        assert ig_render.qc_status == QcStatus.failed
        assert len(ig_render.qc_report["problems"]) > 0


def test_rerender_deletes_failed_renders_and_calls_render_step(seeded_db, tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    renders_dir = media_dir / "renders" / "1" / "v1"
    renders_dir.mkdir(parents=True)
    yt_vid = renders_dir / "youtube.mp4"
    ig_vid = renders_dir / "instagram.mp4"
    yt_vid.write_bytes(b"good youtube file")
    ig_vid.write_bytes(b"bad instagram file")

    with get_session() as s:
        v = s.get(Video, 1)
        v.status = VideoStatus.qc_failed

        s.add(
            Render(
                video_id=1,
                platform=Platform.youtube,
                plan_version=1,
                file_path=str(yt_vid),
                duration_s=3.0,
                qc_status=QcStatus.passed,
            )
        )
        s.add(
            Render(
                video_id=1,
                platform=Platform.instagram,
                plan_version=1,
                file_path=str(ig_vid),
                duration_s=3.0,
                qc_status=QcStatus.failed,
            )
        )

    rendered_calls = []
    monkeypatch.setattr(
        render_handler_module, "render", lambda vid: rendered_calls.append(vid)
    )

    res = qc_module.rerender(1)
    assert res is None
    assert rendered_calls == [1]

    assert not ig_vid.is_file()
    assert yt_vid.is_file()

    with get_session() as s:
        remaining_renders = s.scalars(select(Render).where(Render.video_id == 1)).all()
        assert len(remaining_renders) == 1
        assert remaining_renders[0].platform == Platform.youtube
        assert remaining_renders[0].qc_status == QcStatus.passed
