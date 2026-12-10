"""Private file storage for original uploads and processed Parquet versions.

Files are stored under random keys (never the user's filename) and are only ever returned through
authenticated, workspace-scoped endpoints. No backend exposes a public URL. Every backend streams: a file is
never read into memory whole.
"""

from __future__ import annotations

import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import delete, select

from app.config import get_settings
from app.db import session_scope
from app.models import StorageChunk

log = logging.getLogger("datapilot.storage")

CHUNK = 1024 * 1024
_KEY_RE = re.compile(r"^[0-9a-f-]{36}/[0-9a-f]{32}$")


class StorageError(RuntimeError):
    pass


def new_key(workspace_id: uuid.UUID) -> str:
    return f"{workspace_id}/{uuid.uuid4().hex}"


def _check_key(key: str) -> str:
    if not _KEY_RE.fullmatch(key or ""):
        raise StorageError("Invalid storage key")
    return key


class Storage(Protocol):
    name: str

    def save(self, source: Path, workspace_id: uuid.UUID) -> str: ...

    def fetch(self, key: str, dest: Path) -> None: ...

    def delete(self, key: str) -> None: ...

    def local_path(self, key: str) -> Path | None: ...


class LocalStorage:
    """Stores files in a directory. Use a persistent volume: container disks are often ephemeral."""

    name = "local"

    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / _check_key(key)).resolve()
        if not path.is_relative_to(self.root):
            raise StorageError("Invalid storage key")
        return path

    def save(self, source: Path, workspace_id: uuid.UUID) -> str:
        key = new_key(workspace_id)
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        shutil.copyfile(source, tmp)
        tmp.replace(path)
        return key

    def fetch(self, key: str, dest: Path) -> None:
        path = self._path(key)
        if not path.is_file():
            raise StorageError("Stored file is missing")
        shutil.copyfile(path, dest)

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def local_path(self, key: str) -> Path | None:
        path = self._path(key)
        if not path.is_file():
            raise StorageError("Stored file is missing")
        return path


class DatabaseStorage:
    """Stores files in PostgreSQL as 1 MB chunks. Durable wherever the database is."""

    name = "database"

    def save(self, source: Path, workspace_id: uuid.UUID) -> str:
        key = new_key(workspace_id)
        with session_scope() as db, source.open("rb") as fh:
            seq = 0
            while (data := fh.read(CHUNK)) or seq == 0:
                chunk = StorageChunk(key=key, seq=seq, workspace_id=workspace_id, data=data)
                db.add(chunk)
                db.flush()
                db.expunge(chunk)
                seq += 1
        return key

    def fetch(self, key: str, dest: Path) -> None:
        _check_key(key)
        seq = 0
        with session_scope() as db, dest.open("wb") as fh:
            while True:
                data = db.scalar(
                    select(StorageChunk.data).where(StorageChunk.key == key, StorageChunk.seq == seq)
                )
                if data is None:
                    break
                fh.write(data)
                seq += 1
        if seq == 0:
            dest.unlink(missing_ok=True)
            raise StorageError("Stored file is missing")

    def delete(self, key: str) -> None:
        with session_scope() as db:
            db.execute(delete(StorageChunk).where(StorageChunk.key == _check_key(key)))

    def local_path(self, key: str) -> Path | None:
        return None


class S3Storage:
    """Private S3-compatible bucket (AWS S3, Cloudflare R2, Backblaze B2, MinIO...). Objects are written with
    no ACL, so they stay private; the app streams them to authorised users itself."""

    name = "s3"

    def __init__(self, client: Any | None = None) -> None:
        s = get_settings()
        self.bucket = s.s3_bucket or ""
        self.prefix = s.s3_prefix
        if client is None:
            try:
                import boto3  # optional dependency: pip install ".[s3]"
            except ImportError as exc:  # pragma: no cover - depends on install
                raise StorageError("STORAGE_BACKEND=s3 needs boto3 (pip install '.[s3]')") from exc
            client = boto3.client(
                "s3",
                region_name=s.s3_region,
                endpoint_url=s.s3_endpoint_url,
                aws_access_key_id=s.s3_access_key_id,
                aws_secret_access_key=s.s3_secret_access_key,
            )
        self.client = client

    def save(self, source: Path, workspace_id: uuid.UUID) -> str:
        key = new_key(workspace_id)
        self.client.upload_file(str(source), self.bucket, self.prefix + key)
        return key

    def fetch(self, key: str, dest: Path) -> None:
        _check_key(key)
        try:
            self.client.download_file(self.bucket, self.prefix + key, str(dest))
        except Exception as exc:
            dest.unlink(missing_ok=True)
            raise StorageError("Stored file could not be read") from exc

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=self.prefix + _check_key(key))

    def local_path(self, key: str) -> Path | None:
        return None


_override: Storage | None = None


def set_storage_override(storage: Storage | None) -> None:
    """Tests use this to inject a storage backend."""
    global _override
    _override = storage


def get_storage() -> Storage:
    if _override is not None:
        return _override
    s = get_settings()
    if s.storage_backend == "database":
        return DatabaseStorage()
    if s.storage_backend == "s3":
        return S3Storage()
    return LocalStorage(s.storage_dir)


def delete_quietly(keys: list[str]) -> None:
    """Remove files after their database rows are gone. A failure leaves an unreachable orphan, never a row
    that points at nothing."""
    storage = get_storage()
    for key in keys:
        if not key:
            continue
        try:
            storage.delete(key)
        except Exception:
            log.warning("could not delete stored file %s", key)
