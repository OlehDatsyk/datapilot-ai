import { afterEach, describe, expect, it, vi } from "vitest";
import { isComplete, operatorsFor, readValue } from "@/components/FilterEditor";
import { chartRows } from "@/components/ResultView";
import { api, filenameFromDisposition, setAccessToken } from "@/lib/api";
import { accounting, defaultSpec, xColumns } from "@/lib/charts";
import { columnsAfter, defaultStep, STEP_TYPES, stepProblem, strategiesFor } from "@/lib/steps";
import type { ChartData, Column } from "@/lib/types";
import { cellText, compactNumber, formatBytes, formatNumber } from "@/lib/utils";
import { suggestQuestions } from "@/pages/Analyst";
import { passwordProblems, safeNext } from "@/pages/Auth";

const columns: Column[] = [
  { name: "id", type: "integer" },
  { name: "region", type: "text" },
  { name: "unit price", type: "decimal" },
  { name: "revenue", type: "decimal" },
  { name: "day", type: "date" },
];

describe("values from a dataset", () => {
  it("are shown exactly, without separators or rounding", () => {
    expect(cellText(2025)).toBe("2025");
    expect(cellText(0.123456789)).toBe("0.123456789");
    expect(cellText("9007199254740993")).toBe("9007199254740993");
    expect(cellText(false)).toBe("false");
    expect(cellText(null)).toBe("");
    expect(cellText(0)).toBe("0");
  });
  it("computed figures are readable and never shown as zero when they are not", () => {
    expect(formatNumber(1234567.891)).toBe("1,234,567.89");
    expect(formatNumber(0.00001)).toBe("1.00e-5");
    expect(formatNumber(0)).toBe("0");
    expect(compactNumber(26337.58)).toBe("26.3K");
    expect(formatBytes(1536)).toBe("2 KB");
  });
});

describe("filters", () => {
  it("keep text as text and big numbers exact", () => {
    expect(readValue("007", "text")).toBe("007");
    expect(readValue("42", "integer")).toBe(42);
    expect(readValue("9007199254740993", "integer")).toBe("9007199254740993");
    expect(readValue("0.10", "decimal")).toBe("0.10");
    expect(readValue("true", "boolean")).toBe(true);
  });
  it("offer only operators that fit the column", () => {
    expect(operatorsFor("text")).not.toContain("gt");
    expect(operatorsFor("decimal")).not.toContain("contains");
    expect(operatorsFor("boolean")).toEqual(["eq", "is_missing", "not_missing"]);
  });
  it("are ignored until they are complete", () => {
    expect(isComplete({ column: "a", op: "eq", value: "" })).toBe(false);
    expect(isComplete({ column: "a", op: "eq", value: 0 })).toBe(true);
    expect(isComplete({ column: "a", op: "eq", value: false })).toBe(true);
    expect(isComplete({ column: "a", op: "between", values: [1, ""] })).toBe(false);
    expect(isComplete({ column: "a", op: "is_missing" })).toBe(true);
  });
});

describe("chart defaults", () => {
  it("only use columns that fit the chart", () => {
    expect(xColumns("time_series", columns).map((c) => c.name)).toEqual(["day"]);
    expect(xColumns("histogram", columns).map((c) => c.name)).toEqual(["id", "unit price", "revenue"]);
    expect(defaultSpec("time_series", columns.slice(0, 2))).toBeNull();
    expect(defaultSpec("scatter", [columns[0]])).toBeNull();
  });
  it("keep earlier choices and filters", () => {
    const previous = { type: "bar" as const, x: "region", y: "revenue", aggregation: "sum" as const, filters: [{ column: "id", op: "gt" as const, value: 1 }] };
    const next = defaultSpec("pie", columns, previous);
    expect(next).toMatchObject({ type: "pie", x: "region", y: "revenue", aggregation: "sum", filters: previous.filters });
  });
});

describe("chart accounting", () => {
  const chart: ChartData = {
    type: "bar", x_label: "region", x_kind: "text", y_label: "Sum of revenue", series: ["Sum of revenue"],
    data: [{ x: "North", v: [10] }, { x: "South", v: [null] }],
    rows_total: 100, rows_filtered_out: 10, rows_excluded: [{ reason: "missing revenue", count: 5 }], rows_used: 85, notes: ["Other groups are combined."],
  };
  it("names every row that is not in the chart", () => {
    expect(accounting(chart)).toEqual(["Based on 85 of 100 rows.", "10 rows do not match the filters.", "5 rows left out: missing revenue.", "Other groups are combined."]);
  });
  it("keeps missing values missing in the table view", () => {
    expect(chartRows(chart)).toEqual({ columns: ["region", "Sum of revenue"], rows: [["North", 10], ["South", null]] });
  });
});

describe("cleaning steps", () => {
  it("follow renamed, removed, converted and added columns", () => {
    const after = columnsAfter(columns, [
      { op: "rename_column", column: "region", new_name: "area" },
      { op: "remove_columns", columns: ["id"] },
      { op: "change_type", column: "day", to: "text" },
      { op: "calculated_column", name: "double", formula: "[revenue] * 2" },
    ]);
    expect(after.map((c) => `${c.name}:${c.type}`)).toEqual(["area:text", "unit price:decimal", "revenue:decimal", "day:text", "double:decimal"]);
  });
  it("have a default and a completeness check for every type", () => {
    for (const { op } of STEP_TYPES) {
      const step = defaultStep(op, columns);
      expect(step.op).toBe(op);
      expect([null, "string"]).toContain(stepProblem(step) === null ? null : typeof stepProblem(step));
    }
    expect(stepProblem({ op: "handle_missing", columns: ["a"], strategy: "fill_value", value: "" })).toMatch(/value/);
  });
  it("offer averages only for numbers", () => {
    const names = (chosen: string[]) => strategiesFor(columns, chosen).map((s) => s.value);
    expect(names(["revenue"])).toContain("mean");
    expect(names(["revenue", "region"])).not.toContain("mean");
    expect(names([])).not.toContain("mean");
  });
});

describe("suggested questions", () => {
  it("prefer the most telling number over prices and ids", () => {
    expect(suggestQuestions(columns)).toContain("Which region has the highest revenue?");
    expect(suggestQuestions([{ name: "note", type: "text" }])).toEqual(["Which records contain missing information?"]);
  });
});

describe("account forms", () => {
  it("prevent open redirects", () => {
    expect(safeNext("/app/reports")).toBe("/app/reports");
    for (const bad of ["https://evil.example", "//evil.example", "javascript:alert(1)", null]) expect(safeNext(bad)).toBe("/app");
  });
  it("check password strength like the API", () => {
    expect(passwordProblems("short")).not.toHaveLength(0);
    expect(passwordProblems("Correct-Horse-42")).toHaveLength(0);
  });
});

describe("api client", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setAccessToken(null);
  });
  const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

  it("refreshes an expired session once and repeats the request", async () => {
    setAccessToken("old");
    const calls: [string, string | undefined][] = [];
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      const auth = (init.headers as Record<string, string>).Authorization;
      calls.push([url, auth]);
      if (url === "/api/auth/refresh") return json(200, { access_token: "new" });
      return auth === "Bearer new" ? json(200, { ok: true }) : json(401, { detail: "expired" });
    });
    expect(await api("/api/x")).toEqual({ ok: true });
    expect(calls).toEqual([["/api/x", "Bearer old"], ["/api/auth/refresh", undefined], ["/api/x", "Bearer new"]]);
  });
  it("turns error bodies into readable messages", async () => {
    vi.stubGlobal("fetch", async () => json(422, { detail: "Unknown column" }));
    await expect(api("/api/x")).rejects.toMatchObject({ status: 422, message: "Unknown column" });
  });
  it("reads Unicode file names", () => {
    expect(filenameFromDisposition("attachment; filename=\"x.csv\"; filename*=UTF-8''%C5%BC%C3%B3%C5%82w.csv")).toBe("żółw.csv");
    expect(filenameFromDisposition('attachment; filename="a.csv"')).toBe("a.csv");
  });
});
