import { CheckCircle2, ChevronLeft, ChevronRight, Clock, FlaskConical, Loader2, XCircle } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge } from "@/components/ui/primitives";
import { ApiError, errorMessage } from "@/lib/api";
import type { Cell, Column, JobStatus } from "@/lib/types";
import { cellText, cn, formatNumber, isNumeric } from "@/lib/utils";

export function JobStatusBadge({ status }: { status: JobStatus }) {
  const map = {
    queued: { tone: "neutral", icon: Clock, label: "Waiting" },
    running: { tone: "blue", icon: Loader2, label: "Processing" },
    completed: { tone: "green", icon: CheckCircle2, label: "Ready" },
    failed: { tone: "red", icon: XCircle, label: "Failed" },
  } as const;
  const { tone, icon: Icon, label } = map[status];
  return (
    <Badge tone={tone}>
      <Icon className={cn(status === "running" && "animate-spin")} aria-hidden /> {label}
    </Badge>
  );
}

export function SampleBadge() {
  return (
    <Badge tone="amber" title="Synthetic data made for trying the product. It does not describe a real business.">
      <FlaskConical aria-hidden /> Sample data
    </Badge>
  );
}

export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const notFound = error instanceof ApiError && error.status === 404;
  return (
    <Alert tone="error" title={notFound ? "Not found" : "Could not load this"}>
      <p>{errorMessage(error)}</p>
      {retry && !notFound && (
        <button className="mt-2 text-sm font-medium underline" onClick={retry}>
          Try again
        </button>
      )}
    </Alert>
  );
}

export function Spinner({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status" aria-label={label}>
      <Loader2 className="size-5 animate-spin" aria-hidden />
    </div>
  );
}

export function ProgressLine({ stage, progress }: { stage: string; progress: number }) {
  return (
    <div className="space-y-1.5">
      <div className="flex justify-between gap-3 text-sm">
        <span className="truncate">{stage || "Working"}…</span>
        <span className="tabular-nums text-muted-foreground">{progress}%</span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-muted" role="progressbar" aria-valuenow={progress} aria-valuemin={0} aria-valuemax={100} aria-label={stage}>
        <div className="h-full rounded-full bg-accent transition-[width] duration-500" style={{ width: `${Math.max(progress, 2)}%` }} />
      </div>
    </div>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div>
      <div className="text-sm text-muted-foreground">{label}</div>
      <div className="mt-0.5 text-xl font-semibold">{value}</div>
      {hint && <div className="mt-0.5 text-xs text-muted-foreground">{hint}</div>}
    </div>
  );
}

export function QualityScore({ score }: { score: number | null }) {
  if (score === null) return <span className="text-muted-foreground">—</span>;
  const tone = score >= 90 ? "text-success" : score >= 70 ? "text-warning" : "text-danger";
  return (
    <span className={cn("font-medium tabular-nums", tone)} title="Data-quality score out of 100">
      {score}
    </span>
  );
}

export function Pagination({ total, limit, offset, onChange }: { total: number; limit: number; offset: number; onChange: (offset: number) => void }) {
  if (total <= limit && offset === 0) return null;
  return (
    <div className="flex items-center justify-between gap-2 pt-3 text-sm text-muted-foreground">
      <span className="tabular-nums">
        {formatNumber(Math.min(offset + 1, total))}–{formatNumber(Math.min(offset + limit, total))} of {formatNumber(total)}
      </span>
      <div className="flex gap-1">
        <Button variant="outline" size="sm" disabled={offset <= 0} onClick={() => onChange(Math.max(0, offset - limit))} aria-label="Previous page">
          <ChevronLeft />
        </Button>
        <Button variant="outline" size="sm" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)} aria-label="Next page">
          <ChevronRight />
        </Button>
      </div>
    </div>
  );
}

const KIND_MARK: Record<string, string> = { text: "Aa", integer: "123", decimal: "1.2", boolean: "T/F", date: "date", datetime: "time" };

export function KindMark({ kind }: { kind: string }) {
  return (
    <span className="shrink-0 rounded bg-muted px-1 font-mono text-[10px] font-normal leading-4 text-muted-foreground" title={kind}>
      {KIND_MARK[kind] ?? kind}
    </span>
  );
}

/** Rows of a dataset. Missing cells are visibly marked, never shown as an empty or zero value. */
export function DataTable({
  columns,
  rows,
  firstRow = 1,
  highlight,
  onSort,
  sort,
}: {
  columns: (Column & { new?: boolean; changed?: boolean })[];
  rows: Cell[][];
  firstRow?: number;
  highlight?: boolean;
  onSort?: (column: string) => void;
  sort?: { column: string; descending: boolean } | null;
}) {
  return (
    <div className="overflow-auto rounded-lg border border-border bg-card" style={{ maxHeight: "65vh" }} tabIndex={0} role="region" aria-label="Table of rows">
      <table className="min-w-full border-separate border-spacing-0 text-[13px]">
        <thead className="sticky top-0 z-10 bg-card">
          <tr>
            <th className="sticky left-0 z-10 border-b border-r border-border bg-card px-2 py-2 text-right text-xs font-normal text-muted-foreground" scope="col">
              Row
            </th>
            {columns.map((c) => {
              const marked = highlight && (c.new || c.changed);
              const label = (
                <span className={cn("flex items-center gap-1.5", isNumeric(c.type) && "justify-end")}>
                  <span className="max-w-60 truncate" title={c.name}>
                    {c.name}
                  </span>
                  <KindMark kind={c.type} />
                  {sort?.column === c.name && <span aria-hidden>{sort.descending ? "↓" : "↑"}</span>}
                </span>
              );
              return (
                <th
                  key={c.name}
                  scope="col"
                  aria-sort={sort?.column === c.name ? (sort.descending ? "descending" : "ascending") : undefined}
                  className={cn("whitespace-nowrap border-b border-border px-3 py-2 text-left font-medium", marked && "bg-accent/10")}
                >
                  {onSort ? (
                    <button className="w-full cursor-pointer hover:text-accent" onClick={() => onSort(c.name)} title="Sort by this column">
                      {label}
                    </button>
                  ) : (
                    label
                  )}
                  {marked && <span className="block text-[11px] font-normal text-accent">{c.new ? "new column" : "type changed"}</span>}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} className="hover:bg-muted/60">
              <td className="sticky left-0 border-b border-r border-border bg-card px-2 py-1.5 text-right text-xs tabular-nums text-muted-foreground">{formatNumber(firstRow + i)}</td>
              {row.map((value, j) => (
                <td key={j} className={cn("max-w-80 truncate border-b border-border px-3 py-1.5", isNumeric(columns[j]?.type) && "text-right tabular-nums")} title={cellText(value)}>
                  {value === null ? <span className="text-xs text-muted-foreground/70">missing</span> : cellText(value)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length === 0 && <p className="px-4 py-10 text-center text-sm text-muted-foreground">No rows to show.</p>}
    </div>
  );
}
