"""Charts, analyst conversations, reports, PDF output and AI providers. Every model call here is scripted."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest

from app.ai.providers import AIError, get_provider
from app.data.frames import query_slot
from tests.conftest import Account, FakeAnthropic, HttpRecorder, run_jobs
from tests.test_ai import make_plan, step

BAR = {"type": "bar", "x": "category", "y": "revenue", "aggregation": "sum"}


def ask(account: Account, dataset: dict[str, Any], question: str, **kw: Any) -> dict[str, Any]:
    r = account.post(f"/datasets/{dataset['id']}/ask", json={"question": question, **kw})
    assert r.status_code == 201, r.text
    return dict(r.json())


def test_chart_data_and_csv(account: Account, orders: dict[str, Any]) -> None:
    url = f"/datasets/{orders['id']}"
    r = account.post(f"{url}/chart-data", json={"spec": BAR})
    assert r.status_code == 200, r.text
    assert [(d["x"], d["v"][0]) for d in r.json()["data"]] == [
        ("Toys", 900.4),
        ("Books", 50.2),
        ("Food", 25.05),
    ]
    table = account.post(f"{url}/chart-csv", json={"spec": BAR})
    assert "Toys,900.4" in table.text and table.headers["content-type"].startswith("text/csv")
    bad_specs: list[dict[str, Any]] = [
        {"type": "bar", "x": "nope"},
        {"type": "bar", "x": "category", "y": "region", "aggregation": "sum"},
        {"type": "python"},
    ]
    for bad in bad_specs:
        assert account.post(f"{url}/chart-data", json={"spec": bad}).status_code == 422


def test_saved_charts_follow_the_current_version(account: Account, orders: dict[str, Any]) -> None:
    saved = account.post("/charts", json={"dataset_id": orders["id"], "name": " Revenue ", "spec": BAR})
    assert saved.status_code == 201 and saved.json()["name"] == "Revenue"
    chart = f"/charts/{saved.json()['id']}"
    d = account.clean(orders, {"op": "remove_duplicates"})
    data = account.get(f"{chart}/data").json()
    assert data["version"] == 2 and data["data"][0]["v"][0] == 600.25
    account.clean(d, {"op": "remove_columns", "columns": ["category"]})
    r = account.get(f"{chart}/data")
    assert r.status_code == 422 and "no longer fits" in r.json()["detail"]
    changed = account.patch(chart, json={"name": "New", "spec": {"type": "bar", "x": "region"}})
    assert changed.json()["name"] == "New"
    assert len(account.get("/charts", params={"dataset_id": orders["id"]}).json()) == 1
    assert account.delete(chart).status_code == 204


def test_questions_without_any_ai_key(account: Account, orders: dict[str, Any]) -> None:
    first = "Which category generates the highest revenue?"
    body = ask(account, orders, first)
    a = body["message"]["answer"]
    assert a["planner"] == "rules" and a["provider"] is None
    assert "No AI provider is configured" in " ".join(a["notes"])
    assert a["results"][0]["rows"][0][:2] == ["Toys", 900.4]
    conversation = f"/conversations/{body['conversation']['id']}"
    ask(account, orders, "how many rows are there?", conversation_id=body["conversation"]["id"])
    stored = account.get(conversation).json()
    assert [m["question"] for m in stored["messages"]] == [first, "how many rows are there?"]
    assert stored["messages"][0]["version_number"] == 1
    assert account.post(f"/datasets/{orders['id']}/ask", json={"question": " \n "}).status_code == 422
    assert account.delete(conversation).status_code == 204


def test_ai_answers_are_grounded(
    account: Account, orders: dict[str, Any], fake_anthropic: FakeAnthropic
) -> None:
    good = "Toys has the highest revenue with 900.4."
    bad = "Revenue will reach 12,345 next year."
    fake_anthropic.set(
        make_plan(
            step(
                "aggregate",
                group_by=[{"column": "category", "grain": "none"}],
                metrics=[{"agg": "sum", "column": "revenue"}],
            )
        ),
        {"statements": [{"kind": "fact", "text": good}, {"kind": "fact", "text": bad}]},
    )
    a = ask(account, orders, "best category?")["message"]["answer"]
    texts = [s["text"] for s in a["statements"]]
    assert good in texts and bad not in texts
    assert a["provider"] == "anthropic" and len(fake_anthropic.calls) == 2
    assert account.get("").json()["usage"]["ai_requests"]["used"] == 2


def test_the_workspace_controls_ai(
    account: Account, orders: dict[str, Any], fake_anthropic: FakeAnthropic, settings_env: Any
) -> None:
    def answer(**kw: Any) -> dict[str, Any]:
        return dict(ask(account, orders, "total revenue", **kw)["message"]["answer"])

    assert answer(use_ai=False)["planner"] == "rules"
    assert account.patch("", json={"ai_enabled": False}).status_code == 200
    assert "switched off" in " ".join(answer()["notes"])
    account.patch("", json={"ai_enabled": True})
    settings_env(AI_REQUESTS_PER_DAY_PER_WORKSPACE="0")
    assert answer()["planner"] == "rules"
    assert fake_anthropic.calls == []


def test_provider_outage_still_gives_an_answer(
    account: Account, orders: dict[str, Any], http_ai: HttpRecorder, settings_env: Any
) -> None:
    settings_env(AI_PROVIDER="openai", OPENAI_API_KEY="test-dummy-openai-key")
    http_ai.responses = [(500, {"error": "down"})]
    a = ask(account, orders, "total revenue by region")["message"]["answer"]
    assert a["status"] == "answered" and a["planner"] == "rules" and "unavailable" in " ".join(a["notes"])


# --------------------------------------------------------------------------- reports


def make_report(account: Account, dataset: dict[str, Any], **kw: Any) -> dict[str, Any]:
    r = account.post("/reports", json={"dataset_id": dataset["id"], **kw})
    assert r.status_code == 202, r.text
    run_jobs()
    return dict(account.get(f"/reports/{r.json()['id']}").json())


def pdf_text(content: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(content)).pages)


def test_report_without_ai(account: Account, orders: dict[str, Any]) -> None:
    report = make_report(account, orders, title="Q1 <b>Звіт</b> & more")
    assert report["status"] == "completed", report["error"]
    content = report["content"]
    assert content["columns"] == {"measure": "revenue", "date": "order_date", "category": "category"}
    keys = [s["key"] for s in content["sections"]]
    assert keys[:5] == ["overview", "quality", "statistics", "trends", "groups"]
    groups = next(s for s in content["sections"] if s["key"] == "groups")["results"][0]
    assert groups["rows"][0][:2] == ["Toys", 900.4] and groups["chart_data"]["data"]
    assert content["ai"]["status"] == "off" and content["ai"]["statements"] == []
    assert any("duplicate" in x for x in content["limitations"])
    pdf = account.get(f"/reports/{report['id']}/pdf")
    assert pdf.content.startswith(b"%PDF") and pdf.headers["content-type"] == "application/pdf"
    text = pdf_text(pdf.content)
    assert "<b>Звіт</b>" in text and "900.4" in text and "Limitations" in text and "No AI provider" in text


def test_report_ai_text_is_checked_and_labelled(
    account: Account, orders: dict[str, Any], fake_anthropic: FakeAnthropic
) -> None:
    fake_anthropic.set(
        {
            "statements": [
                {"kind": "fact", "text": "Toys has the highest revenue with 900.4."},
                {"kind": "interpretation", "text": "The shop may depend on a single category."},
                {"kind": "fact", "text": "Books earned 99,999."},
            ]
        }
    )
    report = make_report(account, orders)
    ai = report["content"]["ai"]
    assert ai["status"] == "used" and [s["kind"] for s in ai["statements"]] == ["fact", "interpretation"]
    text = pdf_text(account.get(f"/reports/{report['id']}/pdf").content)
    assert "Interpretation: The shop may depend" in text and "99,999" not in text


def test_report_survives_an_ai_failure(
    account: Account, orders: dict[str, Any], fake_anthropic: FakeAnthropic
) -> None:
    fake_anthropic.set(("", "refusal"))
    report = make_report(account, orders)
    assert report["status"] == "completed" and report["content"]["ai"]["status"] == "unavailable"


def test_report_column_choices(account: Account, orders: dict[str, Any]) -> None:
    r = account.post("/reports", json={"dataset_id": orders["id"], "measure": "region"})
    assert r.status_code == 422 and "cannot be used" in r.json()["detail"]
    report = make_report(account, orders, category="region")
    assert report["content"]["columns"]["category"] == "region"


@pytest.mark.parametrize(
    "content", ["name\nAnn\nBob\n", "v\n1\n", "a,b\n,\nx,\n", "x\n" + "w" * 5_000 + "\n"]
)
def test_reports_on_odd_datasets(account: Account, content: str) -> None:
    report = make_report(account, account.dataset(content))
    assert report["status"] == "completed", report["error"]
    assert account.get(f"/reports/{report['id']}/pdf").status_code == 200


def test_sample_report_is_marked_as_synthetic(account: Account) -> None:
    sample = account.post("/datasets/sample").json()
    run_jobs()
    report = make_report(account, sample)
    keys = {s["key"] for s in report["content"]["sections"]}
    assert keys >= {"trends", "groups", "anomalies", "relationships"}
    assert "synthetic sample" in pdf_text(account.get(f"/reports/{report['id']}/pdf").content)


# --------------------------------------------------------------------------- providers


def test_openai_request(http_ai: HttpRecorder, settings_env: Any) -> None:
    settings_env(AI_PROVIDER="openai", OPENAI_API_KEY="test-dummy-openai-key")
    ok = {"choices": [{"message": {"content": '{"a": 1}'}, "finish_reason": "stop"}]}
    http_ai.responses = [(429, {}), (200, ok)]
    assert get_provider().complete("s", "u", {"type": "object"}, "n") == {"a": 1}
    sent = json.loads(http_ai.requests[0].content)
    assert len(http_ai.requests) == 2 and http_ai.requests[0].url.host == "api.openai.com"
    assert (
        sent["response_format"]["type"] == "json_schema" and sent["response_format"]["json_schema"]["strict"]
    )


def test_gemini_request(http_ai: HttpRecorder, settings_env: Any) -> None:
    settings_env(AI_PROVIDER="gemini", GEMINI_API_KEY="test-dummy-gemini-key")
    candidate = {"content": {"parts": [{"text": '{"a": 2}'}]}, "finishReason": "STOP"}
    http_ai.responses = [(200, {"candidates": [candidate]})]
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    assert get_provider().complete("s", "u", schema, "n") == {"a": 2}
    request = http_ai.requests[0]
    assert "test-dummy" not in str(request.url) and b"additionalProperties" not in request.content


def test_provider_errors_are_readable(
    http_ai: HttpRecorder, fake_anthropic: FakeAnthropic, settings_env: Any
) -> None:
    fake_anthropic.set(('{"a": ', "max_tokens"))
    with pytest.raises(AIError, match="token limit"):
        get_provider().complete("s", "u", {}, "n")
    fake_anthropic.set("not json")
    with pytest.raises(AIError, match="invalid JSON"):
        get_provider().complete("s", "u", {}, "n")
    settings_env(AI_PROVIDER="openai", OPENAI_API_KEY="test-dummy-openai-key")
    http_ai.responses = [(401, {"error": "bad key test-dummy-openai-key"})]
    with pytest.raises(AIError, match="rejected the API key") as e:
        get_provider().complete("s", "u", {}, "n")
    assert "test-dummy" not in str(e.value)


def test_too_many_parallel_analyses_are_refused(
    account: Account, orders: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.data import frames

    monkeypatch.setattr(frames, "SLOT_WAIT_SECONDS", 0.05)
    url = f"/datasets/{orders['id']}/chart-data"
    with query_slot(), query_slot(), query_slot():
        r = account.post(url, json={"spec": BAR})
    assert r.status_code == 503 and r.headers["retry-after"]
    assert account.post(url, json={"spec": BAR}).status_code == 200
