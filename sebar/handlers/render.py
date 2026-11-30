from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import BASE_DIR, settings
from db.models import (
    Asset, AssetType, EditPlan, Platform, Product, Render, Transcript, Video, VideoStatus,
)
from db.session import get_session
from sebar.engine import PermanentError, register_step
from sebar.planner.schema import EditPlan as Plan
from sebar.render.graph import render as render_graph
from sebar.render.overlays import build_overlay_chain
from sebar.render.reframe import face_center_x
from sebar.specs import load_brand, load_campaigns, load_platforms

MANUAL_MUSIC = {Platform.tiktok}

log = get_logger(__name__)


def _resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else BASE_DIR / p


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(json.loads(out)["format"]["duration"])


def _asset_path(session, kind: AssetType, tag: str) -> Path | None:
    for asset in session.scalars(select(Asset).where(Asset.type == kind)):
        if tag in (asset.tags or []):
            return _resolve(asset.path)
    return None


@register_step("render", requires=VideoStatus.planned, produces=VideoStatus.rendered)
def render(video_id: int) -> VideoStatus | None:
    specs, brand = load_platforms(), load_brand()
    with get_session() as session:
        row = session.scalars(
            select(EditPlan).where(EditPlan.video_id == video_id).order_by(EditPlan.version.desc())
        ).first()
        video = session.get(Video, video_id)
        transcript = session.get(Transcript, video_id)
        if row is None or video is None or transcript is None:
            raise PermanentError(f"video {video_id} is missing plan or transcript")
        is_clip = video.parent_id is not None
        campaign = load_campaigns().get(video.campaign or "") if is_clip else None
        crop_bottom = campaign.source_crop_bottom if campaign else 0.0
        product = session.get(Product, video.sku) if video.sku else None
        if product is None and not is_clip:
            raise PermanentError(f"video {video_id}: SKU {video.sku!r} is not in products")
        plan = Plan.model_validate(row.plan_json)
        version = row.version
        src_id = video.parent_id or video_id
        file_name, srt = video.file_name, transcript.srt
        has_narration, duration_s = video.has_narration, transcript.words_json["duration_s"]
        product_name = product.name if product else None
        price = float(product.price) if product else None
        lut = _asset_path(session, AssetType.lut, brand.lut.name) if plan.look.intensity > 0 else None
        bgm = _asset_path(session, AssetType.music, plan.audio.bgm_mood)
        done = set(session.scalars(
            select(Render.platform).where(Render.video_id == video_id, Render.plan_version == version)
        ))

    if plan.look.intensity > 0 and (lut is None or not lut.is_file()):
        raise FileNotFoundError(f"LUT asset {brand.lut.name!r} is not registered or missing on disk")
    if not has_narration:
        srt, bgm = "", None
    elif bgm is not None and not bgm.is_file():
        log.warning("Music asset for mood %r is missing on disk; rendering without BGM", plan.audio.bgm_mood)
        bgm = None

    src = Path(settings.media_dir) / "incoming" / f"{src_id}{Path(file_name).suffix}"
    if not src.is_file():
        raise FileNotFoundError(f"Source file for video {video_id} not found at {src}")

    overlays = {o.type: o for o in plan.overlays}
    crop_x = None
    rendered: Path | None = None
    for name, p in plan.platforms:
        if p is None or Platform(name) in done:
            continue
        platform, spec, trim = Platform(name), specs[Platform(name)], tuple(p.trim)
        if not has_narration:
            trim = (0.0, min(duration_s, spec.max_duration_s))
        out = Path(settings.media_dir) / "renders" / str(video_id) / f"v{version}" / f"{name}.mp4"
        chain = build_overlay_chain(
            platform=platform, trim=trim, srt=srt, highlight=plan.subtitles.highlight,
            hook=overlays.get("hook"), lower_third=overlays.get("lower_third"), cta=overlays.get("cta"),
            product_name=product_name, price=price, spec=spec, brand=brand,
            workdir=Path(settings.media_dir) / "work" / str(video_id) / name,
            with_logo=has_narration and not is_clip,
        )
        if is_clip and rendered is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(rendered, out)
        else:
            if is_clip:
                crop_x = face_center_x(
                    src, *trim, out_aspect=spec.width / spec.height, crop_bottom=crop_bottom
                )
            render_graph(
                src=src, out=out, trim=trim, spec=spec, look=plan.look, audio=plan.audio,
                brand=brand, lut=lut, bgm=None if platform in MANUAL_MUSIC else bgm, overlays=chain,
                crop_x=crop_x, crop_bottom=crop_bottom,
            )
            if is_clip:
                rendered = out
        with get_session() as session:
            session.add(Render(
                video_id=video_id, platform=platform, plan_version=version,
                file_path=str(out), duration_s=probe_duration(out),
            ))
    return None
