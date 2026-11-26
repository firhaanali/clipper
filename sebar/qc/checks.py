from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

from sebar.specs import BrandSpec, PlatformSpec

MAX_BYTES = 100 * 1024 * 1024
LOUDNESS_TOLERANCE_LU = 2.5


def probe(path: Path | str) -> dict:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_streams",
        "-show_format",
        "-of",
        "json",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def integrated_loudness(path: Path | str) -> float:
    cmd = [
        "ffmpeg",
        "-nostats",
        "-i",
        str(path),
        "-af",
        "ebur128=peak=true",
        "-f",
        "null",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    m = re.search(
        r"Summary:[\s\S]*?Integrated loudness:[\s\r\n]*I:\s*(-?(?:\d+(?:\.\d+)?|inf))\s*LUFS",
        res.stderr,
    )
    if not m:
        raise RuntimeError(
            f"Could not parse integrated loudness from ffmpeg output for {path}"
        )
    val_str = m.group(1)
    return float(val_str)


def check_render(
    path: Path | str,
    *,
    spec: PlatformSpec,
    brand: BrandSpec,
    expected_len_s: float,
    has_speech: bool,
    sub_png: Path | None,
) -> list[str]:
    p = Path(path)
    problems: list[str] = []

    if not p.is_file():
        problems.append(f"file not found: {p}")
        return problems

    try:
        size = p.stat().st_size
    except OSError as e:
        problems.append(f"could not stat file: {e}")
        return problems

    if size == 0:
        problems.append(f"file is empty: {p}")
        return problems
    if size > MAX_BYTES:
        problems.append(
            f"file size {size} bytes exceeds MAX_BYTES ({MAX_BYTES})"
        )

    try:
        info = probe(p)
    except Exception as e:
        problems.append(f"ffprobe failed: {e}")
        return problems

    streams = info.get("streams", [])

    video_stream = next(
        (s for s in streams if s.get("codec_type") == "video"), None
    )
    if video_stream is None:
        problems.append("no video stream found")
    else:
        w = video_stream.get("width")
        h = video_stream.get("height")
        if (w, h) != (spec.width, spec.height):
            problems.append(
                f"video resolution {w}x{h} != expected {spec.width}x{spec.height}"
            )

    audio_stream = next(
        (s for s in streams if s.get("codec_type") == "audio"), None
    )
    if audio_stream is None:
        problems.append("no audio stream found")

    format_info = info.get("format", {})
    dur_str = format_info.get("duration")
    if dur_str is None:
        problems.append("duration missing from format info")
    else:
        try:
            dur = float(dur_str)
            if not (spec.min_duration_s <= dur <= spec.max_duration_s):
                problems.append(
                    f"duration {dur:.2f}s outside spec range {spec.min_duration_s}..{spec.max_duration_s}s"
                )
            if abs(dur - expected_len_s) > 0.6:
                problems.append(
                    f"duration {dur:.2f}s differs from expected {expected_len_s:.2f}s by >0.6s"
                )
        except ValueError:
            problems.append(f"invalid duration format: {dur_str!r}")

    if audio_stream is not None:
        try:
            loudness = integrated_loudness(p)
            diff = abs(loudness - brand.loudness_lufs)
            if diff > LOUDNESS_TOLERANCE_LU:
                problems.append(
                    f"integrated loudness {loudness:.1f} LUFS differs from target {brand.loudness_lufs} LUFS by >{LOUDNESS_TOLERANCE_LU} LU"
                )
        except RuntimeError as e:
            problems.append(f"could not measure loudness: {e}")

    if has_speech:
        if sub_png is None or not Path(sub_png).is_file():
            problems.append(f"subtitle overlay PNG missing: {sub_png}")

    return problems
