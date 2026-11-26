from __future__ import annotations

from pathlib import Path
import statistics

from config.logging_config import get_logger

SAMPLES = 12
MIN_HIT_RATE = 0.3
DETECT_WIDTH = 640

log = get_logger(__name__)


def face_center_x(src: Path, start: float, end: float, samples: int = SAMPLES) -> float | None:
    import cv2

    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise FileNotFoundError(f"cannot open {src}")
    centers: list[float] = []
    try:
        step = (end - start) / samples
        for i in range(samples):
            cap.set(cv2.CAP_PROP_POS_MSEC, (start + step * (i + 0.5)) * 1000)
            ok, frame = cap.read()
            if not ok:
                continue
            h, w = frame.shape[:2]
            scale = DETECT_WIDTH / w
            gray = cv2.cvtColor(cv2.resize(frame, (DETECT_WIDTH, int(h * scale))), cv2.COLOR_BGR2GRAY)
            faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(40, 40))
            if len(faces):
                x, _, fw, _ = max(faces, key=lambda f: f[2] * f[3])
                centers.append((x + fw / 2) / DETECT_WIDTH)
    finally:
        cap.release()
    if len(centers) < samples * MIN_HIT_RATE:
        log.info("%s %.1f-%.1fs: face found in %d/%d frames, center crop", src.name, start, end, len(centers), samples)
        return None
    return round(statistics.median(centers), 4)
