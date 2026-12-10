"""Test fixtures.

Tests run against a real PostgreSQL database (TEST_DATABASE_URL) and real files in a temporary directory. They
never reach the network: OpenAI and Gemini go through ``httpx.MockTransport`` fakes and the Anthropic client is
replaced by a scripted fake. Any unexpected outbound request fails the test.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

TEST_DB = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://datapilot:datapilot@127.0.0.1:5464/datapilot_test"
)
_FILES = tempfile.TemporaryDirectory(prefix="datapilot-tests-", ignore_cleanup_errors=True)
os.environ.update(
    {
        "APP_ENV": "test",
        "DATABASE_URL": TEST_DB,
        "EMBEDDED_WORKER": "false",
        "JWT_SECRET_KEY": "test-secret-key-that-is-long-enough-for-hs256-0123456789",
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "GEMINI_API_KEY": "",
        "AI_PROVIDER": "auto",
        "STORAGE_BACKEND": "local",
        "STORAGE_DIR": str(Path(_FILES.name) / "storage"),
        "WORK_DIR": str(Path(_FILES.name) / "work"),
        "FRONTEND_DIST": "",
        "FRONTEND_URL": "http://localhost:5173",
        "BACKEND_URL": "http://localhost:8000",
    }
)

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.ratelimit import limiter  # noqa: E402


def _ensure_database() -> None:
    url = make_url(TEST_DB)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database})
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    get_settings.cache_clear()
    _ensure_database()
    from alembic import command
    from alembic.config import Config

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(here, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "alembic"))
    cfg.attributes["skip_logging"] = True
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


def _no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Unexpected outbound request in a test: {request.method} {request.url}")


def _forbidden_anthropic_client(*_a: Any) -> Any:
    raise AssertionError("A test tried to create a real Anthropic client. Use the fake_anthropic fixture.")


@pytest.fixture(autouse=True)
def clean_db(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from app import models
    from app.ai import providers
    from app.db import get_engine

    tables = ", ".join(t.name for t in models.Base.metadata.sorted_tables)
    with get_engine().begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} CASCADE"))
    limiter.reset()
    get_settings.cache_clear()
    providers.set_http_transport(httpx.MockTransport(_no_network))
    monkeypatch.setattr(providers, "_sleep", lambda _s: None)
    monkeypatch.setattr(providers, "anthropic_client_factory", _forbidden_anthropic_client)
    yield
    providers.set_http_transport(None)
    get_settings.cache_clear()


@pytest.fixture
def settings_env(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Change settings for one test: settings_env(AI_PROVIDER="none")."""

    def apply(**values: str) -> None:
        for k, v in values.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()

    return apply


@pytest.fixture
def client() -> Iterator[TestClient]:
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def run_jobs(limit: int = 20) -> int:
    from app import jobs

    n = 0
    while n < limit and jobs.run_once("test"):
        n += 1
    return n


# --------------------------------------------------------------------------- AI fakes


class _Block:
    def __init__(self, text_value: str) -> None:
        self.type = "text"
        self.text = text_value


class _Message:
    def __init__(self, text_value: str, stop_reason: str = "end_turn") -> None:
        self.content = [_Block(text_value)]
        self.stop_reason = stop_reason


class FakeAnthropic:
    """Scripted stand-in for ``anthropic.Anthropic``. ``script`` items are dicts (returned as JSON text),
    (text, stop_reason) tuples, exceptions, or callables taking the request kwargs. The last item repeats."""

    def __init__(self) -> None:
        self.script: list[Any] = [{}]
        self.calls: list[dict[str, Any]] = []
        outer = self

        class _Messages:
            def create(self, **kwargs: Any) -> _Message:
                return outer._create(kwargs)

        class _Beta:
            messages = _Messages()

        self.messages = _Messages()
        self.beta = _Beta()

    def set(self, *items: Any) -> None:
        self.script = list(items)

    def factory(self, api_key: str, timeout: float, max_retries: int) -> FakeAnthropic:
        return self

    def _create(self, kwargs: dict[str, Any]) -> _Message:
        self.calls.append(kwargs)
        item = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if callable(item) and not isinstance(item, type):
            item = item(kwargs)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, tuple):
            return _Message(item[0], item[1])
        if isinstance(item, dict):
            return _Message(json.dumps(item))
        return _Message(str(item))

    def user_prompt(self, i: int = -1) -> str:
        return str(self.calls[i]["messages"][0]["content"])


@pytest.fixture
def fake_anthropic(monkeypatch: pytest.MonkeyPatch, settings_env: Callable[..., None]) -> FakeAnthropic:
    from app.ai import providers

    fake = FakeAnthropic()
    monkeypatch.setattr(providers, "anthropic_client_factory", fake.factory)
    settings_env(ANTHROPIC_API_KEY="test-dummy-anthropic-key", AI_PROVIDER="anthropic")
    return fake


class HttpRecorder:
    """httpx.MockTransport handler for OpenAI/Gemini. ``responses`` items: (status, json) tuples or
    exceptions; the last repeats."""

    def __init__(self) -> None:
        self.responses: list[Any] = []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses[min(len(self.requests) - 1, len(self.responses) - 1)]
        if isinstance(item, BaseException):
            raise item
        status, body = item
        return httpx.Response(status, json=body)


@pytest.fixture
def http_ai() -> HttpRecorder:
    from app.ai import providers

    rec = HttpRecorder()
    providers.set_http_transport(httpx.MockTransport(rec))
    return rec


# --------------------------------------------------------------------------- accounts


class Account:
    def __init__(self, client: TestClient, email: str, token: str, workspace_id: str, user_id: str) -> None:
        self.client = client
        self.email = email
        self.token = token
        self.workspace_id = workspace_id
        self.user_id = user_id

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def url(self, path: str) -> str:
        return f"/api/workspaces/{self.workspace_id}{path}"

    def get(self, path: str, **kw: Any) -> Any:
        return self.client.get(self.url(path), headers=self.headers, **kw)

    def post(self, path: str, **kw: Any) -> Any:
        return self.client.post(self.url(path), headers=self.headers, **kw)

    def patch(self, path: str, **kw: Any) -> Any:
        return self.client.patch(self.url(path), headers=self.headers, **kw)

    def delete(self, path: str, **kw: Any) -> Any:
        return self.client.request("DELETE", self.url(path), headers=self.headers, **kw)

    # helpers -------------------------------------------------------------
    def upload(
        self, content: str | bytes, filename: str = "orders.csv", expect: int = 201, **form: Any
    ) -> Any:
        data = content.encode() if isinstance(content, str) else content
        r = self.post("/datasets", files={"file": (filename, data)}, data=form)
        assert r.status_code == expect, r.text
        return r.json()

    def dataset(self, content: str | bytes, filename: str = "orders.csv", **form: Any) -> dict[str, Any]:
        """Upload a file and run its import."""
        created = self.upload(content, filename, **form)
        run_jobs()
        done = dict(self.get(f"/datasets/{created['id']}").json())
        assert done["status"] == "completed", done
        return done

    def rows(self, dataset_id: str, **params: Any) -> dict[str, Any]:
        r = self.get(f"/datasets/{dataset_id}/rows", params=params)
        assert r.status_code == 200, r.text
        return dict(r.json())

    def clean(self, dataset: dict[str, Any], *operations: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """Apply cleaning steps to the dataset's current version and return the dataset afterwards."""
        body = {"version_id": dataset["current_version_id"], "operations": list(operations), **kw}
        r = self.post(f"/datasets/{dataset['id']}/transform", json=body)
        assert r.status_code == 202, r.text
        run_jobs()
        return dict(self.get(f"/datasets/{dataset['id']}").json())


STRONG_PASSWORD = "Correct-Horse-42"


@pytest.fixture
def make_account(client: TestClient) -> Callable[..., Account]:
    def factory(email: str | None = None, password: str = STRONG_PASSWORD) -> Account:
        email = email or f"user-{uuid.uuid4().hex[:8]}@example.com"
        response = client.post(
            "/api/auth/register", json={"email": email, "password": password, "full_name": "Test User"}
        )
        assert response.status_code == 201, response.text
        token = response.json()["access_token"]
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
        return Account(client, email, token, str(me["workspaces"][0]["id"]), str(me["user"]["id"]))

    return factory


@pytest.fixture
def account(make_account: Callable[..., Account]) -> Account:
    return make_account()


def add_member(owner: Account, member: Account, role: str) -> str:
    response = owner.post("/members", json={"email": member.email, "role": role})
    assert response.status_code == 201, response.text
    return str(next(m["id"] for m in response.json() if m["email"] == member.email))


def as_member(owner: Account, member: Account) -> Account:
    """The member acting inside the owner's workspace."""
    return Account(member.client, member.email, member.token, owner.workspace_id, member.user_id)


ORDERS = """order_id,order_date,category,region,revenue
1,2024-01-05,Toys,North,100.10
2,2024-01-20,Books,South,50.20
3,2024-02-03,Toys,,200.00
4,2024-02-14,Food,North,25.05
5,2024-03-09,Toys,East,300.15
5,2024-03-09,Toys,East,300.15
"""


@pytest.fixture
def orders(account: Account) -> dict[str, Any]:
    """A small imported dataset with known totals: Toys 900.40, Books 50.20, Food 25.05."""
    return account.dataset(ORDERS)
