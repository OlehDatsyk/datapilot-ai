"""End-to-end smoke test against a running DataPilot AI deployment.

    python scripts/smoke_test.py https://your-app.onrender.com

It registers a throwaway account, uploads a small file with known contents and checks the figures that come
back from every part of the product: preview, profile, cleaning, charts, questions, reports and exports. AI is
switched off for every request, so it costs nothing. The throwaway workspace is deleted at the end.
"""

from __future__ import annotations

import io
import secrets
import sys
import time
import zipfile
from typing import Any

import httpx

# 6 rows, one exact duplicate, one missing amount. Sum = 10+20+20+30.5+(-5) = 75.5; without the copy 55.5.
CSV = (
    "id,region,amount,day\n"
    "1,North,10,2025-01-05\n"
    "2,South,20,2025-01-20\n"
    "2,South,20,2025-01-20\n"
    "3,North,30.5,2025-02-03\n"
    "4,Żółw,-5,2025-02-10\n"
    "5,South,,2025-03-01\n"
)


def main(base: str) -> int:
    with httpx.Client(base_url=base.rstrip("/"), headers={"X-DP-Client": "web"}, timeout=90) as c:

        def check(name: str, ok: bool, detail: Any = "") -> None:
            print(f"[{'PASS' if ok else 'FAIL'}] {name}{f' - {detail}' if detail != '' else ''}")
            if not ok:
                raise SystemExit(1)

        def wait(url: str, done: Any) -> dict[str, Any]:
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                body: dict[str, Any] = c.get(url).json()
                if done(body):
                    return body
                time.sleep(1)
            raise SystemExit(f"[FAIL] timed out waiting for {url}")

        r = c.get("/api/health")
        check("health", r.status_code == 200, r.text[:100])
        r = c.get("/api/health/ready")
        check("database and migrations", r.status_code == 200, r.text[:250])
        r = c.get("/")
        check("web UI served", r.status_code == 200 and '<div id="root">' in r.text)

        email = f"smoke-{secrets.token_hex(6)}@example.com"
        password = "Smoke-" + secrets.token_urlsafe(18)
        r = c.post(
            "/api/auth/register", json={"email": email, "password": password, "full_name": "Smoke Test"}
        )
        check("register", r.status_code == 201, "" if r.status_code == 201 else r.text[:200])
        r = c.post("/api/auth/login", json={"email": email, "password": password})
        check("sign in", r.status_code == 200, "" if r.status_code == 200 else r.text[:200])
        c.headers["Authorization"] = "Bearer " + r.json()["access_token"]
        ws = f"/api/workspaces/{c.get('/api/workspaces').json()[0]['id']}"
        try:
            meta = c.get("/api/meta").json()
            check("AI status reported", isinstance(meta["ai"]["configured"], bool), meta["ai"]["message"])

            r = c.post(f"{ws}/datasets", files={"file": ("smoke.csv", CSV.encode(), "text/csv")})
            check("upload", r.status_code in (201, 202), "" if r.is_success else r.text[:200])
            ds = f"{ws}/datasets/{r.json()['id']}"
            body = wait(ds, lambda d: d["status"] in ("completed", "failed"))
            check("import", body["status"] == "completed", (body.get("job") or {}).get("error", ""))

            rows = c.get(f"{ds}/rows").json()
            check("preview", rows["total"] == 6 and rows["rows"][4][1] == "Żółw")
            p = c.get(f"{ds}/profile").json()
            check(
                "profile",
                (p["duplicate_rows"], p["missing_cells"]) == (1, 1),
                f"quality {p['quality']['score']}",
            )

            steps = {
                "version_id": body["current_version_id"],
                "operations": [{"op": "remove_duplicates", "columns": [], "keep": "first"}],
            }
            r = c.post(f"{ds}/transform/preview", json=steps)
            check("cleaning preview", r.status_code == 200 and r.json()["row_count"] == 5)
            check("cleaning applied", c.post(f"{ds}/transform", json=steps).is_success)
            body = wait(
                ds, lambda d: d["version"]["number"] == 2 or (d["job"] or {}).get("status") == "failed"
            )
            check("new version", (body["version"]["number"], body["row_count"]) == (2, 5))

            spec = {"type": "bar", "x": "region", "y": "amount", "aggregation": "sum"}
            chart = c.post(f"{ds}/chart-data", json={"spec": spec}).json()
            check(
                "chart from real rows",
                {d["x"]: d["v"][0] for d in chart["data"]} == {"North": 40.5, "South": 20, "Żółw": -5},
            )

            r = c.post(f"{ds}/ask", json={"question": "What is the total amount?", "use_ai": False})
            answer = r.json()["message"]["answer"]
            check(
                "question answered",
                any("55.5" in s["text"] for s in answer["statements"]),
                answer["statements"][0]["text"],
            )

            r = c.post(f"{ws}/reports", json={"dataset_id": body["id"], "title": "Smoke", "use_ai": False})
            check("report started", r.is_success, "" if r.is_success else r.text[:200])
            url = f"{ws}/reports/{r.json()['id']}"
            report = wait(url, lambda d: d["status"] in ("completed", "failed"))
            check("report", report["status"] == "completed", report["error"])
            check("report PDF", c.get(f"{url}/pdf").content.startswith(b"%PDF"))

            check("original unchanged", c.get(f"{ds}/original").content == CSV.encode())
            check("CSV export", c.get(f"{ds}/export", params={"format": "csv"}).text.count("\n") == 6)
            xlsx = c.get(f"{ds}/export", params={"format": "xlsx"}).content
            check("Excel export", "xl/workbook.xml" in zipfile.ZipFile(io.BytesIO(xlsx)).namelist())

            # The other two formats, through the same queue. The Excel file is the one exported above.
            records = b'[{"city": "Lviv", "n": 1}, {"city": "Gdynia", "n": 2}]'
            for name, data, count in (("again.xlsx", xlsx, 5), ("records.json", records, 2)):
                r = c.post(f"{ws}/datasets", files={"file": (name, data)})
                d = wait(f"{ws}/datasets/{r.json()['id']}", lambda d: d["status"] in ("completed", "failed"))
                check(f"import {name}", d["row_count"] == count, (d.get("job") or {}).get("error", ""))
        finally:
            print(f"[INFO] clean-up: delete workspace -> HTTP {c.delete(ws).status_code}")
    print("Smoke test passed.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
