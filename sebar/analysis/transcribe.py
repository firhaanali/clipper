from __future__ import annotations

from dataclasses import dataclass
import functools
import json
import math
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any

import httpx

from config.settings import settings
from sebar.engine import PermanentError

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_CHUNK_S = 1200
GROQ_MAX_ATTEMPTS = 5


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
    if settings.transcribe_provider == "groq":
        return _transcribe_groq(path, language)
    if settings.transcribe_provider != "local":
        raise PermanentError(f"unknown TRANSCRIBE_PROVIDER {settings.transcribe_provider!r}")
    return _transcribe_local(path, language)


def _transcribe_local(path: Path, language: str) -> TranscriptResult:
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


def _duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return float(json.loads(out)["format"]["duration"])


def _extract_audio(src: Path, dest: Path, offset: float, length: float) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{offset:.3f}", "-t", f"{length:.3f}", "-i", str(src),
            "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(dest),
        ],
        check=True,
    )


def _groq_request(audio: Path, language: str) -> dict[str, Any]:
    if not settings.groq_api_key:
        raise PermanentError("TRANSCRIBE_PROVIDER=groq but GROQ_API_KEY is empty")
    for attempt in range(1, GROQ_MAX_ATTEMPTS + 1):
        with open(audio, "rb") as f:
            resp = httpx.post(
                GROQ_URL,
                headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                files={"file": (audio.name, f, "audio/mpeg")},
                data={
                    "model": settings.groq_whisper_model,
                    "language": language,
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": ["word", "segment"],
                    "temperature": "0",
                },
                timeout=300.0,
            )
        if resp.status_code == 200:
            return resp.json()
        retryable = resp.status_code == 429 or resp.status_code >= 500
        if not retryable:
            raise PermanentError(f"Groq transcription failed: HTTP {resp.status_code} {resp.text[:200]}")
        if attempt == GROQ_MAX_ATTEMPTS:
            break
        wait = float(resp.headers.get("retry-after") or 0) or 10.0 * attempt
        time.sleep(min(wait, 120.0))
    raise RuntimeError(f"Groq transcription failed after {GROQ_MAX_ATTEMPTS} attempts: HTTP {resp.status_code}")


def _transcribe_groq(path: Path, language: str) -> TranscriptResult:
    duration_s = _duration(path)
    segments: list[tuple[float, float, str]] = []
    words: list[dict[str, Any]] = []
    detected = language
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(max(1, math.ceil(duration_s / GROQ_CHUNK_S))):
            offset = i * GROQ_CHUNK_S
            chunk = Path(tmp) / f"chunk_{i}.mp3"
            _extract_audio(path, chunk, offset, min(GROQ_CHUNK_S, duration_s - offset))
            data = _groq_request(chunk, language)
            detected = str(data.get("language") or detected)
            for seg in data.get("segments") or []:
                text = str(seg.get("text", "")).strip()
                if text:
                    segments.append((offset + float(seg["start"]), offset + float(seg["end"]), text))
            for w in data.get("words") or []:
                word = str(w.get("word", "")).strip()
                if word:
                    words.append(
                        {"word": word, "start": offset + float(w["start"]), "end": offset + float(w["end"])}
                    )

    srt = "".join(
        f"{idx}\n{format_srt_time(start)} --> {format_srt_time(end)}\n{text}\n\n"
        for idx, (start, end, text) in enumerate(segments, start=1)
    )
    return TranscriptResult(language=_language_code(detected, language), srt=srt, words=words, duration_s=duration_s)


def _language_code(detected: str, fallback: str) -> str:
    names = {"indonesian": "id", "english": "en"}
    detected = detected.strip().lower()
    return names.get(detected, detected if len(detected) <= 3 else fallback)
