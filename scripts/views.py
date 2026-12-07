from __future__ import annotations

import sys

from sebar.report import build_report, record_views

USAGE = "usage: python -m scripts.views [<clip_id> <tiktok|youtube|instagram> <views>]"


def main(argv: list[str]) -> int:
    if not argv:
        print(build_report())
        return 0
    if len(argv) != 3 or not argv[0].isdigit() or not argv[2].isdigit():
        print(USAGE)
        return 2
    print(record_views(int(argv[0]), argv[1].lower(), int(argv[2])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
