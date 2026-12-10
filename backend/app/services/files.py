"""Local access to stored dataset files, plus scratch directories.

Polars reads Parquet from disk, so a version kept in the database or a bucket is first copied into a bounded
local cache. Cached files are immutable copies; the least recently used ones are removed when the cache grows
past ``CACHE_MAX_MB``, except files that a request is reading right now.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.config import MB, get_settings
from app.services.storage import get_storage

log = logging.getLogger("datapilot.files")

_lock = threading.Lock()
_in_use: Counter[str] = Counter()
_downloads: dict[str, threading.Lock] = {}


def work_root() -> Path:
    root = Path(get_settings().work_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


@contextmanager
def scratch() -> Iterator[Path]:
    """A private temporary directory that is removed afterwards, whatever happens."""
    path = tempfile.mkdtemp(prefix="job-", dir=work_root())
    try:
        yield Path(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


def clean_stale_scratch(max_age_hours: float = 6) -> None:
    """Remove scratch directories left behind by a crash."""
    cutoff = time.time() - max_age_hours * 3600
    for path in work_root().glob("job-*"):
        try:
            if path.stat().st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


def _cache_dir() -> Path:
    path = work_root() / "cache"
    path.mkdir(exist_ok=True)
    return path


def _evict(limit: int) -> None:
    entries = []
    for p in _cache_dir().glob("*.parquet"):
        try:
            st = p.stat()
        except OSError:
            continue
        entries.append((st.st_mtime, st.st_size, p))
    total = sum(size for _, size, _ in entries)
    for _, size, p in sorted(entries):
        if total <= limit:
            return
        with _lock:
            if _in_use[p.stem]:
                continue
            try:
                p.unlink()
            except OSError:
                continue
        total -= size


@contextmanager
def stored_file(key: str) -> Iterator[Path]:
    """Yield a readable local path for a stored file."""
    storage = get_storage()
    direct = storage.local_path(key)
    if direct is not None:
        yield direct
        return
    name = hashlib.sha256(key.encode()).hexdigest()[:40]
    path = _cache_dir() / f"{name}.parquet"
    with _lock:
        _in_use[name] += 1
        download = _downloads.setdefault(name, threading.Lock())
    try:
        with download:
            if not path.is_file():
                tmp = path.with_name(f"{name}.{uuid.uuid4().hex}.part")
                try:
                    storage.fetch(key, tmp)
                    tmp.replace(path)
                finally:
                    tmp.unlink(missing_ok=True)
                _evict(get_settings().cache_max_mb * MB)
            else:
                os.utime(path)
        yield path
    finally:
        with _lock:
            _in_use[name] -= 1
            if _in_use[name] <= 0:
                del _in_use[name]
                _downloads.pop(name, None)
