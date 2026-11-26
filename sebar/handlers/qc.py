from __future__ import annotations

from pathlib import Path

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import settings
from db.models import EditPlan, QcStatus, Render, Transcript, VideoStatus
from db.session import get_session
from sebar.engine import PermanentError, register_step
from sebar.handlers import render as render_handler_module
from sebar.qc.checks import check_render, integrated_loudness
from sebar.render.overlays import srt_cues
from sebar.specs import load_brand, load_platforms

log = get_logger(__name__)


@register_step("qc", requires=VideoStatus.rendered, produces=VideoStatus.awaiting_approval)
def qc(video_id: int) -> VideoStatus | None:
    specs, brand = load_platforms(), load_brand()

    with get_session() as session:
        plan_row = session.scalars(
            select(EditPlan)
            .where(EditPlan.video_id == video_id)
            .order_by(EditPlan.version.desc())
        ).first()
        transcript = session.get(Transcript, video_id)
        if plan_row is None or transcript is None:
            raise PermanentError(f"video {video_id} is missing plan or transcript")

        plan_version = plan_row.version
        plan_json = plan_row.plan_json
        srt = transcript.srt

        renders_to_check = session.scalars(
            select(Render).where(
                Render.video_id == video_id,
                Render.plan_version == plan_version,
                Render.qc_status.in_([QcStatus.pending, QcStatus.failed]),
            )
        ).all()

        for r in renders_to_check:
            platform_key = r.platform.value
            p_config = plan_json.get("platforms", {}).get(platform_key)
            if not p_config or "trim" not in p_config:
                problems = [f"platform {platform_key} has no trim in plan"]
                r.qc_status = QcStatus.failed
                r.qc_report = {"problems": problems, "loudness_lufs": None}
                continue

            trim = tuple(p_config["trim"])
            expected_len_s = trim[1] - trim[0]
            cues = srt_cues(srt, trim)
            has_speech = bool(cues)
            sub_png = (
                Path(settings.media_dir)
                / "work"
                / str(video_id)
                / platform_key
                / f"{platform_key}_sub_0.png"
            ) if has_speech else None

            spec = specs[r.platform]
            render_path = Path(r.file_path)

            problems = check_render(
                render_path,
                spec=spec,
                brand=brand,
                expected_len_s=expected_len_s,
                has_speech=has_speech,
                sub_png=sub_png,
            )

            try:
                loudness: float | None = integrated_loudness(render_path)
            except Exception:
                loudness = None

            r.qc_status = QcStatus.passed if not problems else QcStatus.failed
            r.qc_report = {"problems": problems, "loudness_lufs": loudness}

        session.flush()
        has_failed = session.scalar(
            select(Render.id)
            .where(
                Render.video_id == video_id,
                Render.plan_version == plan_version,
                Render.qc_status == QcStatus.failed,
            )
            .limit(1)
        ) is not None

        if has_failed:
            return VideoStatus.qc_failed
        return None


@register_step("rerender", requires=VideoStatus.qc_failed, produces=VideoStatus.rendered, max_runs=1)
def rerender(video_id: int) -> VideoStatus | None:
    with get_session() as session:
        plan_row = session.scalars(
            select(EditPlan)
            .where(EditPlan.video_id == video_id)
            .order_by(EditPlan.version.desc())
        ).first()
        if plan_row is None:
            raise PermanentError(f"video {video_id} has no edit plan")

        plan_version = plan_row.version
        failed_renders = session.scalars(
            select(Render).where(
                Render.video_id == video_id,
                Render.plan_version == plan_version,
                Render.qc_status == QcStatus.failed,
            )
        ).all()

        for r in failed_renders:
            p = Path(r.file_path)
            try:
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
            session.delete(r)

    render_handler_module.render(video_id)
    return None
