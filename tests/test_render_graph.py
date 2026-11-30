import json
import shutil
import subprocess

import pytest

from sebar.planner.schema import Audio, Look
from sebar.render.graph import build_filter_graph, render
from sebar.specs import load_brand, load_platforms
from db.models import Platform

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")

SPEC = load_platforms()[Platform.instagram]
BRAND = load_brand()
LOOK = Look(lut="dbusana-natural", intensity=0.3)


def _graph(duck=True, has_bgm=True):
    return build_filter_graph(
        trim=(1.0, 4.0), spec=SPEC, look=LOOK,
        audio=Audio(bgm_mood="calm", duck_under_speech=duck),
        brand=BRAND, lut_path="x.cube", has_bgm=has_bgm,
    )


def test_graph_contents():
    g = _graph()
    assert "trim=start=1.0:end=4.0" in g
    assert "scale=1080:1920" in g
    assert "sidechaincompress" in g
    assert f"loudnorm=I={BRAND.loudness_lufs}" in g


def test_graph_without_ducking_or_bgm():
    assert "sidechaincompress" not in _graph(duck=False)
    g = _graph(has_bgm=False)
    assert "amix" not in g and "loudnorm" in g


def test_source_banner_is_cut_before_reframing():
    g = build_filter_graph(
        trim=(1.0, 4.0), spec=SPEC, look=LOOK, audio=Audio(bgm_mood="none", duck_under_speech=False),
        brand=BRAND, lut_path=None, has_bgm=False, crop_x=0.8, crop_bottom=0.25,
    )
    assert "setpts=PTS-STARTPTS,crop=iw:trunc(ih*0.7500/2)*2:0:0,crop='min(iw" in g
    assert "crop=iw:trunc" not in _graph()


@pytest.fixture
def media(tmp_path):
    src, bgm, lut = tmp_path / "src.mp4", tmp_path / "bgm.wav", tmp_path / "id.cube"
    def run(*a):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)

    run("-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=30:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6", "-shortest", str(src))
    run("-f", "lavfi", "-i", "sine=frequency=220:duration=2", str(bgm))
    n = 2
    rows = [f"{r/(n-1)} {g/(n-1)} {b/(n-1)}" for b in range(n) for g in range(n) for r in range(n)]
    lut.write_text(f"LUT_3D_SIZE {n}\n" + "\n".join(rows) + "\n")
    return src, bgm, lut


@pytest.mark.parametrize("duck", [True, False])
def test_render_output(tmp_path, media, duck):
    src, bgm, lut = media
    out = render(
        src=src, out=tmp_path / "out.mp4", trim=(1.0, 4.0), spec=SPEC, look=LOOK,
        audio=Audio(bgm_mood="calm", duck_under_speech=duck), brand=BRAND, lut=lut, bgm=bgm,
    )
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out)],
        capture_output=True, text=True, check=True).stdout)
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1080, 1920)
    assert float(probe["format"]["duration"]) == pytest.approx(3.0, abs=0.2)
    assert any(s["codec_type"] == "audio" for s in probe["streams"])


def test_overlay_chain_is_appended():
    g = build_filter_graph(
        trim=(1.0, 4.0), spec=SPEC, look=LOOK,
        audio=Audio(bgm_mood="calm", duck_under_speech=True),
        brand=BRAND, lut_path="x.cube", has_bgm=True,
        overlays="[vbase]drawbox=x=0:y=0:w=10:h=10[v]",
    )
    assert "format=yuv420p[vbase];[vbase]drawbox" in g
    assert "[v]" in g
