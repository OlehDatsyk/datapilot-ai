import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { DataTable } from "@/components/common";
import { StepEditor } from "@/components/StepEditor";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/overlay";
import { Alert, Card, CardContent, CardDescription, CardHeader, CardTitle, Input } from "@/components/ui/primitives";
import { api, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useMeta, useProfile } from "@/lib/hooks";
import { columnsAfter, defaultStep, stepLabel, stepProblem, STEP_TYPES } from "@/lib/steps";
import type { Dataset, Effect, Step, TransformPreview, Version } from "@/lib/types";
import { formatNumber, pluralize } from "@/lib/utils";

export function EffectList({ effects }: { effects: Effect[] }) {
  return (
    <ol className="space-y-2 text-sm">
      {effects.map((e, i) => {
        const removed = e.rows_before - e.rows_after;
        const parts = [
          removed > 0 && `${pluralize(removed, "row")} removed`,
          e.cells_changed !== null && `${pluralize(e.cells_changed, "cell")} changed`,
          e.became_missing > 0 && `${pluralize(e.became_missing, "value")} became missing`,
        ].filter(Boolean);
        return (
          <li key={i} className="flex gap-2">
            <span className="w-5 shrink-0 text-right tabular-nums text-muted-foreground">{i + 1}.</span>
            <span className="min-w-0">
              {e.title}
              <span className="text-muted-foreground"> — {parts.length ? parts.join(", ") : "no change to the number of rows"}</span>
              {e.warnings.map((w) => (
                <span key={w} className="block text-warning">
                  {w}
                </span>
              ))}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

type Item = { id: number; step: Step; suggestion?: string };
let counter = 0;

export default function CleanTab({ dataset, version, busy }: { dataset: Dataset; version: Version; busy: boolean }) {
  const { id, path } = useWorkspace();
  const qc = useQueryClient();
  const meta = useMeta();
  const profile = useProfile(dataset.id, version.id);
  const [items, setItems] = useState<Item[]>([]);
  const [note, setNote] = useState("");
  const [preview, setPreview] = useState<TransformPreview | null>(null);
  const steps = items.map((i) => i.step);
  const limit = meta.data?.limits.max_transform_steps ?? 20;

  const change = (next: Item[]) => {
    setItems(next);
    setPreview(null); // a preview must always match the steps on screen
    run.reset();
  };
  const add = (step: Step, suggestion?: string) => change([...items, { id: ++counter, step, suggestion }]);
  const body = { version_id: version.id, operations: steps };

  const run = useMutation({
    mutationFn: () => api<TransformPreview>(path(`/datasets/${dataset.id}/transform/preview`), { body }),
    onSuccess: setPreview,
  });
  const apply = useMutation({
    mutationFn: () => api(path(`/datasets/${dataset.id}/transform`), { body: { ...body, note } }),
    onSuccess: () => {
      toast.success("Creating a new version");
      void qc.invalidateQueries({ queryKey: ["ws", id, "dataset", dataset.id] });
      void qc.invalidateQueries({ queryKey: ["ws", id, "datasets"] });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const suggestions = (profile.data?.suggestions ?? []).filter((s) => !items.some((i) => i.suggestion === s.title));
  const problems = steps.map(stepProblem);
  const ready = steps.length > 0 && problems.every((p) => !p);
  const move = (i: number, by: number) => {
    const next = [...items];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    change(next);
  };

  return (
    <div className="space-y-6">
      <p className="max-w-3xl text-sm text-muted-foreground">
        Add steps, preview the exact result, then apply them. Applying creates a new version: the uploaded file and version {version.number} stay as they are.
      </p>

      {suggestions.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Suggested for this dataset</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="divide-y divide-border">
              {suggestions.map((s) => (
                <li key={s.title} className="flex flex-wrap items-center gap-3 py-2 text-sm first:pt-0 last:pb-0">
                  <span className="min-w-0 flex-1">
                    <span className="font-medium">{s.title}</span> <span className="text-muted-foreground">{s.reason}</span>
                  </span>
                  <Button size="sm" variant="outline" onClick={() => add(s.operation, s.title)} aria-label={`Add step: ${s.title}`}>
                    <Plus /> Add step
                  </Button>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {items.length > 0 && (
        <ol className="space-y-3">
          {items.map(({ id: key, step }, i) => (
            <li key={key}>
              <Card>
                <div className="flex items-center gap-1 px-5 pb-1 pt-3">
                  <h3 className="min-w-0 flex-1 font-medium">
                    {i + 1}. {stepLabel(step.op)}
                  </h3>
                  <Button variant="ghost" size="icon" disabled={i === 0} onClick={() => move(i, -1)} aria-label="Move step up">
                    <ArrowUp />
                  </Button>
                  <Button variant="ghost" size="icon" disabled={i === items.length - 1} onClick={() => move(i, 1)} aria-label="Move step down">
                    <ArrowDown />
                  </Button>
                  <Button variant="ghost" size="icon" onClick={() => change(items.filter((x) => x.id !== key))} aria-label={`Remove step ${i + 1}`}>
                    <Trash2 />
                  </Button>
                </div>
                <div className="px-5 pb-4">
                  <StepEditor step={step} columns={columnsAfter(version.columns, steps.slice(0, i))} onChange={(s) => change(items.map((x) => (x.id === key ? { ...x, step: s } : x)))} />
                  {problems[i] && <p className="mt-3 text-sm text-muted-foreground">{problems[i]}</p>}
                </div>
              </Card>
            </li>
          ))}
        </ol>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" disabled={items.length >= limit}>
              <Plus /> Add step
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="max-h-96 w-80 overflow-y-auto">
            {STEP_TYPES.map((t) => (
              <DropdownMenuItem key={t.op} onSelect={() => add(defaultStep(t.op, columnsAfter(version.columns, steps)))}>
                <span>
                  {t.label}
                  <span className="block text-xs text-muted-foreground">{t.hint}</span>
                </span>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        {items.length > 0 && (
          <Button variant={preview ? "outline" : "default"} disabled={!ready} loading={run.isPending} onClick={() => run.mutate()}>
            Preview result
          </Button>
        )}
      </div>

      {run.isError && <Alert tone="error">{errorMessage(run.error)}</Alert>}

      {preview && (
        <section className="space-y-4" aria-label="Preview">
          <Card>
            <CardHeader>
              <CardTitle>
                {formatNumber(preview.rows_before)} rows become {formatNumber(preview.row_count)}
              </CardTitle>
              <CardDescription>Measured on the whole dataset. Nothing has been saved yet.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <EffectList effects={preview.effects} />
              <form
                className="flex flex-wrap gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  apply.mutate();
                }}
              >
                <Input className="max-w-sm" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note for this version (optional)" aria-label="Note for this version" maxLength={300} />
                <Button type="submit" loading={apply.isPending} disabled={busy}>
                  Apply as new version
                </Button>
              </form>
            </CardContent>
          </Card>
          <div>
            <h3 className="mb-2 text-sm font-medium">First {Math.min(50, preview.rows.length)} rows of the result</h3>
            <DataTable columns={preview.columns} rows={preview.rows} highlight />
          </div>
        </section>
      )}
    </div>
  );
}
