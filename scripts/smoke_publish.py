from __future__ import annotations

import argparse
import sys
from pathlib import Path

from config.settings import settings

TITLE = "Tes koneksi Sebar"
BODY = "Video uji koneksi otomatis."
TAGS = ["#sebar", "#tes", "#uji"]


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="smoke_publish")
    parser.add_argument("platform", choices=["youtube", "instagram"])
    parser.add_argument("file", type=Path)
    parser.add_argument("--confirm-real-upload", action="store_true")
    parser.add_argument("--instagram-is-public", action="store_true")
    args = parser.parse_args(argv)

    if settings.dry_run:
        print("DRY_RUN is on, nothing to test. Run with DRY_RUN=false in front of the command.")
        return 2
    if not args.confirm_real_upload:
        print("Refused: add --confirm-real-upload to upload for real.")
        return 2
    if not args.file.is_file():
        print(f"Refused: file not found: {args.file}")
        return 2

    if args.platform == "youtube":
        if settings.youtube_privacy != "private":
            print("Refused: YOUTUBE_PRIVACY must be 'private' for a smoke test.")
            return 2
        from sebar.publish.youtube import upload_short

        external_id = upload_short(file_path=args.file, title=TITLE, description=BODY, hashtags=TAGS)
    else:
        if not args.instagram_is_public:
            print("Refused: an Instagram Reel is public at once. Add --instagram-is-public to accept that.")
            return 2
        from sebar.publish.instagram import publish_reel

        external_id = publish_reel(file_path=args.file, caption=BODY, hashtags=TAGS)

    print(f"Uploaded to {args.platform}: {external_id}")
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
