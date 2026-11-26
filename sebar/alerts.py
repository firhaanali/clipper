from __future__ import annotations

import re

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import settings
from db.models import JobEvent, Post, PostStatus, Video
from db.session import get_session
from db.states import log_event
from sebar.approval.telegram import approver_ids, send_message

log = get_logger(__name__)


def _sanitize_alert_text(text: str) -> str:
    for token in (
        settings.telegram_bot_token,
        settings.telegram_webhook_secret,
        settings.token_encryption_key,
        settings.youtube_client_secret,
        settings.youtube_refresh_token,
        settings.youtube_client_id,
        settings.instagram_app_secret,
        settings.instagram_app_id,
    ):
        if token:
            text = text.replace(token, "[REDACTED]")

    if "Traceback (most recent call last):" in text:
        before = text.split("Traceback (most recent call last):")[0].strip()
        last = text.splitlines()[-1].strip()
        text = before if before else last

    text = re.sub(r"/(?:[\w.-]+/)+[\w.-]+", "[PATH]", text)
    text = re.sub(r"[A-Za-z]:\\(?:[\w.-]+\\)+[\w.-]+", "[PATH]", text)

    return text.strip()


def notify_approvers(text: str) -> None:
    for chat_id in sorted(approver_ids()):
        send_message(chat_id, _sanitize_alert_text(text)[:1000])


def send_failure_alerts() -> int:
    approvers = approver_ids()
    if not approvers:
        return 0

    errors: list[Exception] = []
    alerted_count = 0

    with get_session() as session:
        failed_events = session.scalars(
            select(JobEvent)
            .where(JobEvent.status == "failed")
            .order_by(JobEvent.id.asc())
        ).all()

        for event in failed_events:
            marker_exists = session.scalar(
                select(JobEvent.id).where(
                    JobEvent.step == "alert",
                    JobEvent.status == "sent",
                    JobEvent.message == str(event.id),
                )
            )
            if marker_exists:
                continue

            video = session.get(Video, event.video_id)
            sku = video.sku if (video and video.sku) else "-"
            event_msg = _sanitize_alert_text(event.message or "")[:300]
            lines = [
                f"⚠️ Video {event.video_id} ({sku}) gagal di step {event.step}: {event_msg}"
            ]

            if event.step == "publish":
                failed_posts = session.scalars(
                    select(Post)
                    .where(
                        Post.video_id == event.video_id,
                        Post.status == PostStatus.failed,
                    )
                    .order_by(Post.id.asc())
                ).all()

                for post in failed_posts:
                    platform_str = (
                        post.platform.value
                        if hasattr(post.platform, "value")
                        else str(post.platform)
                    )
                    last_err = _sanitize_alert_text(post.last_error or "")[:200]
                    lines.append(f"- {platform_str}: {last_err}")

            message_text = "\n".join(lines)

            try:
                for chat_id in sorted(approvers):
                    send_message(chat_id, message_text)

                log_event(session, event.video_id, "alert", "sent", str(event.id))
                session.commit()
                alerted_count += 1
                log.info(
                    "Sent failure alert for event %s (video %s)",
                    event.id,
                    event.video_id,
                )
            except Exception as exc:
                session.rollback()
                log.error(
                    "Failed sending failure alert for event %s: %s",
                    event.id,
                    exc,
                )
                errors.append(exc)

    if errors:
        if len(errors) == 1:
            raise RuntimeError(f"Alert sending failed: {errors[0]}") from errors[0]
        raise RuntimeError(
            f"Alert sending failed with {len(errors)} errors: {errors}"
        )

    return alerted_count

