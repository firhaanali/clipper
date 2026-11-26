from __future__ import annotations

from pathlib import Path

from config.settings import settings
from db.models import Transcript, Video, VideoStatus
from db.session import get_session
from sebar.analysis.transcribe import transcribe
from sebar.engine import PermanentError, register_step
from sebar.specs import load_campaigns


@register_step(
    "analyze",
    requires=VideoStatus.discovered,
    produces=VideoStatus.analyzed,
    time_limit_s=3 * 60 * 60,
)
def analyze(video_id: int) -> VideoStatus | None:
    with get_session() as session:
        video = session.get(Video, video_id)
        if video is None:
            raise FileNotFoundError(f"Video {video_id} not found in database")
        file_name = video.file_name
        campaign = load_campaigns().get(video.campaign or "")
        if campaign is None:
            raise PermanentError(f"video {video_id}: campaign {video.campaign!r} is not in campaigns.yaml")

    suffix = Path(file_name).suffix
    file_path = Path(settings.media_dir) / "incoming" / f"{video_id}{suffix}"
    if not file_path.is_file():
        raise FileNotFoundError(
            f"Source file for video {video_id} not found at {file_path}"
        )

    result = transcribe(file_path, language=campaign.language)

    with get_session() as session:
        existing = session.get(Transcript, video_id)
        words_payload = {
            "duration_s": result.duration_s,
            "words": result.words,
        }
        if existing is not None:
            existing.language = result.language
            existing.srt = result.srt
            existing.words_json = words_payload
        else:
            transcript = Transcript(
                video_id=video_id,
                language=result.language,
                srt=result.srt,
                words_json=words_payload,
            )
            session.add(transcript)

    return None
