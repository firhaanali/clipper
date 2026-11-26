from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
if str(scripts_dir) not in sys.path:
    sys.path.insert(0, str(scripts_dir))

from e2e_dryrun import run_dryrun_pipeline


@pytest.mark.slow
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")
def test_e2e_one_source_to_clip_packs():
    success, summary = run_dryrun_pipeline(num_videos=1, verbose=False)
    failed = [name for name, ok in summary["checks"].items() if not ok]
    assert success, f"failed checks: {failed}; videos: {summary['videos']}"
