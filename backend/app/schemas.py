"""API response shapes. Serialisers never include storage keys, password hashes or tokens."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.models import ChatMessage, Conversation, Dataset, DatasetVersion, Report, SavedChart, User, Workspace


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: str
    full_name: str
    last_workspace_id: uuid.UUID | None = None
    created_at: datetime


def user_out(user: User) -> UserOut:
    return UserOut.model_validate(user)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth token type, not a secret
    expires_in: int
    user: UserOut


def workspace_out(w: Workspace, role: str) -> dict[str, Any]:
    return {
        "id": w.id,
        "name": w.name,
        "ai_enabled": w.ai_enabled,
        "ai_share_values": w.ai_share_values,
        "role": role,
        "created_at": w.created_at,
    }


def dataset_out(
    d: Dataset, uploader: str | None = None, job: DatasetVersion | None = None, can_delete: bool = False
) -> dict[str, Any]:
    """``job`` is the newest version that is still being processed or has failed, if any."""
    return {
        "id": d.id,
        "name": d.name,
        "description": d.description,
        "original_filename": d.original_filename,
        "file_format": d.file_format,
        "is_sample": d.is_sample,
        "original_size": d.original_size,
        "original_sha256": d.original_sha256,
        "import_options": d.import_options,
        "status": d.status,
        "row_count": d.row_count,
        "column_count": d.column_count,
        "quality_score": d.quality_score,
        "current_version_id": d.current_version_id,
        "uploaded_by": uploader,
        "can_delete": can_delete,
        "job": version_progress(job) if job else None,
        "created_at": d.created_at,
        "updated_at": d.updated_at,
    }


def version_progress(v: DatasetVersion) -> dict[str, Any]:
    return {
        "version_id": v.id,
        "number": v.number,
        "status": v.status,
        "stage": v.stage,
        "progress": v.progress,
        "error": v.error,
    }


def version_out(v: DatasetVersion, author: str | None = None, *, full: bool = False) -> dict[str, Any]:
    out = {
        "id": v.id,
        "dataset_id": v.dataset_id,
        "number": v.number,
        "parent_id": v.parent_id,
        "note": v.note,
        "status": v.status,
        "stage": v.stage,
        "progress": v.progress,
        "error": v.error,
        "row_count": v.row_count,
        "column_count": v.column_count,
        "size_bytes": v.size_bytes,
        "quality_score": ((v.profile or {}).get("quality") or {}).get("score"),
        "effects": v.effects,
        "operations": v.operations,
        "created_by": author,
        "created_at": v.created_at,
        "finished_at": v.finished_at,
    }
    if full:
        out |= {"columns": v.columns, "import_notes": v.import_notes}
    return out


def chart_out(c: SavedChart, dataset_name: str | None = None, author: str | None = None) -> dict[str, Any]:
    return {
        "id": c.id,
        "dataset_id": c.dataset_id,
        "dataset_name": dataset_name,
        "name": c.name,
        "spec": c.spec,
        "created_by": author,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
    }


def conversation_out(c: Conversation, author: str | None = None) -> dict[str, Any]:
    return {
        "id": c.id,
        "dataset_id": c.dataset_id,
        "title": c.title,
        "created_by": author,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
    }


def message_out(m: ChatMessage, version_number: int | None = None) -> dict[str, Any]:
    return {
        "id": m.id,
        "conversation_id": m.conversation_id,
        "question": m.question,
        "answer": m.answer,
        "version_id": m.version_id,
        "version_number": version_number,
        "created_at": m.created_at,
    }


def report_out(r: Report, dataset_name: str | None = None, *, full: bool = False) -> dict[str, Any]:
    out = {
        "id": r.id,
        "dataset_id": r.dataset_id,
        "dataset_name": dataset_name,
        "version_id": r.version_id,
        "title": r.title,
        "options": r.options,
        "status": r.status,
        "stage": r.stage,
        "progress": r.progress,
        "error": r.error,
        "created_at": r.created_at,
        "finished_at": r.finished_at,
    }
    if full:
        out["content"] = r.content
    return out
