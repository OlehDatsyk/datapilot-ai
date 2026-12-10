"""Authentication, workspace isolation (IDOR), roles and HTTP hardening."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import STRONG_PASSWORD, Account, add_member, as_member, run_jobs

CSRF = {"x-dp-client": "web"}


def test_register_login_refresh_logout(client: TestClient) -> None:
    def register(email: str, password: str) -> int:
        return client.post("/api/auth/register", json={"email": email, "password": password}).status_code

    assert register("a@example.com", STRONG_PASSWORD) == 201
    assert register("A@example.com", STRONG_PASSWORD) == 409
    assert register("b@example.com", "short") == 422
    bad = client.post("/api/auth/login", json={"email": "a@example.com", "password": "Wrong-Password-1"})
    assert bad.status_code == 401
    ok = client.post("/api/auth/login", json={"email": "a@example.com", "password": STRONG_PASSWORD})
    assert ok.status_code == 200
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/auth" in cookie
    assert client.post("/api/auth/refresh").status_code == 403  # no CSRF header
    rotated = client.post("/api/auth/refresh", headers=CSRF)
    assert rotated.status_code == 200 and rotated.json()["access_token"]
    assert client.post("/api/auth/logout", headers=CSRF).status_code == 204
    assert client.post("/api/auth/refresh", headers=CSRF).status_code == 401


def test_refresh_token_reuse_revokes_the_family(client: TestClient) -> None:
    client.post("/api/auth/register", json={"email": "r@example.com", "password": STRONG_PASSWORD})
    old = client.cookies.get("dp_refresh") or ""
    assert client.post("/api/auth/refresh", headers=CSRF).status_code == 200
    new = client.cookies.get("dp_refresh") or ""
    for token in (old, new):  # the stolen token, then the rotated one of the same family
        client.cookies.clear()
        r = client.post("/api/auth/refresh", headers={**CSRF, "cookie": f"dp_refresh={token}"})
        assert r.status_code == 401


def test_account_lockout(client: TestClient, settings_env: Any) -> None:
    settings_env(RATE_LIMIT_ENABLED="false")
    client.post("/api/auth/register", json={"email": "lock@example.com", "password": STRONG_PASSWORD})
    for _ in range(10):
        client.post("/api/auth/login", json={"email": "lock@example.com", "password": "Wrong-Password-1"})
    r = client.post("/api/auth/login", json={"email": "lock@example.com", "password": STRONG_PASSWORD})
    assert r.status_code == 401


def test_login_rate_limit(client: TestClient) -> None:
    body = {"email": "nobody@example.com", "password": "Wrong-Password-1"}
    codes = [client.post("/api/auth/login", json=body).status_code for _ in range(10)]
    assert codes[0] == 401 and codes[-1] == 429


def test_password_change_ends_other_sessions(account: Account) -> None:
    body = {"current_password": STRONG_PASSWORD, "new_password": "Another-Horse-43"}
    r = account.client.post("/api/auth/change-password", json=body, headers=account.headers)
    assert r.status_code == 200
    assert account.get("/datasets").status_code == 401
    account.token = r.json()["access_token"]
    assert account.get("/datasets").status_code == 200


def test_every_workspace_route_needs_a_session(client: TestClient) -> None:
    checked = 0
    for path, methods in client.get("/api/openapi.json").json()["paths"].items():
        if not path.startswith("/api/workspaces"):
            continue
        for method in methods:
            url = path.replace("{", "").replace("}", "")
            for name in (
                "workspace_id",
                "dataset_id",
                "version_id",
                "chart_id",
                "conversation_id",
                "report_id",
                "member_id",
            ):
                url = url.replace(f"/{name}", f"/{uuid.uuid4()}")
            assert client.request(method.upper(), url).status_code == 401, (method, path)
            bad = client.request(method.upper(), url, headers={"Authorization": "Bearer nope"})
            assert bad.status_code == 401, (method, path)
            checked += 1
    assert checked >= 35


def test_workspace_isolation(make_account: Any, account: Account, orders: dict[str, Any]) -> None:
    """Every object of one workspace is invisible to members of another, by any route."""
    other: Account = make_account()
    ds, version = orders["id"], orders["current_version_id"]
    spec = {"type": "bar", "x": "category"}
    chart = account.post("/charts", json={"dataset_id": ds, "name": "C", "spec": spec}).json()["id"]
    asked = account.post(f"/datasets/{ds}/ask", json={"question": "how many rows"}).json()
    conversation = asked["conversation"]["id"]
    report = account.post("/reports", json={"dataset_id": ds}).json()["id"]
    run_jobs()
    mine = other.dataset("a,b\n1,2\n")
    steps = [{"op": "remove_duplicates"}]
    calls: list[tuple[str, str, Any]] = [
        ("GET", f"/datasets/{ds}", None),
        ("PATCH", f"/datasets/{ds}", {"name": "x"}),
        ("DELETE", f"/datasets/{ds}", None),
        ("GET", f"/datasets/{ds}/rows", None),
        ("GET", f"/datasets/{ds}/profile", None),
        ("GET", f"/datasets/{ds}/versions", None),
        ("GET", f"/datasets/{ds}/original", None),
        ("GET", f"/datasets/{ds}/export", None),
        ("POST", f"/datasets/{ds}/restore", {"version_id": version}),
        ("DELETE", f"/datasets/{ds}/versions/{version}", None),
        ("POST", f"/datasets/{ds}/transform", {"version_id": version, "operations": steps}),
        ("POST", f"/datasets/{ds}/transform/preview", {"version_id": version, "operations": steps}),
        ("POST", f"/datasets/{ds}/chart-data", {"spec": spec}),
        ("POST", f"/datasets/{ds}/chart-csv", {"spec": spec}),
        ("POST", f"/datasets/{ds}/ask", {"question": "how many rows"}),
        ("POST", "/charts", {"dataset_id": ds, "name": "x", "spec": spec}),
        ("GET", f"/charts/{chart}/data", None),
        ("PATCH", f"/charts/{chart}", {"name": "x"}),
        ("DELETE", f"/charts/{chart}", None),
        ("GET", f"/conversations/{conversation}", None),
        ("DELETE", f"/conversations/{conversation}", None),
        ("POST", "/reports", {"dataset_id": ds}),
        ("GET", f"/reports/{report}", None),
        ("GET", f"/reports/{report}/pdf", None),
        ("DELETE", f"/reports/{report}", None),
        # Own dataset id combined with a foreign version or conversation id
        ("GET", f"/datasets/{mine['id']}/rows?version_id={version}", None),
        ("GET", f"/datasets/{mine['id']}/profile?version_id={version}", None),
        ("POST", f"/datasets/{mine['id']}/restore", {"version_id": version}),
        ("POST", f"/datasets/{mine['id']}/transform", {"version_id": version, "operations": steps}),
        (
            "POST",
            f"/datasets/{mine['id']}/ask",
            {"question": "how many rows", "conversation_id": conversation},
        ),
    ]
    for method, path, body in calls:
        for base in (other.url(path), account.url(path)):  # through the own and through the foreign workspace
            r = other.client.request(method, base, headers=other.headers, json=body)
            assert r.status_code == 404, (method, base, r.status_code, r.text)
    for path in ("/charts", "/conversations", "/reports"):
        assert other.get(path).json() == []
    assert [d["id"] for d in other.get("/datasets").json()["items"]] == [mine["id"]]
    assert account.get(f"/datasets/{ds}").json()["name"] == "orders"


def test_roles(make_account: Any, account: Account) -> None:
    member_user, admin_user = make_account(), make_account()
    add_member(account, member_user, "member")
    add_member(account, admin_user, "admin")
    member, admin = as_member(account, member_user), as_member(account, admin_user)
    owners = account.dataset("a\n1\n")
    own = member.dataset("b\n2\n")
    # Members work with all datasets of the workspace, but delete only their own.
    assert member.rows(owners["id"])["rows"] == [[1]]
    assert member.delete(f"/datasets/{owners['id']}").status_code == 403
    assert member.delete(f"/datasets/{own['id']}").status_code == 204
    again = member.dataset("b\n2\n")
    assert admin.delete(f"/datasets/{again['id']}").status_code == 204
    assert member.get("/audit").status_code == 403
    assert member.post("/members", json={"email": "x@example.com", "role": "member"}).status_code == 403
    assert member.patch("", json={"ai_enabled": False}).status_code == 403
    # Admins cannot change the owner, and nobody can remove the last one.
    owner_row = next(m for m in admin.get("/members").json() if m["role"] == "owner")
    assert admin.patch(f"/members/{owner_row['id']}", json={"role": "member"}).status_code == 403
    assert admin.delete("").status_code == 403
    actions = {e["action"] for e in admin.get("/audit").json()["items"]}
    assert {"dataset.uploaded", "dataset.deleted", "member.added"} <= actions
    assert account.patch(f"/members/{owner_row['id']}", json={"role": "admin"}).status_code in (409, 422)


def test_security_headers(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"


def test_cors_only_allows_the_configured_origin(client: TestClient) -> None:
    ok = client.get("/api/health", headers={"origin": "http://localhost:5173"})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert (
        "access-control-allow-origin"
        not in client.get("/api/health", headers={"origin": "https://evil.example"}).headers
    )


def test_body_size_limits(client: TestClient, account: Account, settings_env: Any) -> None:
    big = b"x" * 300_000
    headers = {**account.headers, "content-type": "application/json"}
    assert client.post(account.url("/charts"), headers=headers, content=big).status_code == 413
    # Without a valid token the large upload limit does not apply either.
    assert client.post(account.url("/datasets"), files={"file": ("a.csv", big)}).status_code == 413
    assert account.post("/datasets", files={"file": ("a.csv", b"a\n" + b"1\n" * 150_000)}).status_code == 201


def test_meta_and_health_do_not_leak(client: TestClient, settings_env: Any) -> None:
    ready = client.get("/api/health/ready")
    assert ready.status_code == 200 and ready.json()["checks"]["database"] == "ok"
    settings_env(OPENAI_API_KEY="test-dummy-openai-key")
    text = client.get("/api/meta").text + client.get("/api/health/ready").text
    assert "test-dummy" not in text and "postgresql" not in text


def test_production_refuses_the_development_secret() -> None:
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        Settings(app_env="production", jwt_secret_key="dev-only-insecure-secret-change-me-0123456789")


def test_logs_are_redacted(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    from app.main import RedactingFilter

    record = logging.LogRecord(
        "x", logging.INFO, "", 0, "connect %s", ("postgresql://u:hunter2secret@db/x",), None
    )
    RedactingFilter().filter(record)
    assert "hunter2secret" not in record.getMessage()
