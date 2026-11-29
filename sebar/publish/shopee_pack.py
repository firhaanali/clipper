from __future__ import annotations

from pathlib import Path
import shutil

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import BASE_DIR, settings
from db.models import EditPlan, JobEvent, Platform, Post, Product, Render, Video, VideoStatus
from db.session import get_session
from db.states import advance, log_event
from sebar.approval.notify import MAX_FILE_BYTES
from sebar.approval.telegram import approver_ids, send_message, send_video
from sebar.specs import load_campaigns

log = get_logger(__name__)

STEP = "shopee_pack"
PACKS = {
    Platform.shopee: (STEP, "shopee_ready", "Paket Shopee Video siap unggah manual"),
    Platform.tiktok: (
        "tiktok_pack", "tiktok_ready",
        "Paket TikTok siap unggah manual. Video belum diberi musik: pilih lagu yang sedang tren di aplikasi",
    ),
    Platform.youtube: ("youtube_pack", "youtube_ready", "Paket YouTube Shorts siap unggah manual"),
}


def _export_dir(folder: str) -> Path:
    media = Path(settings.media_dir)
    return (media if media.is_absolute() else BASE_DIR / media) / folder


def _caption_text(platform: Platform, plan: dict, product: Product | None, required_text: str = "") -> str:
    section = (plan.get("platforms") or {}).get(platform.value) or {}
    if platform == Platform.youtube:
        lines = [f"Judul: {section.get('title', '')}", section.get("description", "")]
    else:
        lines = [section.get("caption", "")]
    if section.get("hashtags"):
        lines.append(" ".join(section["hashtags"]))
    if section.get("sound_hint"):
        lines.append(f"Saran gaya lagu: {section['sound_hint']}")
    if product:
        lines.append(f"{product.name} - Rp{int(product.price):,}".replace(",", "."))
        if product.product_url:
            lines.append(product.product_url)
    if required_text:
        lines.append(required_text)
    return "\n\n".join(line for line in lines if line)


def export_shopee_packs() -> int:
    created = 0
    with get_session() as session:
        videos = session.scalars(
            select(Video).where(Video.status.in_([VideoStatus.approved, VideoStatus.completed])).order_by(Video.id)
        ).all()
        for video in videos:
            required_text = ""
            if video.campaign:
                spec = load_campaigns().get(video.campaign)
                required_text = spec.required_text if spec else ""
            for platform, (step, folder_name, hint) in PACKS.items():
                if platform == Platform.youtube and settings.youtube_api_upload:
                    continue
                render = session.scalars(
                    select(Render)
                    .where(Render.video_id == video.id, Render.platform == platform)
                    .order_by(Render.plan_version.desc(), Render.id.desc())
                ).first()
                if render is None:
                    continue
                tag = f"v{render.plan_version}"
                if session.scalar(
                    select(JobEvent.id).where(
                        JobEvent.video_id == video.id, JobEvent.step == step, JobEvent.message == tag
                    )
                ):
                    continue

                plan = session.scalar(
                    select(EditPlan.plan_json).where(
                        EditPlan.video_id == video.id, EditPlan.version == render.plan_version
                    )
                ) or {}
                product = session.get(Product, video.sku) if video.sku else None
                caption = _caption_text(platform, plan, product, required_text)

                name = f"{video.campaign}-clip-{video.id}" if video.parent_id else (video.sku or f"video-{video.id}")
                folder = _export_dir(folder_name) / name
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / f"{tag}.mp4"
                shutil.copyfile(render.file_path, target)
                (folder / f"{tag}.txt").write_text(caption, encoding="utf-8")

                for chat_id in sorted(approver_ids()):
                    note = f"{hint}: {target}\n\n{caption}"
                    if target.stat().st_size > MAX_FILE_BYTES:
                        send_message(chat_id, note[:4000])
                    else:
                        send_video(chat_id, str(target), note[:1000])

                _to_drive(target, f"{platform.value}-{name}-{tag}")

                log_event(session, video.id, step, "done", tag)
                session.commit()
                created += 1
                log.info("%s pack exported for video %s (%s)", platform.value, video.id, tag)
            if video.parent_id is not None and video.status == VideoStatus.approved and _all_packed(session, video.id):
                advance(session, video.id, VideoStatus.completed, step="pack")
                session.commit()
    return created


def _to_drive(target: Path, stem: str) -> None:
    if not settings.pack_drive_folder:
        return
    if settings.dry_run:
        log.info("[DRY_RUN] skip Drive upload of %s", stem)
        return
    from sebar.publish import gdrive

    gdrive.upload_file(target, f"{stem}.mp4", "video/mp4")
    gdrive.upload_file(target.with_suffix(".txt"), f"{stem}.txt", "text/plain")


def _all_packed(session, video_id: int) -> bool:
    if session.scalar(select(Post.id).where(Post.video_id == video_id)) is not None:
        return False
    platforms = set(session.scalars(select(Render.platform).where(Render.video_id == video_id)))
    packed = set(session.scalars(
        select(JobEvent.step).where(JobEvent.video_id == video_id, JobEvent.status == "done")
    ))
    return bool(platforms) and all(
        PACKS[p][0] in packed for p in platforms
        if p in PACKS and not (p == Platform.youtube and settings.youtube_api_upload)
    )
