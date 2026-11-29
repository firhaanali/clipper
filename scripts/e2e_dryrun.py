from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from collections import deque
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from unittest.mock import patch

repo_root = Path(__file__).resolve().parent.parent
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db.session
from config.settings import settings
from db.models import Base, Video
from db.session import get_session
from sebar.analysis.transcribe import TranscriptResult
from sebar.approval.auto import auto_approve
from sebar.engine import _BY_STATUS, execute_step
from sebar.ingest.archive import archive_finished
from sebar.ingest.drive import DriveFile
from sebar.ingest.scan import scan_folder
from sebar.llm.adapter import LLMResponse
from sebar.publish.shopee_pack import export_shopee_packs
from sebar.specs import CampaignSpec

SOURCE_S = 40
SENTENCE_WORDS = 10
WORD_S = 0.5
REQUIRED_TEXT = "#demo @creator"
CAMPAIGN = CampaignSpec(
    name="Demo",
    drive_folder_id="folder_demo",
    min_duration_s=8,
    max_duration_s=20,
    max_clips=2,
    required_text=REQUIRED_TEXT,
)


def fake_words() -> list[dict]:
    words, t, n = [], 0.0, 0
    while t + WORD_S <= SOURCE_S:
        n += 1
        text = f"kata{n}." if n % SENTENCE_WORDS == 0 else f"kata{n}"
        words.append({"word": text, "start": t, "end": t + WORD_S - 0.1})
        t += WORD_S
    return words


class FakeLLM:
    def complete(self, system: str, user: str) -> LLMResponse:
        clips = [
            {
                "start_sentence": a,
                "end_sentence": b,
                "score": s,
                "reason": "momen jelas",
                "hook": "Simak ini",
                "title": f"Klip {a}",
                "caption": "Caption klip",
                "hashtags": ["#tips", "#viral", "#fyp"],
                "highlight": ["kata1"],
            }
            for a, b, s in ((0, 1, 80), (4, 5, 65))
        ]
        return LLMResponse(
            json.dumps({"clips": clips}), "fake", "fake-model", 100, 50, 0.001
        )


def run_dryrun_pipeline(
    num_videos: int = 2, verbose: bool = True, restore_session: bool = True
) -> tuple[bool, dict[str, Any]]:
    if not settings.dry_run:
        raise RuntimeError("settings.dry_run must be True")
    tmp = Path(tempfile.mkdtemp(prefix="clipper_e2e_"))
    queue: deque = deque()
    sent: list[tuple] = []
    moved: list[tuple] = []
    times: dict[str, float] = {}
    orig_session = db.session.SessionLocal

    def enqueue(video_id, status):
        queue.append((video_id, status))
        return status in _BY_STATUS

    def drain() -> None:
        while queue:
            video_id, status = queue.popleft()
            step = _BY_STATUS.get(status)
            if step is not None:
                execute_step(video_id, step.name)

    def timed(name, fn):
        t0 = time.time()
        out = fn()
        times[name] = round(time.time() - t0, 2)
        return out

    sources = tmp / "drive"
    sources.mkdir()
    files = []
    for i in range(1, num_videos + 1):
        path = sources / f"episode{i}.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc2=size=1280x720:rate=30:duration={SOURCE_S}",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={300 + i * 50}:duration={SOURCE_S}",
                "-shortest",
                str(path),
            ],
            check=True,
        )
        files.append(
            DriveFile(
                id=f"drive{i}", name=path.name, md5=f"md5-{i}", size=path.stat().st_size
            )
        )
    by_id = {f.id: sources / f.name for f in files}

    try:
        eng = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(eng)
        db.session.SessionLocal = sessionmaker(
            bind=eng, autoflush=False, expire_on_commit=False
        )

        with ExitStack() as stack:
            p = lambda target, value: stack.enter_context(patch(target, value))
            p("config.settings.settings.media_dir", str(tmp / "media"))
            p("config.settings.settings.approval_mode", "auto")
            p("config.settings.settings.youtube_api_upload", False)
            p("config.settings.settings.pack_drive_folder", "")
            p("config.settings.settings.dry_run", True)
            p("config.settings.settings.drive_done_folder_id", "folder_done")
            for mod in (
                "sebar.ingest.scan",
                "sebar.handlers.analyze",
                "sebar.handlers.segment",
                "sebar.publish.shopee_pack",
                "sebar.approval.auto",
            ):
                p(f"{mod}.load_campaigns", lambda: {"DEMO": CAMPAIGN})
            p(
                "sebar.ingest.drive.list_videos",
                lambda folder_id: files if folder_id == "folder_demo" else [],
            )
            p(
                "sebar.ingest.drive.download",
                lambda file_id, dest: shutil.copyfile(by_id[file_id], dest),
            )
            p(
                "sebar.ingest.drive.move_file",
                lambda file_id, folder: moved.append((file_id, folder)),
            )
            p(
                "sebar.handlers.analyze.transcribe",
                lambda path, language: TranscriptResult(
                    language=language,
                    srt="",
                    words=fake_words(),
                    duration_s=float(SOURCE_S),
                ),
            )
            p("sebar.segment.select.get_provider", lambda: FakeLLM())
            p("sebar.publish.shopee_pack.send_video", lambda *a, **k: sent.append(("video", a, k)))
            p("sebar.publish.shopee_pack.send_message", lambda *a, **k: sent.append(("message", a, k)))
            for mod in (
                "sebar.engine",
                "sebar.ingest.scan",
                "sebar.approval.decide",
                "sebar.handlers.segment",
            ):
                p(f"{mod}.dispatch_next", enqueue)

            timed("ingest", scan_folder)
            timed("transcribe+segment+render+qc", drain)
            decisions = timed("auto approve", auto_approve)
            with get_session() as s:
                clips = s.execute(
                    select(Video.id, Video.clip_score)
                    .where(Video.parent_id.is_not(None))
                    .order_by(Video.id)
                ).all()
            clip_ids = [vid for vid, _ in clips]
            rejected = {vid for vid, score in clips if score < CAMPAIGN.auto_approve_score}
            timed("decide", drain)
            packs = timed("packs", export_shopee_packs)
            timed("archive", archive_finished)

        with get_session() as s:
            videos = s.scalars(select(Video).order_by(Video.id)).all()
            rows = [
                {
                    "id": v.id,
                    "parent": v.parent_id,
                    "status": v.status.value,
                    "clip": f"{v.clip_start}-{v.clip_end}" if v.parent_id else "",
                    "score": v.clip_score,
                }
                for v in videos
            ]

        media = tmp / "media"
        pack_texts = list(media.glob("*_ready/*/v1.txt"))
        checks = {
            "sources segmented": all(
                r["status"] == "segmented" for r in rows if r["parent"] is None
            ),
            "two clips per source": len(clip_ids) == 2 * num_videos,
            "every clip decided by score": decisions == len(clip_ids)
            and 0 < len(rejected) < len(clip_ids),
            "approved clips completed": all(
                r["status"] == "completed"
                for r in rows
                if r["parent"] and r["id"] not in rejected
            ),
            "low-score clips closed": all(
                r["status"] == "closed" for r in rows if r["id"] in rejected
            ),
            "youtube+tiktok pack per approved clip": packs
            == 2 * (len(clip_ids) - len(rejected))
            == len(pack_texts),
            "campaign text in every pack": all(
                t.read_text().rstrip().endswith(REQUIRED_TEXT) for t in pack_texts
            ),
            "sources archived": sorted(f for f, _ in moved)
            == sorted(f.id for f in files),
        }
        summary = {"videos": rows, "checks": checks, "stages": times}
        if verbose:
            print(f"{'id':>3} {'parent':>6} {'status':<18} {'clip':<14} score")
            for r in rows:
                print(
                    f"{r['id']:>3} {r['parent'] or ''!s:>6} {r['status']:<18} {r['clip']:<14} {r['score'] or ''}"
                )
            for name, ok in checks.items():
                print(f"{'OK  ' if ok else 'FAIL'} {name}")
            print("seconds per stage:", times)
        return all(checks.values()), summary
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if restore_session:
            db.session.SessionLocal = orig_session


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--videos", type=int, default=2)
    ok, _ = run_dryrun_pipeline(num_videos=parser.parse_args().videos)
    sys.exit(0 if ok else 1)
