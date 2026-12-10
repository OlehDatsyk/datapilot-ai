"""Datasets: upload, preview, profile, cleaning, versions, downloads and exports."""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import polars as pl
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import MB, get_settings
from app.data.export import export_csv, export_xlsx
from app.data.frames import (
    DataError,
    collect,
    json_rows,
    query_slot,
    require_columns,
    row_count,
    scan,
    schema_of,
)
from app.data.ingest import DELIMITERS, ENCODINGS, ImportOptions, format_for, validate_file
from app.data.transform import parse_operations, run_steps
from app.db import get_db
from app.deps import WorkspaceContext, get_scoped, not_found, workspace_context
from app.jobs import enqueue
from app.models import ACTIVE_JOB_STATUSES, Dataset, DatasetVersion, JobStatus, Role, User
from app.ratelimit import enforce
from app.schemas import dataset_out, version_out
from app.services import audit, usage
from app.services.files import scratch, stored_file, work_root
from app.services.storage import delete_quietly, get_storage

router = APIRouter(prefix="/api/workspaces/{workspace_id}/datasets", tags=["datasets"])

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "sample_orders.csv"
COPY_CHUNK = 1024 * 1024


class DatasetPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2_000)


class TransformIn(BaseModel):
    version_id: uuid.UUID
    operations: list[dict[str, Any]] = Field(max_length=100)
    note: str = Field(default="", max_length=300)


class RestoreIn(BaseModel):
    version_id: uuid.UUID


# --------------------------------------------------------------------------- helpers


def get_dataset(db: Session, ctx: WorkspaceContext, dataset_id: uuid.UUID) -> Dataset:
    return get_scoped(db, Dataset, dataset_id, ctx, "Dataset")


def get_version(
    db: Session, ctx: WorkspaceContext, dataset: Dataset, version_id: uuid.UUID | None = None
) -> DatasetVersion:
    """A finished version of this dataset (the current one by default)."""
    wanted = version_id or dataset.current_version_id
    if wanted is None:
        raise HTTPException(status_code=409, detail="This dataset is not ready yet.")
    version = db.scalar(
        select(DatasetVersion).where(
            DatasetVersion.id == wanted,
            DatasetVersion.dataset_id == dataset.id,
            DatasetVersion.workspace_id == ctx.workspace_id,
        )
    )
    if version is None:
        raise not_found("Version")
    if version.status != JobStatus.COMPLETED.value or version.profile is None:
        raise HTTPException(status_code=409, detail="This version is not ready yet.")
    return version


@contextmanager
def opened(db: Session, version: DatasetVersion) -> Iterator[Path]:
    """The version's file, with a query slot. The database connection is returned to the pool first, so slow
    analyses do not block other requests."""
    key = version.storage_key
    db.commit()
    with query_slot(), stored_file(key) as path:
        yield path


def can_delete(ctx: WorkspaceContext, owner_id: uuid.UUID | None) -> bool:
    return ctx.at_least(Role.ADMIN) or (owner_id is not None and owner_id == ctx.user.id)


def clean_name(value: str) -> str:
    return " ".join(re.sub(r"[\x00-\x1f\x7f]+", " ", value).split())


def attachment(filename: str) -> dict[str, str]:
    """Content-Disposition with an ASCII fallback; quotes, slashes and control characters are removed."""
    safe = re.sub(r'[\x00-\x1f\x7f"\\/:*?<>|;]+', "_", filename).strip(" .") or "download"
    ascii_name = safe.encode("ascii", "replace").decode().replace("?", "_")
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(safe)}"}


def send_file(
    tasks: BackgroundTasks, folder: Path, path: Path, filename: str, media: str, headers: dict[str, str] | None = None
) -> FileResponse:  # fmt: skip
    """Stream a temporary file and remove its folder once the download has finished."""
    tasks.add_task(shutil.rmtree, folder, ignore_errors=True)
    return FileResponse(
        path, media_type=media, headers={**attachment(filename), **(headers or {})}, background=tasks
    )


def _newest_open_version(db: Session, dataset_ids: list[uuid.UUID]) -> dict[uuid.UUID, DatasetVersion]:
    rows = db.scalars(
        select(DatasetVersion)
        .distinct(DatasetVersion.dataset_id)
        .where(DatasetVersion.dataset_id.in_(dataset_ids))
        .order_by(DatasetVersion.dataset_id, DatasetVersion.number.desc())
    )
    return {v.dataset_id: v for v in rows if v.status != JobStatus.COMPLETED.value}


def _out(db: Session, ctx: WorkspaceContext, dataset: Dataset) -> dict[str, Any]:
    uploader = (
        db.scalar(select(User.email).where(User.id == dataset.uploaded_by)) if dataset.uploaded_by else None
    )
    job = _newest_open_version(db, [dataset.id]).get(dataset.id)
    return dataset_out(dataset, uploader, job, can_delete(ctx, dataset.uploaded_by))


# --------------------------------------------------------------------------- library


@router.get("")
def list_datasets(
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
    search: str = Query("", max_length=200),
    ready: bool = Query(False, description="Only datasets that can be analysed"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=100_000),
) -> dict[str, Any]:
    where = [Dataset.workspace_id == ctx.workspace_id]
    if search.strip():
        pattern = "%" + re.sub(r"([\\%_])", r"\\\1", search.strip()) + "%"
        fields = (Dataset.name, Dataset.description, Dataset.original_filename)
        where.append(or_(*(f.ilike(pattern, escape="\\") for f in fields)))
    if ready:
        where.append(Dataset.current_version_id.is_not(None))
    total = db.scalar(select(func.count()).select_from(Dataset).where(*where)) or 0
    rows = db.execute(
        select(Dataset, User.email)
        .outerjoin(User, User.id == Dataset.uploaded_by)
        .where(*where)
        .order_by(Dataset.created_at.desc(), Dataset.id)
        .limit(limit)
        .offset(offset)
    ).all()
    jobs = _newest_open_version(db, [d.id for d, _ in rows])
    items = [dataset_out(d, email, jobs.get(d.id), can_delete(ctx, d.uploaded_by)) for d, email in rows]
    return {"total": total, "items": items}


def _check_quotas(db: Session, ctx: WorkspaceContext, size: int) -> None:
    limit = get_settings().max_datasets_per_workspace
    if usage.dataset_count(db, ctx.workspace_id) >= limit:
        raise HTTPException(status_code=409, detail=f"This workspace reached its limit of {limit} datasets. Delete some first.")  # fmt: skip
    usage.require_storage(db, ctx.workspace_id, size)
    usage.require_job_slot(db, ctx.workspace_id)


def _create(
    db: Session, ctx: WorkspaceContext, source: Path, *, name: str, description: str, filename: str,
    file_format: str, options: dict[str, Any], digest: str, is_sample: bool = False,
) -> Dataset:  # fmt: skip
    """Check quotas, store the original and queue the import."""
    size = source.stat().st_size
    _check_quotas(db, ctx, size)
    # Release the connection while the file is stored. Database storage needs one of its own, and parallel
    # uploads that each held one while waiting for a second would block each other.
    db.commit()
    key = get_storage().save(source, ctx.workspace_id)
    try:
        usage.lock_workspace(db, ctx.workspace_id)
        _check_quotas(db, ctx, size)
        usage.require(db, ctx.workspace_id, usage.UPLOADS)
        dataset = Dataset(
            workspace_id=ctx.workspace_id, name=name, description=description, original_filename=filename,
            file_format=file_format, is_sample=is_sample, import_options=options, original_key=key, original_size=size,
            original_sha256=digest, uploaded_by=ctx.user.id,
        )  # fmt: skip
        db.add(dataset)
        db.flush()
        version = DatasetVersion(
            workspace_id=ctx.workspace_id, dataset_id=dataset.id, number=1, note="Imported", created_by=ctx.user.id
        )  # fmt: skip
        db.add(version)
        db.flush()
        enqueue(db, ctx.workspace_id, "import", version.id)
        audit.record(
            db, "dataset.uploaded", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="dataset",
            target_id=dataset.id, details={"name": name, "format": file_format, "bytes": size, "sample": is_sample},
            ip_address=ctx.ip,
        )  # fmt: skip
        db.commit()
    except BaseException:
        db.rollback()
        delete_quietly([key])
        raise
    return dataset


@router.post("", status_code=status.HTTP_201_CREATED)
def upload(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form("", max_length=200),
    description: str = Form("", max_length=2_000),
    has_header: bool = Form(True),
    encoding: str = Form("auto"),
    delimiter: str = Form("auto"),
    sheet: str = Form("", max_length=200),
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enforce(request, "upload", limit=30, window_seconds=600, subject=str(ctx.user.id))
    if encoding not in ENCODINGS or delimiter not in DELIMITERS:
        raise HTTPException(status_code=422, detail="Unknown encoding or delimiter.")
    # Only the last path component is kept, and only for display: files are stored under random keys.
    filename = clean_name(re.split(r"[\\/]", file.filename or "")[-1])[-255:]
    file_format = format_for(filename)
    limit = get_settings().max_upload_bytes
    db.commit()  # no connection is held while the file is copied and checked
    with scratch() as work:
        path = work / "upload"
        digest = hashlib.sha256()
        size = 0
        with path.open("wb") as out:
            while chunk := file.file.read(COPY_CHUNK):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status_code=413, detail=f"The file is larger than {limit // MB} MB.")
                digest.update(chunk)
                out.write(chunk)
        validate_file(path, file_format)
        options = ImportOptions(
            has_header=has_header, encoding=encoding, delimiter=delimiter, sheet=sheet.strip() or None
        )
        dataset = _create(
            db, ctx, path, name=(clean_name(name) or filename.rsplit(".", 1)[0] or filename)[:200], description=description.strip(),
            filename=filename, file_format=file_format, options=vars(options), digest=digest.hexdigest(),
        )  # fmt: skip
    return _out(db, ctx, dataset)


@router.post("/sample", status_code=status.HTTP_201_CREATED)
def add_sample(
    request: Request, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Add the bundled synthetic dataset, so that the product can be tried without any data."""
    enforce(request, "upload", limit=30, window_seconds=600, subject=str(ctx.user.id))
    dataset = _create(
        db, ctx, SAMPLE, name="Sample: online shop orders",
        description="Synthetic example data made for DataPilot AI. It contains deliberate errors to clean up.",
        filename=SAMPLE.name, file_format="csv", options=vars(ImportOptions()),
        digest=hashlib.sha256(SAMPLE.read_bytes()).hexdigest(), is_sample=True,
    )  # fmt: skip
    return _out(db, ctx, dataset)


@router.get("/{dataset_id}")
def get_one(
    dataset_id: uuid.UUID, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    dataset = get_dataset(db, ctx, dataset_id)
    out = _out(db, ctx, dataset)
    if dataset.current_version_id:
        version = db.get(DatasetVersion, dataset.current_version_id)
        out["version"] = version_out(version, full=True) if version else None
    return out


@router.patch("/{dataset_id}")
def update(
    dataset_id: uuid.UUID, body: DatasetPatch, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:  # fmt: skip
    dataset = get_dataset(db, ctx, dataset_id)
    if body.name is not None:
        name = clean_name(body.name)
        if not name:
            raise HTTPException(status_code=422, detail="The name cannot be empty.")
        dataset.name = name
    if body.description is not None:
        dataset.description = body.description.strip()
    audit.record(db, "dataset.updated", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="dataset", target_id=dataset.id, details={"name": dataset.name}, ip_address=ctx.ip)  # fmt: skip
    db.commit()
    return _out(db, ctx, dataset)


@router.delete("/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete(
    dataset_id: uuid.UUID, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> None:
    dataset = get_dataset(db, ctx, dataset_id)
    if not can_delete(ctx, dataset.uploaded_by):
        raise HTTPException(status_code=403, detail="Only the person who uploaded this dataset or an admin can delete it.")  # fmt: skip
    keys = [dataset.original_key]
    keys += db.scalars(
        select(DatasetVersion.storage_key).where(DatasetVersion.dataset_id == dataset.id)
    ).all()
    audit.record(db, "dataset.deleted", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="dataset", target_id=dataset.id, details={"name": dataset.name}, ip_address=ctx.ip)  # fmt: skip
    db.delete(dataset)
    db.commit()
    delete_quietly(keys)


# --------------------------------------------------------------------------- preview and profile


@router.get("/{dataset_id}/rows")
def preview(
    dataset_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
    version_id: uuid.UUID | None = None,
    columns: list[str] = Query(default=[], max_length=300),
    search: str = Query("", max_length=200),
    sort: str = Query("", max_length=300),
    descending: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """One page of rows. Only the requested columns and rows are read from the file."""
    dataset = get_dataset(db, ctx, dataset_id)
    version = get_version(db, ctx, dataset, version_id)
    with opened(db, version) as path:
        lf = scan(path)
        schema = schema_of(lf)
        chosen = list(dict.fromkeys(columns)) or list(schema)
        require_columns(schema, [*chosen, *([sort] if sort else [])])
        total = int(version.row_count or 0)
        matching = total
        if needle := search.strip().lower():
            hits = [
                pl.col(c)
                .cast(pl.String)
                .str.to_lowercase()
                .str.contains(needle, literal=True)
                .fill_null(False)
                for c in chosen
            ]
            lf = lf.filter(pl.any_horizontal(hits))
            matching = row_count(lf)
        if sort:
            lf = lf.sort(sort, descending=descending, nulls_last=True, maintain_order=True)
        page = collect(lf.select(chosen).slice(offset, limit))
    return {
        "version_id": version.id,
        "columns": [{"name": c, "type": schema[c]} for c in chosen],
        "rows": json_rows(page),
        "total": total,
        "matching": matching,
        "limit": limit,
        "offset": offset,
    }


@router.get("/{dataset_id}/profile")
def profile(
    dataset_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    version = get_version(db, ctx, get_dataset(db, ctx, dataset_id), version_id)
    return {"version_id": version.id, "version": version.number, **(version.profile or {})}


# --------------------------------------------------------------------------- versions and cleaning


@router.get("/{dataset_id}/versions")
def versions(
    dataset_id: uuid.UUID, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    dataset = get_dataset(db, ctx, dataset_id)
    rows = db.execute(
        select(DatasetVersion, User.email)
        .outerjoin(User, User.id == DatasetVersion.created_by)
        .where(DatasetVersion.dataset_id == dataset.id)
        .order_by(DatasetVersion.number.desc())
    ).all()
    return [
        version_out(v, email, full=True) | {"current": v.id == dataset.current_version_id}
        for v, email in rows
    ]


@router.post("/{dataset_id}/transform/preview")
def preview_transform(
    dataset_id: uuid.UUID,
    body: TransformIn,
    request: Request,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Run the steps on the full data without saving anything: exact effects and the first 50 resulting rows."""
    enforce(request, "transform", limit=60, window_seconds=300, subject=str(ctx.user.id))
    version = get_version(db, ctx, get_dataset(db, ctx, dataset_id), body.version_id)
    steps = parse_operations(body.operations)
    with scratch() as work, opened(db, version) as source:
        path, effects = run_steps(source, steps, work)
        lf = scan(path)
        schema = schema_of(lf)
        page = collect(lf.limit(50))
        rows = row_count(lf)
        before = schema_of(scan(source))
    return {
        "effects": effects,
        "columns": [{"name": n, "type": k, "new": n not in before, "changed": before.get(n) not in (None, k)} for n, k in schema.items()],
        "rows": json_rows(page),
        "row_count": rows,
        "rows_before": version.row_count,
    }  # fmt: skip


@router.post("/{dataset_id}/transform", status_code=status.HTTP_202_ACCEPTED)
def apply_transform(
    dataset_id: uuid.UUID,
    body: TransformIn,
    request: Request,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Queue the steps. The result becomes a new version; the original file and older versions stay as they are."""
    enforce(request, "transform", limit=60, window_seconds=300, subject=str(ctx.user.id))
    steps = parse_operations(body.operations)
    usage.lock_workspace(db, ctx.workspace_id)
    dataset = db.scalar(
        select(Dataset)
        .where(Dataset.id == dataset_id, Dataset.workspace_id == ctx.workspace_id)
        .with_for_update()
    )
    if dataset is None:
        raise not_found("Dataset")
    parent = get_version(db, ctx, dataset, body.version_id)
    existing = db.execute(select(DatasetVersion.number, DatasetVersion.status).where(DatasetVersion.dataset_id == dataset.id)).all()  # fmt: skip
    if any(s in ACTIVE_JOB_STATUSES for _, s in existing):
        raise HTTPException(status_code=409, detail="Another change to this dataset is still running.")
    limit = get_settings().max_versions_per_dataset
    if len(existing) >= limit:
        raise HTTPException(status_code=409, detail=f"This dataset has {limit} versions, the maximum. Delete old versions first.")  # fmt: skip
    usage.require_job_slot(db, ctx.workspace_id)
    usage.require_storage(db, ctx.workspace_id)
    version = DatasetVersion(
        workspace_id=ctx.workspace_id, dataset_id=dataset.id, number=max(n for n, _ in existing) + 1, parent_id=parent.id,
        note=clean_name(body.note), operations=[s.model_dump(mode="json") for s in steps], created_by=ctx.user.id,
    )  # fmt: skip
    db.add(version)
    db.flush()
    enqueue(db, ctx.workspace_id, "transform", version.id)
    audit.record(db, "dataset.transformed", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="dataset", target_id=dataset.id, details={"version": version.number, "steps": [s.op for s in steps]}, ip_address=ctx.ip)  # fmt: skip
    db.commit()
    return version_out(version, full=True)


@router.post("/{dataset_id}/restore")
def restore(
    dataset_id: uuid.UUID, body: RestoreIn, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> dict[str, Any]:  # fmt: skip
    """Make an existing version the current one. Nothing is deleted."""
    dataset = get_dataset(db, ctx, dataset_id)
    version = get_version(db, ctx, dataset, body.version_id)
    dataset.current_version_id = version.id
    dataset.row_count, dataset.column_count = version.row_count, version.column_count
    dataset.quality_score = ((version.profile or {}).get("quality") or {}).get("score")
    audit.record(db, "dataset.version_restored", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="dataset", target_id=dataset.id, details={"version": version.number}, ip_address=ctx.ip)  # fmt: skip
    db.commit()
    return _out(db, ctx, dataset)


@router.delete("/{dataset_id}/versions/{version_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_version(
    dataset_id: uuid.UUID, version_id: uuid.UUID, ctx: WorkspaceContext = Depends(workspace_context), db: Session = Depends(get_db)
) -> None:  # fmt: skip
    dataset = get_dataset(db, ctx, dataset_id)
    version = db.scalar(select(DatasetVersion).where(DatasetVersion.id == version_id, DatasetVersion.dataset_id == dataset.id))  # fmt: skip
    if version is None:
        raise not_found("Version")
    if not can_delete(ctx, version.created_by):
        raise HTTPException(
            status_code=403, detail="Only the person who made this version or an admin can delete it."
        )
    if version.id == dataset.current_version_id:
        raise HTTPException(status_code=409, detail="The current version cannot be deleted. Restore another version first.")  # fmt: skip
    if version.number == 1:
        raise HTTPException(status_code=409, detail="The imported version is always kept.")
    if version.status in ACTIVE_JOB_STATUSES:
        raise HTTPException(status_code=409, detail="This version is still being processed.")
    key = version.storage_key
    audit.record(db, "dataset.version_deleted", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="dataset", target_id=dataset.id, details={"version": version.number}, ip_address=ctx.ip)  # fmt: skip
    db.delete(version)
    db.commit()
    delete_quietly([key])


# --------------------------------------------------------------------------- downloads


@router.get("/{dataset_id}/original")
def download_original(
    dataset_id: uuid.UUID,
    tasks: BackgroundTasks,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> FileResponse:
    """The uploaded file, byte for byte."""
    dataset = get_dataset(db, ctx, dataset_id)
    audit.record(db, "dataset.original_downloaded", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="dataset", target_id=dataset.id, ip_address=ctx.ip)  # fmt: skip
    db.commit()
    folder = Path(tempfile.mkdtemp(prefix="job-", dir=work_root()))
    try:
        get_storage().fetch(dataset.original_key, folder / "file")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    # A neutral type plus nosniff: browsers save the file instead of interpreting it.
    return send_file(tasks, folder, folder / "file", dataset.original_filename, "application/octet-stream")


@router.get("/{dataset_id}/export")
def export(
    dataset_id: uuid.UUID,
    request: Request,
    tasks: BackgroundTasks,
    format: Literal["csv", "xlsx"] = "csv",
    version_id: uuid.UUID | None = None,
    spreadsheet_safe: bool = True,
    ctx: WorkspaceContext = Depends(workspace_context),
    db: Session = Depends(get_db),
) -> FileResponse:
    enforce(request, "export", limit=30, window_seconds=300, subject=str(ctx.user.id))
    dataset = get_dataset(db, ctx, dataset_id)
    version = get_version(db, ctx, dataset, version_id)
    audit.record(db, "dataset.exported", workspace_id=ctx.workspace_id, user_id=ctx.user.id, target_type="dataset", target_id=dataset.id, details={"format": format, "version": version.number}, ip_address=ctx.ip)  # fmt: skip
    folder = Path(tempfile.mkdtemp(prefix="job-", dir=work_root()))
    path = folder / f"export.{format}"
    try:
        with opened(db, version) as source:
            info = (
                export_csv(source, path, spreadsheet_safe) if format == "csv" else export_xlsx(source, path)
            )
    except pl.exceptions.PolarsError as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise DataError("The export could not be written.") from exc
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    media = (
        "text/csv" if format == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    headers = {"X-Altered-Cells": str(info["altered_cells"])}
    return send_file(tasks, folder, path, f"{dataset.name} v{version.number}.{format}", media, headers)
