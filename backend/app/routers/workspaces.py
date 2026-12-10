"""Workspaces, members and roles, audit log, usage, and server capabilities."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.providers import provider_status
from app.config import get_settings
from app.data.expressions import FUNCTIONS_HELP
from app.data.ingest import DELIMITERS, ENCODINGS
from app.db import get_db
from app.deps import WorkspaceContext, get_current_user, not_found, require_role, workspace_context
from app.models import AuditEvent, Dataset, DatasetVersion, Membership, Role, User, Workspace
from app.ratelimit import client_ip, enforce
from app.schemas import workspace_out
from app.services import audit, usage
from app.services.storage import delete_quietly
from app.services.workspaces import create_workspace

router = APIRouter(prefix="/api", tags=["workspaces"])

MAX_WORKSPACES_PER_USER = 10


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class WorkspacePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    ai_enabled: bool | None = None
    ai_share_values: bool | None = None


class MemberIn(BaseModel):
    email: EmailStr
    role: Role = Role.MEMBER


class RoleIn(BaseModel):
    role: Role


@router.get("/meta")
def meta() -> dict[str, Any]:
    """Public capabilities and limits of this server. Never includes keys or connection details."""
    s = get_settings()
    return {
        "ai": provider_status(),
        "import": {"encodings": list(ENCODINGS), "delimiters": list(DELIMITERS)},
        "formula_functions": [{"syntax": a, "description": b} for a, b in FUNCTIONS_HELP],
        "limits": {
            "max_upload_mb": s.max_upload_mb,
            "max_rows": s.max_rows,
            "max_columns": s.max_columns,
            "max_transform_steps": s.max_transform_steps,
            "max_versions_per_dataset": s.max_versions_per_dataset,
            "max_datasets": s.max_datasets_per_workspace,
            "max_storage_mb": s.max_storage_mb_per_workspace,
            "uploads_per_day": s.uploads_per_day_per_workspace,
            "reports_per_day": s.reports_per_day_per_workspace,
            "ai_requests_per_day": s.ai_requests_per_day_per_workspace,
        },
    }


@router.get("/workspaces")
def list_workspaces(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Membership.user_id == user.id)
        .order_by(Workspace.created_at)
    ).all()
    return [workspace_out(w, role) for w, role in rows]


@router.post("/workspaces", status_code=status.HTTP_201_CREATED)
def new_workspace(
    body: WorkspaceIn, request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    owned = db.scalar(
        select(func.count()).where(Membership.user_id == user.id, Membership.role == Role.OWNER.value)
    )
    if (owned or 0) >= MAX_WORKSPACES_PER_USER:
        raise HTTPException(
            status_code=409, detail=f"You can own at most {MAX_WORKSPACES_PER_USER} workspaces."
        )
    ws = create_workspace(db, user, body.name)
    audit.record(db, "workspace.created", workspace_id=ws.id, user_id=user.id, ip_address=client_ip(request))
    db.commit()
    return workspace_out(ws, Role.OWNER.value)


@router.get("/workspaces/{workspace_id}")
def get_workspace(
    ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    ctx.user.last_workspace_id = ctx.workspace_id
    db.commit()
    return {**workspace_out(ctx.workspace, ctx.role.value), "usage": usage.summary(db, ctx.workspace_id)}


@router.patch("/workspaces/{workspace_id}")
def update_workspace(
    body: WorkspacePatch,
    ctx: WorkspaceContext = Depends(require_role(Role.ADMIN)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if body.name is not None:
        ctx.workspace.name = " ".join(body.name.split())[:120]
        changes["name"] = ctx.workspace.name
    if body.ai_enabled is not None:
        ctx.workspace.ai_enabled = body.ai_enabled
        changes["ai_enabled"] = body.ai_enabled
    if body.ai_share_values is not None:
        ctx.workspace.ai_share_values = body.ai_share_values
        changes["ai_share_values"] = body.ai_share_values
    audit.record(
        db,
        "workspace.updated",
        workspace_id=ctx.workspace_id,
        user_id=ctx.user.id,
        details=changes,
        ip_address=ctx.ip,
    )
    db.commit()
    return workspace_out(ctx.workspace, ctx.role.value)


@router.delete("/workspaces/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workspace(
    ctx: WorkspaceContext = Depends(require_role(Role.OWNER)), db: Session = Depends(get_db)
) -> None:
    keys = list(db.scalars(select(Dataset.original_key).where(Dataset.workspace_id == ctx.workspace_id)))
    keys += db.scalars(
        select(DatasetVersion.storage_key).where(DatasetVersion.workspace_id == ctx.workspace_id)
    ).all()
    audit.record(
        db,
        "workspace.deleted",
        user_id=ctx.user.id,
        details={"workspace_id": str(ctx.workspace_id)},
        ip_address=ctx.ip,
    )
    db.delete(ctx.workspace)
    db.commit()
    delete_quietly(keys)


# --------------------------------------------------------------------------- members


def _members(db: Session, workspace_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == workspace_id)
        .order_by(Membership.created_at)
    ).all()
    return [
        {
            "id": m.id,
            "user_id": u.id,
            "email": u.email,
            "full_name": u.full_name,
            "role": m.role,
            "created_at": m.created_at,
        }
        for m, u in rows
    ]


@router.get("/workspaces/{workspace_id}/members")
def list_members(
    ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    return _members(db, ctx.workspace_id)


@router.post("/workspaces/{workspace_id}/members", status_code=status.HTTP_201_CREATED)
def add_member(
    body: MemberIn,
    request: Request,
    ctx: WorkspaceContext = Depends(require_role(Role.ADMIN)),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    enforce(request, "add-member", limit=30, window_seconds=3600, subject=str(ctx.user.id))
    if body.role != Role.MEMBER and not ctx.at_least(Role.OWNER):
        raise HTTPException(status_code=403, detail="Only an owner can add admins or owners.")
    count = db.scalar(select(func.count()).where(Membership.workspace_id == ctx.workspace_id)) or 0
    if count >= get_settings().max_members_per_workspace:
        raise HTTPException(status_code=409, detail="This workspace reached its member limit.")
    user = db.scalar(select(User).where(func.lower(User.email) == body.email.lower()))
    if user is None:
        raise HTTPException(
            status_code=404,
            detail="No DataPilot account uses that email. Ask the person to register first.",
        )
    if db.scalar(
        select(Membership.id).where(
            Membership.workspace_id == ctx.workspace_id, Membership.user_id == user.id
        )
    ):
        raise HTTPException(status_code=409, detail="That person is already a member.")
    db.add(Membership(workspace_id=ctx.workspace_id, user_id=user.id, role=body.role.value))
    audit.record(
        db, "member.added", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="user",
        target_id=user.id, details={"role": body.role.value}, ip_address=ctx.ip,
    )  # fmt: skip
    db.commit()
    return _members(db, ctx.workspace_id)


def _get_membership(db: Session, ctx: WorkspaceContext, membership_id: uuid.UUID) -> Membership:
    m = db.scalar(
        select(Membership).where(Membership.id == membership_id, Membership.workspace_id == ctx.workspace_id)
    )
    if m is None:
        raise not_found("Member")
    return m


def _owner_count(db: Session, workspace_id: uuid.UUID) -> int:
    return (
        db.scalar(
            select(func.count()).where(
                Membership.workspace_id == workspace_id, Membership.role == Role.OWNER.value
            )
        )
        or 0
    )


@router.patch("/workspaces/{workspace_id}/members/{membership_id}")
def change_role(
    membership_id: uuid.UUID,
    body: RoleIn,
    ctx: WorkspaceContext = Depends(require_role(Role.ADMIN)),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    m = _get_membership(db, ctx, membership_id)
    if not ctx.at_least(Role.OWNER) and (m.role != Role.MEMBER.value or body.role != Role.MEMBER):
        raise HTTPException(status_code=403, detail="Only an owner can change admin or owner roles.")
    if m.role == Role.OWNER.value and body.role != Role.OWNER and _owner_count(db, ctx.workspace_id) <= 1:
        raise HTTPException(status_code=409, detail="A workspace must keep at least one owner.")
    old = m.role
    m.role = body.role.value
    audit.record(
        db, "member.role_changed", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="user",
        target_id=m.user_id, details={"from": old, "to": m.role}, ip_address=ctx.ip,
    )  # fmt: skip
    db.commit()
    return _members(db, ctx.workspace_id)


@router.delete("/workspaces/{workspace_id}/members/{membership_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    membership_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> None:
    m = _get_membership(db, ctx, membership_id)
    leaving_self = m.user_id == ctx.user.id
    if not leaving_self:
        if not ctx.at_least(Role.ADMIN):
            raise HTTPException(status_code=403, detail="This action requires the Admin role or higher.")
        if m.role != Role.MEMBER.value and not ctx.at_least(Role.OWNER):
            raise HTTPException(status_code=403, detail="Only an owner can remove admins or owners.")
    if m.role == Role.OWNER.value and _owner_count(db, ctx.workspace_id) <= 1:
        raise HTTPException(status_code=409, detail="A workspace must keep at least one owner.")
    audit.record(
        db, "member.removed", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="user",
        target_id=m.user_id, ip_address=ctx.ip,
    )  # fmt: skip
    db.delete(m)
    db.commit()


# --------------------------------------------------------------------------- audit and usage


@router.get("/workspaces/{workspace_id}/audit")
def audit_log(
    ctx: WorkspaceContext = Depends(require_role(Role.ADMIN)),
    db: Session = Depends(get_db),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=100_000),
) -> dict[str, Any]:
    total = db.scalar(select(func.count()).where(AuditEvent.workspace_id == ctx.workspace_id)) or 0
    rows = db.execute(
        select(AuditEvent, User.email)
        .outerjoin(User, User.id == AuditEvent.user_id)
        .where(AuditEvent.workspace_id == ctx.workspace_id)
        .order_by(AuditEvent.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {
        "total": total,
        "items": [
            {
                "id": e.id,
                "action": e.action,
                "actor": email,
                "target_type": e.target_type,
                "target_id": e.target_id,
                "details": e.details,
                "ip_address": e.ip_address,
                "created_at": e.created_at,
            }
            for e, email in rows
        ],
    }


@router.get("/workspaces/{workspace_id}/usage")
def get_usage(
    ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return usage.summary(db, ctx.workspace_id)
