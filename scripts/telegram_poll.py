from __future__ import annotations

import time

from config.logging_config import get_logger
from sebar.approval import telegram

log = get_logger(__name__)

ERROR_BACKOFF_S = 5.0


def poll_once(offset: int | None) -> int | None:
    for update in telegram.get_updates(offset):
        offset = update["update_id"] + 1
        try:
            telegram.handle_update(update)
        except Exception:
            log.exception("failed to handle update %s", update["update_id"])
    return offset


def main() -> None:
    import sebar.celery_app  # noqa: F401  (registers step handlers so `decide` can dispatch)

    offset: int | None = None
    log.info("polling Telegram for updates")
    while True:
        try:
            offset = poll_once(offset)
        except Exception as exc:
            log.error("getUpdates failed: %s", exc)
            time.sleep(ERROR_BACKOFF_S)


if __name__ == "__main__":
    main()
