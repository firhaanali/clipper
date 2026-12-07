from __future__ import annotations

import datetime as dt
from collections import defaultdict
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select

from config.logging_config import get_logger
from config.settings import settings
from db.models import ClipView, JobEvent, Platform, Post, PostStatus, Video, VideoStatus
from db.session import get_session
from sebar.approval.telegram import approver_ids, send_message
from sebar.specs import load_campaigns

log = get_logger(__name__)

VIEW_PLATFORMS = {Platform.youtube.value, Platform.tiktok.value, Platform.instagram.value}
REPORT_DAYS = 7
REPORT_FILE = "Laporan Clipper.txt"
SUBMIT_FILE = "Link Setor Whop.txt"
SUBMIT_DAYS = 3
PACK_STEPS = {"tiktok_pack": "tiktok", "youtube_pack": "youtube"}
STATS_BATCH = 50


def record_views(video_id: int, platform: str, views: int) -> str:
    if platform not in VIEW_PLATFORMS:
        return "Platform harus youtube, tiktok, atau instagram."
    if views < 0:
        return "Jumlah view tidak boleh negatif."
    with get_session() as session:
        video = session.get(Video, video_id)
        if video is None or video.parent_id is None:
            return f"Klip {video_id} tidak ditemukan."
        if video.status != VideoStatus.completed:
            return f"Klip {video_id} belum disetujui (status {video.status.value})."
        _upsert_views(session, video_id, Platform(platform), views)
    return f"Tercatat: klip {video_id} {platform} {views:,} view.".replace(",", ".")


def build_report(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    since = now - dt.timedelta(days=REPORT_DAYS)
    campaigns = load_campaigns()
    stats: dict[str, dict] = defaultdict(
        lambda: {"new": 0, "approved": 0, "rejected": 0, "waiting": 0, "views": 0}
    )
    with get_session() as session:
        clips = session.scalars(select(Video).where(Video.parent_id.is_not(None))).all()
        views = defaultdict(int)
        for row in session.scalars(select(ClipView)):
            views[row.video_id] += row.views
        for clip in clips:
            s = stats[clip.campaign or "-"]
            created = (
                clip.created_at
                if clip.created_at.tzinfo
                else clip.created_at.replace(tzinfo=dt.timezone.utc)
            )
            if created >= since:
                s["new"] += 1
            if clip.status == VideoStatus.completed:
                s["approved"] += 1
            elif clip.status == VideoStatus.closed:
                s["rejected"] += 1
            elif clip.status == VideoStatus.awaiting_approval:
                s["waiting"] += 1
            s["views"] += views[clip.id]

    if not stats:
        return "Belum ada klip."
    lines = [f"Laporan klip ({now.date().isoformat()})"]
    total_usd = 0.0
    for code, s in sorted(stats.items()):
        cpm = campaigns[code].cpm_usd if code in campaigns else 0.0
        usd = s["views"] / 1000 * cpm
        total_usd += usd
        lines += [
            "",
            f"{code}: {s['new']} klip baru {REPORT_DAYS} hari terakhir",
            f"Disetujui {s['approved']}, ditolak {s['rejected']}, menunggu {s['waiting']}",
            f"View {s['views']:,}".replace(",", ".")
            + f", estimasi ${usd:.2f} (CPM ${cpm:g})",
        ]
    lines += ["", f"Total estimasi: ${total_usd:.2f}"]
    if approver_ids():
        lines.append("Catat view: /views <id_klip> <tiktok|youtube> <angka>")
    return "\n".join(lines)


def send_weekly_report() -> int:
    text = build_report()
    for chat_id in sorted(approver_ids()):
        send_message(chat_id, text[:4000])
    return len(approver_ids())


def _upsert_views(session, video_id: int, platform: Platform, views: int) -> None:
    row = session.get(ClipView, (video_id, platform))
    if row is None:
        session.add(ClipView(video_id=video_id, platform=platform, views=views))
    else:
        row.views = views
        row.updated_at = dt.datetime.now(dt.timezone.utc)


def _published(platform: Platform) -> dict[str, int]:
    with get_session() as session:
        return dict(
            session.execute(
                select(Post.external_id, Post.video_id).where(
                    Post.platform == platform,
                    Post.status == PostStatus.published,
                    Post.external_id.is_not(None),
                    Post.external_id != "DRYRUN",
                )
            ).all()
        )


def sync_youtube_views() -> int:
    if settings.dry_run or not settings.youtube_refresh_token:
        return 0
    posts = _published(Platform.youtube)
    if not posts:
        return 0
    from googleapiclient.discovery import build

    from sebar.google_oauth import user_credentials

    service = build("youtube", "v3", credentials=user_credentials(), cache_discovery=False)
    ids = sorted(posts)
    updated = 0
    for i in range(0, len(ids), STATS_BATCH):
        chunk = ids[i : i + STATS_BATCH]
        items = service.videos().list(part="statistics", id=",".join(chunk)).execute().get("items", [])
        with get_session() as session:
            for item in items:
                views = int(item.get("statistics", {}).get("viewCount", 0))
                _upsert_views(session, posts[item["id"]], Platform.youtube, views)
                updated += 1
    return updated


def _insight_views(data: dict) -> int:
    for metric in data.get("data") or []:
        if metric.get("name") != "views":
            continue
        if "total_value" in metric:
            return int(metric["total_value"].get("value", 0))
        values = metric.get("values") or [{}]
        return int(values[-1].get("value", 0))
    return 0


def sync_instagram_views() -> int:
    if settings.dry_run or not settings.instagram_api_upload:
        return 0
    posts = _published(Platform.instagram)
    if not posts:
        return 0
    import httpx

    from sebar.security.tokens import load_account

    _, token, _ = load_account(Platform.instagram)
    base = f"https://graph.facebook.com/{settings.instagram_graph_version}"
    updated = 0
    with httpx.Client(timeout=30.0, headers={"Authorization": f"Bearer {token}"}) as client:
        for media_id, video_id in sorted(posts.items()):
            resp = client.get(f"{base}/{media_id}/insights", params={"metric": "views"})
            if resp.status_code != 200:
                log.warning("instagram insights for %s failed: HTTP %s", media_id, resp.status_code)
                continue
            with get_session() as session:
                _upsert_views(session, video_id, Platform.instagram, _insight_views(resp.json()))
            updated += 1
    return updated


def daily_sync() -> int:
    updated = 0
    errors: list[str] = []
    for sync in (sync_youtube_views, sync_instagram_views):
        try:
            updated += sync()
        except Exception as exc:
            log.error("%s failed: %s", sync.__name__, exc)
            errors.append(f"{sync.__name__}: {type(exc).__name__}")
    if settings.pack_drive_folder and not settings.dry_run:
        from sebar.publish import gdrive

        gdrive.put_text(REPORT_FILE, build_report())
    if errors:
        raise RuntimeError(f"view sync failed: {'; '.join(errors)}")
    return updated


def _instagram_permalinks(media_ids: list[str]) -> dict[str, str]:
    import httpx

    from sebar.security.tokens import load_account

    _, token, _ = load_account(Platform.instagram)
    base = f"https://graph.facebook.com/{settings.instagram_graph_version}"
    links = {}
    with httpx.Client(timeout=30.0, headers={"Authorization": f"Bearer {token}"}) as client:
        for media_id in media_ids:
            resp = client.get(f"{base}/{media_id}", params={"fields": "permalink"})
            if resp.status_code == 200 and resp.json().get("permalink"):
                links[media_id] = resp.json()["permalink"]
            else:
                log.warning("instagram permalink for %s failed: HTTP %s", media_id, resp.status_code)
    return links


def build_submit_list(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    since = now - dt.timedelta(days=SUBMIT_DAYS)
    tz = ZoneInfo(settings.timezone)
    campaigns = load_campaigns()
    with get_session() as session:
        posts = session.execute(
            select(Post.platform, Post.external_id, Post.url, Post.published_at, Video.id, Video.campaign)
            .join(Video, Video.id == Post.video_id)
            .where(
                Post.status == PostStatus.published,
                Post.published_at >= since,
                Post.submitted_at.is_(None),
                or_(Post.url.is_not(None), and_(Post.external_id.is_not(None), Post.external_id != "DRYRUN")),
            )
            .order_by(Post.published_at.desc())
        ).all()
        packs = session.execute(
            select(JobEvent.step, JobEvent.message, JobEvent.created_at, Video.id, Video.campaign)
            .join(Video, Video.id == JobEvent.video_id)
            .where(
                JobEvent.step.in_(PACK_STEPS),
                JobEvent.status == "done",
                JobEvent.created_at >= since,
                Video.parent_id.is_not(None),
            )
            .order_by(JobEvent.created_at.desc())
        ).all()
        posted = {(clip_id, platform.value) for clip_id, platform in session.execute(select(Post.video_id, Post.platform))}

    permalinks: dict[str, str] = {}
    ig_ids = [ext for platform, ext, url, *_ in posts if platform == Platform.instagram and not url]
    if ig_ids:
        try:
            permalinks = _instagram_permalinks(ig_ids)
        except Exception as exc:
            log.error("instagram permalinks failed: %s", exc)

    rows: dict[str, list[str]] = defaultdict(list)
    for platform, ext, link, published_at, clip_id, campaign in posts:
        when = _aware(published_at).astimezone(tz).strftime("%d/%m %H:%M")
        if link:
            url = link
        elif platform == Platform.youtube:
            url = f"https://youtube.com/shorts/{ext}"
        else:
            url = permalinks.get(ext, f"(link belum tersedia, media {ext})")
        rows[campaign or "-"].append(f"[ ] klip {clip_id} {platform.value} {when}: {url}")
    for step, tag, created_at, clip_id, campaign in packs:
        platform = PACK_STEPS[step]
        if (clip_id, platform) in posted:
            continue
        when = _aware(created_at).astimezone(tz).strftime("%d/%m %H:%M")
        name = f"{platform}-{campaign}-clip-{clip_id}-{tag}.mp4"
        rows[campaign or "-"].append(
            f"[ ] klip {clip_id} {platform} {when}: unggah manual {name}, lalu setor link postingan Anda"
        )

    stamp = now.astimezone(tz).strftime("%d/%m/%Y %H:%M")
    if not rows:
        return f"Link setor Whop ({stamp})\n\nBelum ada klip tayang {SUBMIT_DAYS} hari terakhir."
    lines = [f"Link setor Whop ({stamp}), klip {SUBMIT_DAYS} hari terakhir"]
    for code in sorted(rows):
        spec = campaigns.get(code)
        lines += ["", f"{code}: {spec.name if spec else code}"]
        if spec and spec.whop_url:
            lines.append(f"Setor di: {spec.whop_url}")
        lines += rows[code]
    return "\n".join(lines)


def refresh_submit_list() -> bool:
    if not settings.pack_drive_folder or settings.dry_run:
        return False
    from sebar.publish import gdrive

    gdrive.put_text(SUBMIT_FILE, build_submit_list())
    return True


def _aware(value: dt.datetime) -> dt.datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
