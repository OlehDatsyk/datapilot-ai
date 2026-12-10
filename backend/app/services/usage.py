"""Per-workspace usage: daily counters (uploads, reports, AI requests) and storage/dataset quotas, enforced
before work is queued or a paid AI call is made."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import MB, get_settings
from app.models import ACTIVE_JOB_STATUSES, Dataset, DatasetVersion, Job, UsageCounter

UPLOADS = "uploads"
REPORTS = "reports"
AI_REQUESTS = "ai_requests"
LABELS = {UPLOADS: "uploads", REPORTS: "reports", AI_REQUESTS: "AI requests"}


def today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def limit_for(kind: str) -> int:
    s = get_settings()
    return {
        UPLOADS: s.uploads_per_day_per_workspace,
        REPORTS: s.reports_per_day_per_workspace,
        AI_REQUESTS: s.ai_requests_per_day_per_workspace,
    }[kind]


def used(db: Session, workspace_id: uuid.UUID, kind: str) -> int:
    value = db.scalar(
        select(UsageCounter.count).where(
            UsageCounter.workspace_id == workspace_id, UsageCounter.kind == kind, UsageCounter.day == today()
        )
    )
    return int(value or 0)


def consume(db: Session, workspace_id: uuid.UUID, kind: str, amount: int = 1) -> bool:
    """Atomically add ``amount`` if it stays within today's limit. Returns False when the limit is reached."""
    limit = limit_for(kind)
    if amount > limit:
        return False
    stmt = (
        insert(UsageCounter)
        .values(id=uuid.uuid4(), workspace_id=workspace_id, kind=kind, day=today(), count=amount)
        .on_conflict_do_update(
            constraint="uq_usage_counter",
            set_={"count": UsageCounter.count + amount},
            where=UsageCounter.count + amount <= limit,
        )
        .returning(UsageCounter.count)
    )
    return db.execute(stmt).scalar() is not None


def require(db: Session, workspace_id: uuid.UUID, kind: str) -> None:
    if not consume(db, workspace_id, kind):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"This workspace reached its daily limit of {limit_for(kind)} {LABELS[kind]}. "
            "It resets at midnight UTC.",
        )


def storage_bytes(db: Session, workspace_id: uuid.UUID) -> int:
    originals = db.scalar(
        select(func.coalesce(func.sum(Dataset.original_size), 0)).where(Dataset.workspace_id == workspace_id)
    )
    versions = db.scalar(
        select(func.coalesce(func.sum(DatasetVersion.size_bytes), 0)).where(
            DatasetVersion.workspace_id == workspace_id
        )
    )
    return int(originals or 0) + int(versions or 0)


def dataset_count(db: Session, workspace_id: uuid.UUID) -> int:
    return int(
        db.scalar(select(func.count()).select_from(Dataset).where(Dataset.workspace_id == workspace_id)) or 0
    )


def lock_workspace(db: Session, workspace_id: uuid.UUID) -> None:
    """Serialise quota checks for one workspace until the transaction ends, so that parallel requests cannot
    all pass the same check."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"quota:{workspace_id}"})


def require_storage(db: Session, workspace_id: uuid.UUID, extra_bytes: int = 0) -> None:
    limit = get_settings().max_storage_mb_per_workspace * MB
    if storage_bytes(db, workspace_id) + extra_bytes > limit:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This workspace would exceed its storage limit of {limit // MB} MB. "
            "Delete datasets or old versions first.",
        )


def require_job_slot(db: Session, workspace_id: uuid.UUID) -> None:
    active = db.scalar(
        select(func.count())
        .select_from(Job)
        .where(Job.workspace_id == workspace_id, Job.status.in_(ACTIVE_JOB_STATUSES))
    )
    limit = get_settings().max_active_jobs_per_workspace
    if int(active or 0) >= limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"This workspace already has {limit} tasks in progress. Wait for one to finish.",
        )


def summary(db: Session, workspace_id: uuid.UUID) -> dict[str, Any]:
    s = get_settings()
    out: dict[str, Any] = {
        kind: {"used": used(db, workspace_id, kind), "limit": limit_for(kind)}
        for kind in (UPLOADS, REPORTS, AI_REQUESTS)
    }
    out["datasets"] = {"used": dataset_count(db, workspace_id), "limit": s.max_datasets_per_workspace}
    out["storage_bytes"] = {
        "used": storage_bytes(db, workspace_id),
        "limit": s.max_storage_mb_per_workspace * MB,
    }
    return out
