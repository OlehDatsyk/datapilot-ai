"""Chart data, saved charts and chart table downloads."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.data.charts import ChartSpec, chart_table, compute_chart
from app.data.export import table_csv
from app.data.frames import DataError
from app.db import get_db
from app.deps import WorkspaceContext, get_scoped, workspace_context
from app.models import Dataset, SavedChart, User
from app.ratelimit import enforce
from app.routers.datasets import attachment, can_delete, clean_name, get_dataset, get_version, opened
from app.schemas import chart_out
from app.services import audit

router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["charts"])

MAX_CHARTS = 200


class ChartQuery(BaseModel):
    spec: ChartSpec
    version_id: uuid.UUID | None = None


class ChartIn(BaseModel):
    dataset_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    spec: ChartSpec


class ChartPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    spec: ChartSpec | None = None


def _compute(
    db: Session, ctx: WorkspaceContext, dataset_id: uuid.UUID, spec: ChartSpec, version_id: uuid.UUID | None = None
) -> dict[str, Any]:  # fmt: skip
    version = get_version(db, ctx, get_dataset(db, ctx, dataset_id), version_id)
    with opened(db, version) as path:
        return {"version_id": version.id, "version": version.number, **compute_chart(path, spec)}


@router.post("/datasets/{dataset_id}/chart-data")
def chart_data(
    dataset_id: uuid.UUID,
    body: ChartQuery,
    request: Request,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enforce(request, "chart", limit=240, window_seconds=300, subject=str(ctx.user.id))
    return _compute(db, ctx, dataset_id, body.spec, body.version_id)


@router.post("/datasets/{dataset_id}/chart-csv")
def chart_csv(
    dataset_id: uuid.UUID,
    body: ChartQuery,
    request: Request,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> Response:
    enforce(request, "chart", limit=240, window_seconds=300, subject=str(ctx.user.id))
    header, rows = chart_table(_compute(db, ctx, dataset_id, body.spec, body.version_id))
    return Response(
        table_csv(header, rows), media_type="text/csv; charset=utf-8", headers=attachment("chart.csv")
    )


@router.get("/charts")
def list_charts(
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
    dataset_id: uuid.UUID | None = None,
    limit: int = Query(100, ge=1, le=MAX_CHARTS),
) -> list[dict[str, Any]]:
    where = [SavedChart.workspace_id == ctx.workspace_id]
    if dataset_id:
        where.append(SavedChart.dataset_id == dataset_id)
    rows = db.execute(
        select(SavedChart, Dataset.name, User.email)
        .join(Dataset, Dataset.id == SavedChart.dataset_id)
        .outerjoin(User, User.id == SavedChart.created_by)
        .where(*where)
        .order_by(SavedChart.created_at.desc())
        .limit(limit)
    ).all()
    return [
        chart_out(c, name, email) | {"can_delete": can_delete(ctx, c.created_by)} for c, name, email in rows
    ]


@router.post("/charts", status_code=status.HTTP_201_CREATED)
def save_chart(
    body: ChartIn, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    dataset = get_dataset(db, ctx, body.dataset_id)
    count = db.scalar(select(func.count()).select_from(SavedChart).where(SavedChart.workspace_id == ctx.workspace_id)) or 0  # fmt: skip
    if count >= MAX_CHARTS:
        raise HTTPException(
            status_code=409, detail=f"This workspace reached its limit of {MAX_CHARTS} saved charts."
        )
    _compute(db, ctx, dataset.id, body.spec)  # a chart that cannot be drawn is not saved
    chart = SavedChart(
        workspace_id=ctx.workspace_id, dataset_id=dataset.id, name=clean_name(body.name) or "Chart",
        spec=body.spec.model_dump(mode="json", exclude_none=True), created_by=ctx.user.id,
    )  # fmt: skip
    db.add(chart)
    db.flush()
    audit.record(db, "chart.saved", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="chart", target_id=chart.id, details={"name": chart.name}, ip_address=ctx.ip)  # fmt: skip
    db.commit()
    return chart_out(chart, dataset.name, ctx.user.email) | {"can_delete": True}


@router.get("/charts/{chart_id}/data")
def saved_chart_data(
    chart_id: uuid.UUID, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Recomputed from the dataset's current version, so a saved chart never shows stale numbers."""
    chart = get_scoped(db, SavedChart, chart_id, ctx, "Chart")
    try:
        return _compute(db, ctx, chart.dataset_id, ChartSpec(**chart.spec))
    except DataError as exc:
        raise HTTPException(status_code=422, detail=f"This chart no longer fits the dataset: {exc}") from exc


@router.patch("/charts/{chart_id}")
def update_chart(
    chart_id: uuid.UUID, body: ChartPatch, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:  # fmt: skip
    chart = get_scoped(db, SavedChart, chart_id, ctx, "Chart")
    if not can_delete(ctx, chart.created_by):
        raise HTTPException(
            status_code=403, detail="Only the person who saved this chart or an admin can change it."
        )
    if body.spec is not None:
        _compute(db, ctx, chart.dataset_id, body.spec)
        chart.spec = body.spec.model_dump(mode="json", exclude_none=True)
    if body.name is not None:
        chart.name = clean_name(body.name) or chart.name
    db.commit()
    name = db.scalar(select(Dataset.name).where(Dataset.id == chart.dataset_id))
    return chart_out(chart, name) | {"can_delete": True}


@router.delete("/charts/{chart_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_chart(
    chart_id: uuid.UUID, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> None:
    chart = get_scoped(db, SavedChart, chart_id, ctx, "Chart")
    if not can_delete(ctx, chart.created_by):
        raise HTTPException(
            status_code=403, detail="Only the person who saved this chart or an admin can delete it."
        )
    audit.record(db, "chart.deleted", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="chart", target_id=chart.id, details={"name": chart.name}, ip_address=ctx.ip)  # fmt: skip
    db.delete(chart)
    db.commit()
