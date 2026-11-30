from __future__ import annotations

import functools
from pathlib import Path
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator
import yaml

from config.settings import BASE_DIR
from db.models import Platform

_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class BaseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HashtagRange(BaseSpec):
    min: int
    max: int

    @model_validator(mode="after")
    def validate_range(self) -> HashtagRange:
        if self.min > self.max:
            raise ValueError(f"hashtags min ({self.min}) must be <= max ({self.max})")
        return self


class PlatformSpec(BaseSpec):
    width: int
    height: int
    min_duration_s: int
    max_duration_s: int
    hashtags: HashtagRange
    publish_time: str

    @model_validator(mode="after")
    def validate_durations(self) -> PlatformSpec:
        if self.min_duration_s > self.max_duration_s:
            raise ValueError(
                f"min_duration_s ({self.min_duration_s}) must be <= max_duration_s ({self.max_duration_s})"
            )
        return self

    @field_validator("publish_time")
    @classmethod
    def validate_publish_time(cls, v: str) -> str:
        if not _TIME_RE.match(v):
            raise ValueError(
                f"publish_time must match 'HH:MM' (24-hour format), got {v!r}"
            )
        return v


class SubtitleSpec(BaseSpec):
    max_lines: int
    font_size: int
    safe_bottom_px: int


class LutSpec(BaseSpec):
    name: str
    max_intensity: float

    @field_validator("max_intensity")
    @classmethod
    def validate_max_intensity(cls, v: float) -> float:
        if not (0.0 <= v <= 1.0):
            raise ValueError(f"lut.max_intensity must be in [0, 1], got {v}")
        return v


class BrandSpec(BaseSpec):
    font: str
    logo: str
    subtitle: SubtitleSpec
    loudness_lufs: int | float
    lut: LutSpec
    hook_window_s: float
    cta_window_s: float
    cta_text: dict[Platform, str]

    @field_validator("cta_text")
    @classmethod
    def validate_cta_text(cls, v: dict[Platform, str]) -> dict[Platform, str]:
        missing = set(Platform) - set(v.keys())
        if missing:
            missing_names = sorted(p.value for p in missing)
            raise ValueError(
                f"cta_text must have an entry for every Platform, missing: {missing_names}"
            )
        return v


class PlatformsConfig(BaseSpec):
    youtube: PlatformSpec
    instagram: PlatformSpec
    shopee: PlatformSpec
    tiktok: PlatformSpec


@functools.lru_cache
def load_platforms(path: Path | str | None = None) -> dict[Platform, PlatformSpec]:
    file_path = (
        Path(path) if path is not None else BASE_DIR / "config" / "platforms.yaml"
    )
    with open(file_path, "r", encoding="utf-8") as f:
        data: Any = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"platforms.yaml must be a mapping, got {type(data).__name__}")
    parsed = PlatformsConfig.model_validate(data)
    return {
        Platform.youtube: parsed.youtube,
        Platform.instagram: parsed.instagram,
        Platform.shopee: parsed.shopee,
        Platform.tiktok: parsed.tiktok,
    }


@functools.lru_cache
def load_brand(path: Path | str | None = None) -> BrandSpec:
    file_path = Path(path) if path is not None else BASE_DIR / "config" / "brand.yaml"
    with open(file_path, "r", encoding="utf-8") as f:
        data: Any = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"brand.yaml must be a mapping, got {type(data).__name__}")
    return BrandSpec.model_validate(data)


class CampaignSpec(BaseSpec):
    name: str
    drive_folder_id: str = ""
    youtube_channels: list[str] = []
    channel_recent: int = 2
    language: str = "id"
    cpm_usd: float = 0.0
    min_duration_s: float = 20
    max_duration_s: float = 60
    max_clips: int = 8
    min_score: float = 50
    auto_approve_score: float = 70
    source_urls: list[str] = []
    source_crop_bottom: float = 0.0
    required_text: str = ""
    platform_text: dict[str, str] = {}
    rules: str = ""
    whop_url: str = ""

    def required_for(self, platform: str) -> str:
        parts = (self.required_text.strip(), self.platform_text.get(platform, "").strip())
        return " ".join(part for part in parts if part)

    @model_validator(mode="after")
    def validate_campaign(self) -> CampaignSpec:
        if not 0 < self.min_duration_s < self.max_duration_s:
            raise ValueError("campaign needs 0 < min_duration_s < max_duration_s")
        if not 1 <= self.max_clips <= 15:
            raise ValueError("max_clips must be in 1..15")
        if not 1 <= self.channel_recent <= 10:
            raise ValueError("channel_recent must be in 1..10")
        if not 0 <= self.source_crop_bottom < 0.5:
            raise ValueError("source_crop_bottom must be in 0..0.5")
        unknown = set(self.platform_text) - {p.value for p in Platform}
        if unknown:
            raise ValueError(f"platform_text has unknown platforms: {', '.join(sorted(unknown))}")
        return self


CAMPAIGNS_FILE = BASE_DIR / "config" / "campaigns.yaml"
LOCAL_CAMPAIGNS_FILE = BASE_DIR / "config" / "campaigns.local.yaml"


@functools.lru_cache
def load_campaigns(path: Path | str | None = None) -> dict[str, CampaignSpec]:
    if path is None:
        path = LOCAL_CAMPAIGNS_FILE if LOCAL_CAMPAIGNS_FILE.is_file() else CAMPAIGNS_FILE
    file_path = Path(path)
    with open(file_path, "r", encoding="utf-8") as f:
        data: Any = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"campaigns.yaml must be a mapping, got {type(data).__name__}")
    return {str(key).upper(): CampaignSpec.model_validate(value) for key, value in data.items()}
