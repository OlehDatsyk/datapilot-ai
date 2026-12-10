"""Natural-language questions. Answers are computed from a fixed dataset version and stored with their results."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.analyst import MAX_QUESTION, answer
from app.db import get_db
from app.deps import WorkspaceContext, get_scoped, workspace_context
from app.models import ChatMessage, Conversation, DatasetVersion, User, utcnow
from app.ratelimit import enforce
from app.routers.datasets import can_delete, clean_name, get_dataset, get_version
from app.schemas import conversation_out, message_out
from app.services import audit
from app.services.files import stored_file
from app.services.processing import ai_context

router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["analyst"])

MAX_MESSAGES = 200


class QuestionIn(BaseModel):
    question: str = Field(min_length=2, max_length=MAX_QUESTION)
    conversation_id: uuid.UUID | None = None
    use_ai: bool = True


@router.post("/datasets/{dataset_id}/ask", status_code=status.HTTP_201_CREATED)
def ask(
    dataset_id: uuid.UUID,
    body: QuestionIn,
    request: Request,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enforce(request, "ask", limit=30, window_seconds=300, subject=str(ctx.user.id))
    dataset = get_dataset(db, ctx, dataset_id)
    version = get_version(db, ctx, dataset)
    question = clean_name(body.question)
    if len(question) < 2:
        raise HTTPException(status_code=422, detail="Write a question.")
    conversation: Conversation | None = None
    if body.conversation_id:
        conversation = get_scoped(db, Conversation, body.conversation_id, ctx, "Conversation")
        if conversation.dataset_id != dataset.id:
            raise HTTPException(status_code=404, detail="Conversation not found")
        count = db.scalar(select(func.count()).select_from(ChatMessage).where(ChatMessage.conversation_id == conversation.id))  # fmt: skip
        if (count or 0) >= MAX_MESSAGES:
            raise HTTPException(status_code=409, detail="This conversation is full. Start a new one.")
    context = ai_context(ctx.workspace, body.use_ai)
    profile = version.profile or {}
    # The connection goes back to the pool: a model call can take a minute.
    db.commit()
    with stored_file(version.storage_key) as path:
        result = answer(question, path, profile, context)
    if conversation is None:
        conversation = Conversation(
            workspace_id=ctx.workspace_id, dataset_id=dataset.id, title=question[:200], created_by=ctx.user.id
        )  # fmt: skip
        db.add(conversation)
        db.flush()
    conversation.updated_at = utcnow()
    message = ChatMessage(
        workspace_id=ctx.workspace_id, conversation_id=conversation.id, question=question, answer=result,
        version_id=version.id, created_by=ctx.user.id,
    )  # fmt: skip
    db.add(message)
    db.commit()
    return {"conversation": conversation_out(conversation), "message": message_out(message, version.number)}


@router.get("/conversations")
def conversations(
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
    dataset_id: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> list[dict[str, Any]]:
    where = [Conversation.workspace_id == ctx.workspace_id]
    if dataset_id:
        where.append(Conversation.dataset_id == dataset_id)
    rows = db.execute(
        select(Conversation, User.email)
        .outerjoin(User, User.id == Conversation.created_by)
        .where(*where)
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
    ).all()
    return [conversation_out(c, email) | {"can_delete": can_delete(ctx, c.created_by)} for c, email in rows]


@router.get("/conversations/{conversation_id}")
def conversation(
    conversation_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    c = get_scoped(db, Conversation, conversation_id, ctx, "Conversation")
    rows = db.execute(
        select(ChatMessage, DatasetVersion.number)
        .outerjoin(DatasetVersion, DatasetVersion.id == ChatMessage.version_id)
        .where(ChatMessage.conversation_id == c.id)
        .order_by(ChatMessage.created_at)
    ).all()
    return conversation_out(c) | {"messages": [message_out(m, number) for m, number in rows]}


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(
    conversation_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> None:
    c = get_scoped(db, Conversation, conversation_id, ctx, "Conversation")
    if not can_delete(ctx, c.created_by):
        raise HTTPException(status_code=403, detail="Only the person who asked or an admin can delete this conversation.")  # fmt: skip
    audit.record(db, "conversation.deleted", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="conversation", target_id=c.id, ip_address=ctx.ip)  # fmt: skip
    db.delete(c)
    db.commit()
