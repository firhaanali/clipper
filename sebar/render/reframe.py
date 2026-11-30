from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from pathlib import Path

from config.logging_config import get_logger

SAMPLES = 16
MIN_HIT_RATE = 0.3
DETECT_WIDTH = 640
MOTION_GAP_FRAMES = 4
SAME_FACE_DISTANCE = 0.12
SEAM_SIGMA = 6.0
SEAM_MARGIN = 0.05
PANEL_INSET = 0.012

log = get_logger(__name__)


@dataclass
class FaceTrack:
    centers: list[float] = field(default_factory=list)
    motion: float = 0.0

    @property
    def center(self) -> float:
        return statistics.median(self.centers)

    @property
    def hits(self) -> int:
        return len(self.centers)

    def add(self, center: float, motion: float) -> None:
        self.centers.append(center)
        self.motion += motion


def track_faces(tracks: list[FaceTrack], center: float, motion: float) -> None:
    near = [t for t in tracks if abs(t.center - center) < SAME_FACE_DISTANCE]
    if near:
        min(near, key=lambda t: abs(t.center - center)).add(center, motion)
    else:
        tracks.append(FaceTrack())
        tracks[-1].add(center, motion)


def pick_speaker(tracks: list[FaceTrack], samples: int) -> float | None:
    steady = [t for t in tracks if t.hits >= samples * MIN_HIT_RATE]
    if not steady:
        return None
    return round(max(steady, key=lambda t: t.motion / t.hits).center, 4)


def find_seams(edge_profile) -> list[float]:
    import numpy as np

    width = len(edge_profile)
    cutoff = edge_profile.mean() + SEAM_SIGMA * edge_profile.std()
    seams: list[float] = []
    for col in np.flatnonzero(edge_profile > cutoff):
        pos = float(col / width)
        if SEAM_MARGIN < pos < 1 - SEAM_MARGIN and not (
            seams and pos - seams[-1] < SEAM_MARGIN
        ):
            seams.append(pos)
    return seams


def fit_in_panel(center: float, seams: list[float], crop_width: float) -> float:
    edges = [0.0, *seams, 1.0]
    left, right = next((a, b) for a, b in zip(edges, edges[1:]) if a <= center <= b)
    if seams:
        left = left + PANEL_INSET if left > 0 else left
        right = right - PANEL_INSET if right < 1 else right
    if right - left <= crop_width:
        return round((left + right) / 2, 4)
    return round(min(max(center, left + crop_width / 2), right - crop_width / 2), 4)


def face_center_x(
    src: Path,
    start: float,
    end: float,
    samples: int = SAMPLES,
    out_aspect: float = 9 / 16,
    crop_bottom: float = 0.0,
) -> float | None:
    import cv2
    import numpy as np

    cascade = cv2.CascadeClassifier(
        cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    )
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise FileNotFoundError(f"cannot open {src}")

    def gray_frame():
        ok, frame = cap.read()
        if not ok:
            return None
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (DETECT_WIDTH, int(h * DETECT_WIDTH / w)))
        return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

    tracks: list[FaceTrack] = []
    edge_profile = None
    try:
        step = (end - start) / samples
        for i in range(samples):
            cap.set(cv2.CAP_PROP_POS_MSEC, (start + step * (i + 0.5)) * 1000)
            first = gray_frame()
            for _ in range(MOTION_GAP_FRAMES - 1):
                cap.grab()
            second = gray_frame()
            if first is None or second is None:
                continue
            first_shape = first.shape
            rows = first[: int(first.shape[0] * (1 - crop_bottom))].astype(np.int16)
            profile = np.abs(np.diff(rows, axis=1)).mean(axis=0)
            edge_profile = (
                profile if edge_profile is None else np.minimum(edge_profile, profile)
            )
            faces = cascade.detectMultiScale(
                first, scaleFactor=1.1, minNeighbors=6, minSize=(40, 40)
            )
            for x, y, fw, fh in faces:
                mouth = (
                    slice(y + int(fh * 0.65), y + fh),
                    slice(x + int(fw * 0.2), x + int(fw * 0.8)),
                )
                motion = float(cv2.absdiff(first[mouth], second[mouth]).mean())
                track_faces(tracks, (x + fw / 2) / DETECT_WIDTH, motion)
    finally:
        cap.release()
    center = pick_speaker(tracks, samples)
    if center is None:
        log.info(
            "%s %.1f-%.1fs: no steady face in %d samples, center crop",
            src.name,
            start,
            end,
            samples,
        )
        return None
    height, width = first_shape
    crop_width = min(1.0, height * (1 - crop_bottom) * out_aspect / width)
    return fit_in_panel(center, find_seams(edge_profile), crop_width)
