import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChartColumn, ChartLine, ChartNoAxesColumn, ChartPie, ChartScatter, ChartSpline, Plus, Table2, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { toast } from "sonner";
import { ErrorState, Spinner } from "@/components/common";
import { FilterEditor, isComplete } from "@/components/FilterEditor";
import { ChartPanel } from "@/components/ResultView";
import { Button } from "@/components/ui/button";
import { Alert, Card, EmptyState, Field, Input, PageHeader, Select } from "@/components/ui/primitives";
import { api, errorMessage, fetchBlob } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { saveBlob } from "@/lib/chartImage";
import { CHART_TYPES, defaultSpec, xColumns } from "@/lib/charts";
import { useDataset, useDebounced, useDocumentTitle, useReadyDatasets } from "@/lib/hooks";
import type { Aggregation, ChartData, ChartSpec, ChartType, Column, Grain, SavedChart } from "@/lib/types";
import { cn, isNumeric } from "@/lib/utils";

const ICONS: Record<ChartType, typeof ChartColumn> = {
  bar: ChartColumn,
  time_series: ChartLine,
  line: ChartSpline,
  pie: ChartPie,
  scatter: ChartScatter,
  histogram: ChartNoAxesColumn,
};

const AGGREGATIONS: [Aggregation, string][] = [
  ["count", "Number of rows"],
  ["sum", "Sum"],
  ["mean", "Average"],
  ["median", "Median"],
  ["min", "Minimum"],
  ["max", "Maximum"],
  ["count_distinct", "Different values"],
  ["std", "Standard deviation"],
];

/** Unfinished choices are not sent: the chart keeps showing the last complete one. */
function cleanSpec(spec: ChartSpec): ChartSpec | null {
  if (!["histogram", "scatter"].includes(spec.type) && spec.aggregation !== "count" && !spec.y) return null;
  return { ...spec, filters: (spec.filters ?? []).filter(isComplete) };
}

function SpecForm({ spec, columns, onChange }: { spec: ChartSpec; columns: Column[]; onChange: (s: ChartSpec) => void }) {
  const set = (patch: Partial<ChartSpec>) => onChange({ ...spec, ...patch });
  const numbers = columns.filter((c) => isNumeric(c.type));
  const valueColumns = spec.aggregation === "count_distinct" ? columns : numbers;
  const aggregated = !["histogram", "scatter"].includes(spec.type);
  const groups = columns.filter((c) => c.name !== spec.x && c.name !== spec.y && (c.type === "text" || c.type === "boolean"));
  const options = (list: Column[]) => list.map((c) => <option key={c.name}>{c.name}</option>);
  return (
    <div className="space-y-4">
      <fieldset>
        <legend className="mb-1.5 text-sm font-medium">Type</legend>
        <div className="grid grid-cols-3 gap-1.5">
          {CHART_TYPES.map((t) => {
            const Icon = ICONS[t.value];
            const next = defaultSpec(t.value, columns, spec);
            return (
              <label
                key={t.value}
                title={next ? t.use : "This dataset has no suitable columns for this chart"}
                className={cn(
                  "flex cursor-pointer flex-col items-center gap-1 rounded-md border px-1 py-2 text-xs has-focus-visible:outline-2 has-focus-visible:outline-accent",
                  spec.type === t.value ? "border-accent bg-accent/10" : "border-input hover:bg-muted",
                  !next && "cursor-not-allowed opacity-40",
                )}
              >
                <input type="radio" name="chart-type" className="sr-only" disabled={!next} checked={spec.type === t.value} onChange={() => next && onChange(next)} />
                <Icon className="size-4" aria-hidden />
                {t.label}
              </label>
            );
          })}
        </div>
      </fieldset>
      <Field label={spec.type === "histogram" ? "Column" : spec.type === "pie" ? "Parts" : "Horizontal axis (X)"} htmlFor="spec-x">
        <Select id="spec-x" value={spec.x} onChange={(e) => set({ x: e.target.value, group: spec.group === e.target.value ? null : spec.group })}>
          {options(xColumns(spec.type, columns))}
        </Select>
      </Field>
      {spec.type === "scatter" && (
        <Field label="Vertical axis (Y)" htmlFor="spec-y">
          <Select id="spec-y" value={spec.y ?? ""} onChange={(e) => set({ y: e.target.value })}>
            {options(numbers)}
          </Select>
        </Field>
      )}
      {aggregated && (
        <div className={cn("grid gap-2", spec.aggregation !== "count" && "grid-cols-2")}>
          <Field label="Show" htmlFor="spec-agg">
            <Select
              id="spec-agg"
              value={spec.aggregation}
              onChange={(e) => {
                const aggregation = e.target.value as Aggregation;
                const fits = aggregation === "count_distinct" || numbers.some((c) => c.name === spec.y);
                set({ aggregation, y: aggregation === "count" ? null : fits && spec.y ? spec.y : ((aggregation === "count_distinct" ? columns : numbers)[0]?.name ?? null) });
              }}
            >
              {AGGREGATIONS.filter(([a]) => a === "count" || a === "count_distinct" || numbers.length > 0).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>
          {spec.aggregation !== "count" && (
            <Field label="of" htmlFor="spec-value">
              <Select id="spec-value" value={spec.y ?? ""} onChange={(e) => set({ y: e.target.value })}>
                {options(valueColumns)}
              </Select>
            </Field>
          )}
        </div>
      )}
      {spec.type !== "pie" && spec.type !== "histogram" && (
        <Field label="Split by" htmlFor="spec-group">
          <Select id="spec-group" value={spec.group ?? ""} onChange={(e) => set({ group: e.target.value || null })}>
            <option value="">No split</option>
            {options(groups)}
          </Select>
        </Field>
      )}
      {spec.type === "time_series" && (
        <Field label="Period" htmlFor="spec-grain">
          <Select id="spec-grain" value={spec.grain ?? "auto"} onChange={(e) => set({ grain: e.target.value as Grain })}>
            {["auto", "day", "week", "month", "quarter", "year"].map((g) => (
              <option key={g} value={g}>
                {g === "auto" ? "Choose automatically" : g[0].toUpperCase() + g.slice(1)}
              </option>
            ))}
          </Select>
        </Field>
      )}
      {spec.type === "bar" && (
        <div className="grid grid-cols-2 gap-2">
          <Field label="Order" htmlFor="spec-sort">
            <Select id="spec-sort" value={spec.sort ?? "value"} onChange={(e) => set({ sort: e.target.value as "value" | "label" })}>
              <option value="value">Largest first</option>
              <option value="label">By name</option>
            </Select>
          </Field>
          <Field label="At most" htmlFor="spec-limit">
            <Select id="spec-limit" value={String(spec.limit ?? 20)} onChange={(e) => set({ limit: Number(e.target.value) })}>
              {[5, 10, 20, 50].map((n) => (
                <option key={n} value={n}>
                  {n} bars
                </option>
              ))}
            </Select>
          </Field>
        </div>
      )}
      {spec.type === "histogram" && (
        <Field label="Ranges" htmlFor="spec-bins">
          <Select id="spec-bins" value={String(spec.bins ?? "")} onChange={(e) => set({ bins: e.target.value ? Number(e.target.value) : null })}>
            <option value="">Choose automatically</option>
            {[5, 10, 20, 40, 80].map((n) => (
              <option key={n}>{n}</option>
            ))}
          </Select>
        </Field>
      )}
    </div>
  );
}

function Builder({ datasetId, editing, onSaved }: { datasetId: string; editing: SavedChart | null; onSaved: () => void }) {
  const { id, path } = useWorkspace();
  const qc = useQueryClient();
  const dataset = useDataset(datasetId);
  const version = dataset.data?.version;
  const [spec, setSpec] = useState<ChartSpec | null>(editing?.spec ?? null);
  const [name, setName] = useState(editing?.name ?? "");
  useEffect(() => {
    if (!spec && version) setSpec(defaultSpec("bar", version.columns));
  }, [spec, version]);
  const request = useDebounced(JSON.stringify(spec ? cleanSpec(spec) : null), 250);
  const url = path(`/datasets/${datasetId}`);
  const chart = useQuery({
    queryKey: ["ws", id, "dataset", datasetId, "chart", version?.id, request],
    queryFn: () => api<ChartData>(`${url}/chart-data`, { body: { spec: JSON.parse(request) } }),
    enabled: Boolean(version) && request !== "null",
    placeholderData: keepPreviousData,
    retry: false,
  });
  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), spec: spec && cleanSpec(spec) };
      return editing?.can_delete ? api(path(`/charts/${editing.id}`), { method: "PATCH", body }) : api(path("/charts"), { body: { ...body, dataset_id: datasetId } });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["ws", id, "charts"] });
      toast.success("Chart saved");
      onSaved();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const csv = async () => {
    try {
      const { blob } = await fetchBlob(`${url}/chart-csv`, { spec: JSON.parse(request) });
      saveBlob(blob, `${name || "chart"}.csv`);
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };

  if (dataset.isPending) return <Spinner />;
  if (dataset.isError) return <ErrorState error={dataset.error} />;
  if (!version || !spec) return <Alert>This dataset has no data to plot yet.</Alert>;
  return (
    <div className="grid items-start gap-6 lg:grid-cols-[18rem_minmax(0,1fr)]">
      <Card className="p-4">
        <SpecForm spec={spec} columns={version.columns} onChange={setSpec} />
      </Card>
      <div className="min-w-0 space-y-4">
        <Card className="p-5">
          {chart.isError ? (
            <Alert tone="warning" title="This chart cannot be drawn">
              {errorMessage(chart.error)}
            </Alert>
          ) : chart.data ? (
            <div className={cn("transition-opacity", chart.isFetching && "opacity-60")}>
              <ChartPanel chart={chart.data} title={name.trim() || undefined} onCsv={() => void csv()} />
            </div>
          ) : (
            <Spinner />
          )}
        </Card>
        <Card className="space-y-3 p-5">
          <h2 className="text-sm font-medium">Filters</h2>
          <FilterEditor columns={version.columns} conditions={spec.filters ?? []} match={spec.match ?? "all"} onChange={(filters, match) => setSpec({ ...spec, filters, match })} />
        </Card>
        <form
          className="flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <Input className="max-w-xs" value={name} onChange={(e) => setName(e.target.value)} placeholder="Name this chart" aria-label="Chart name" maxLength={200} />
          <Button type="submit" loading={save.isPending} disabled={!name.trim() || chart.isError || !chart.data}>
            {editing?.can_delete ? "Save changes" : "Save chart"}
          </Button>
        </form>
      </div>
    </div>
  );
}

function SavedCard({ chart, onEdit }: { chart: SavedChart; onEdit: () => void }) {
  const { id, path } = useWorkspace();
  const qc = useQueryClient();
  const data = useQuery({ queryKey: ["ws", id, "charts", chart.id, "data"], queryFn: () => api<ChartData>(path(`/charts/${chart.id}/data`)), retry: false });
  const remove = useMutation({
    mutationFn: () => api(path(`/charts/${chart.id}`), { method: "DELETE" }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["ws", id, "charts"] });
      toast.success("Chart deleted");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Card className="flex min-w-0 flex-col p-5">
      <div className="flex-1">
        {data.isPending ? <Spinner /> : data.isError ? <Alert tone="warning" title={chart.name}>{errorMessage(data.error)}</Alert> : <ChartPanel chart={data.data} title={chart.name} />}
      </div>
      <div className="mt-4 flex items-center gap-2 border-t border-border pt-3 text-sm">
        <Link to={`/app/datasets/${chart.dataset_id}`} className="min-w-0 flex-1 truncate text-muted-foreground hover:text-accent">
          {chart.dataset_name}
        </Link>
        <Button size="sm" variant="ghost" onClick={onEdit}>
          {chart.can_delete ? "Edit" : "Open a copy"}
        </Button>
        {chart.can_delete && (
          <Button size="icon" variant="ghost" onClick={() => remove.mutate()} disabled={remove.isPending} aria-label={`Delete chart ${chart.name}`}>
            <Trash2 />
          </Button>
        )}
      </div>
    </Card>
  );
}

export function DatasetSelect({ value, onChange, id = "dataset" }: { value: string; onChange: (id: string) => void; id?: string }) {
  const datasets = useReadyDatasets();
  return (
    <Select id={id} className="w-72 max-w-full" value={value} onChange={(e) => onChange(e.target.value)} aria-label="Dataset">
      <option value="" disabled>
        Choose a dataset
      </option>
      {datasets.data?.items.map((d) => (
        <option key={d.id} value={d.id}>
          {d.name}
        </option>
      ))}
    </Select>
  );
}

export function NeedsDataset({ purpose }: { purpose: string }) {
  return (
    <EmptyState
      icon={<Table2 />}
      title="Upload a dataset first"
      description={purpose}
      action={
        <Button asChild>
          <Link to="/app/datasets">Go to datasets</Link>
        </Button>
      }
    />
  );
}

export default function Charts() {
  useDocumentTitle("Charts");
  const { id, path } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const datasets = useReadyDatasets();
  const datasetId = params.get("dataset") ?? "";
  const editId = params.get("edit");
  const charts = useQuery({ queryKey: ["ws", id, "charts"], queryFn: () => api<SavedChart[]>(path("/charts")) });
  const editing = charts.data?.find((c) => c.id === editId) ?? null;
  const building = Boolean(datasetId) && (!editId || Boolean(editing));

  if (datasets.isPending || charts.isPending) return <Spinner />;
  if (charts.isError) return <ErrorState error={charts.error} retry={() => void charts.refetch()} />;
  const first = datasets.data?.items[0];
  return (
    <>
      <PageHeader
        title="Charts"
        description={building ? "Every figure is calculated from all matching rows. Rows that cannot be shown are counted below the chart." : "Saved charts always show the current version of their dataset."}
        actions={
          building ? (
            <>
              <DatasetSelect value={datasetId} onChange={(d) => setParams({ dataset: d })} />
              <Button variant="outline" onClick={() => setParams({})}>
                Saved charts
              </Button>
            </>
          ) : (
            first && (
              <Button onClick={() => setParams({ dataset: first.id })}>
                <Plus /> New chart
              </Button>
            )
          )
        }
      />
      {building ? (
        <Builder key={`${datasetId}-${editId}`} datasetId={datasetId} editing={editing} onSaved={() => setParams({})} />
      ) : charts.data.length ? (
        <div className="grid gap-5 xl:grid-cols-2">
          {charts.data.map((c) => (
            <SavedCard key={c.id} chart={c} onEdit={() => setParams({ dataset: c.dataset_id, edit: c.id })} />
          ))}
        </div>
      ) : first ? (
        <EmptyState
          icon={<ChartColumn />}
          title="No saved charts"
          description="Build a chart from any dataset and save it here."
          action={
            <Button onClick={() => setParams({ dataset: first.id })}>
              <Plus /> New chart
            </Button>
          }
        />
      ) : (
        <NeedsDataset purpose="Charts are drawn from the data you upload." />
      )}
    </>
  );
}
