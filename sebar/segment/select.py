from __future__ import annotations

from dataclasses import dataclass, field
import re

from sebar.llm.adapter import LLMProvider, LLMResponse, get_provider, parse_json_object
from sebar.planner.schema import InvalidPlan
from sebar.segment.prompt import SYSTEM_PROMPT, build_user_prompt
from sebar.segment.sentences import Sentence
from sebar.specs import CampaignSpec

PAD_START_S = 0.1
PAD_END_S = 0.3
MAX_OVERLAP = 0.5
_HASHTAG = re.compile(r"^#\w+$")


@dataclass
class Candidate:
    start: float
    end: float
    score: float
    reason: str
    hook: str
    title: str
    caption: str
    hashtags: list[str] = field(default_factory=list)
    highlight: list[str] = field(default_factory=list)

    @property
    def length(self) -> float:
        return self.end - self.start


def _hashtags(raw) -> list[str]:
    tags: list[str] = []
    for t in raw if isinstance(raw, list) else []:
        tag = "#" + str(t).strip().lstrip("#").replace(" ", "")
        if _HASHTAG.match(tag) and tag.lower() not in {x.lower() for x in tags}:
            tags.append(tag)
    return tags[:5]


def _overlap(a: Candidate, b: Candidate) -> float:
    shared = min(a.end, b.end) - max(a.start, b.start)
    return max(0.0, shared) / min(a.length, b.length)


def parse_candidates(
    raw: dict, sentences: list[Sentence], campaign: CampaignSpec, duration_s: float
) -> tuple[list[Candidate], list[str]]:
    items = raw.get("clips")
    if not isinstance(items, list):
        raise ValueError('expected {"clips": [...]}')

    dropped: list[str] = []
    valid: list[Candidate] = []
    for n, item in enumerate(items):
        try:
            first, last = int(item["start_sentence"]), int(item["end_sentence"])
            score = float(item.get("score", 0))
        except (KeyError, TypeError, ValueError):
            dropped.append(f"clip {n}: missing sentence indexes or score")
            continue
        if not 0 <= first <= last < len(sentences):
            dropped.append(f"clip {n}: sentences {first}..{last} out of range")
            continue
        start = max(0.0, sentences[first].start - PAD_START_S)
        end = sentences[last].end + PAD_END_S
        if duration_s:
            end = min(end, duration_s)
        if not campaign.min_duration_s <= end - start <= campaign.max_duration_s:
            dropped.append(
                f"clip {n}: {end - start:.1f}s outside {campaign.min_duration_s:g}-{campaign.max_duration_s:g}s"
            )
            continue
        title = str(item.get("title") or "").strip()[:100]
        caption = str(item.get("caption") or "").strip()[:2000] or title
        if not title or not caption:
            dropped.append(f"clip {n}: empty title")
            continue
        valid.append(Candidate(
            start=round(start, 3), end=round(end, 3), score=max(0.0, min(100.0, score)),
            reason=str(item.get("reason") or "").strip()[:500],
            hook=str(item.get("hook") or "").strip()[:80],
            title=title, caption=caption, hashtags=_hashtags(item.get("hashtags")),
            highlight=[str(w).strip() for w in item.get("highlight") or [] if str(w).strip()][:5],
        ))

    kept: list[Candidate] = []
    for c in sorted(valid, key=lambda c: c.score, reverse=True):
        if any(_overlap(c, k) > MAX_OVERLAP for k in kept):
            dropped.append(f"clip {c.start:.1f}-{c.end:.1f}: overlaps a better clip")
            continue
        kept.append(c)
    return kept[: campaign.max_clips], dropped


def generate_candidates(
    *,
    sentences: list[Sentence],
    campaign: CampaignSpec,
    duration_s: float,
    provider: LLMProvider | None = None,
) -> tuple[list[Candidate], list[LLMResponse]]:
    provider = provider if provider is not None else get_provider()
    user = build_user_prompt(sentences, campaign)
    responses: list[LLMResponse] = []
    for attempt in range(2):
        response = provider.complete(SYSTEM_PROMPT, user)
        responses.append(response)
        try:
            kept, dropped = parse_candidates(
                parse_json_object(response.text), sentences, campaign, duration_s
            )
            if kept:
                return kept, responses
            problem = "no usable clip: " + "; ".join(dropped[:10])
        except ValueError as exc:
            problem = str(exc)
        if attempt:
            raise InvalidPlan(problem)
        user += f"\n\nPrevious output:\n{response.text}\n\nError: {problem}\nReturn corrected JSON."
    raise AssertionError("unreachable")
