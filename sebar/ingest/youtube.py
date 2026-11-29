from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

SOURCE_PREFIX = "yt:"
SKIP_LIVE = {"is_live", "is_upcoming", "post_live"}


@dataclass
class ChannelVideo:
    id: str
    title: str
    duration_s: float | None


def channel_url(channel: str) -> str:
    channel = channel.strip().rstrip("/")
    if channel.startswith("http"):
        base = channel
    elif channel.startswith("@"):
        base = f"https://www.youtube.com/{channel}"
    elif channel.startswith("UC"):
        base = f"https://www.youtube.com/channel/{channel}"
    else:
        raise ValueError(
            f"unrecognised YouTube channel {channel!r}; use @handle, UC… id or a URL"
        )
    base = re.sub(r"/(videos|shorts|streams|featured)$", "", base)
    return f"{base}/videos"


def latest_videos(channel: str, limit: int) -> list[ChannelVideo]:
    import yt_dlp

    opts = {
        "extract_flat": "in_playlist",
        "playlistend": limit,
        "quiet": True,
        "no_warnings": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(channel_url(channel), download=False)
    videos = []
    for entry in (info or {}).get("entries") or []:
        if not entry or not entry.get("id") or entry.get("live_status") in SKIP_LIVE:
            continue
        duration = entry.get("duration")
        videos.append(
            ChannelVideo(
                id=entry["id"],
                title=str(entry.get("title") or entry["id"]),
                duration_s=float(duration) if duration else None,
            )
        )
    return videos[:limit]


def download(video_id: str, dest: Path) -> Path:
    import yt_dlp

    opts = {
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(dest.with_suffix("")) + ".%(ext)s",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "overwrites": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
    if not dest.is_file():
        raise FileNotFoundError(f"yt-dlp finished but {dest} is missing")
    return dest


def file_name(title: str) -> str:
    stem = re.sub(r"[^\w\- ]+", "", title).strip()[:200] or "youtube"
    return f"{stem}.mp4"
