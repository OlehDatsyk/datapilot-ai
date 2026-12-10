"""Reports: created in the background from one dataset version, then readable online or as PDF."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import WorkspaceContext, get_scoped, workspace_context
from app.jobs import enqueue
from app.models import ACTIVE_JOB_STATUSES, Dataset, JobStatus, Report
from app.ratelimit import enforce
from app.routers.datasets import can_delete, clean_name, get_dataset, get_version, send_file
from app.schemas import report_out
from app.services import audit, usage
from app.services.files import work_root
from app.services.reports import choose_columns

router = APIRouter(prefix="/api/workspaces/{workspace_id}/reports", tags=["reports"])


class ReportIn(BaseModel):
    dataset_id: uuid.UUID
    title: str = Field(default="", max_length=200)
    measure: str | None = Field(default=None, max_length=300)
    date: str | None = Field(default=None, max_length=300)
    category: str | None = Field(default=None, max_length=300)
    grain: Literal["auto", "day", "week", "month", "quarter", "year"] = "auto"
    use_ai: bool = True


@router.get("")
def list_reports(
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
    dataset_id: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> list[dict[str, Any]]:
    where = [Report.workspace_id == ctx.workspace_id]
    if dataset_id:
        where.append(Report.dataset_id == dataset_id)
    rows = db.execute(
        select(Report, Dataset.name)
        .join(Dataset, Dataset.id == Report.dataset_id)
        .where(*where)
        .order_by(Report.created_at.desc())
        .limit(limit)
    ).all()
    return [report_out(r, name) | {"can_delete": can_delete(ctx, r.created_by)} for r, name in rows]


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def create(
    body: ReportIn, request: Request, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:  # fmt: skip
    enforce(request, "report", limit=20, window_seconds=600, subject=str(ctx.user.id))
    dataset = get_dataset(db, ctx, body.dataset_id)
    version = get_version(db, ctx, dataset)
    if not version.row_count:
        raise HTTPException(status_code=422, detail="The dataset has no rows to report on.")
    options = body.model_dump(include={"measure", "date", "category", "grain", "use_ai"}, exclude_none=True)
    choose_columns(version.profile or {}, options)  # reject unsuitable columns now, not in the background
    usage.lock_workspace(db, ctx.workspace_id)
    usage.require_job_slot(db, ctx.workspace_id)
    usage.require(db, ctx.workspace_id, usage.REPORTS)
    report = Report(
        workspace_id=ctx.workspace_id, dataset_id=dataset.id, version_id=version.id,
        title=clean_name(body.title) or f"Report: {dataset.name}"[:200], options=options, created_by=ctx.user.id,
    )  # fmt: skip
    db.add(report)
    db.flush()
    enqueue(db, ctx.workspace_id, "report", report.id)
    audit.record(db, "report.created", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="report", target_id=report.id, details={"title": report.title}, ip_address=ctx.ip)  # fmt: skip
    db.commit()
    return report_out(report, dataset.name) | {"can_delete": True}


@router.get("/{report_id}")
def get_report(
    report_id: uuid.UUID, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    report = get_scoped(db, Report, report_id, ctx, "Report")
    name = db.scalar(select(Dataset.name).where(Dataset.id == report.dataset_id))
    return report_out(report, name, full=True) | {"can_delete": can_delete(ctx, report.created_by)}


@router.get("/{report_id}/pdf")
def get_pdf(
    report_id: uuid.UUID,
    request: Request,
    tasks: BackgroundTasks,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> FileResponse:
    from app.services.report_pdf import render_pdf

    enforce(request, "export", limit=30, window_seconds=300, subject=str(ctx.user.id))
    report = get_scoped(db, Report, report_id, ctx, "Report")
    if report.status != JobStatus.COMPLETED.value or not report.content:
        raise HTTPException(status_code=409, detail="This report is not ready yet.")
    audit.record(db, "report.exported", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="report", target_id=report.id, ip_address=ctx.ip)  # fmt: skip
    db.commit()
    folder = Path(tempfile.mkdtemp(prefix="job-", dir=work_root()))
    try:
        render_pdf(report.title, report.content, folder / "report.pdf")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return send_file(tasks, folder, folder / "report.pdf", f"{report.title}.pdf", "application/pdf")


@router.delete("/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_report(
    report_id: uuid.UUID, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> None:
    report = get_scoped(db, Report, report_id, ctx, "Report")
    if not can_delete(ctx, report.created_by):
        raise HTTPException(status_code=403, detail="Only the person who created this report or an admin can delete it.")  # fmt: skip
    if report.status in ACTIVE_JOB_STATUSES:
        raise HTTPException(status_code=409, detail="This report is still being created.")
    audit.record(db, "report.deleted", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="report", target_id=report.id, details={"title": report.title}, ip_address=ctx.ip)  # fmt: skip
    db.delete(report)
    db.commit()
