from __future__ import annotations

from pathlib import Path
import pytest
from pydantic import ValidationError

from db.models import Platform
from sebar.specs import (
    BrandSpec,
    HashtagRange,
    LutSpec,
    PlatformSpec,
    SubtitleSpec,
    load_brand,
    load_platforms,
)


def _valid_platforms_yaml() -> str:
    return """
youtube:
  width: 1080
  height: 1920
  min_duration_s: 3
  max_duration_s: 180
  hashtags: {min: 3, max: 8}
  publish_time: "19:00"
instagram:
  width: 1080
  height: 1920
  min_duration_s: 15
  max_duration_s: 60
  hashtags: {min: 3, max: 5}
  publish_time: "12:00"
shopee:
  width: 1080
  height: 1920
  min_duration_s: 3
  max_duration_s: 60
  hashtags: {min: 0, max: 5}
  publish_time: "20:00"
"""


def _valid_brand_yaml() -> str:
    return """
font: assets/fonts/Roboto-Bold.ttf
logo: assets/templates/logo.png
subtitle: {max_lines: 2, font_size: 64, safe_bottom_px: 380}
loudness_lufs: -14
lut: {name: dbusana-natural, max_intensity: 0.3}
hook_window_s: 3.0
cta_window_s: 3.0
cta_text: {youtube: "Subscribe untuk koleksi terbaru", instagram: "Cek link di bio", shopee: "Klik keranjang kuning"}
"""


def test_real_files_load_and_platforms_present():
    platforms = load_platforms()
    assert set(platforms.keys()) == {
        Platform.youtube,
        Platform.instagram,
        Platform.shopee,
        Platform.tiktok,
    }

    yt = platforms[Platform.youtube]
    assert yt.width == 1080
    assert yt.height == 1920
    assert yt.min_duration_s == 3
    assert yt.max_duration_s == 180
    assert yt.hashtags.min == 3
    assert yt.hashtags.max == 8
    assert yt.publish_time == "19:00"

    ig = platforms[Platform.instagram]
    assert ig.min_duration_s == 15
    assert ig.max_duration_s == 60
    assert ig.hashtags.min == 3
    assert ig.hashtags.max == 5
    assert ig.publish_time == "12:00"

    shopee = platforms[Platform.shopee]
    assert shopee.min_duration_s == 3
    assert shopee.max_duration_s == 60
    assert shopee.hashtags.min == 0
    assert shopee.hashtags.max == 5
    assert shopee.publish_time == "20:00"

    brand = load_brand()
    assert isinstance(brand, BrandSpec)
    assert brand.font == "assets/fonts/Roboto-Bold.ttf"
    assert brand.logo == "assets/templates/logo.png"
    assert brand.subtitle.max_lines == 2
    assert brand.subtitle.font_size == 64
    assert brand.subtitle.safe_bottom_px == 380
    assert brand.loudness_lufs == -14
    assert brand.lut.name == "dbusana-natural"
    assert brand.lut.max_intensity == 0.3
    assert brand.hook_window_s == 3.0
    assert brand.cta_window_s == 3.0
    assert set(brand.cta_text.keys()) == {
        Platform.youtube,
        Platform.instagram,
        Platform.shopee,
        Platform.tiktok,
    }
    assert brand.cta_text[Platform.youtube] == "Subscribe untuk koleksi terbaru"

    assert load_platforms() is platforms
    assert load_brand() is brand


def test_unknown_key_rejected(tmp_path: Path):
    bad_platforms = tmp_path / "platforms_bad_top.yaml"
    bad_platforms.write_text(_valid_platforms_yaml() + "\ntiktok:\n  width: 1080\n")
    with pytest.raises(ValidationError):
        load_platforms(bad_platforms)

    bad_platforms_nested = tmp_path / "platforms_bad_nested.yaml"
    content = _valid_platforms_yaml().replace(
        'publish_time: "19:00"', 'publish_time: "19:00"\n  extra_key: 123'
    )
    bad_platforms_nested.write_text(content)
    with pytest.raises(ValidationError):
        load_platforms(bad_platforms_nested)

    bad_brand = tmp_path / "brand_bad_top.yaml"
    bad_brand.write_text(_valid_brand_yaml() + "\nextra_key: value\n")
    with pytest.raises(ValidationError):
        load_brand(bad_brand)

    bad_brand_nested = tmp_path / "brand_bad_nested.yaml"
    content_b = _valid_brand_yaml().replace(
        "safe_bottom_px: 380", "safe_bottom_px: 380, extra_prop: 99"
    )
    bad_brand_nested.write_text(content_b)
    with pytest.raises(ValidationError):
        load_brand(bad_brand_nested)

    with pytest.raises(ValidationError):
        PlatformSpec(
            width=1080,
            height=1920,
            min_duration_s=3,
            max_duration_s=60,
            hashtags=HashtagRange(min=1, max=3),
            publish_time="12:00",
            unexpected_field=1,
        )


def test_min_greater_than_max_duration_rejected(tmp_path: Path):
    bad_file = tmp_path / "platforms_inverted_duration.yaml"
    content = _valid_platforms_yaml().replace(
        "min_duration_s: 3\n  max_duration_s: 180",
        "min_duration_s: 200\n  max_duration_s: 180",
    )
    bad_file.write_text(content)
    with pytest.raises(ValidationError):
        load_platforms(bad_file)

    with pytest.raises(ValidationError):
        PlatformSpec(
            width=1080,
            height=1920,
            min_duration_s=100,
            max_duration_s=60,
            hashtags=HashtagRange(min=1, max=3),
            publish_time="12:00",
        )

    with pytest.raises(ValidationError):
        HashtagRange(min=5, max=2)


def test_bad_publish_time_rejected(tmp_path: Path):
    for bad_time in ["25:00", "12:60", "invalid", "9:00", "12:00:00"]:
        bad_file = tmp_path / f"platforms_bad_time_{bad_time.replace(':', '_')}.yaml"
        content = _valid_platforms_yaml().replace(
            'publish_time: "19:00"', f'publish_time: "{bad_time}"'
        )
        bad_file.write_text(content)
        with pytest.raises(ValidationError):
            load_platforms(bad_file)


def test_missing_cta_rejected(tmp_path: Path):
    bad_file = tmp_path / "brand_missing_cta.yaml"
    content = _valid_brand_yaml().replace(', shopee: "Klik keranjang kuning"', "")
    bad_file.write_text(content)
    with pytest.raises(ValidationError):
        load_brand(bad_file)

    with pytest.raises(ValidationError):
        BrandSpec(
            font="assets/fonts/Roboto-Bold.ttf",
            logo="assets/templates/logo.png",
            subtitle=SubtitleSpec(max_lines=2, font_size=64, safe_bottom_px=380),
            loudness_lufs=-14,
            lut=LutSpec(name="dbusana-natural", max_intensity=0.3),
            hook_window_s=3.0,
            cta_window_s=3.0,
            cta_text={Platform.youtube: "A", Platform.instagram: "B"},
        )


def test_bad_lut_intensity_rejected(tmp_path: Path):
    for bad_intensity in [1.5, -0.1]:
        bad_file = tmp_path / f"brand_bad_lut_{bad_intensity}.yaml"
        content = _valid_brand_yaml().replace(
            "max_intensity: 0.3", f"max_intensity: {bad_intensity}"
        )
        bad_file.write_text(content)
        with pytest.raises(ValidationError):
            load_brand(bad_file)
