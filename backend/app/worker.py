"""Standalone background worker: ``python -m app.worker`` (use with EMBEDDED_WORKER=false on the web service).

Jobs live in PostgreSQL (``jobs`` table) and are claimed with SELECT ... FOR UPDATE SKIP LOCKED, so any number
of worker processes can run safely and queued work survives restarts.
"""

from __future__ import annotations

import logging
import signal
import threading

from app.config import get_settings
from app.jobs import Worker
from app.main import RedactingFilter


def main() -> None:
    logging.basicConfig(
        level=get_settings().log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactingFilter())
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    worker = Worker()
    worker.start()
    logging.getLogger("datapilot").info("worker started")
    stop.wait()
    worker.stop()


if __name__ == "__main__":
    main()
