"""Uploads, preview, cleaning versions, exports, storage backends and the job queue, through the HTTP API."""

from __future__ import annotations

import csv
import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from app import jobs
from app.config import get_settings
from app.db import get_engine, session_scope
from app.models import DatasetVersion, Job, StorageChunk, utcnow
from app.services import processing
from app.services.storage import LocalStorage, StorageError, get_storage, set_storage_override
from tests.conftest import ORDERS, Account, run_jobs
from tests.datakit import xlsx


def stored_files() -> int:
    root = LocalStorage(get_settings().storage_dir).root
    return sum(1 for p in root.rglob("*") if p.is_file())


def test_upload_import_and_metadata(account: Account) -> None:
    created = account.upload(ORDERS, "..\\..\\evil/orders 2024.csv", description=" Shop ")
    assert created["status"] == "queued" and created["name"] == "orders 2024"
    assert created["original_filename"] == "orders 2024.csv"  # path parts are dropped
    assert account.get(f"/datasets/{created['id']}/rows").status_code == 409  # not ready yet
    run_jobs()
    d = account.get(f"/datasets/{created['id']}").json()
    assert (d["status"], d["row_count"], d["column_count"], d["description"]) == ("completed", 6, 5, "Shop")
    assert d["original_sha256"] == hashlib.sha256(ORDERS.encode()).hexdigest()
    types = {c["name"]: c["type"] for c in d["version"]["columns"]}
    assert types == {
        "order_id": "integer",
        "order_date": "date",
        "category": "text",
        "region": "text",
        "revenue": "decimal",
    }
    assert d["job"] is None and d["uploaded_by"] == account.email and 0 < d["quality_score"] <= 100


def test_preview_pages_search_sort_and_columns(account: Account, orders: dict[str, Any]) -> None:
    ds = orders["id"]
    page = account.rows(
        ds, limit=2, offset=1, columns=["category", "revenue"], sort="revenue", descending=True
    )
    assert page["rows"] == [["Toys", 300.15], ["Toys", 200.0]] and page["total"] == 6
    found = account.rows(ds, search="NORTH")
    assert found["matching"] == 2 and found["total"] == 6
    assert account.rows(ds, search="%")["matching"] == 0  # literal text, not a pattern
    assert account.get(f"/datasets/{ds}/rows", params={"sort": "nope"}).status_code == 422
    assert account.get(f"/datasets/{ds}/rows", params={"limit": 5000}).status_code == 422


def test_library_search(account: Account) -> None:
    for name in ("sales", "stock_100%", "people"):
        account.upload("a\n1\n", f"{name}.csv")
        run_jobs()

    def names(search: str) -> list[str]:
        return [d["name"] for d in account.get("/datasets", params={"search": search}).json()["items"]]

    assert names("100%") == ["stock_100%"] and names("_") == ["stock_100%"] and names("SALES") == ["sales"]


@pytest.mark.parametrize(
    ("filename", "content", "message"),
    [
        ("virus.exe", b"MZ", "CSV"),
        ("a.csv", b"", "empty"),
        ("a.csv", b"PK\x03\x04junk", "looks like"),
        ("a.csv", b"a,b\x00\x01\n", "binary"),
        ("a.json", b"hello", "JSON"),
        ("a.xlsx", b"not a zip", "xlsx"),
        ("noextension", b"a\n1\n", "CSV"),
    ],
)
def test_bad_uploads_are_rejected(account: Account, filename: str, content: bytes, message: str) -> None:
    before = stored_files()
    r = account.post("/datasets", files={"file": (filename, content)})
    assert r.status_code == 422 and message in r.json()["detail"]
    assert account.get("/datasets").json()["total"] == 0 and stored_files() == before


def test_xlsx_upload_through_the_job_queue(account: Account, tmp_path: Any) -> None:
    """Found in the audit: the job reads the stored file, whose name has no extension, and openpyxl refused it."""
    book = xlsx(tmp_path, {"Sales": [["city", "amount"], ["Kraków", 10.5], ["Lviv", 20]]})
    d = account.dataset(book, "sales.xlsx")
    assert d["status"] == "completed" and d["row_count"] == 2, d["job"]
    rows = account.get(f"/datasets/{d['id']}/rows").json()["rows"]
    assert [r[-2:] for r in rows] == [["Kraków", 10.5], ["Lviv", 20.0]]


def test_uploads_hold_no_connection_while_storing(account: Account) -> None:
    """Found in the audit: parallel uploads deadlocked on the connection pool with database storage."""
    held: list[int] = []

    class Watching(LocalStorage):
        def save(self, source: Any, workspace_id: Any) -> str:
            held.append(get_engine().pool.checkedout())  # type: ignore[attr-defined]
            return super().save(source, workspace_id)

    set_storage_override(Watching(get_settings().storage_dir))
    try:
        account.upload("a,b\n1,2\n")
    finally:
        set_storage_override(None)
    assert held == [0]


def test_very_long_file_names_are_shortened(account: Account) -> None:
    d = account.dataset("a,b\n1,2\n", "n" * 400 + ".csv")
    assert len(d["name"]) == 200 and len(d["original_filename"]) == 255 and d["status"] == "completed"


def test_a_file_that_cannot_be_parsed_fails_with_a_reason(account: Account) -> None:
    d = account.upload('[{"a": 1}, {"a": ', "broken.json")
    run_jobs()
    d = account.get(f"/datasets/{d['id']}").json()
    assert d["status"] == "failed" and d["job"]["error"]
    assert "Internal" not in d["job"]["error"]
    assert account.get(f"/datasets/{d['id']}/original").content == b'[{"a": 1}, {"a": '


def test_upload_size_limit(account: Account, settings_env: Any) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    settings_env(MAX_UPLOAD_MB="1")
    big = {"file": ("a.csv", b"a\n" * 600_000)}
    with TestClient(create_app()) as small:
        r = small.post(account.url("/datasets"), headers=account.headers, files=big)
    assert r.status_code == 413 and "1 MB" in r.json()["detail"]
    # The route also counts the bytes itself, whatever the headers said.
    assert account.post("/datasets", files=big).status_code == 413


def test_quotas(account: Account, settings_env: Any) -> None:
    settings_env(MAX_DATASETS_PER_WORKSPACE="2", MAX_ACTIVE_JOBS_PER_WORKSPACE="1")
    account.upload("a\n1\n")
    assert "in progress" in account.upload("a\n1\n", expect=429)["detail"]
    run_jobs()
    account.upload("a\n1\n")
    run_jobs()
    assert "limit of 2" in account.upload("a\n1\n", expect=409)["detail"]
    settings_env(UPLOADS_PER_DAY_PER_WORKSPACE="2", MAX_DATASETS_PER_WORKSPACE="9")
    assert "daily limit" in account.upload("a\n1\n", expect=429)["detail"]


def test_parallel_uploads_cannot_exceed_the_quota(account: Account, settings_env: Any) -> None:
    settings_env(MAX_DATASETS_PER_WORKSPACE="3", MAX_ACTIVE_JOBS_PER_WORKSPACE="50")

    def send(i: int) -> int:
        return int(account.post("/datasets", files={"file": (f"{i}.csv", b"a\n1\n")}).status_code)

    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(send, range(8)))
    assert sorted(codes) == [201] * 3 + [409] * 5
    assert run_jobs() == 3


# --------------------------------------------------------------------------- cleaning


def test_cleaning_creates_versions_and_keeps_the_original(account: Account, orders: dict[str, Any]) -> None:
    ds = orders["id"]
    steps = [
        {"op": "remove_duplicates"},
        {"op": "handle_missing", "columns": ["region"], "strategy": "fill_value", "value": "Unknown"},
        {"op": "calculated_column", "name": "with_tax", "formula": "round([revenue] * 1.2, 2)"},
    ]
    body = {"version_id": orders["current_version_id"], "operations": steps}
    preview = account.post(f"/datasets/{ds}/transform/preview", json=body).json()
    assert preview["row_count"] == 5 and preview["rows_before"] == 6
    assert preview["columns"][-1] == {"name": "with_tax", "type": "decimal", "new": True, "changed": False}
    assert account.get(f"/datasets/{ds}/versions").json()[0]["number"] == 1  # nothing was saved

    after = account.clean(orders, *steps, note="First clean-up")
    assert after["row_count"] == 5 and after["version"]["number"] == 2
    assert [e["op"] for e in after["version"]["effects"]] == [s["op"] for s in steps]
    assert account.rows(ds)["rows"] == preview["rows"]
    # The first version and the original file are unchanged.
    assert account.rows(ds, version_id=orders["current_version_id"])["total"] == 6
    original = account.get(f"/datasets/{ds}/original")
    assert original.content == ORDERS.encode()
    assert original.headers["content-type"] == "application/octet-stream"
    assert "attachment" in original.headers["content-disposition"]

    new, old = account.get(f"/datasets/{ds}/versions").json()
    assert (new["number"], new["current"], new["note"]) == (2, True, "First clean-up")
    assert (old["number"], old["current"], old["note"]) == (1, False, "Imported")
    back = account.post(f"/datasets/{ds}/restore", json={"version_id": old["id"]}).json()
    assert back["row_count"] == 6
    assert account.delete(f"/datasets/{ds}/versions/{old['id']}").status_code == 409  # current
    assert account.delete(f"/datasets/{ds}/versions/{new['id']}").status_code == 204
    assert account.clean(back, {"op": "remove_duplicates"})["row_count"] == 5


def test_a_failing_step_leaves_the_dataset_unchanged(account: Account, orders: dict[str, Any]) -> None:
    step = {"op": "change_type", "column": "category", "to": "integer"}
    body = {"version_id": orders["current_version_id"], "operations": [step]}
    r = account.post(f"/datasets/{orders['id']}/transform/preview", json=body)
    assert r.status_code == 422 and "category" in r.json()["detail"]
    after = account.clean(orders, step)
    assert after["status"] == "completed" and after["job"]["status"] == "failed" and after["row_count"] == 6
    assert after["current_version_id"] == orders["current_version_id"]
    assert account.clean(after, {"op": "remove_duplicates"})["row_count"] == 5


def test_one_change_at_a_time(account: Account, orders: dict[str, Any]) -> None:
    body = {"version_id": orders["current_version_id"], "operations": [{"op": "remove_duplicates"}]}
    url = f"/datasets/{orders['id']}/transform"
    with ThreadPoolExecutor(5) as pool:
        codes = list(pool.map(lambda _: account.post(url, json=body).status_code, range(5)))
    assert sorted(codes) == [202, 409, 409, 409, 409]
    run_jobs()


# --------------------------------------------------------------------------- exports and deletion


def test_csv_export_is_safe_for_spreadsheets(account: Account) -> None:
    d = account.dataset('name,note\nAnn,"=HYPERLINK(""http://x"")"\nBob,-5 apples\n')
    account.patch(f"/datasets/{d['id']}", json={"name": 'q"u/o\r\nte'})
    r = account.get(f"/datasets/{d['id']}/export")
    table = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert table[1][1].startswith("'=") and r.headers["x-altered-cells"] == "2"
    disposition = r.headers["content-disposition"]
    assert "\r" not in disposition and disposition.count('"') == 2 and "/" not in disposition
    raw = account.get(f"/datasets/{d['id']}/export", params={"spreadsheet_safe": False})
    assert ',"=HYPERLINK' in raw.text


def test_xlsx_export(account: Account, orders: dict[str, Any]) -> None:
    import openpyxl

    r = account.get(f"/datasets/{orders['id']}/export", params={"format": "xlsx"})
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).worksheets[0]
    assert ws.max_row == 7 and ws["E2"].value == 100.1
    assert str(ws["B2"].value).startswith("2024-01-05")


def test_deleting_removes_the_files(account: Account, orders: dict[str, Any]) -> None:
    account.clean(orders, {"op": "remove_duplicates"})
    before = stored_files()
    assert account.delete(f"/datasets/{orders['id']}").status_code == 204
    assert stored_files() == before - 3  # original and two versions
    assert account.get(f"/datasets/{orders['id']}").status_code == 404
    account.dataset("a\n1\n")
    assert account.delete("").status_code == 204  # the whole workspace
    assert stored_files() == before - 3


def test_temporary_files_are_removed(account: Account, orders: dict[str, Any]) -> None:
    from app.services.files import work_root

    account.get(f"/datasets/{orders['id']}/export")
    account.get(f"/datasets/{orders['id']}/original")
    account.clean(orders, {"op": "remove_duplicates"})
    assert list(work_root().glob("job-*")) == []


def test_database_storage(account: Account, settings_env: Any) -> None:
    def chunks() -> int:
        with session_scope() as db:
            return int(db.scalar(select(func.count()).select_from(StorageChunk)) or 0)

    settings_env(STORAGE_BACKEND="database")
    d = account.dataset(ORDERS)
    assert account.get(f"/datasets/{d['id']}/original").content == ORDERS.encode()
    assert account.clean(d, {"op": "remove_duplicates"})["row_count"] == 5
    assert account.rows(d["id"])["total"] == 5
    assert chunks() == 3
    account.delete(f"/datasets/{d['id']}")
    assert chunks() == 0


def test_storage_rejects_foreign_paths() -> None:
    for key in ("../../etc/passwd", "a/b", "", "/etc/passwd", "C:\\x"):
        with pytest.raises(StorageError):
            get_storage().local_path(key)


def test_sample_dataset(account: Account) -> None:
    r = account.post("/datasets/sample")
    assert r.status_code == 201 and r.json()["is_sample"] is True
    run_jobs()
    d = account.get(f"/datasets/{r.json()['id']}").json()
    assert d["row_count"] == 1476 and d["column_count"] == 11
    profile = account.get(f"/datasets/{d['id']}/profile").json()
    assert profile["duplicate_rows"] == 15 and profile["missing_cells"] > 0 and profile["suggestions"]


# --------------------------------------------------------------------------- queue


def _job() -> Job:
    with session_scope() as db:
        job = db.scalar(select(Job))
        assert job is not None
        return job


def _stop_heartbeat() -> None:
    with session_scope() as db:
        job = db.scalar(select(Job))
        assert job is not None
        job.heartbeat_at = utcnow() - timedelta(hours=1)


def test_interrupted_jobs_run_again(account: Account) -> None:
    d = account.upload(ORDERS)
    assert jobs.claim("crashed") is not None
    assert jobs.claim("other") is None  # nobody else can take it
    _stop_heartbeat()
    run_jobs()
    assert account.get(f"/datasets/{d['id']}").json()["status"] == "completed"
    assert _job().attempts == 2


def test_a_job_that_keeps_crashing_is_given_up(account: Account) -> None:
    d = account.upload(ORDERS)
    for _ in range(3):
        assert jobs.claim("crashed") is not None
        _stop_heartbeat()
    assert jobs.claim("x") is None
    d = account.get(f"/datasets/{d['id']}").json()
    assert d["status"] == "failed" and "interrupted" in d["job"]["error"]


def test_storage_outage_is_retried(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    class Flaky(LocalStorage):
        broken = True

        def fetch(self, key: str, dest: Any) -> None:
            if Flaky.broken:
                raise StorageError("bucket is down")
            super().fetch(key, dest)

    monkeypatch.setattr(jobs, "RETRY_SECONDS", 0)
    set_storage_override(Flaky(get_settings().storage_dir))
    try:
        d = account.upload(ORDERS)
        assert jobs.run_once()
        assert account.get(f"/datasets/{d['id']}").json()["job"]["status"] == "queued"
        Flaky.broken = False
        run_jobs()
        assert account.get(f"/datasets/{d['id']}").json()["status"] == "completed"
    finally:
        set_storage_override(None)


def test_unexpected_errors_are_not_shown_to_users(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_id: Any) -> None:
        raise RuntimeError("secret path C:/private")

    monkeypatch.setitem(jobs.HANDLERS, "import", boom)
    d = account.upload(ORDERS)
    run_jobs()
    r = account.get(f"/datasets/{d['id']}")
    assert "secret path" not in r.text and r.json()["status"] == "failed"


def test_deleting_while_processing(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    d = account.upload(ORDERS)
    real = processing.build_profile

    def delete_first(*args: Any, **kw: Any) -> Any:
        assert account.delete(f"/datasets/{d['id']}").status_code == 204
        return real(*args, **kw)

    before = stored_files()
    monkeypatch.setattr(processing, "build_profile", delete_first)
    run_jobs()
    assert stored_files() == before - 1  # the original is gone and no new file was left behind
    assert _job().status == "completed"


def test_storage_quota(account: Account, orders: dict[str, Any], settings_env: Any) -> None:
    with session_scope() as db:
        version = db.scalar(select(DatasetVersion))
        assert version is not None
        version.size_bytes = 3 * 1024 * 1024
    settings_env(MAX_STORAGE_MB_PER_WORKSPACE="1")
    body = {"version_id": orders["current_version_id"], "operations": [{"op": "remove_duplicates"}]}
    r = account.post(f"/datasets/{orders['id']}/transform", json=body)
    assert r.status_code == 409 and "storage limit" in r.json()["detail"]
    assert "storage limit" in account.upload("a\n1\n", expect=409)["detail"]


def test_database_errors_do_not_contain_values() -> None:
    """Found in the audit: a failed statement was logged with its parameters, including user data."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    with session_scope() as db, pytest.raises(DBAPIError) as failure:
        db.execute(text("SELECT CAST(:v AS integer) / 0"), {"v": 424242})
    assert "424242" not in str(failure.value)
