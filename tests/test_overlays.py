import json
from pathlib import Path
import shutil
import subprocess

from PIL import Image
import pytest

from db.models import Platform
from sebar.planner.schema import (
    Audio,
    CtaOverlay,
    HookOverlay,
    Look,
    LowerThirdOverlay,
)
from sebar.render.graph import build_filter_graph, render
from sebar.render.overlays import Cue, build_overlay_chain, srt_cues
from sebar.render.text import load_font, render_text_png
from sebar.specs import load_brand, load_platforms

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg missing"
)

SPEC = load_platforms()[Platform.instagram]
BRAND = load_brand()
LOOK = Look(lut="dbusana-natural", intensity=0.3)


def find_system_font() -> Path:
    candidates = [
        Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path("/Library/Fonts/Arial Bold.ttf"),
        Path("/System/Library/Fonts/Helvetica.ttc"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for c in candidates:
        if c.is_file():
            return c
    pytest.skip("No system TTF font found")


def test_missing_font_raises():
    with pytest.raises(FileNotFoundError, match="not found"):
        load_font("nonexistent_font_12345.ttf", 32)


def test_srt_cues_shift_clamp_drop_limit():
    srt = """1
00:00:00,500 --> 00:00:01,800
Cue 1 overlaps start

2
00:00:02,000 --> 00:00:03,500
Cue 2 middle

3
00:00:04,500 --> 00:00:05,800
Cue 3 overlaps end

4
00:00:00,100 --> 00:00:00,900
Cue 4 completely before

5
00:00:06,000 --> 00:00:07,000
Cue 5 completely after

6
00:00:01,000 --> 00:00:01,150
Cue 6 too short
"""
    cues = srt_cues(srt, trim=(1.0, 5.0))
    assert len(cues) == 3
    assert cues[0] == Cue(0.0, 0.8, "Cue 1 overlaps start")
    assert cues[1] == Cue(1.0, 2.5, "Cue 2 middle")
    assert cues[2] == Cue(3.5, 4.0, "Cue 3 overlaps end")

    blocks = []
    for i in range(50):
        blocks.append(
            f"{i + 1}\n00:00:{i:02d},000 --> 00:00:{i:02d},500\nCue {i + 1}\n"
        )
    large_srt = "\n".join(blocks)
    many_cues = srt_cues(large_srt, trim=(0.0, 60.0))
    assert len(many_cues) == 40
    assert many_cues[0].text == "Cue 1"
    assert many_cues[39].text == "Cue 40"


def test_wrap_respects_max_lines_and_max_width(tmp_path):
    font_path = find_system_font()
    out = tmp_path / "wrapped.png"

    text = (
        "Koleksi gamis terbaru dengan bahan katun premium yang sangat nyaman"
    )
    render_text_png(
        text,
        font_path=font_path,
        font_size=64,
        max_width=400,
        max_lines=3,
        out=out,
    )
    with Image.open(out) as im:
        assert im.size[0] <= 400

    very_long = (
        "Ini adalah deskripsi produk yang amat sangat luar biasa panjang sekali "
        "melebihi kapasitas dua baris sehingga harus dipotong dan diakhiri tanda elipsis "
        "agar tidak meluber keluar dari batas canvas video"
    )
    out_trunc = tmp_path / "truncated.png"
    render_text_png(
        very_long,
        font_path=font_path,
        font_size=64,
        max_width=450,
        max_lines=2,
        out=out_trunc,
    )
    with Image.open(out_trunc) as im:
        assert im.size[0] <= 450


def test_highlight_changes_pixels(tmp_path):
    font_path = find_system_font()
    out_no_hl = tmp_path / "no_hl.png"
    out_hl = tmp_path / "hl.png"

    text = "Promo Spesial Hari Ini Cantik Banget"
    render_text_png(
        text,
        font_path=font_path,
        font_size=48,
        max_width=600,
        max_lines=2,
        out=out_no_hl,
        highlight=[],
    )
    render_text_png(
        text,
        font_path=font_path,
        font_size=48,
        max_width=600,
        max_lines=2,
        out=out_hl,
        highlight=["Spesial", "Cantik"],
    )

    im1 = Image.open(out_no_hl)
    im2 = Image.open(out_hl)
    assert im1.size == im2.size
    assert im1.tobytes() != im2.tobytes()


def test_chain_contents_and_layering(tmp_path):
    font_path = find_system_font()
    brand = BRAND.model_copy(update={"font": str(font_path)})

    logo_path = tmp_path / "dummy_logo.png"
    Image.new("RGBA", (320, 160), (255, 0, 0, 255)).save(logo_path)
    brand = brand.model_copy(update={"logo": str(logo_path)})

    srt = "1\n00:00:01,000 --> 00:00:02,500\nSub 1\n"
    hook = HookOverlay(type="hook", text="Cek model ini!", start=0.0, end=2.0)
    lower_third = LowerThirdOverlay(type="lower_third", start=1.0, end=3.5)
    cta = CtaOverlay(type="cta", start=-2.0)

    chain = build_overlay_chain(
        platform=Platform.instagram,
        trim=(0.0, 5.0),
        srt=srt,
        highlight=["model"],
        hook=hook,
        lower_third=lower_third,
        cta=cta,
        product_name="Gamis Casual",
        price=189000,
        spec=SPEC,
        brand=brand,
        workdir=tmp_path / "workdir",
    )

    assert "[vbase]" in chain
    assert chain.endswith("[v]")
    assert chain.count("enable='between(") == 5

    sub_idx = chain.find("instagram_sub_0.png")
    lt_idx = chain.find("instagram_lower_third.png")
    hk_idx = chain.find("instagram_hook.png")
    cta_idx = chain.find("instagram_cta.png")
    logo_idx = chain.find("instagram_logo.png")

    assert -1 < sub_idx < lt_idx < hk_idx < cta_idx < logo_idx


def test_cta_times_computed_from_negative_start(tmp_path):
    font_path = find_system_font()
    brand = BRAND.model_copy(
        update={"font": str(font_path), "logo": "nonexistent_logo.png"}
    )

    chain = build_overlay_chain(
        platform=Platform.instagram,
        trim=(1.0, 6.0),
        srt="",
        highlight=[],
        hook=HookOverlay(type="hook", text="Hook", start=0.0, end=1.5),
        lower_third=LowerThirdOverlay(
            type="lower_third", start=1.0, end=3.0
        ),
        cta=CtaOverlay(type="cta", start=-2.0),
        product_name="Gamis",
        price=120000,
        spec=SPEC,
        brand=brand,
        workdir=tmp_path / "workdir",
    )

    assert "between(t,3.000,5.000)" in chain


@pytest.fixture
def media_5s(tmp_path):
    src, bgm, lut = (
        tmp_path / "src.mp4",
        tmp_path / "bgm.wav",
        tmp_path / "id.cube",
    )

    def run(*a):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)

    run(
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=1920x1080:rate=30:duration=6",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=6",
        "-shortest",
        str(src),
    )
    run("-f", "lavfi", "-i", "sine=frequency=220:duration=2", str(bgm))
    n = 2
    rows = [
        f"{r / (n - 1)} {g / (n - 1)} {b / (n - 1)}"
        for b in range(n)
        for g in range(n)
        for r in range(n)
    ]
    lut.write_text(f"LUT_3D_SIZE {n}\n" + "\n".join(rows) + "\n")
    return src, bgm, lut


@pytest.mark.slow
def test_end_to_end_render_with_overlays(tmp_path, media_5s):
    src, bgm, lut = media_5s
    font_path = find_system_font()

    logo_path = tmp_path / "logo.png"
    Image.new("RGBA", (160, 160), (255, 255, 0, 255)).save(logo_path)

    brand = BRAND.model_copy(
        update={"font": str(font_path), "logo": str(logo_path)}
    )

    srt = "1\n00:00:00,500 --> 00:00:03,000\nSubtitles at one second\n"
    hook = HookOverlay(type="hook", text="Hook at one second", start=0.0, end=2.0)
    lower_third = LowerThirdOverlay(type="lower_third", start=0.5, end=3.0)
    cta = CtaOverlay(type="cta", start=-1.5)

    chain = build_overlay_chain(
        platform=Platform.instagram,
        trim=(0.0, 5.0),
        srt=srt,
        highlight=["Subtitles", "second"],
        hook=hook,
        lower_third=lower_third,
        cta=cta,
        product_name="Gamis Silk",
        price=219000,
        spec=SPEC,
        brand=brand,
        workdir=tmp_path / "workdir",
    )

    graph = build_filter_graph(
        trim=(0.0, 5.0),
        spec=SPEC,
        look=LOOK,
        audio=Audio(bgm_mood="calm", duck_under_speech=True),
        brand=brand,
        lut_path=str(lut),
        has_bgm=True,
        overlays=chain,
    )
    assert "[vbase]" in graph and "[v]" in graph

    out_with = tmp_path / "out_with_overlays.mp4"
    out_no = tmp_path / "out_no_overlays.mp4"

    render(
        src=src,
        out=out_with,
        trim=(0.0, 5.0),
        spec=SPEC,
        look=LOOK,
        audio=Audio(bgm_mood="calm", duck_under_speech=True),
        brand=brand,
        lut=lut,
        bgm=bgm,
        overlays=chain,
    )

    render(
        src=src,
        out=out_no,
        trim=(0.0, 5.0),
        spec=SPEC,
        look=LOOK,
        audio=Audio(bgm_mood="calm", duck_under_speech=True),
        brand=brand,
        lut=lut,
        bgm=bgm,
        overlays=None,
    )

    probe = json.loads(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(out_with),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1080, 1920)

    frame_with = tmp_path / "frame_with.png"
    frame_no = tmp_path / "frame_no.png"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-ss",
            "1.0",
            "-i",
            str(out_with),
            "-vframes",
            "1",
            str(frame_with),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-ss",
            "1.0",
            "-i",
            str(out_no),
            "-vframes",
            "1",
            str(frame_no),
        ],
        check=True,
    )

    assert frame_with.is_file() and frame_no.is_file()
    assert frame_with.read_bytes() != frame_no.read_bytes()


def test_strip_unrenderable_removes_emoji_keeps_text():
    from sebar.render.text import strip_unrenderable

    assert strip_unrenderable("Niki ✨ Rp177.000 👗") == "Niki  Rp177.000 "
