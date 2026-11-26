from __future__ import annotations

from dataclasses import dataclass
import functools
from pathlib import Path
from typing import Any

from config.settings import settings


@dataclass
class TranscriptResult:
    language: str
    srt: str
    words: list[dict[str, Any]]
    duration_s: float


def format_srt_time(seconds: float) -> str:
    total_ms = int(round(seconds * 1000))
    total_sec, ms = divmod(total_ms, 1000)
    minutes, sec = divmod(total_sec, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{sec:02d},{ms:03d}"


@functools.lru_cache(maxsize=1)
def _model() -> Any:
    from faster_whisper import WhisperModel

    return WhisperModel(
        settings.whisper_model,
        device="cpu",
        compute_type=settings.whisper_compute_type,
    )


def transcribe(path: Path, language: str = "id") -> TranscriptResult:
    model = _model()
    segments_iter, info = model.transcribe(
        str(path),
        language=language,
        word_timestamps=True,
        vad_filter=True,
    )
    segments = list(segments_iter)

    language = str(getattr(info, "language", language) or language)
    duration_s = float(getattr(info, "duration", 0.0) or 0.0)

    if not segments:
        return TranscriptResult(
            language=language,
            srt="",
            words=[],
            duration_s=duration_s,
        )

    srt_blocks: list[str] = []
    words: list[dict[str, Any]] = []

    for idx, seg in enumerate(segments, start=1):
        start_str = format_srt_time(float(seg.start))
        end_str = format_srt_time(float(seg.end))
        text = str(seg.text).strip()
        srt_blocks.append(f"{idx}\n{start_str} --> {end_str}\n{text}\n\n")

        seg_words = getattr(seg, "words", None)
        if seg_words:
            for w in seg_words:
                words.append(
                    {
                        "word": str(getattr(w, "word", "")).strip(),
                        "start": float(getattr(w, "start", 0.0)),
                        "end": float(getattr(w, "end", 0.0)),
                    }
                )

    return TranscriptResult(
        language=language,
        srt="".join(srt_blocks),
        words=words,
        duration_s=duration_s,
    )
