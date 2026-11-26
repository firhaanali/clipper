from __future__ import annotations

from dataclasses import dataclass

from sebar.analysis.transcribe import format_srt_time

SENTENCE_END = (".", "?", "!", "…")
SENTENCE_GAP_S = 0.8
SENTENCE_MAX_S = 20.0
CUE_MAX_WORDS = 3
CUE_GAP_S = 0.4


@dataclass(frozen=True)
class Sentence:
    start: float
    end: float
    text: str


def _clean(words: list[dict]) -> list[dict]:
    return [w for w in words if str(w.get("word", "")).strip() and w["end"] > w["start"]]


def build_sentences(words: list[dict]) -> list[Sentence]:
    words = _clean(words)
    sentences: list[Sentence] = []
    current: list[dict] = []
    for i, w in enumerate(words):
        current.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        text = str(w["word"]).strip()
        if (
            nxt is None
            or text.endswith(SENTENCE_END)
            or nxt["start"] - w["end"] > SENTENCE_GAP_S
            or w["end"] - current[0]["start"] > SENTENCE_MAX_S
        ):
            sentences.append(Sentence(
                start=float(current[0]["start"]),
                end=float(w["end"]),
                text=" ".join(str(x["word"]).strip() for x in current),
            ))
            current = []
    return sentences


def clip_words(words: list[dict], start: float, end: float) -> list[dict]:
    return [w for w in _clean(words) if w["start"] >= start and w["end"] <= end]


def clip_srt(words: list[dict], start: float, end: float) -> str:
    inside = clip_words(words, start, end)
    cues: list[list[dict]] = []
    for w in inside:
        last = cues[-1][-1] if cues else None
        if (
            last is None
            or len(cues[-1]) >= CUE_MAX_WORDS
            or w["start"] - last["end"] > CUE_GAP_S
            or str(last["word"]).strip().endswith(SENTENCE_END + (",",))
        ):
            cues.append([])
        cues[-1].append(w)
    blocks = []
    for idx, cue in enumerate(cues, start=1):
        text = " ".join(str(x["word"]).strip() for x in cue)
        blocks.append(
            f"{idx}\n{format_srt_time(cue[0]['start'])} --> {format_srt_time(cue[-1]['end'])}\n{text}\n\n"
        )
    return "".join(blocks)
