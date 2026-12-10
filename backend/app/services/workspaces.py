"""Workspace creation helpers."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Membership, Role, User, Workspace


def create_workspace(db: Session, owner: User, name: str) -> Workspace:
    workspace = Workspace(name=" ".join(name.split())[:120] or "My workspace", created_by=owner.id)
    db.add(workspace)
    db.flush()
    db.add(Membership(workspace_id=workspace.id, user_id=owner.id, role=Role.OWNER.value))
    owner.last_workspace_id = workspace.id
    return workspace
