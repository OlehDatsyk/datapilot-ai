import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { toast } from "sonner";
import { ErrorState, JobStatusBadge, Spinner } from "@/components/common";
import { Button } from "@/components/ui/button";
import { ConfirmDialog, Dialog, DialogContent } from "@/components/ui/overlay";
import { Alert, Card, EmptyState, Field, Input, PageHeader, Select } from "@/components/ui/primitives";
import { api, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { isActive, useDataset, useDocumentTitle, useMeta, useReadyDatasets } from "@/lib/hooks";
import type { Column, Report } from "@/lib/types";
import { isNumeric, isTemporal, timeAgo } from "@/lib/utils";
import { DatasetSelect, NeedsDataset } from "@/pages/Charts";

function CreateDialog({ open, onOpenChange, initial }: { open: boolean; onOpenChange: (o: boolean) => void; initial: string }) {
  const { id, path, workspace } = useWorkspace();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const meta = useMeta();
  const [datasetId, setDatasetId] = useState(initial);
  const [title, setTitle] = useState("");
  const [choice, setChoice] = useState({ measure: "", date: "", category: "", grain: "auto" });
  const [useAi, setUseAi] = useState(true);
  const dataset = useDataset(datasetId);
  const columns = dataset.data?.version?.columns ?? [];
  const aiReady = Boolean(meta.data?.ai.configured && workspace.ai_enabled);
  const create = useMutation({
    mutationFn: () =>
      api<Report>(path("/reports"), {
        body: { dataset_id: datasetId, title, measure: choice.measure || null, date: choice.date || null, category: choice.category || null, grain: choice.grain, use_ai: useAi },
      }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ["ws", id, "reports"] });
      navigate(`/app/reports/${r.id}`);
    },
  });
  const pick = (key: "measure" | "date" | "category", label: string, hint: string, fits: (c: Column) => boolean) => (
    <Field label={label} htmlFor={`report-${key}`} hint={hint}>
      <Select id={`report-${key}`} value={choice[key]} onChange={(e) => setChoice({ ...choice, [key]: e.target.value })}>
        <option value="">Choose automatically</option>
        {columns.filter(fits).map((c) => (
          <option key={c.name}>{c.name}</option>
        ))}
      </Select>
    </Field>
  );
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="New report" description="Overview, data quality, statistics, trends, groups and unusual values, with charts.">
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            create.mutate();
          }}
        >
          <Field label="Dataset" htmlFor="report-dataset">
            <DatasetSelect
              id="report-dataset"
              value={datasetId}
              onChange={(d) => {
                setDatasetId(d);
                setChoice({ measure: "", date: "", category: "", grain: "auto" });
              }}
            />
          </Field>
          <Field label="Title" htmlFor="report-title">
            <Input id="report-title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder={dataset.data ? `Report: ${dataset.data.name}` : ""} maxLength={200} />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            {pick("measure", "Main figure", "Added up per group and period", (c) => isNumeric(c.type))}
            {pick("category", "Main grouping", "Compared in the report", (c) => c.type === "text" || c.type === "boolean")}
            {pick("date", "Date", "Used for trends", (c) => isTemporal(c.type))}
            <Field label="Period" htmlFor="report-grain">
              <Select id="report-grain" value={choice.grain} onChange={(e) => setChoice({ ...choice, grain: e.target.value })}>
                {["auto", "day", "week", "month", "quarter", "year"].map((g) => (
                  <option key={g} value={g}>
                    {g === "auto" ? "Choose automatically" : g[0].toUpperCase() + g.slice(1)}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          {aiReady ? (
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} />
              Add insights written by AI ({meta.data?.ai.provider}), checked against the figures
            </label>
          ) : (
            <p className="text-sm text-muted-foreground">AI insights are not available here. All computed sections are included.</p>
          )}
          {create.isError && <Alert tone="error">{errorMessage(create.error)}</Alert>}
          <div className="flex justify-end">
            <Button type="submit" loading={create.isPending} disabled={!datasetId}>
              Create report
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export default function Reports() {
  useDocumentTitle("Reports");
  const { id, path } = useWorkspace();
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const datasets = useReadyDatasets();
  const [creating, setCreating] = useState(params.has("dataset"));
  const [deleting, setDeleting] = useState<Report | null>(null);
  const reports = useQuery({
    queryKey: ["ws", id, "reports"],
    queryFn: () => api<Report[]>(path("/reports")),
    refetchInterval: (q) => (q.state.data?.some((r) => isActive(r.status)) ? 1500 : false),
  });
  const remove = useMutation({
    mutationFn: (r: Report) => api(path(`/reports/${r.id}`), { method: "DELETE" }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["ws", id, "reports"] });
      setDeleting(null);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  if (reports.isPending || datasets.isPending) return <Spinner />;
  if (reports.isError) return <ErrorState error={reports.error} retry={() => void reports.refetch()} />;
  const first = params.get("dataset") ?? datasets.data?.items[0]?.id;
  const button = (
    <Button onClick={() => setCreating(true)}>
      <Plus /> New report
    </Button>
  );
  return (
    <>
      <PageHeader title="Reports" description="A report is a snapshot of one dataset version. It does not change when the data does." actions={reports.data.length > 0 && first && button} />
      {reports.data.length ? (
        <Card>
          <ul className="divide-y divide-border">
            {reports.data.map((r) => (
              <li key={r.id} className="flex items-center gap-4 px-5 py-3">
                <div className="min-w-0 flex-1">
                  <Link to={`/app/reports/${r.id}`} className="block truncate text-sm font-medium hover:text-accent">
                    {r.title}
                  </Link>
                  <p className="truncate text-xs text-muted-foreground">
                    {r.dataset_name} · {timeAgo(r.created_at)}
                  </p>
                </div>
                <JobStatusBadge status={r.status} />
                {r.can_delete && !isActive(r.status) && (
                  <Button variant="ghost" size="icon" onClick={() => setDeleting(r)} aria-label={`Delete ${r.title}`}>
                    <Trash2 />
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </Card>
      ) : first ? (
        <EmptyState icon={<FileText />} title="No reports yet" description="Create a report to summarise a dataset with figures and charts, and save it as PDF." action={button} />
      ) : (
        <NeedsDataset purpose="Reports summarise the data you upload." />
      )}
      {first && <CreateDialog open={creating} onOpenChange={setCreating} initial={first} />}
      <ConfirmDialog
        open={Boolean(deleting)}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete “${deleting?.title}”?`}
        description="The dataset is not affected."
        loading={remove.isPending}
        onConfirm={() => deleting && remove.mutate(deleting)}
      />
    </>
  );
}
