"""Durable background jobs on PostgreSQL.

* Jobs are rows in ``jobs``; a worker claims one with ``SELECT ... FOR UPDATE SKIP LOCKED``, so several worker
  threads or processes never take the same job. Nothing is held only in memory: a restart loses no work.
* A heartbeat thread refreshes ``heartbeat_at``. Jobs whose heartbeat stops (crash, deploy, out of memory) are
  queued again after ``JOB_STALE_MINUTES``, up to ``JOB_MAX_ATTEMPTS``.
* Problems with the user's data fail the job at once with a clear message; storage and database interruptions
  are retried.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.data.frames import DataError
from app.db import session_scope
from app.models import Dataset, DatasetVersion, Job, JobStatus, Report, utcnow
from app.services import processing
from app.services.files import clean_stale_scratch
from app.services.redaction import redact_text
from app.services.storage import StorageError

log = logging.getLogger("datapilot.worker")

HANDLERS: dict[str, Callable[[uuid.UUID], None]] = {
    "import": processing.run_import,
    "transform": processing.run_transform,
    "report": processing.run_report,
}
TARGETS: dict[str, Any] = {"import": DatasetVersion, "transform": DatasetVersion, "report": Report}
RETRY_SECONDS = 15


def enqueue(db: Session, workspace_id: uuid.UUID, kind: str, target_id: uuid.UUID) -> Job:
    job = Job(
        workspace_id=workspace_id, kind=kind, target_id=target_id, max_attempts=get_settings().job_max_attempts
    )  # fmt: skip
    db.add(job)
    return job


def requeue_stale(db: Session) -> int:
    cutoff = utcnow() - timedelta(minutes=get_settings().job_stale_minutes)
    stale = db.scalars(
        select(Job)
        .where(Job.status == JobStatus.RUNNING.value, Job.heartbeat_at < cutoff)
        .with_for_update(skip_locked=True)
    ).all()
    for job in stale:
        target = db.get(TARGETS[job.kind], job.target_id)
        if job.attempts < job.max_attempts:
            job.status, job.run_after, job.locked_by = JobStatus.QUEUED.value, utcnow(), ""
            job.last_error = "Worker stopped responding; queued again."
            if target is not None and target.status == JobStatus.RUNNING.value:
                target.status, target.stage = JobStatus.QUEUED.value, "Queued again after an interruption"
        else:
            job.status, job.finished_at = JobStatus.FAILED.value, utcnow()
            job.last_error = "Worker stopped responding too many times."
            if target is not None and target.status != JobStatus.COMPLETED.value:
                target.status, target.stage, target.finished_at = JobStatus.FAILED.value, "Failed", utcnow()
                target.error = "Processing was interrupted repeatedly. The file may need more memory than this server has."  # fmt: skip
                dataset = db.get(Dataset, target.dataset_id)
                if dataset is not None and dataset.current_version_id is None:
                    dataset.status = JobStatus.FAILED.value
    db.flush()  # so that the claim below sees them
    return len(stale)


def claim(worker_id: str) -> tuple[uuid.UUID, str, uuid.UUID, int, int] | None:
    with session_scope() as db:
        requeue_stale(db)
        job = db.scalar(
            select(Job)
            .where(Job.status == JobStatus.QUEUED.value, Job.run_after <= utcnow())
            .order_by(Job.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        job.status = JobStatus.RUNNING.value
        job.attempts += 1
        job.locked_by = worker_id
        job.heartbeat_at = utcnow()
        return job.id, job.kind, job.target_id, job.attempts, job.max_attempts


def _heartbeat(job_id: uuid.UUID, stop: threading.Event) -> None:
    while not stop.wait(15.0):
        try:
            with session_scope() as db:
                job = db.get(Job, job_id)
                if job is not None:
                    job.heartbeat_at = utcnow()
        except Exception:
            log.warning("heartbeat update failed for job %s", job_id)


def execute(job_id: uuid.UUID, kind: str, target_id: uuid.UUID, attempts: int, max_attempts: int) -> None:
    stop = threading.Event()
    beat = threading.Thread(target=_heartbeat, args=(job_id, stop), daemon=True)
    beat.start()
    error = ""
    retry = False
    try:
        HANDLERS[kind](target_id)
    except processing.TargetGone:
        log.info("job %s (%s): its target was deleted", job_id, kind)
    except DataError as exc:
        error = str(exc)
    except (StorageError, OperationalError):
        log.exception("job %s (%s) was interrupted", job_id, kind)
        error = "The file storage or database was not available. Please try again."
        retry = attempts < max_attempts
    except MemoryError:
        log.exception("job %s (%s) ran out of memory", job_id, kind)
        error = "The file needs more memory than this server has. Split it and try again."
    except Exception:
        log.exception("job %s (%s) crashed", job_id, kind)
        error = "Internal error while processing. The details were logged on the server."
    finally:
        stop.set()
        beat.join(timeout=5)

    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is not None:
            job.last_error = redact_text(error)[:2000]
            job.locked_by = ""
            if retry:
                job.status = JobStatus.QUEUED.value
                job.run_after = utcnow() + timedelta(seconds=RETRY_SECONDS * attempts)
            else:
                job.status = JobStatus.FAILED.value if error else JobStatus.COMPLETED.value
                job.finished_at = utcnow()
        if retry:
            target = db.get(TARGETS[kind], target_id)
            if target is not None:
                target.status, target.stage = JobStatus.QUEUED.value, "Waiting to try again"
    if error and not retry:
        processing.mark_failed(TARGETS[kind], target_id, error)


def run_once(worker_id: str = "inline") -> bool:
    """Claim and run one job. Returns False when the queue is empty (used by tests)."""
    claimed = claim(worker_id)
    if claimed is None:
        return False
    execute(*claimed)
    return True


class Worker:
    def __init__(self, concurrency: int | None = None) -> None:
        self.concurrency = max(1, concurrency or get_settings().worker_concurrency)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}"

    def start(self) -> None:
        clean_stale_scratch()
        for i in range(self.concurrency):
            t = threading.Thread(
                target=self._loop, args=(f"{self.worker_id}-{i}",), name=f"worker-{i}", daemon=True
            )
            t.start()
            self._threads.append(t)
        log.info("worker started (%d thread(s))", self.concurrency)

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=10)

    def _loop(self, worker_id: str) -> None:
        poll = get_settings().worker_poll_seconds
        while not self._stop.is_set():
            try:
                claimed = claim(worker_id)
            except Exception:
                log.warning("could not poll the job queue; retrying")
                self._stop.wait(10)
                continue
            if claimed is None:
                self._stop.wait(poll)
                continue
            try:
                execute(*claimed)
            except Exception:
                # The job row keeps its heartbeat timestamp, so it is picked up again as stale.
                log.exception("could not record the outcome of a job")
                self._stop.wait(5)
