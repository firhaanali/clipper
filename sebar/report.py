from __future__ import annotations

import datetime as dt
from collections import defaultdict

from sqlalchemy import select

from db.models import ClipView, Platform, Video, VideoStatus
from db.session import get_session
from sebar.approval.telegram import approver_ids, send_message
from sebar.specs import load_campaigns

VIEW_PLATFORMS = {Platform.youtube.value, Platform.tiktok.value}
REPORT_DAYS = 7


def record_views(video_id: int, platform: str, views: int) -> str:
    if platform not in VIEW_PLATFORMS:
        return "Platform harus youtube atau tiktok."
    if views < 0:
        return "Jumlah view tidak boleh negatif."
    with get_session() as session:
        video = session.get(Video, video_id)
        if video is None or video.parent_id is None:
            return f"Klip {video_id} tidak ditemukan."
        if video.status != VideoStatus.completed:
            return f"Klip {video_id} belum disetujui (status {video.status.value})."
        row = session.get(ClipView, (video_id, Platform(platform)))
        if row is None:
            session.add(
                ClipView(video_id=video_id, platform=Platform(platform), views=views)
            )
        else:
            row.views = views
            row.updated_at = dt.datetime.now(dt.timezone.utc)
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
    lines += [
        "",
        f"Total estimasi: ${total_usd:.2f}",
        "Catat view: /views <id_klip> <tiktok|youtube> <angka>",
    ]
    return "\n".join(lines)


def send_weekly_report() -> int:
    text = build_report()
    for chat_id in sorted(approver_ids()):
        send_message(chat_id, text[:4000])
    return len(approver_ids())
