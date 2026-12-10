import { Download } from "lucide-react";
import { lazy, Suspense, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Spinner } from "@/components/common";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/overlay";
import { errorMessage } from "@/lib/api";
import { saveChart } from "@/lib/chartImage";
import { accounting, chartTitle } from "@/lib/charts";
import type { CategoryPoint, Cell, ChartData, QueryResult, ScatterPoint } from "@/lib/types";
import { cellText, cn, formatNumber } from "@/lib/utils";

const ChartView = lazy(() => import("@/components/ChartView"));

/** A small result table: the figures behind a statement or a chart. */
export function SimpleTable({ columns, rows, max = 12 }: { columns: string[]; rows: Cell[][]; max?: number }) {
  const [all, setAll] = useState(false);
  if (!rows.length) return null;
  const numeric = columns.map((_, i) => rows.some((r) => typeof r[i] === "number") && rows.every((r) => r[i] === null || typeof r[i] === "number"));
  const shown = all ? rows : rows.slice(0, max);
  return (
    <div>
      <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Result table">
        <table className="w-full text-[13px]">
          <thead>
            <tr>
              {columns.map((c, i) => (
                <th key={i} scope="col" className={cn("whitespace-nowrap border-b border-input py-1.5 pr-4 text-left font-medium last:pr-1", numeric[i] && "text-right")}>
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row, i) => (
              <tr key={i}>
                {row.map((v, j) => (
                  <td key={j} className={cn("max-w-72 truncate border-b border-border py-1.5 pr-4 last:pr-1", numeric[j] && "text-right tabular-nums")} title={cellText(v)}>
                    {v === null ? <span className="text-muted-foreground">—</span> : typeof v === "number" && j > 0 ? formatNumber(v) : cellText(v)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > max && (
        <button className="mt-2 text-sm text-accent hover:underline" onClick={() => setAll(!all)}>
          {all ? "Show fewer rows" : `Show all ${formatNumber(rows.length)} rows`}
        </button>
      )}
    </div>
  );
}

export function chartRows(chart: ChartData): { columns: string[]; rows: Cell[][] } {
  if (chart.type === "scatter") {
    const points = chart.data as ScatterPoint[];
    const grouped = chart.series.length > 1;
    return {
      columns: [chart.x_label, chart.y_label, ...(grouped ? ["Group"] : [])],
      rows: points.map((p) => [p.x, p.y, ...(grouped ? [chart.series[p.s]] : [])]),
    };
  }
  const pie = chart.type === "pie";
  return {
    columns: [chart.x_label, ...chart.series, ...(pie ? ["Share %"] : [])],
    rows: (chart.data as CategoryPoint[]).map((d) => [d.x, ...d.v, ...(pie ? [d.share ?? null] : [])]),
  };
}

/** A chart with everything needed to judge it: what was left out, the same data as a table, and downloads. */
export function ChartPanel({ chart, title, onCsv }: { chart: ChartData; title?: string; onCsv?: () => void }) {
  const [mode, setMode] = useState<"chart" | "table">("chart");
  const ref = useRef<HTMLDivElement>(null);
  const name = useId();
  const heading = title ?? chartTitle(chart);
  const table = chartRows(chart);
  const save = async (format: "png" | "svg") => {
    try {
      if (ref.current) await saveChart(ref.current, chart, heading, format);
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };
  return (
    <figure className="min-w-0">
      <figcaption className="mb-3 flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1 font-medium">{heading}</span>
        <span className="inline-flex rounded-md border border-input p-0.5 text-xs" role="radiogroup" aria-label="View">
          {(["chart", "table"] as const).map((m) => (
            <label key={m} className={cn("cursor-pointer rounded px-2 py-1 capitalize has-focus-visible:outline-2 has-focus-visible:outline-accent", mode === m && "bg-muted font-medium")}>
              <input type="radio" name={name} className="sr-only" checked={mode === m} onChange={() => setMode(m)} />
              {m}
            </label>
          ))}
        </span>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" size="sm">
              <Download /> Save
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem disabled={mode !== "chart"} onSelect={() => void save("png")}>
              Image (PNG)
            </DropdownMenuItem>
            <DropdownMenuItem disabled={mode !== "chart"} onSelect={() => void save("svg")}>
              Vector image (SVG)
            </DropdownMenuItem>
            {onCsv && <DropdownMenuItem onSelect={onCsv}>Chart data (CSV)</DropdownMenuItem>}
          </DropdownMenuContent>
        </DropdownMenu>
      </figcaption>
      {mode === "chart" ? (
        <div ref={ref}>
          <Suspense fallback={<Spinner />}>
            <ChartView chart={chart} />
          </Suspense>
        </div>
      ) : (
        <SimpleTable columns={table.columns} rows={table.rows} max={25} />
      )}
      <ChartAccounting chart={chart} />
    </figure>
  );
}

/** Says how many rows a chart uses and why any are missing from it. */
export function ChartAccounting({ chart }: { chart: ChartData }) {
  return <p className="mt-3 text-xs text-muted-foreground">{accounting(chart).join(" ")}</p>;
}

export function ResultView({ result, showTitle = true, chart }: { result: QueryResult; showTitle?: boolean; chart?: ChartData }) {
  const drawn = chart ?? result.chart_data;
  return (
    <div className="space-y-4">
      {drawn ? <ChartPanel chart={drawn} title={result.title} /> : showTitle && <h3 className="font-medium">{result.title}</h3>}
      <SimpleTable columns={result.columns} rows={result.rows} />
      {result.notes.map((n) => (
        <p key={n} className="text-xs text-muted-foreground">
          {n}
        </p>
      ))}
    </div>
  );
}
