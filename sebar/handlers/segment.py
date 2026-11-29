from __future__ import annotations

import hashlib

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import settings
from db.models import EditPlan, SourceType, Transcript, Video, VideoStatus
from db.session import get_session
from sebar.engine import PermanentError, dispatch_next, register_step
from sebar.planner.schema import (
    AiDisclosure, Audio, EditPlan as Plan, HookOverlay, InstagramPlan, Look, Platforms, Subtitles,
    TikTokPlan, YouTubePlan,
)
from sebar.segment.select import Candidate, generate_candidates
from sebar.segment.sentences import build_sentences, clip_srt, clip_words
from sebar.specs import load_brand, load_campaigns

INSTAGRAM_MAX_HASHTAGS = 5

log = get_logger(__name__)


def build_clip_plan(c: Candidate, hook_window_s: float, instagram: bool = False) -> Plan:
    trim = [c.start, c.end]
    overlays = []
    if c.hook:
        overlays.append(HookOverlay(type="hook", text=c.hook, start=0.0, end=min(hook_window_s, c.length)))
    return Plan(
        platforms=Platforms(
            youtube=YouTubePlan(trim=trim, title=c.title, description=c.caption, hashtags=c.hashtags),
            tiktok=TikTokPlan(trim=trim, caption=c.caption, hashtags=c.hashtags),
            instagram=InstagramPlan(trim=trim, caption=c.caption, hashtags=c.hashtags[:INSTAGRAM_MAX_HASHTAGS])
            if instagram
            else None,
        ),
        subtitles=Subtitles(style="brand-default", highlight=c.highlight),
        overlays=overlays,
        audio=Audio(bgm_mood="none", duck_under_speech=False),
        look=Look(lut="none", intensity=0.0),
        ai_disclosure=AiDisclosure(synthetic_voice=False, generated_visuals=False),
    )


@register_step("segment", requires=VideoStatus.analyzed, produces=VideoStatus.segmented)
def segment(video_id: int) -> VideoStatus | None:
    with get_session() as session:
        children = session.scalars(
            select(Video.id).where(Video.parent_id == video_id, Video.status == VideoStatus.planned)
        ).all()
        if session.scalar(select(Video.id).where(Video.parent_id == video_id)) is not None:
            for child_id in children:
                dispatch_next(child_id, VideoStatus.planned)
            return None
        video = session.get(Video, video_id)
        transcript = session.get(Transcript, video_id)
        if video is None or transcript is None:
            raise PermanentError(f"video {video_id} has no transcript")
        campaign = load_campaigns().get(video.campaign or "")
        if campaign is None:
            raise PermanentError(f"video {video_id}: campaign {video.campaign!r} is not in campaigns.yaml")
        words = transcript.words_json.get("words") or []
        duration_s = float(transcript.words_json.get("duration_s") or 0.0)
        language = transcript.language
        parent = (video.drive_file_id, video.checksum, video.file_name, video.campaign)

    sentences = build_sentences(words)
    if not sentences:
        raise PermanentError(f"video {video_id} has no speech to clip")

    candidates, responses = generate_candidates(
        sentences=sentences, campaign=campaign, duration_s=duration_s
    )
    good = [c for c in candidates if c.score >= campaign.min_score]
    if not good:
        best = max(c.score for c in candidates)
        raise PermanentError(f"no clip scored {campaign.min_score:g} or more (best {best:g}); source is not worth clipping")
    candidates = good
    hook_window = load_brand().hook_window_s
    cost = sum(r.cost_usd for r in responses) / len(candidates)

    created: list[int] = []
    with get_session() as session:
        for n, c in enumerate(candidates, start=1):
            child = Video(
                drive_file_id=f"{parent[0]}#{n}",
                checksum=hashlib.md5(f"{parent[1]}#{n}".encode()).hexdigest(),
                source_type=SourceType.clip,
                campaign=parent[3],
                file_name=parent[2],
                parent_id=video_id,
                clip_start=c.start,
                clip_end=c.end,
                clip_score=c.score,
                clip_reason=c.reason,
                status=VideoStatus.planned,
            )
            session.add(child)
            session.flush()
            session.add(Transcript(
                video_id=child.id, language=language, srt=clip_srt(words, c.start, c.end),
                words_json={"duration_s": duration_s, "words": clip_words(words, c.start, c.end)},
            ))
            session.add(EditPlan(
                video_id=child.id, version=1,
                plan_json=build_clip_plan(c, hook_window, settings.instagram_api_upload).model_dump(mode="json"),
                llm_provider=responses[-1].provider, llm_model=responses[-1].model, cost_usd=cost,
            ))
            created.append(child.id)

    log.info("video %s: %d clip(s) created %s", video_id, len(created), created)
    for child_id in created:
        dispatch_next(child_id, VideoStatus.planned)
    return None


@register_step("close", requires=VideoStatus.rejected, produces=VideoStatus.closed)
def close(video_id: int) -> VideoStatus | None:
    return None
