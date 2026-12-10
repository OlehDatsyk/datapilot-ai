import { useMutation, useQuery } from "@tanstack/react-query";
import { FileDown } from "lucide-react";
import { Link, useParams } from "react-router";
import { toast } from "sonner";
import { ErrorState, ProgressLine, SampleBadge, Spinner } from "@/components/common";
import { ResultView, SimpleTable } from "@/components/ResultView";
import { Button } from "@/components/ui/button";
import { Alert, Card, PageHeader } from "@/components/ui/primitives";
import { api, downloadFile, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { isActive, useDocumentTitle } from "@/lib/hooks";
import type { Report, ReportContent } from "@/lib/types";
import { formatDate, formatNumber } from "@/lib/utils";

function Bullets({ items }: { items: string[] }) {
  return (
    <ul className="list-disc space-y-1 pl-5">
      {items.map((t) => (
        <li key={t} className="break-words">
          {t}
        </li>
      ))}
    </ul>
  );
}

function Insights({ ai }: { ai: ReportContent["ai"] }) {
  return (
    <Card className="space-y-3 p-6">
      <h2 className="text-lg font-semibold">AI insights</h2>
      {ai.statements.length > 0 && (
        <>
          <p className="text-sm text-muted-foreground">
            Written by {ai.provider} ({ai.model}) from the computed results.
          </p>
          <ul className="space-y-2">
            {ai.statements.map((s) => (
              <li key={s.text} className="grid gap-x-4 sm:grid-cols-[7rem_1fr]">
                <span className="text-sm text-muted-foreground">{s.kind === "fact" ? "Fact" : "Interpretation"}</span>
                <span>{s.text}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {ai.note && <p className="text-sm text-muted-foreground">{ai.note}</p>}
    </Card>
  );
}

function Content({ content }: { content: ReportContent }) {
  const { quality } = content;
  return (
    <div className="space-y-6">
      <Card className="space-y-3 p-6">
        <h2 className="text-lg font-semibold">Highlights</h2>
        <Bullets items={content.highlights} />
      </Card>
      <Insights ai={content.ai} />
      {content.sections.map((section) => (
        <Card key={section.key} className="space-y-6 p-6">
          <h2 className="text-lg font-semibold">{section.title}</h2>
          {section.key === "quality" && quality.score !== null && (
            <div>
              <h3 className="mb-2 font-medium">Quality score: {quality.score} out of 100</h3>
              <SimpleTable columns={["Part", "Points", "Out of", "Explanation"]} rows={quality.components.map((c) => [c.label, c.points, c.weight, c.explanation])} />
            </div>
          )}
          {section.results.map((r) => (
            <div key={r.title} className="space-y-3">
              {section.results.length > 1 && !r.chart_data && <h3 className="font-medium">{r.title}</h3>}
              <Bullets items={r.facts} />
              <ResultView result={r} showTitle={false} />
            </div>
          ))}
        </Card>
      ))}
      <Card className="space-y-3 p-6">
        <h2 className="text-lg font-semibold">Limitations</h2>
        <Bullets items={content.limitations} />
      </Card>
    </div>
  );
}

export default function ReportDetail() {
  const { reportId } = useParams();
  const { id, path } = useWorkspace();
  const report = useQuery({
    queryKey: ["ws", id, "report", reportId],
    queryFn: () => api<Report>(path(`/reports/${reportId}`)),
    refetchInterval: (q) => (isActive(q.state.data?.status) ? 1000 : false),
  });
  const pdf = useMutation({
    mutationFn: () => downloadFile(path(`/reports/${reportId}/pdf`), "report.pdf"),
    onError: (e) => toast.error(errorMessage(e)),
  });
  useDocumentTitle(report.data?.title ?? "Report");
  if (report.isPending) return <Spinner />;
  if (report.isError) return <ErrorState error={report.error} retry={() => void report.refetch()} />;
  const r = report.data;
  const content = r.content;
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-3">
            {r.title}
            {content?.dataset.is_sample && <SampleBadge />}
          </span>
        }
        description={
          <>
            <Link to={`/app/datasets/${r.dataset_id}`} className="hover:text-accent">
              {r.dataset_name}
            </Link>
            {content && ` · version ${content.dataset.version} · ${formatNumber(content.dataset.rows)} rows`} · {formatDate(content?.generated_at ?? r.created_at)}
          </>
        }
        actions={
          content && (
            <Button onClick={() => pdf.mutate()} loading={pdf.isPending}>
              {!pdf.isPending && <FileDown />} Download PDF
            </Button>
          )
        }
      />
      {isActive(r.status) && <ProgressLine stage={r.status === "queued" ? "Waiting to start" : r.stage} progress={r.progress} />}
      {r.status === "failed" && (
        <Alert tone="error" title="This report could not be created">
          {r.error}
        </Alert>
      )}
      {content && <Content content={content} />}
    </div>
  );
}
