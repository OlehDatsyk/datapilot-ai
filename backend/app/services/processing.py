"""Background work: importing uploads, applying cleaning steps and building reports.

Each function loads what it needs in a short transaction, works on files without holding a database
connection, and publishes the result in one final transaction. A version or report therefore appears complete
or not at all, and a job that runs twice (after a crash) simply redoes the work.
"""

from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.analyst import AIContext
from app.ai.providers import AINotConfigured, get_provider
from app.config import MB, get_settings
from app.data.frames import DataError, columns_meta, scan
from app.data.ingest import ImportOptions, import_file
from app.data.profile import build_profile
from app.data.transform import parse_operations, run_steps
from app.db import session_scope
from app.models import Dataset, DatasetVersion, JobStatus, Report, Workspace, utcnow
from app.services import usage
from app.services.files import scratch, stored_file
from app.services.storage import delete_quietly, get_storage

log = logging.getLogger("datapilot.processing")


class TargetGone(Exception):
    """The dataset or report was deleted while its job was queued or running."""


class Progress:
    """Writes progress to the target row at most once per second."""

    def __init__(self, model: Any, target_id: uuid.UUID) -> None:
        self.model, self.target_id = model, target_id
        self._last = 0.0

    def __call__(self, percent: int, stage: str) -> None:
        now = time.monotonic()
        if now - self._last < 1.0:
            return
        self._last = now
        with session_scope() as db:
            row = db.get(self.model, self.target_id)
            if row is None:
                raise TargetGone
            row.progress, row.stage = max(0, min(99, percent)), stage[:200]


def ai_context(workspace: Workspace, use_ai: bool = True) -> AIContext:
    """What AI may do for this workspace right now. Booking a request commits in its own transaction."""
    if not use_ai:
        return AIContext(unavailable="AI was not used for this request.")
    if not workspace.ai_enabled:
        return AIContext(unavailable="AI is switched off for this workspace.")
    try:
        provider = get_provider()
    except AINotConfigured as exc:
        return AIContext(unavailable=exc.message)
    workspace_id = workspace.id

    def consume() -> bool:
        with session_scope() as db:
            return usage.consume(db, workspace_id, usage.AI_REQUESTS)

    return AIContext(provider=provider, share_values=workspace.ai_share_values, consume=consume)


def _start(db: Session, model: Any, target_id: uuid.UUID) -> Any:
    row = db.get(model, target_id)
    if row is None:
        raise TargetGone
    row.status, row.started_at, row.error = JobStatus.RUNNING.value, utcnow(), ""
    row.stage, row.progress = "Starting", 1
    return row


def _publish(version_id: uuid.UUID, path: Path, profile: dict[str, Any], **fields: Any) -> None:
    """Store the Parquet file and make the version current."""
    size = path.stat().st_size
    with session_scope() as db:
        version = db.get(DatasetVersion, version_id)
        if version is None:
            raise TargetGone
        workspace_id = version.workspace_id
        limit = get_settings().max_storage_mb_per_workspace * MB
        if usage.storage_bytes(db, workspace_id) + size > limit:
            raise DataError(
                f"The result does not fit into the workspace's storage limit of {limit // MB} MB."
            )
    key = get_storage().save(path, workspace_id)
    try:
        with session_scope() as db:
            version = db.get(DatasetVersion, version_id, with_for_update=True)
            dataset = db.get(Dataset, version.dataset_id, with_for_update=True) if version else None
            if version is None or dataset is None:
                raise TargetGone
            for name, value in fields.items():
                setattr(version, name, value)
            version.columns = columns_meta(scan(path))
            version.row_count = profile["rows"]
            version.column_count = profile["columns_count"]
            version.profile = profile
            version.storage_key, version.size_bytes = key, size
            version.status, version.stage, version.progress = JobStatus.COMPLETED.value, "Ready", 100
            version.finished_at = utcnow()
            dataset.current_version_id = version.id
            dataset.status = JobStatus.COMPLETED.value
            dataset.row_count, dataset.column_count = version.row_count, version.column_count
            dataset.quality_score = profile["quality"]["score"]
    except BaseException:
        delete_quietly([key])
        raise


def run_import(version_id: uuid.UUID) -> None:
    with session_scope() as db:
        version = _start(db, DatasetVersion, version_id)
        dataset = db.get(Dataset, version.dataset_id)
        if dataset is None:
            raise TargetGone
        dataset.status = JobStatus.RUNNING.value
        original, file_format, options = (
            dataset.original_key,
            dataset.file_format,
            dict(dataset.import_options),
        )
    progress = Progress(DatasetVersion, version_id)
    with scratch() as work:
        source = work / "original"
        get_storage().fetch(original, source)
        result = import_file(source, file_format, work, ImportOptions.from_dict(options), progress)
        source.unlink(missing_ok=True)
        profile = build_profile(result.path, lambda f, s: progress(84 + int(14 * f), s))
        _publish(version_id, result.path, profile, import_notes=result.notes)


def run_transform(version_id: uuid.UUID) -> None:
    with session_scope() as db:
        version = _start(db, DatasetVersion, version_id)
        parent = db.get(DatasetVersion, version.parent_id) if version.parent_id else None
        if parent is None or not parent.storage_key:
            raise DataError("The version these steps were based on no longer exists.")
        key, operations = parent.storage_key, list(version.operations)
    progress = Progress(DatasetVersion, version_id)
    steps = parse_operations(operations)
    with scratch() as work, stored_file(key) as source:
        path, effects = run_steps(
            source, steps, work, lambda i, title: progress(5 + int(60 * i / len(steps)), title)
        )
        profile = build_profile(path, lambda f, s: progress(68 + int(30 * f), s))
        _publish(version_id, path, profile, effects=effects)


def dataset_meta(dataset: Dataset, version: DatasetVersion) -> dict[str, Any]:
    return {
        "id": str(dataset.id),
        "name": dataset.name,
        "original_filename": dataset.original_filename,
        "is_sample": dataset.is_sample,
        "version": version.number,
        "version_note": version.note,
        "rows": version.row_count,
        "columns": version.column_count,
    }


def run_report(report_id: uuid.UUID) -> None:
    from app.services.reports import build_report

    with session_scope() as db:
        report = _start(db, Report, report_id)
        dataset = db.get(Dataset, report.dataset_id)
        version = db.get(DatasetVersion, report.version_id)
        workspace = db.get(Workspace, report.workspace_id)
        if dataset is None or workspace is None:
            raise TargetGone
        if version is None or version.profile is None:
            raise DataError("The dataset version of this report no longer exists.")
        meta = dataset_meta(dataset, version)
        # Import notes belong to the first version but matter for every version built on it.
        first = db.scalar(
            select(DatasetVersion).where(DatasetVersion.dataset_id == dataset.id, DatasetVersion.number == 1)
        )
        meta["import_notes"] = first.import_notes if first else []
        key, profile, options = version.storage_key, version.profile, dict(report.options)
        context = ai_context(workspace, bool(options.get("use_ai", True)))
    progress = Progress(Report, report_id)
    with stored_file(key) as path:
        content = build_report(path, profile, meta, options, context, progress)
    with session_scope() as db:
        report = db.get(Report, report_id)
        if report is None:
            raise TargetGone
        report.content, report.status = content, JobStatus.COMPLETED.value
        report.stage, report.progress, report.finished_at = "Ready", 100, utcnow()


def mark_failed(model: Any, target_id: uuid.UUID, message: str) -> None:
    with session_scope() as db:
        row = db.get(model, target_id)
        if row is None:
            return
        row.status, row.error = JobStatus.FAILED.value, message[:2000]
        row.stage, row.finished_at = "Failed", utcnow()
        if isinstance(row, DatasetVersion):
            dataset = db.get(Dataset, row.dataset_id)
            # A failed cleaning run leaves the dataset on its previous version.
            if dataset is not None and dataset.current_version_id is None:
                dataset.status = JobStatus.FAILED.value
