import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from db.models import Base, EditPlan, SourceType, Transcript, Video, VideoStatus
from db.session import get_session
from sebar import engine
from sebar.engine import PermanentError
from sebar.handlers import segment as segment_module
from sebar.llm.adapter import LLMResponse
from sebar.planner.schema import InvalidPlan
from sebar.segment.select import generate_candidates, parse_candidates
from sebar.segment.sentences import build_sentences, clip_srt
from sebar.specs import CampaignSpec

CAMPAIGN = CampaignSpec(
    name="Demo", min_duration_s=6, max_duration_s=20, max_clips=3, required_text="#demo"
)


def words_from(text: str, start: float = 0.0, step: float = 0.5) -> list[dict]:
    out, t = [], start
    for w in text.split():
        out.append({"word": w, "start": t, "end": t + step - 0.1})
        t += step
    return out


WORDS = words_from(
    " ".join(
        " ".join(f"kata{s}{i}" for i in range(9)) + f" akhir{s}." for s in range(6)
    )
)
SENTENCES = build_sentences(WORDS)


def clip(first, last, score=50, **kw):
    item = {
        "start_sentence": first,
        "end_sentence": last,
        "score": score,
        "reason": "bagus",
        "hook": "Hook",
        "title": "Judul",
        "caption": "Caption",
        "hashtags": ["#a", "b", "#a", "#c d"],
        "highlight": ["kata"],
    }
    item.update(kw)
    return item


def test_sentences_split_on_punctuation_pause_and_length():
    assert len(SENTENCES) == 6
    assert SENTENCES[1].start == pytest.approx(5.0) and SENTENCES[1].text.endswith(
        "akhir1."
    )
    paused = words_from("satu dua") + words_from("tiga empat", start=3.0)
    assert [s.text for s in build_sentences(paused)] == ["satu dua", "tiga empat"]
    long_run = words_from(" ".join(["x"] * 50), step=1.0)
    assert all(s.end - s.start <= 21 for s in build_sentences(long_run))
    assert build_sentences([]) == []


def test_clip_srt_short_cues_on_source_timeline():
    srt = clip_srt(WORDS, 5.0, 10.0)
    blocks = [b for b in srt.strip().split("\n\n") if b]
    texts = [b.split("\n")[2] for b in blocks]
    assert all(len(t.split()) <= 3 for t in texts)
    assert texts[-1].endswith("akhir1.")
    assert blocks[0].split("\n")[1].startswith("00:00:05,000")


def test_parse_candidates_keeps_valid_drops_bad_and_overlaps():
    raw = {
        "clips": [
            clip(0, 1, score=60),
            clip(
                1, 2, score=90
            ),
            clip(3, 4, score=70),
            clip(0, 0, score=99),
            clip(0, 5, score=99),
            clip(4, 9, score=99),
            {"score": 99},
        ]
    }
    kept, dropped = parse_candidates(raw, SENTENCES, CAMPAIGN, duration_s=30.0)
    assert [c.score for c in kept] == [90, 70]
    assert kept[0].start == pytest.approx(4.9) and kept[0].end == pytest.approx(15.2)
    assert kept[0].hashtags == ["#a", "#b", "#cd"]
    assert len(dropped) == 5 and any("overlaps" in d for d in dropped)


def test_parse_candidates_drops_heavy_overlap_and_caps_count():
    raw = {
        "clips": [
            clip(0, 1, score=80),
            clip(0, 2, score=90),
            clip(2, 3, 10),
            clip(4, 5, 20),
            clip(3, 4, 5),
        ]
    }
    kept, dropped = parse_candidates(raw, SENTENCES, CAMPAIGN, duration_s=30.0)
    assert [c.score for c in kept] == [
        90,
        20,
    ]
    assert any("overlaps" in d for d in dropped)
    many = {
        "clips": [clip(i, i + 1, score=i) for i in range(0, 6, 2)] + [clip(1, 2, 1)]
    }
    assert (
        len(
            parse_candidates(
                many, SENTENCES, CAMPAIGN.model_copy(update={"max_clips": 2}), 30.0
            )[0]
        )
        == 2
    )


class FakeProvider:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []

    def complete(self, system, user):
        self.calls.append((system, user))
        return LLMResponse(next(self.answers), "fake", "fake-model", 1, 2, 0.02)


def test_generate_repairs_once_then_raises():
    good = json.dumps({"clips": [clip(0, 1)]})
    provider = FakeProvider("garbage", good)
    kept, responses = generate_candidates(
        sentences=SENTENCES, campaign=CAMPAIGN, duration_s=30, provider=provider
    )
    assert len(kept) == 1 and len(responses) == 2
    assert "No JSON object" in provider.calls[1][1]
    assert "Demo" in provider.calls[0][1] and "[5]" in provider.calls[0][1]

    with pytest.raises(InvalidPlan, match="no usable clip"):
        generate_candidates(
            sentences=SENTENCES,
            campaign=CAMPAIGN,
            duration_s=30,
            provider=FakeProvider('{"clips": []}', json.dumps({"clips": [clip(0, 5)]})),
        )


@pytest.fixture()
def seeded(monkeypatch):
    eng = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    monkeypatch.setattr(
        db.session,
        "SessionLocal",
        sessionmaker(bind=eng, autoflush=False, expire_on_commit=False),
    )
    monkeypatch.setattr(segment_module, "load_campaigns", lambda: {"DEMO": CAMPAIGN})
    dispatched = []
    monkeypatch.setattr(
        segment_module, "dispatch_next", lambda vid, st: dispatched.append((vid, st))
    )
    monkeypatch.setattr(
        engine, "dispatch_next", lambda vid, st: dispatched.append((vid, st))
    )
    calls = []

    def fake_generate(**kw):
        calls.append(kw)
        resp = LLMResponse("{}", "fake", "m", 1, 1, 0.04)
        kept, _ = parse_candidates(
            {"clips": [clip(1, 2, 90), clip(3, 4, 70)]},
            kw["sentences"],
            kw["campaign"],
            30.0,
        )
        return kept, [resp]

    monkeypatch.setattr(segment_module, "generate_candidates", fake_generate)
    with get_session() as s:
        s.add(
            Video(
                drive_file_id="d1",
                checksum="c1",
                source_type=SourceType.final,
                campaign="DEMO",
                file_name="podcast.mp4",
                status=VideoStatus.analyzed,
            )
        )
        s.flush()
        s.add(
            Transcript(
                video_id=1,
                language="id",
                srt="",
                words_json={"duration_s": 30.0, "words": WORDS},
            )
        )
    return dispatched, calls


def test_segment_creates_planned_clip_videos(seeded):
    dispatched, calls = seeded
    assert engine.execute_step(1, "segment") == "done"
    with get_session() as s:
        source = s.get(Video, 1)
        clips = s.scalars(
            select(Video).where(Video.parent_id == 1).order_by(Video.id)
        ).all()
        assert source.status == VideoStatus.segmented
        assert [(c.clip_start, c.clip_end, c.clip_score) for c in clips] == [
            (4.9, 15.2, 90.0),
            (14.9, 25.2, 70.0),
        ]
        c = clips[0]
        assert (c.status, c.source_type, c.campaign, c.file_name) == (
            VideoStatus.planned,
            SourceType.clip,
            "DEMO",
            "podcast.mp4",
        )
        plan = s.scalars(select(EditPlan).where(EditPlan.video_id == c.id)).one()
        assert plan.cost_usd == pytest.approx(0.02)
        p = plan.plan_json
        assert (
            p["platforms"]["youtube"]["trim"]
            == [4.9, 15.2]
            == p["platforms"]["tiktok"]["trim"]
        )
        assert p["platforms"]["instagram"] is None and p["look"]["intensity"] == 0.0
        assert [o["type"] for o in p["overlays"]] == ["hook"]
        transcript = s.get(Transcript, c.id)
        assert "00:00:05,000" in transcript.srt and "kata00" not in transcript.srt
    assert (clips[0].id, VideoStatus.planned) in dispatched and (
        clips[1].id,
        VideoStatus.planned,
    ) in dispatched
    assert len(calls) == 1


def test_segment_is_idempotent(seeded):
    dispatched, calls = seeded
    segment_module.segment(1)
    segment_module.segment(1)
    with get_session() as s:
        assert len(s.scalars(select(Video).where(Video.parent_id == 1)).all()) == 2
    assert len(calls) == 1


def test_segment_rejects_unknown_campaign_and_silence(seeded):
    with get_session() as s:
        s.get(Video, 1).campaign = "NOPE"
    with pytest.raises(PermanentError, match="campaign"):
        segment_module.segment(1)
    with get_session() as s:
        s.get(Video, 1).campaign = "DEMO"
        s.get(Transcript, 1).words_json = {"duration_s": 30.0, "words": []}
    with pytest.raises(PermanentError, match="no speech"):
        segment_module.segment(1)


def test_rejected_clip_is_closed(seeded):
    with get_session() as s:
        s.add(
            Video(
                drive_file_id="d1#1",
                checksum="x",
                source_type=SourceType.clip,
                campaign="DEMO",
                file_name="podcast.mp4",
                parent_id=1,
                status=VideoStatus.rejected,
            )
        )
    assert engine.execute_step(2, "close") == "done"
    with get_session() as s:
        assert s.get(Video, 2).status == VideoStatus.closed


def test_segment_skips_low_scores_and_fails_when_nothing_is_good(seeded, monkeypatch):
    low = CAMPAIGN.model_copy(update={"min_score": 80})
    monkeypatch.setattr(segment_module, "load_campaigns", lambda: {"DEMO": low})
    segment_module.segment(1)
    with get_session() as s:
        assert [v.clip_score for v in s.scalars(select(Video).where(Video.parent_id == 1))] == [90.0]

    with get_session() as s:
        for v in s.scalars(select(Video).where(Video.parent_id == 1)):
            s.delete(s.get(Transcript, v.id))
            for plan in s.scalars(select(EditPlan).where(EditPlan.video_id == v.id)):
                s.delete(plan)
            s.delete(v)
    monkeypatch.setattr(segment_module, "load_campaigns", lambda: {"DEMO": low.model_copy(update={"min_score": 95})})
    with pytest.raises(PermanentError, match="best 90"):
        segment_module.segment(1)
