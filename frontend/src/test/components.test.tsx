import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { canStack } from "@/components/ChartView";
import { DataTable } from "@/components/common";
import { FilterEditor } from "@/components/FilterEditor";
import { ChartPanel, SimpleTable } from "@/components/ResultView";
import { StepEditor } from "@/components/StepEditor";
import type { ChartData, Column, Condition, Step } from "@/lib/types";
import { AnswerView } from "@/pages/Analyst";

const columns: Column[] = [
  { name: "region", type: "text" },
  { name: "revenue", type: "decimal" },
];

const chart: ChartData = {
  type: "bar", x_label: "region", x_kind: "text", y_label: "Sum of revenue", series: ["A", "B"],
  data: [{ x: "North", v: [1, 2] }], rows_total: 3, rows_filtered_out: 0, rows_excluded: [], rows_used: 3, notes: [],
};

const withQueries = (ui: React.ReactNode) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

describe("DataTable", () => {
  it("shows hostile cells as text and marks missing values", () => {
    const { container } = render(<DataTable columns={columns} rows={[['<img src=x onerror="alert(1)">', null], ["", 0]]} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain("<img src=x");
    expect(screen.getAllByText("missing")).toHaveLength(1);
    expect(screen.getByText("0")).toBeInTheDocument();
  });
  it("sorts through an accessible button", async () => {
    const onSort = vi.fn();
    render(<DataTable columns={columns} rows={[]} onSort={onSort} sort={{ column: "revenue", descending: true }} />);
    expect(screen.getByRole("columnheader", { name: /revenue/ })).toHaveAttribute("aria-sort", "descending");
    await userEvent.click(screen.getByRole("button", { name: /region/ }));
    expect(onSort).toHaveBeenCalledWith("region");
  });
});

describe("SimpleTable", () => {
  it("shows a limited number of rows with a way to see all", async () => {
    render(<SimpleTable columns={["n"]} rows={Array.from({ length: 30 }, (_, i) => [`row ${i}`])} max={5} />);
    expect(screen.queryByText("row 20")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Show all 30 rows/ }));
    expect(screen.getByText("row 29")).toBeInTheDocument();
  });
});

describe("charts", () => {
  it("stack only parts that add up", () => {
    expect(canStack(chart)).toBe(true);
    expect(canStack({ ...chart, y_label: "Average of revenue" })).toBe(false);
    expect(canStack({ ...chart, data: [{ x: "North", v: [1, -2] }] })).toBe(false);
  });
  it("offer the same data as a table", async () => {
    render(<ChartPanel chart={chart} />);
    await userEvent.click(screen.getByRole("radio", { name: "table" }));
    expect(screen.getByRole("columnheader", { name: "B" })).toBeInTheDocument();
    expect(screen.getByText("Based on 3 of 3 rows.")).toBeInTheDocument();
  });
});

describe("FilterEditor", () => {
  it("builds a condition that fits the column", async () => {
    const seen: Condition[][] = [];
    function Host() {
      const [c, setC] = useState<Condition[]>([]);
      return (
        <FilterEditor
          columns={columns}
          conditions={c}
          match="all"
          onChange={(next) => {
            seen.push(next);
            setC(next);
          }}
        />
      );
    }
    render(<Host />);
    await userEvent.click(screen.getByRole("button", { name: /Add filter/ }));
    await userEvent.selectOptions(screen.getByLabelText("Filter column"), "revenue");
    await userEvent.selectOptions(screen.getByLabelText("Filter condition"), "gte");
    await userEvent.type(screen.getByLabelText("Value"), "12.5");
    expect(seen.at(-1)).toEqual([{ column: "revenue", op: "gte", value: "12.5" }]);
  });
});

describe("StepEditor", () => {
  it("resets a numeric strategy when a text column is added", async () => {
    const onChange = vi.fn<(s: Step) => void>();
    withQueries(<StepEditor step={{ op: "handle_missing", columns: ["revenue"], strategy: "mean" }} columns={columns} onChange={onChange} />);
    await userEvent.click(screen.getByLabelText("region"));
    expect(onChange).toHaveBeenLastCalledWith({ op: "handle_missing", columns: ["revenue", "region"], strategy: "drop_rows" });
  });
  it("turns an empty replacement into a missing value", async () => {
    const onChange = vi.fn<(s: Step) => void>();
    withQueries(<StepEditor step={{ op: "replace_values", column: "region", replacements: {} }} columns={columns} onChange={onChange} />);
    await userEvent.type(screen.getByLabelText("Current value"), "x");
    expect(onChange).toHaveBeenLastCalledWith({ op: "replace_values", column: "region", replacements: { x: null } });
  });
});

describe("AnswerView", () => {
  const answer = {
    planner: "ai" as const, provider: "anthropic", model: "m", interpretation: "Sum", status: "answered" as const, reason: "", notes: [], results: [],
    statements: [
      { kind: "fact" as const, text: "North leads." },
      { kind: "interpretation" as const, text: "Perhaps demand is higher there." },
    ],
  };
  it("separates computed facts from AI interpretation", async () => {
    withQueries(<AnswerView answer={answer} datasetId="d" stale />);
    await waitFor(() => expect(screen.getByText("AI interpretation, not a computed fact")).toBeInTheDocument());
    expect(screen.getByText("Perhaps demand is higher there.").closest("div")).toHaveTextContent("not a computed fact");
    expect(screen.getByText("North leads.").closest("ul")).not.toHaveTextContent("Perhaps");
  });
  it("gives the reason when there is no answer", () => {
    withQueries(<AnswerView answer={{ ...answer, status: "cannot_answer", reason: "There is no date column.", statements: [] }} datasetId="d" stale />);
    expect(screen.getByText("There is no date column.")).toBeInTheDocument();
  });
});
