import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search, Table2, Trash2, Upload } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { ErrorState, JobStatusBadge, Pagination, QualityScore, SampleBadge, Spinner } from "@/components/common";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/overlay";
import { Card, EmptyState, Input, PageHeader } from "@/components/ui/primitives";
import { SampleButton, UploadDialog } from "@/components/UploadDialog";
import { api, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { isActive, useDebounced, useDocumentTitle } from "@/lib/hooks";
import type { Dataset, DatasetList } from "@/lib/types";
import { formatNumber, timeAgo } from "@/lib/utils";

const LIMIT = 25;

export function DatasetTable({ items, onDelete }: { items: Dataset[]; onDelete?: (d: Dataset) => void }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-muted-foreground">
            <th className="px-5 py-2.5 font-medium">Dataset</th>
            <th className="px-3 py-2.5 text-right font-medium">Rows</th>
            <th className="px-3 py-2.5 text-right font-medium">Columns</th>
            <th className="px-3 py-2.5 text-right font-medium">Quality</th>
            <th className="px-3 py-2.5 font-medium">Status</th>
            <th className="px-3 py-2.5 font-medium">Uploaded</th>
            {onDelete && <th className="w-12" />}
          </tr>
        </thead>
        <tbody>
          {items.map((d) => (
            <tr key={d.id} className="border-t border-border hover:bg-muted/40">
              <td className="max-w-80 px-5 py-3">
                <Link to={`/app/datasets/${d.id}`} className="block truncate font-medium hover:text-accent">
                  {d.name}
                </Link>
                <span className="flex items-center gap-2 text-xs text-muted-foreground">
                  <span className="truncate">{d.original_filename}</span>
                  {d.is_sample && <SampleBadge />}
                </span>
              </td>
              <td className="px-3 py-3 text-right tabular-nums">{d.row_count === null ? "—" : formatNumber(d.row_count)}</td>
              <td className="px-3 py-3 text-right tabular-nums">{d.column_count ?? "—"}</td>
              <td className="px-3 py-3 text-right">
                <QualityScore score={d.quality_score} />
              </td>
              <td className="px-3 py-3">
                <JobStatusBadge status={isActive(d.job?.status) ? d.job!.status : d.status} />
              </td>
              <td className="whitespace-nowrap px-3 py-3 text-muted-foreground" title={d.uploaded_by ?? undefined}>
                {timeAgo(d.created_at)}
              </td>
              {onDelete && (
                <td className="pr-3 text-right">
                  {d.can_delete && (
                    <Button variant="ghost" size="icon" onClick={() => onDelete(d)} aria-label={`Delete ${d.name}`}>
                      <Trash2 />
                    </Button>
                  )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function useDeleteDataset(onDone?: () => void) {
  const { id, path } = useWorkspace();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (datasetId: string) => api(path(`/datasets/${datasetId}`), { method: "DELETE" }),
    onSuccess: (_, datasetId) => {
      qc.removeQueries({ queryKey: ["ws", id, "dataset", datasetId] });
      void qc.invalidateQueries({ queryKey: ["ws", id] });
      toast.success("Dataset deleted");
      onDone?.();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
}

export function DeleteDatasetDialog({ dataset, onClose, onDone }: { dataset: Dataset | null; onClose: () => void; onDone?: () => void }) {
  const remove = useDeleteDataset(() => {
    onClose();
    onDone?.();
  });
  return (
    <ConfirmDialog
      open={Boolean(dataset)}
      onOpenChange={(o) => !o && onClose()}
      title={`Delete “${dataset?.name}”?`}
      description="This removes the uploaded file, every version, and all charts, conversations and reports made from it. It cannot be undone."
      loading={remove.isPending}
      onConfirm={() => dataset && remove.mutate(dataset.id)}
    />
  );
}

export default function Datasets() {
  useDocumentTitle("Datasets");
  const { id, path } = useWorkspace();
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [deleting, setDeleting] = useState<Dataset | null>(null);
  const term = useDebounced(search);
  const list = useQuery({
    queryKey: ["ws", id, "datasets", term, offset],
    queryFn: () => api<DatasetList>(path(`/datasets?${new URLSearchParams({ search: term, limit: String(LIMIT), offset: String(offset) })}`)),
    placeholderData: keepPreviousData,
    refetchInterval: (q) => (q.state.data?.items.some((d) => isActive(d.status) || isActive(d.job?.status)) ? 1500 : false),
  });
  const empty = list.data?.total === 0 && !term;
  return (
    <>
      <PageHeader
        title="Datasets"
        description="Everything you have uploaded to this workspace."
        actions={
          !empty && (
            <>
              <SampleButton />
              <Button onClick={() => setUploading(true)}>
                <Upload /> Upload
              </Button>
            </>
          )
        }
      />
      {list.isPending ? (
        <Spinner />
      ) : list.isError ? (
        <ErrorState error={list.error} retry={() => void list.refetch()} />
      ) : empty ? (
        <EmptyState
          icon={<Table2 />}
          title="No datasets yet"
          description="Upload a CSV, Excel or JSON file. Or start with the sample: synthetic shop orders with a few deliberate errors to clean up."
          action={
            <div className="flex flex-wrap justify-center gap-2">
              <Button onClick={() => setUploading(true)}>
                <Upload /> Upload a file
              </Button>
              <SampleButton />
            </div>
          }
        />
      ) : (
        <Card>
          <div className="relative p-4 pb-2">
            <Search className="pointer-events-none absolute left-7 top-[26px] size-4 text-muted-foreground" aria-hidden />
            <Input
              type="search"
              className="max-w-sm pl-9"
              placeholder="Search by name, file or description"
              aria-label="Search datasets"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setOffset(0);
              }}
            />
          </div>
          {list.data.items.length ? <DatasetTable items={list.data.items} onDelete={setDeleting} /> : <p className="px-5 py-10 text-center text-sm text-muted-foreground">No dataset matches “{term}”.</p>}
          <div className="px-5 pb-4">
            <Pagination total={list.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </div>
        </Card>
      )}
      <UploadDialog open={uploading} onOpenChange={setUploading} />
      <DeleteDatasetDialog dataset={deleting} onClose={() => setDeleting(null)} />
    </>
  );
}
