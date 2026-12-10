import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ChartColumn, Download, MessageSquareText, MoreHorizontal, Pencil, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { toast } from "sonner";
import { ErrorState, ProgressLine, SampleBadge, Spinner } from "@/components/common";
import CleanTab from "@/components/dataset/CleanTab";
import DataTab from "@/components/dataset/DataTab";
import HistoryTab from "@/components/dataset/HistoryTab";
import ProfileTab from "@/components/dataset/ProfileTab";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Alert, Field, Input, PageHeader, Textarea } from "@/components/ui/primitives";
import { api, downloadFile, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { isActive, useDataset, useDocumentTitle } from "@/lib/hooks";
import type { Dataset } from "@/lib/types";
import { formatBytes, formatNumber, pluralize } from "@/lib/utils";
import { DeleteDatasetDialog } from "@/pages/Datasets";

function ExportMenu({ dataset }: { dataset: Dataset }) {
  const { path } = useWorkspace();
  const save = useMutation({
    mutationFn: (url: string) => downloadFile(path(`/datasets/${dataset.id}${url}`), dataset.name),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const ready = Boolean(dataset.current_version_id);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" loading={save.isPending}>
          {!save.isPending && <Download />} Export
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-72">
        <DropdownMenuItem disabled={!ready} onSelect={() => save.mutate("/export?format=xlsx")}>
          Excel workbook (.xlsx)
        </DropdownMenuItem>
        <DropdownMenuItem disabled={!ready} onSelect={() => save.mutate("/export?format=csv")}>
          <span>
            CSV, safe for spreadsheets
            <span className="block text-xs text-muted-foreground">Values that look like formulas get a leading apostrophe</span>
          </span>
        </DropdownMenuItem>
        <DropdownMenuItem disabled={!ready} onSelect={() => save.mutate("/export?format=csv&spreadsheet_safe=false")}>
          <span>
            CSV, exact values
            <span className="block text-xs text-muted-foreground">For other programs, not for Excel</span>
          </span>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => save.mutate("/original")}>Original file as uploaded</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function EditDialog({ dataset, open, onOpenChange }: { dataset: Dataset; open: boolean; onOpenChange: (o: boolean) => void }) {
  const { id, path } = useWorkspace();
  const qc = useQueryClient();
  const [name, setName] = useState(dataset.name);
  const [description, setDescription] = useState(dataset.description);
  const save = useMutation({
    mutationFn: () => api(path(`/datasets/${dataset.id}`), { method: "PATCH", body: { name, description } }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["ws", id] });
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="Edit details">
        <form
          className="space-y-4"
          onSubmit={(e: FormEvent) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <Field label="Name" htmlFor="edit-name">
            <Input id="edit-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} required />
          </Field>
          <Field label="Description" htmlFor="edit-description">
            <Textarea id="edit-description" value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} />
          </Field>
          <div className="flex justify-end">
            <Button type="submit" loading={save.isPending} disabled={!name.trim()}>
              Save
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const TABS = [
  ["data", "Data"],
  ["profile", "Profile"],
  ["clean", "Clean"],
  ["history", "History"],
] as const;

export default function DatasetDetail() {
  const { datasetId } = useParams();
  const { id } = useWorkspace();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const query = useDataset(datasetId);
  const dataset = query.data;
  useDocumentTitle(dataset?.name ?? "Dataset");

  // When a background job ends, everything derived from the dataset is refreshed.
  const working = isActive(dataset?.status) || isActive(dataset?.job?.status);
  const wasWorking = useRef(false);
  useEffect(() => {
    if (wasWorking.current && !working) void qc.invalidateQueries({ queryKey: ["ws", id] });
    wasWorking.current = working;
  }, [working, qc, id]);

  if (query.isPending) return <Spinner />;
  if (query.isError) return <ErrorState error={query.error} retry={() => void query.refetch()} />;
  const d = query.data;
  const version = d.version;
  const tab = params.get("tab") ?? "data";
  const warnings = version?.import_notes ?? [];
  const meta = [
    d.original_filename,
    formatBytes(d.original_size),
    d.row_count !== null && `${pluralize(d.row_count, "row")} × ${formatNumber(d.column_count ?? 0)} columns`,
    version && `version ${version.number}`,
  ].filter(Boolean);

  return (
    <>
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-3">
            <span className="min-w-0 break-words">{d.name}</span>
            {d.is_sample && <SampleBadge />}
          </span>
        }
        description={
          <>
            {meta.join(" · ")}
            {d.description && <span className="mt-1 block max-w-3xl whitespace-pre-line">{d.description}</span>}
          </>
        }
        actions={
          <>
            {version && (
              <>
                <Button variant="outline" asChild>
                  <Link to={`/app/charts?dataset=${d.id}`}>
                    <ChartColumn /> Chart
                  </Link>
                </Button>
                <Button variant="outline" asChild>
                  <Link to={`/app/analyst?dataset=${d.id}`}>
                    <MessageSquareText /> Ask
                  </Link>
                </Button>
              </>
            )}
            <ExportMenu dataset={d} />
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" size="icon" aria-label="More actions">
                  <MoreHorizontal />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={() => setEditing(true)}>
                  <Pencil /> Edit details
                </DropdownMenuItem>
                {d.can_delete && (
                  <DropdownMenuItem onSelect={() => setDeleting(true)}>
                    <Trash2 /> Delete dataset
                  </DropdownMenuItem>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        }
      />
      {working && d.job && (
        <div className="mb-5 max-w-xl">
          <ProgressLine stage={d.job.status === "queued" ? "Waiting to start" : d.job.stage} progress={d.job.progress} />
        </div>
      )}
      {d.job?.status === "failed" && (
        <Alert tone="error" className="mb-5" title={version ? `Version ${d.job.number} could not be created` : "This file could not be imported"}>
          <p>{d.job.error}</p>
          <p className="mt-1">{version ? "The dataset still uses the previous version." : "Correct the file and upload it again. You can download the original or delete this entry."}</p>
        </Alert>
      )}
      {version?.number === 1 && warnings.length > 0 && (
        <Alert tone={warnings.some((n) => n.level === "warning") ? "warning" : "info"} className="mb-5" title="Notes from the import">
          <ul className="list-disc space-y-0.5 pl-4">
            {warnings.map((n) => (
              <li key={n.message}>{n.message}</li>
            ))}
          </ul>
        </Alert>
      )}
      {version && (
        <Tabs value={tab} onValueChange={(v) => setParams({ tab: v }, { replace: true })}>
          <TabsList>
            {TABS.map(([value, label]) => (
              <TabsTrigger key={value} value={value}>
                {label}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent value="data">
            <DataTab key={version.id} dataset={d} version={version} />
          </TabsContent>
          <TabsContent value="profile">
            <ProfileTab dataset={d} version={version} />
          </TabsContent>
          <TabsContent value="clean">
            <CleanTab key={version.id} dataset={d} version={version} busy={working} />
          </TabsContent>
          <TabsContent value="history">
            <HistoryTab dataset={d} busy={working} />
          </TabsContent>
        </Tabs>
      )}
      <EditDialog key={d.updated_at} dataset={d} open={editing} onOpenChange={setEditing} />
      <DeleteDatasetDialog dataset={deleting ? d : null} onClose={() => setDeleting(false)} onDone={() => navigate("/app/datasets")} />
    </>
  );
}
