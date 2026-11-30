from __future__ import annotations

import subprocess
from pathlib import Path

from sebar.planner.schema import Audio, Look
from sebar.specs import BrandSpec, PlatformSpec

BGM_VOLUME = 0.35
TRUE_PEAK_DB = -1.5
LOUDNESS_RANGE = 11


def build_filter_graph(
    *,
    trim: tuple[float, float],
    spec: PlatformSpec,
    look: Look,
    audio: Audio,
    brand: BrandSpec,
    lut_path: str | None,
    has_bgm: bool,
    overlays: str | None = None,
    crop_x: float | None = None,
    crop_bottom: float = 0.0,
) -> str:
    start, end = trim
    length = end - start
    w, h = spec.width, spec.height

    out_label = "vbase" if overlays else "v"
    crop = f"crop='min(iw,ih*{w}/{h})':'min(ih,iw*{h}/{w})'"
    if crop_x is not None:
        crop += f":'max(0,min(iw-ow,{crop_x}*iw-ow/2))':'(ih-oh)/2'"
    keep = f"crop=iw:trunc(ih*{1 - crop_bottom:.4f}/2)*2:0:0," if crop_bottom > 0 else ""
    video = f"[0:v]trim=start={start}:end={end},setpts=PTS-STARTPTS,{keep}{crop},scale={w}:{h},setsar=1"
    if lut_path is None:
        video += f",format=yuv420p[{out_label}]"
    else:
        video += (
            f",split[base][graded];[graded]lut3d=file='{lut_path}'[lut];"
            f"[base][lut]blend=all_expr='A*(1-{look.intensity})+B*{look.intensity}',format=yuv420p[{out_label}]"
        )
    if overlays:
        video += f";{overlays}"

    speech = f"[0:a]atrim=start={start}:end={end},asetpts=PTS-STARTPTS"
    loudnorm = (
        f"loudnorm=I={brand.loudness_lufs}:TP={TRUE_PEAK_DB}:LRA={LOUDNESS_RANGE}"
    )
    if not has_bgm:
        audio_chain = f"{speech},{loudnorm}[a]"
    else:
        bgm = (
            f"[1:a]aloop=loop=-1:size=2147483647,atrim=duration={length},"
            f"asetpts=PTS-STARTPTS,volume={BGM_VOLUME}[bgm]"
        )
        if audio.duck_under_speech:
            audio_chain = (
                f"{speech},asplit[sc][speech];{bgm};"
                f"[bgm][sc]sidechaincompress=threshold=0.05:ratio=8:attack=20:release=400[ducked];"
                f"[speech][ducked]amix=inputs=2:duration=first:normalize=0,{loudnorm}[a]"
            )
        else:
            audio_chain = (
                f"{speech}[speech];{bgm};"
                f"[speech][bgm]amix=inputs=2:duration=first:normalize=0,{loudnorm}[a]"
            )
    return f"{video};{audio_chain}"


def build_command(
    *, src: Path, out: Path, graph: str, bgm: Path | None, fps: int = 30,
    seek: float = 0.0, duration: float | None = None,
) -> list[str]:
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if seek > 0:
        cmd += ["-ss", f"{seek:.3f}"]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-i", str(src)]
    if bgm is not None:
        cmd += ["-i", str(bgm)]
    cmd += [
        "-filter_complex", graph,
        "-map", "[v]", "-map", "[a]",
        "-r", str(fps),
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        str(out),
    ]
    return cmd


def render(
    *,
    src: Path,
    out: Path,
    trim: tuple[float, float],
    spec: PlatformSpec,
    look: Look,
    audio: Audio,
    brand: BrandSpec,
    lut: Path | None,
    bgm: Path | None = None,
    overlays: str | None = None,
    crop_x: float | None = None,
    crop_bottom: float = 0.0,
) -> Path:
    start, end = trim
    graph = build_filter_graph(
        trim=(0, round(end - start, 3)), spec=spec, look=look, audio=audio, brand=brand,
        lut_path=str(lut) if lut is not None else None, has_bgm=bgm is not None,
        overlays=overlays, crop_x=crop_x, crop_bottom=crop_bottom,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        build_command(src=src, out=out, graph=graph, bgm=bgm, seek=start, duration=end - start + 0.1),
        check=True, capture_output=True, text=True,
    )
    return out
