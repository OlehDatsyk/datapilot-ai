import { useQuery } from "@tanstack/react-query";
import { FileText, MessageSquareText, Upload } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { ErrorState, JobStatusBadge, Spinner, Stat } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle, PageHeader, Progress } from "@/components/ui/primitives";
import { SampleButton, UploadDialog } from "@/components/UploadDialog";
import { api } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { isActive, useDocumentTitle, useMeta } from "@/lib/hooks";
import type { Conversation, DatasetList, Report, SavedChart, Usage } from "@/lib/types";
import { formatBytes, formatNumber, timeAgo } from "@/lib/utils";
import { DatasetTable } from "@/pages/Datasets";

function Welcome({ onUpload }: { onUpload: () => void }) {
  const meta = useMeta();
  return (
    <Card className="max-w-3xl p-8">
      <h2 className="text-lg font-semibold">Start with a file</h2>
      <p className="mt-2 text-muted-foreground">
        Upload a CSV, Excel or JSON file{meta.data && ` of up to ${meta.data.limits.max_upload_mb} MB`}. DataPilot reads its columns, checks its quality and lets you clean it, chart it and ask questions about it. Your original file is never
        changed.
      </p>
      <div className="mt-6 flex flex-wrap gap-2">
        <Button onClick={onUpload}>
          <Upload /> Upload a file
        </Button>
        <SampleButton />
      </div>
      <p className="mt-4 text-sm text-muted-foreground">The sample is synthetic: one year of made-up shop orders with deliberate errors.</p>
    </Card>
  );
}

export default function Overview() {
  useDocumentTitle("Overview");
  const { id, path, workspace } = useWorkspace();
  const [uploading, setUploading] = useState(false);
  const datasets = useQuery({
    queryKey: ["ws", id, "datasets", "recent"],
    queryFn: () => api<DatasetList>(path("/datasets?limit=5")),
    refetchInterval: (q) => (q.state.data?.items.some((d) => isActive(d.status) || isActive(d.job?.status)) ? 1500 : false),
  });
  const usage = useQuery({ queryKey: ["ws", id, "usage"], queryFn: () => api<Usage>(path("/usage")) });
  const reports = useQuery({ queryKey: ["ws", id, "reports"], queryFn: () => api<Report[]>(path("/reports")) });
  const charts = useQuery({ queryKey: ["ws", id, "charts"], queryFn: () => api<SavedChart[]>(path("/charts")) });
  const conversations = useQuery({ queryKey: ["ws", id, "conversations", "recent"], queryFn: () => api<Conversation[]>(path("/conversations?limit=5")) });

  if (datasets.isPending) return <Spinner />;
  if (datasets.isError) return <ErrorState error={datasets.error} retry={() => void datasets.refetch()} />;
  const u = usage.data;
  return (
    <>
      <PageHeader
        title={workspace.name}
        actions={
          datasets.data.total > 0 && (
            <Button onClick={() => setUploading(true)}>
              <Upload /> Upload
            </Button>
          )
        }
      />
      {datasets.data.total === 0 ? (
        <Welcome onUpload={() => setUploading(true)} />
      ) : (
        <div className="space-y-6">
          <div className="grid grid-cols-2 gap-6 sm:grid-cols-4">
            <Stat label="Datasets" value={formatNumber(datasets.data.total)} />
            <Stat label="Saved charts" value={charts.data ? formatNumber(charts.data.length) : "—"} />
            <Stat label="Reports" value={reports.data ? formatNumber(reports.data.length) : "—"} />
            <Stat label="Storage" value={u ? formatBytes(u.storage_bytes.used) : "—"} hint={u && <Progress value={u.storage_bytes.used / u.storage_bytes.limit} label="Storage used" />} />
          </div>
          <Card>
            <CardHeader className="flex-row items-center justify-between pb-1">
              <CardTitle>Recent datasets</CardTitle>
              <Link to="/app/datasets" className="text-sm text-accent hover:underline">
                All datasets
              </Link>
            </CardHeader>
            <DatasetTable items={datasets.data.items} />
          </Card>
          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <CardHeader className="flex-row items-center justify-between">
                <CardTitle>Recent questions</CardTitle>
                <Link to="/app/analyst" className="text-sm text-accent hover:underline">
                  Ask a question
                </Link>
              </CardHeader>
              <ul className="pb-3">
                {conversations.data?.map((c) => (
                  <li key={c.id}>
                    <Link to={`/app/analyst?dataset=${c.dataset_id}&conversation=${c.id}`} className="flex items-center gap-3 px-5 py-2 text-sm hover:bg-muted/40">
                      <MessageSquareText className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="min-w-0 flex-1 truncate">{c.title}</span>
                      <span className="text-xs text-muted-foreground">{timeAgo(c.updated_at)}</span>
                    </Link>
                  </li>
                ))}
                {conversations.data?.length === 0 && <li className="px-5 pb-2 text-sm text-muted-foreground">No questions yet.</li>}
              </ul>
            </Card>
            <Card>
              <CardHeader className="flex-row items-center justify-between">
                <CardTitle>Recent reports</CardTitle>
                <Link to="/app/reports" className="text-sm text-accent hover:underline">
                  All reports
                </Link>
              </CardHeader>
              <ul className="pb-3">
                {reports.data?.slice(0, 5).map((r) => (
                  <li key={r.id}>
                    <Link to={`/app/reports/${r.id}`} className="flex items-center gap-3 px-5 py-2 text-sm hover:bg-muted/40">
                      <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="min-w-0 flex-1 truncate">{r.title}</span>
                      <JobStatusBadge status={r.status} />
                    </Link>
                  </li>
                ))}
                {reports.data?.length === 0 && <li className="px-5 pb-2 text-sm text-muted-foreground">No reports yet.</li>}
              </ul>
            </Card>
          </div>
        </div>
      )}
      <UploadDialog open={uploading} onOpenChange={setUploading} />
    </>
  );
}
