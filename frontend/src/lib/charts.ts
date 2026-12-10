import type { ChartData, ChartSpec, ChartType, Column } from "./types";
import { formatNumber, isNumeric, isTemporal } from "./utils";

export function chartTitle(chart: ChartData): string {
  if (chart.type === "histogram") return `Distribution of ${chart.x_label}`;
  if (chart.type === "scatter") return `${chart.y_label} against ${chart.x_label}`;
  return `${chart.y_label} by ${chart.x_label}`;
}

/** How many rows a chart uses and why any are missing from it. */
export function accounting(chart: ChartData): string[] {
  const parts = [`Based on ${formatNumber(chart.rows_used)} of ${formatNumber(chart.rows_total)} rows.`];
  if (chart.rows_filtered_out) parts.push(`${formatNumber(chart.rows_filtered_out)} rows do not match the filters.`);
  for (const e of chart.rows_excluded) parts.push(`${formatNumber(e.count)} rows left out: ${e.reason}.`);
  if (chart.correlation && chart.correlation.r !== null) parts.push(`Correlation r = ${chart.correlation.r} (${formatNumber(chart.correlation.n)} points).`);
  return [...parts, ...chart.notes];
}

export const CHART_TYPES: { value: ChartType; label: string; use: string }[] = [
  { value: "bar", label: "Bar", use: "Compare groups" },
  { value: "time_series", label: "Time series", use: "Show change over time" },
  { value: "line", label: "Line", use: "Follow an ordered value" },
  { value: "pie", label: "Pie", use: "Show parts of a whole" },
  { value: "scatter", label: "Scatter", use: "Relate two numbers" },
  { value: "histogram", label: "Histogram", use: "Show how values are spread" },
];

/** Columns that can be used on the horizontal axis of each chart type. */
export function xColumns(type: ChartType, columns: Column[]): Column[] {
  if (type === "time_series") return columns.filter((c) => isTemporal(c.type));
  if (type === "scatter" || type === "histogram") return columns.filter((c) => isNumeric(c.type));
  return columns;
}

/** A sensible starting chart for a type, keeping earlier choices where they still fit. */
export function defaultSpec(type: ChartType, columns: Column[], previous?: ChartSpec): ChartSpec | null {
  const xs = xColumns(type, columns);
  if (!xs.length) return null;
  const numbers = columns.filter((c) => isNumeric(c.type));
  const text = xs.filter((c) => c.type === "text" || c.type === "boolean");
  const x = xs.find((c) => c.name === previous?.x)?.name ?? (text.length && (type === "bar" || type === "pie") ? (text[1] ?? text[0]) : xs[0]).name;
  const base: ChartSpec = { type, x, filters: previous?.filters ?? [], match: previous?.match ?? "all" };
  if (type === "histogram") return base;
  if (type === "scatter") {
    const y = numbers.find((c) => c.name === previous?.y && c.name !== x) ?? numbers.find((c) => c.name !== x);
    return y ? { ...base, y: y.name } : null;
  }
  const aggregation = previous?.aggregation ?? "count";
  return { ...base, y: aggregation === "count" ? null : previous?.y, aggregation, grain: "auto" };
}
