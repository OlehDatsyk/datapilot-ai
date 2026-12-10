import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, RotateCcw, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ErrorState, JobStatusBadge, QualityScore, Spinner } from "@/components/common";
import { EffectList } from "@/components/dataset/CleanTab";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/overlay";
import { Badge, Card } from "@/components/ui/primitives";
import { api, downloadFile, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { isActive } from "@/lib/hooks";
import type { Dataset, Version } from "@/lib/types";
import { formatDate, formatNumber } from "@/lib/utils";

export default function HistoryTab({ dataset, busy }: { dataset: Dataset; busy: boolean }) {
  const { id, path } = useWorkspace();
  const qc = useQueryClient();
  const [deleting, setDeleting] = useState<Version | null>(null);
  const versions = useQuery({
    queryKey: ["ws", id, "dataset", dataset.id, "versions"],
    queryFn: () => api<Version[]>(path(`/datasets/${dataset.id}/versions`)),
    refetchInterval: busy ? 1500 : false,
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["ws", id] });
  const restore = useMutation({
    mutationFn: (v: Version) => api(path(`/datasets/${dataset.id}/restore`), { body: { version_id: v.id } }),
    onSuccess: (_, v) => {
      void refresh();
      toast.success(`Version ${v.number} is now the current version`);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (v: Version) => api(path(`/datasets/${dataset.id}/versions/${v.id}`), { method: "DELETE" }),
    onSuccess: () => {
      void refresh();
      setDeleting(null);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const save = useMutation({
    mutationFn: (v: Version) => downloadFile(path(`/datasets/${dataset.id}/export?format=csv&version_id=${v.id}`), `${dataset.name} v${v.number}.csv`),
    onError: (e) => toast.error(errorMessage(e)),
  });
  if (versions.isPending) return <Spinner />;
  if (versions.isError) return <ErrorState error={versions.error} />;
  const numbers = new Map(versions.data.map((v) => [v.id, v.number]));
  return (
    <div className="space-y-3">
      <p className="max-w-3xl text-sm text-muted-foreground">Each version is kept unchanged. Charts, questions and new reports use the current one.</p>
      <ol className="space-y-3">
        {versions.data.map((v) => {
          const usable = v.status === "completed";
          return (
            <li key={v.id}>
              <Card className="px-5 py-4">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                  <h3 className="font-medium">Version {v.number}</h3>
                  {v.current ? <Badge tone="green">Current</Badge> : !usable && <JobStatusBadge status={v.status} />}
                  <span className="text-sm text-muted-foreground">
                    {formatDate(v.created_at)}
                    {v.created_by && ` · ${v.created_by}`}
                  </span>
                  <span className="ml-auto flex gap-1">
                    {usable && !v.current && (
                      <Button size="sm" variant="outline" disabled={busy || restore.isPending} onClick={() => restore.mutate(v)}>
                        <RotateCcw /> Make current
                      </Button>
                    )}
                    {usable && (
                      <Button size="icon" variant="ghost" disabled={save.isPending} onClick={() => save.mutate(v)} aria-label={`Download version ${v.number} as CSV`} title="Download as CSV">
                        <Download />
                      </Button>
                    )}
                    {v.number > 1 && !v.current && !isActive(v.status) && (
                      <Button size="icon" variant="ghost" onClick={() => setDeleting(v)} aria-label={`Delete version ${v.number}`} title="Delete this version">
                        <Trash2 />
                      </Button>
                    )}
                  </span>
                </div>
                {v.note && <p className="mt-1 text-sm">{v.note}</p>}
                {usable && (
                  <p className="mt-1 text-sm text-muted-foreground">
                    {formatNumber(v.row_count ?? 0)} rows, {v.column_count} columns, quality <QualityScore score={v.quality_score} />
                    {v.parent_id && numbers.has(v.parent_id) && ` · made from version ${numbers.get(v.parent_id)}`}
                  </p>
                )}
                {v.error && <p className="mt-1 text-sm text-danger">{v.error}</p>}
                {v.effects.length > 0 && (
                  <details className="mt-2 text-sm">
                    <summary className="cursor-pointer text-accent">{v.effects.length === 1 ? "1 step" : `${v.effects.length} steps`}</summary>
                    <div className="mt-2">
                      <EffectList effects={v.effects} />
                    </div>
                  </details>
                )}
              </Card>
            </li>
          );
        })}
      </ol>
      <ConfirmDialog
        open={Boolean(deleting)}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete version ${deleting?.number}?`}
        description="The data of this version is removed. Other versions and the original file are not affected."
        loading={remove.isPending}
        onConfirm={() => deleting && remove.mutate(deleting)}
      />
    </div>
  );
}
