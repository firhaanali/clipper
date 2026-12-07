from __future__ import annotations

import datetime as dt
import enum

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _enum(cls: type[enum.Enum]) -> Enum:
    return Enum(
        cls, native_enum=False, create_constraint=False, length=32,
        values_callable=lambda e: [m.value for m in e],
    )


class VideoStatus(str, enum.Enum):
    discovered = "discovered"
    analyzed = "analyzed"
    planned = "planned"
    rendered = "rendered"
    qc_failed = "qc_failed"
    awaiting_approval = "awaiting_approval"
    approved = "approved"
    rejected = "rejected"
    segmented = "segmented"
    completed = "completed"
    closed = "closed"
    failed = "failed"


class PostStatus(str, enum.Enum):
    scheduled = "scheduled"
    published = "published"
    failed = "failed"


class SourceType(str, enum.Enum):
    final = "final"
    raw = "raw"
    clip = "clip"


class Platform(str, enum.Enum):
    youtube = "youtube"
    instagram = "instagram"
    shopee = "shopee"
    tiktok = "tiktok"


class QcStatus(str, enum.Enum):
    pending = "pending"
    passed = "passed"
    failed = "failed"


class ApprovalStatus(str, enum.Enum):
    approved = "approved"
    rejected = "rejected"


class AssetType(str, enum.Enum):
    music = "music"
    broll = "broll"
    sfx = "sfx"
    lut = "lut"
    logo = "logo"


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _ts(**kw) -> Mapped[dt.datetime]:
    return mapped_column(DateTime(timezone=True), default=_utcnow, **kw)


class Video(Base):
    __tablename__ = "videos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    drive_file_id: Mapped[str] = mapped_column(String(100), unique=True)
    checksum: Mapped[str] = mapped_column(String(64), unique=True)
    source_type: Mapped[SourceType] = mapped_column(_enum(SourceType))
    sku: Mapped[str | None] = mapped_column(String(64), index=True)
    file_name: Mapped[str] = mapped_column(String(300))
    has_narration: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    campaign: Mapped[str | None] = mapped_column(String(64), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("videos.id"), index=True)
    clip_start: Mapped[float | None] = mapped_column(Float)
    clip_end: Mapped[float | None] = mapped_column(Float)
    clip_score: Mapped[float | None] = mapped_column(Float)
    clip_reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[VideoStatus] = mapped_column(
        _enum(VideoStatus), default=VideoStatus.discovered, index=True
    )
    created_at: Mapped[dt.datetime] = _ts()
    updated_at: Mapped[dt.datetime] = _ts(onupdate=_utcnow)


class Transcript(Base):
    __tablename__ = "transcripts"

    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), primary_key=True)
    language: Mapped[str] = mapped_column(String(8))
    srt: Mapped[str] = mapped_column(Text)
    words_json: Mapped[list] = mapped_column(JSON)


class EditPlan(Base):
    __tablename__ = "edit_plans"
    __table_args__ = (UniqueConstraint("video_id", "version", name="uq_plan_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    plan_json: Mapped[dict] = mapped_column(JSON)
    llm_provider: Mapped[str] = mapped_column(String(40))
    llm_model: Mapped[str] = mapped_column(String(80))
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[dt.datetime] = _ts()


class Render(Base):
    __tablename__ = "renders"
    __table_args__ = (
        UniqueConstraint("video_id", "platform", "plan_version", name="uq_render_plan"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), index=True)
    platform: Mapped[Platform] = mapped_column(_enum(Platform))
    plan_version: Mapped[int] = mapped_column(Integer)
    file_path: Mapped[str] = mapped_column(String(500))
    duration_s: Mapped[float | None] = mapped_column(Float)
    qc_status: Mapped[QcStatus] = mapped_column(_enum(QcStatus), default=QcStatus.pending)
    qc_report: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[dt.datetime] = _ts()


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    render_id: Mapped[int] = mapped_column(ForeignKey("renders.id"), index=True)
    status: Mapped[ApprovalStatus] = mapped_column(_enum(ApprovalStatus))
    decided_by: Mapped[str] = mapped_column(String(64))
    decided_at: Mapped[dt.datetime] = _ts()
    note: Mapped[str | None] = mapped_column(Text)


class Post(Base):
    __tablename__ = "posts"
    __table_args__ = (UniqueConstraint("video_id", "platform", name="uq_post_video_platform"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), index=True)
    render_id: Mapped[int] = mapped_column(ForeignKey("renders.id"))
    platform: Mapped[Platform] = mapped_column(_enum(Platform))
    external_id: Mapped[str | None] = mapped_column(String(100))
    scheduled_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[PostStatus] = mapped_column(
        _enum(PostStatus), default=PostStatus.scheduled, index=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    ai_label: Mapped[bool] = mapped_column(Boolean, default=False)
    url: Mapped[str | None] = mapped_column(String(500))
    submitted_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class ClipView(Base):
    __tablename__ = "clip_views"

    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), primary_key=True)
    platform: Mapped[Platform] = mapped_column(_enum(Platform), primary_key=True)
    views: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[dt.datetime] = _ts(onupdate=_utcnow)


class Product(Base):
    __tablename__ = "products"

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    price: Mapped[float] = mapped_column(Numeric(12, 0))
    product_url: Mapped[str | None] = mapped_column(String(500))
    synced_at: Mapped[dt.datetime] = _ts()


class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[AssetType] = mapped_column(_enum(AssetType))
    tags: Mapped[list] = mapped_column(JSON, default=list)
    license_ref: Mapped[str | None] = mapped_column(String(300))
    path: Mapped[str] = mapped_column(String(500))


class PlatformAccount(Base):
    __tablename__ = "platform_accounts"

    platform: Mapped[Platform] = mapped_column(_enum(Platform), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(100))
    token_encrypted: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class JobEvent(Base):
    __tablename__ = "job_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), index=True)
    step: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(32))
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = _ts()
