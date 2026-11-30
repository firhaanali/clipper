from __future__ import annotations

from celery import Celery, Task
from celery.schedules import crontab

from config.logging_config import get_logger
from config.settings import settings
from db.session import get_session
from db.states import log_event
from sebar import engine

log = get_logger(__name__)

celery_app = Celery("sebar", broker=settings.redis_url, backend=settings.redis_url)

celery_app.conf.update(
    task_default_queue="light",
    task_routes={"sebar.run_step": {"queue": "heavy"}},
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone=settings.timezone,
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=engine.DEFAULT_TIME_LIMIT_S,
    task_soft_time_limit=engine.DEFAULT_TIME_LIMIT_S - engine.SOFT_LIMIT_MARGIN_S,
    broker_transport_options={"visibility_timeout": engine.MAX_TIME_LIMIT_S + 60 * 60},
    worker_max_tasks_per_child=20,
    beat_schedule={
        "sweep-stuck": {"task": "sebar.sweep_stuck", "schedule": 600.0},
        "scan-drive": {"task": "sebar.scan_drive", "schedule": 900.0},
        "send-approvals": {"task": "sebar.send_approvals", "schedule": 60.0},
        "schedule-approved": {"task": "sebar.schedule_approved", "schedule": 60.0},
        "publish-due": {"task": "sebar.publish_due", "schedule": 60.0},
        "refresh-instagram-token": {
            "task": "sebar.refresh_instagram_token",
            "schedule": 86400.0,
        },
        "archive-drive": {"task": "sebar.archive_drive", "schedule": 300.0},
        "send-alerts": {"task": "sebar.send_alerts", "schedule": 60.0},
        "export-shopee-packs": {"task": "sebar.export_shopee_packs", "schedule": 300.0},
        "daily-sync": {
            "task": "sebar.daily_sync",
            "schedule": crontab(hour=8, minute=0),
        },
        "submit-list": {"task": "sebar.submit_list", "schedule": crontab(minute=10)},
        "weekly-report": {
            "task": "sebar.weekly_report",
            "schedule": crontab(hour=9, minute=0, day_of_week=1),
        },
    },
)


class StepTask(Task):
    def on_retry(self, exc, task_id, args, kwargs, einfo):
        video_id, step_name = args
        with get_session() as session:
            log_event(
                session,
                video_id,
                step_name,
                "retry",
                f"{type(exc).__name__}: {exc}"[:2000],
            )

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        video_id, step_name = args
        engine.fail_step(video_id, step_name, exc)


@celery_app.task(
    base=StepTask,
    name="sebar.run_step",
    autoretry_for=(Exception,),
    dont_autoretry_for=(engine.PermanentError,),
    retry_backoff=30,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
)
def run_step(video_id: int, step_name: str) -> str:
    return engine.execute_step(video_id, step_name)


@celery_app.task(name="sebar.sweep_stuck")
def sweep_stuck() -> int:
    return engine.sweep_stuck()


@celery_app.task(name="sebar.weekly_report")
def weekly_report() -> int:
    from sebar.report import send_weekly_report

    return send_weekly_report()


@celery_app.task(name="sebar.daily_sync")
def daily_sync() -> int:
    from sebar.report import daily_sync as run

    return run()


@celery_app.task(name="sebar.submit_list")
def submit_list() -> bool:
    from sebar.report import refresh_submit_list

    return refresh_submit_list()


@celery_app.task(
    name="sebar.scan_drive", time_limit=2 * 60 * 60, soft_time_limit=2 * 60 * 60 - 300
)
def scan_drive() -> int:
    import redis

    from sebar.ingest.scan import scan_folder

    lock = redis.Redis.from_url(settings.redis_url).lock(
        "sebar:scan", timeout=2 * 60 * 60
    )
    if not lock.acquire(blocking=False):
        log.info("scan skipped: another scan is still running")
        return 0
    try:
        return scan_folder()
    finally:
        lock.release()


@celery_app.task(name="sebar.send_approvals")
def send_approvals() -> int:
    if settings.approval_mode == "auto":
        from sebar.approval.auto import auto_approve

        return auto_approve()
    if settings.approval_mode != "telegram":
        raise ValueError(f"unknown APPROVAL_MODE {settings.approval_mode!r}")
    from sebar.approval.notify import send_pending_approvals

    return send_pending_approvals()


@celery_app.task(name="sebar.schedule_approved")
def schedule_approved() -> int:
    from sebar.publish.schedule import schedule_approved as run

    return run()


@celery_app.task(name="sebar.publish_due")
def publish_due() -> int:
    from sebar.publish.runner import publish_due as run

    return run()


@celery_app.task(name="sebar.refresh_instagram_token")
def refresh_instagram_token() -> bool:
    from db.models import Platform
    from sebar.alerts import notify_approvers
    from sebar.publish import PublishError
    from sebar.publish.instagram import refresh_token_if_needed
    from sebar.security.tokens import load_account

    try:
        load_account(Platform.instagram)
    except LookupError:
        return False

    try:
        return refresh_token_if_needed()
    except PublishError as exc:
        log.error("instagram token refresh failed: %s", exc)
        notify_approvers(
            f"⚠️ Refresh token Instagram gagal: {exc}. Jalankan ulang scripts.instagram_connect sebelum token kedaluwarsa."
        )
        return False


@celery_app.task(name="sebar.archive_drive")
def archive_drive() -> int:
    from sebar.ingest.archive import archive_finished

    return archive_finished()


@celery_app.task(name="sebar.send_alerts")
def send_alerts() -> int:
    from sebar.alerts import send_failure_alerts

    return send_failure_alerts()


@celery_app.task(name="sebar.export_shopee_packs")
def export_shopee_packs() -> int:
    from sebar.publish.shopee_pack import export_shopee_packs as run

    return run()


import sebar.handlers  # noqa: F401  (registers step handlers)
