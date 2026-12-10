import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUp, Plus, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { toast } from "sonner";
import { ErrorState, Spinner } from "@/components/common";
import { ResultView } from "@/components/ResultView";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, PageHeader, Textarea } from "@/components/ui/primitives";
import { api, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useDataset, useDocumentTitle, useMeta, useReadyDatasets } from "@/lib/hooks";
import type { Answer, ChartData, Column, Conversation, Message, QueryResult } from "@/lib/types";
import { cn, isNumeric, isTemporal, timeAgo } from "@/lib/utils";
import { DatasetSelect, NeedsDataset } from "@/pages/Charts";

/** Example questions that this dataset can actually answer. */
export function suggestQuestions(columns: Column[]): string[] {
  const numbers = columns.filter((c) => isNumeric(c.type) && !/(^|[_ ])id$/i.test(c.name));
  const measure = [/revenue|sales|turnover/i, /amount|total/i, /profit|cost|value|price/i].map((re) => numbers.find((c) => re.test(c.name))).find(Boolean) ?? numbers[0];
  const group = columns.find((c) => c.type === "text" && /categor|type|region|channel|department|country|status/i.test(c.name));
  const out: string[] = [];
  if (columns.some((c) => isTemporal(c.type))) out.push("What are the main trends?");
  if (measure && group) out.push(`Which ${group.name} has the highest ${measure.name}?`);
  out.push("Which records contain missing information?");
  if (measure) out.push("Are there unusual values?");
  return out;
}

function ResultWithChart({ result, datasetId }: { result: QueryResult; datasetId: string }) {
  const { id, path } = useWorkspace();
  // The chart is drawn from the dataset's current version. If that changed since, the server may refuse: the
  // stored figures below still show what the answer was based on.
  const chart = useQuery({
    queryKey: ["ws", id, "dataset", datasetId, "chart", "answer", JSON.stringify(result.chart)],
    queryFn: () => api<ChartData>(path(`/datasets/${datasetId}/chart-data`), { body: { spec: result.chart } }),
    enabled: Boolean(result.chart),
    retry: false,
  });
  return <ResultView result={result} chart={chart.data} />;
}

export function AnswerView({ answer, datasetId, stale }: { answer: Answer; datasetId: string; stale: boolean }) {
  const byAi = answer.planner === "ai";
  const facts = answer.statements.filter((s) => s.kind === "fact");
  const opinions = answer.statements.filter((s) => s.kind === "interpretation");
  return (
    <div className="space-y-5">
      {answer.status === "cannot_answer" ? (
        <Alert title="No answer">{answer.reason}</Alert>
      ) : (
        <div className="space-y-3">
          <ul className="space-y-1.5">
            {facts.map((s) => (
              <li key={s.text} className="break-words">
                {s.text}
              </li>
            ))}
          </ul>
          {opinions.length > 0 && (
            <div className="rounded-lg bg-muted px-4 py-3 text-sm">
              <p className="mb-1 font-medium">AI interpretation, not a computed fact</p>
              <ul className="space-y-1">
                {opinions.map((s) => (
                  <li key={s.text}>{s.text}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
      {answer.results.map((r, i) => (
        <div key={i} className="border-t border-border pt-4">
          {stale ? <ResultView result={r} /> : <ResultWithChart result={r} datasetId={datasetId} />}
        </div>
      ))}
      <div className="space-y-1 text-xs text-muted-foreground">
        {answer.interpretation && <p>Understood as: {answer.interpretation}</p>}
        {answer.notes.map((n) => (
          <p key={n}>{n}</p>
        ))}
        <p>{byAi ? `Planned by ${answer.provider} (${answer.model}). Calculated by DataPilot.` : "Planned and calculated by the built-in analyst, without AI."}</p>
      </div>
    </div>
  );
}

function Turn({ message, datasetId, currentVersion }: { message: Message; datasetId: string; currentVersion: number | undefined }) {
  const stale = message.version_number !== currentVersion;
  return (
    <article className="space-y-3">
      <h2 className="break-words text-lg font-semibold">{message.question}</h2>
      <Card className="p-5">
        {stale && (
          <p className="mb-4">
            <Badge tone="amber">{message.version_number ? `Answered from version ${message.version_number}` : "Answered from a deleted version"}</Badge>
          </p>
        )}
        <AnswerView answer={message.answer} datasetId={datasetId} stale={stale} />
      </Card>
    </article>
  );
}

function Workbench({ datasetId, conversationId, onConversation }: { datasetId: string; conversationId: string | null; onConversation: (id: string | null) => void }) {
  const { id, path, workspace } = useWorkspace();
  const qc = useQueryClient();
  const meta = useMeta();
  const dataset = useDataset(datasetId);
  const [text, setText] = useState("");
  const [useAi, setUseAi] = useState(true);
  const latest = useRef<HTMLDivElement>(null);
  const aiReady = Boolean(meta.data?.ai.configured && workspace.ai_enabled);
  const list = useQuery({ queryKey: ["ws", id, "conversations", datasetId], queryFn: () => api<Conversation[]>(path(`/conversations?dataset_id=${datasetId}`)) });
  const current = useQuery({
    queryKey: ["ws", id, "conversation", conversationId],
    queryFn: () => api<Conversation>(path(`/conversations/${conversationId}`)),
    enabled: Boolean(conversationId),
  });
  const ask = useMutation({
    mutationFn: (question: string) =>
      api<{ conversation: Conversation; message: Message }>(path(`/datasets/${datasetId}/ask`), { body: { question, conversation_id: conversationId, use_ai: useAi && aiReady } }),
    onSuccess: ({ conversation, message }) => {
      setText("");
      qc.setQueryData<Conversation>(["ws", id, "conversation", conversation.id], (old) => ({ ...conversation, messages: [...(old?.messages ?? []), message] }));
      void qc.invalidateQueries({ queryKey: ["ws", id, "conversations"] });
      onConversation(conversation.id);
    },
  });
  const remove = useMutation({
    mutationFn: (conversation: string) => api(path(`/conversations/${conversation}`), { method: "DELETE" }),
    onSuccess: (_, conversation) => {
      void qc.invalidateQueries({ queryKey: ["ws", id, "conversations"] });
      if (conversation === conversationId) onConversation(null);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const messages = useMemo(() => (conversationId ? (current.data?.messages ?? []) : []), [conversationId, current.data]);
  const suggestions = useMemo(() => suggestQuestions(dataset.data?.version?.columns ?? []), [dataset.data]);
  useEffect(() => {
    // Show a new question from its start; the answer grows below it.
    if (messages.length > 1 || ask.isPending) latest.current?.scrollIntoView({ block: "start" });
  }, [messages.length, ask.isPending]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (text.trim().length > 1 && !ask.isPending) ask.mutate(text.trim());
  };
  if (dataset.isError) return <ErrorState error={dataset.error} />;
  const form = (
    <form onSubmit={submit} className="rounded-xl border border-input bg-card p-2 shadow-xs focus-within:border-accent">
      <Textarea
        className="min-h-12 resize-none border-0 bg-transparent shadow-none focus-visible:ring-0"
        rows={2}
        value={text}
        maxLength={1000}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) submit(e);
        }}
        placeholder="Ask about totals, trends, groups, gaps or unusual values"
        aria-label="Your question"
      />
      <div className="flex items-center gap-3 px-2 pb-1">
        {aiReady ? (
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} />
            Use AI ({meta.data?.ai.provider})
          </label>
        ) : (
          <span className="text-xs text-muted-foreground">{meta.data?.ai.configured ? "AI is switched off for this workspace." : "No AI provider is configured."} The built-in analyst answers.</span>
        )}
        <Button type="submit" size="icon" className="ml-auto" loading={ask.isPending} disabled={text.trim().length < 2} aria-label="Ask">
          {!ask.isPending && <ArrowUp />}
        </Button>
      </div>
    </form>
  );

  return (
    <div className="grid items-start gap-8 lg:grid-cols-[minmax(0,1fr)_16rem]">
      <div className="min-w-0 space-y-8">
        {conversationId && current.isPending ? (
          <Spinner />
        ) : current.isError && conversationId ? (
          <ErrorState error={current.error} />
        ) : (
          messages.map((m, i) => (
            <div key={m.id} ref={i === messages.length - 1 && !ask.isPending ? latest : undefined} className="scroll-mt-20">
              <Turn message={m} datasetId={datasetId} currentVersion={dataset.data?.version?.number} />
            </div>
          ))
        )}
        {ask.isPending && (
          <div ref={latest} className="scroll-mt-20 space-y-2">
            <h2 className="break-words text-lg font-semibold">{ask.variables}</h2>
            <p className="text-sm text-muted-foreground" role="status">
              Calculating…
            </p>
          </div>
        )}
        {ask.isError && <Alert tone="error">{errorMessage(ask.error)}</Alert>}
        {!messages.length && !ask.isPending && !conversationId && (
          <div>
            <h2 className="text-lg font-semibold">What would you like to know about {dataset.data?.name ?? "this dataset"}?</h2>
            <ul className="mt-3 flex flex-wrap gap-2">
              {suggestions.map((q) => (
                <li key={q}>
                  <button className="cursor-pointer rounded-full border border-input px-3 py-1.5 text-sm hover:border-accent hover:text-accent" onClick={() => ask.mutate(q)}>
                    {q}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className={cn(messages.length > 0 && "sticky bottom-4")}>{form}</div>
      </div>
      <aside className="space-y-2 lg:sticky lg:top-6">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-medium">Conversations</h2>
          <Button size="sm" variant="ghost" onClick={() => onConversation(null)} disabled={!conversationId}>
            <Plus /> New
          </Button>
        </div>
        {list.data?.length === 0 && <p className="text-sm text-muted-foreground">Questions about this dataset are saved here.</p>}
        <ul className="max-h-96 space-y-0.5 overflow-y-auto">
          {list.data?.map((c) => (
            <li key={c.id} className={cn("group flex items-center rounded-md text-sm hover:bg-muted", c.id === conversationId && "bg-muted")}>
              <button className="min-w-0 flex-1 cursor-pointer px-2 py-1.5 text-left" onClick={() => onConversation(c.id)} aria-current={c.id === conversationId}>
                <span className="block truncate">{c.title}</span>
                <span className="block text-xs text-muted-foreground">{timeAgo(c.updated_at)}</span>
              </button>
              {c.can_delete && (
                <button className="cursor-pointer p-2 text-muted-foreground opacity-0 hover:text-danger focus-visible:opacity-100 group-hover:opacity-100" onClick={() => remove.mutate(c.id)} aria-label={`Delete conversation: ${c.title}`}>
                  <Trash2 className="size-3.5" />
                </button>
              )}
            </li>
          ))}
        </ul>
      </aside>
    </div>
  );
}

export default function Analyst() {
  useDocumentTitle("Analyst");
  const [params, setParams] = useSearchParams();
  const datasets = useReadyDatasets();
  if (datasets.isPending) return <Spinner />;
  if (datasets.isError) return <ErrorState error={datasets.error} retry={() => void datasets.refetch()} />;
  const datasetId = params.get("dataset") ?? datasets.data.items[0]?.id ?? "";
  return (
    <>
      <PageHeader
        title="Analyst"
        description="Ask in plain language. Every figure in an answer is calculated from your data, and shown with the answer."
        actions={datasetId && <DatasetSelect value={datasetId} onChange={(d) => setParams({ dataset: d })} />}
      />
      {datasetId ? (
        <Workbench
          key={datasetId}
          datasetId={datasetId}
          conversationId={params.get("conversation")}
          onConversation={(c) => setParams(c ? { dataset: datasetId, conversation: c } : { dataset: datasetId }, { replace: true })}
        />
      ) : (
        <NeedsDataset purpose="The analyst answers questions about the data you upload." />
      )}
    </>
  );
}
