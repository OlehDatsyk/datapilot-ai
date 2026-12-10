import { AlertTriangle, Info } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { ErrorState, KindMark, Spinner, Stat } from "@/components/common";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/primitives";
import { useProfile } from "@/lib/hooks";
import type { Cell, ColumnProfile, Dataset, Profile, Version } from "@/lib/types";
import { cellText, cn, formatNumber, isNumeric } from "@/lib/utils";

/** Small unlabelled bars: the shape of a column at a glance. Exact counts are in the tooltip and the details. */
function MiniBars({ items }: { items: { label: string; count: number }[] }) {
  const top = Math.max(...items.map((i) => i.count), 1);
  return (
    <div className="flex h-10 items-end gap-px" aria-hidden>
      {items.map((i, n) => (
        <div key={n} className="min-w-0 flex-1 rounded-t-[2px] bg-[var(--chart-1)]" style={{ height: `${i.count ? Math.max((i.count / top) * 100, 4) : 0}%` }} title={`${i.label}: ${formatNumber(i.count)}`} />
      ))}
    </div>
  );
}

function shape(c: ColumnProfile): { label: string; count: number }[] | null {
  if (c.histogram?.length) return c.histogram.map((b) => ({ label: `${formatNumber(b.from)} to ${formatNumber(b.to)}`, count: b.count }));
  if (c.timeline?.periods.length) return c.timeline.periods.map((p) => ({ label: p.label, count: p.count }));
  return null;
}

const show = (v: Cell | undefined) => (v === null || v === undefined ? "—" : typeof v === "number" ? formatNumber(v) : cellText(v));

function ColumnDetails({ c, rows }: { c: ColumnProfile; rows: number }) {
  const bars = shape(c);
  const facts: [string, string][] = [
    ["Missing", `${formatNumber(c.missing)} (${c.missing_pct}%)`],
    ["Different values", `${formatNumber(c.unique)}${c.identifier ? " (looks like an identifier)" : ""}`],
  ];
  if (c.min !== undefined) facts.push(["Smallest", cellText(c.min) || "—"], ["Largest", cellText(c.max) || "—"]);
  if (isNumeric(c.type)) facts.push(["Average", show(c.mean)], ["Median", show(c.median)], ["Standard deviation", show(c.std)], ["Middle half", `${show(c.q1)} to ${show(c.q3)}`], ["Sum", show(c.sum)]);
  if (c.span_days !== undefined) facts.push(["Span", `${formatNumber(c.span_days)} days`]);
  return (
    <div className="grid gap-x-10 gap-y-5 px-5 pb-5 pt-1 lg:grid-cols-2">
      <dl className="grid grid-cols-[auto_1fr] content-start gap-x-6 gap-y-1 text-sm">
        {facts.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-muted-foreground">{k}</dt>
            <dd className="break-words tabular-nums">{v}</dd>
          </div>
        ))}
      </dl>
      <div className="space-y-4">
        {bars && (
          <div>
            <MiniBars items={bars} />
            <div className="mt-1 flex justify-between text-xs text-muted-foreground">
              <span>{cellText(c.min)}</span>
              <span>{c.timeline ? `rows per ${c.timeline.grain}` : "rows per range"}</span>
              <span>{cellText(c.max)}</span>
            </div>
          </div>
        )}
        {c.top_values && (
          <table className="w-full text-sm">
            <caption className="pb-1 text-left text-xs text-muted-foreground">Most common values</caption>
            <tbody>
              {c.top_values.map((t) => (
                <tr key={String(t.value)}>
                  <td className="max-w-52 truncate py-0.5 pr-3" title={cellText(t.value)}>
                    <span className="whitespace-pre">{cellText(t.value) || "(empty)"}</span>
                  </td>
                  <td className="w-2/5 py-0.5">
                    <div className="h-2 rounded-r-[3px] bg-[var(--chart-1)]" style={{ width: `${Math.max((t.count / rows) * 100, 1)}%` }} />
                  </td>
                  <td className="py-0.5 pl-3 text-right tabular-nums text-muted-foreground">{formatNumber(t.count)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      {c.issues.length > 0 && (
        <ul className="space-y-1.5 text-sm lg:col-span-2">
          {c.issues.map((i) => (
            <li key={i.code} className="flex items-start gap-2">
              {i.severity === "info" ? <Info className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-label="Note" /> : <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-label="Warning" />}
              <span>
                {i.message}
                {i.examples.length > 0 && <span className="text-muted-foreground"> Examples: {i.examples.map((e) => `“${cellText(e)}”`).join(", ")}.</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Quality({ quality }: { quality: Profile["quality"] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{quality.score === null ? "Data quality" : `Data quality: ${quality.score} out of 100`}</CardTitle>
        <CardDescription>{quality.method}</CardDescription>
      </CardHeader>
      <CardContent>
        <table className="w-full text-sm">
          <tbody>
            {quality.components.map((c) => (
              <tr key={c.key} className="border-t border-border first:border-0">
                <td className="py-2 pr-4 font-medium">{c.label}</td>
                <td className="whitespace-nowrap py-2 pr-4 text-right tabular-nums">
                  {c.points.toFixed(2)} <span className="text-muted-foreground">of {c.weight}</span>
                </td>
                <td className="w-full py-2 text-muted-foreground">{c.explanation}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  );
}

export default function ProfileTab({ dataset, version }: { dataset: Dataset; version: Version }) {
  const profile = useProfile(dataset.id, version.id);
  const [open, setOpen] = useState<string | null>(null);
  if (profile.isPending) return <Spinner />;
  if (profile.isError) return <ErrorState error={profile.error} retry={() => void profile.refetch()} />;
  const p = profile.data;
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-3 xl:grid-cols-6">
        <Stat label="Rows" value={formatNumber(p.rows)} />
        <Stat label="Columns" value={formatNumber(p.columns_count)} />
        <Stat label="Missing cells" value={formatNumber(p.missing_cells)} hint={p.cells ? `${formatNumber((100 * p.missing_cells) / p.cells)}% of all cells` : undefined} />
        <Stat label="Duplicate rows" value={formatNumber(p.duplicate_rows)} />
        <Stat label="Invalid values" value={formatNumber(p.invalid_values)} hint="do not fit their column" />
        <Stat label="Unusual values" value={formatNumber(p.outlier_values)} hint="outside the usual range" />
      </div>
      <Quality quality={p.quality} />
      {p.suggestions.length > 0 && (
        <p className="text-sm">
          {p.suggestions.length === 1 ? "One cleaning step is suggested" : `${p.suggestions.length} cleaning steps are suggested`} for this dataset.{" "}
          <Link to="?tab=clean" replace className="text-accent hover:underline">
            Review them in Clean
          </Link>
        </p>
      )}
      <Card>
        <CardHeader>
          <CardTitle>Columns</CardTitle>
          <CardDescription>Select a column for its full statistics.</CardDescription>
        </CardHeader>
        <ul>
          {p.columns.map((c) => {
            const isOpen = open === c.name;
            const warnings = c.issues.filter((i) => i.severity !== "info").length;
            const bars = shape(c);
            return (
              <li key={c.name} className="border-t border-border">
                <button
                  className={cn("grid w-full cursor-pointer grid-cols-[1fr_auto] items-center gap-x-6 gap-y-1 px-5 py-3 text-left text-sm hover:bg-muted/40 md:grid-cols-[minmax(12rem,1.4fr)_8rem_8rem_1fr_10rem]", isOpen && "bg-muted/40")}
                  aria-expanded={isOpen}
                  onClick={() => setOpen(isOpen ? null : c.name)}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <span className="truncate font-medium">{c.name}</span>
                    <KindMark kind={c.type} />
                    {warnings > 0 && <AlertTriangle className="size-3.5 shrink-0 text-warning" aria-label="Has warnings" />}
                  </span>
                  <span className="text-muted-foreground tabular-nums">{c.missing ? `${c.missing_pct}% missing` : "complete"}</span>
                  <span className="hidden text-muted-foreground tabular-nums md:block">{formatNumber(c.unique)} different</span>
                  <span className="hidden truncate text-muted-foreground tabular-nums md:block">
                    {c.min !== undefined && c.min !== null ? `${cellText(c.min)} to ${cellText(c.max)}` : c.top_values?.length ? c.top_values.slice(0, 3).map((t) => cellText(t.value)).join(", ") : ""}
                  </span>
                  <span className="hidden md:block">{bars && !isOpen && <MiniBars items={bars} />}</span>
                </button>
                {isOpen && <ColumnDetails c={c} rows={p.rows} />}
              </li>
            );
          })}
        </ul>
      </Card>
    </div>
  );
}
