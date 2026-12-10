import { Plus, X } from "lucide-react";
import { useState } from "react";
import { FilterEditor } from "@/components/FilterEditor";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/primitives";
import { useMeta } from "@/lib/hooks";
import { strategiesFor } from "@/lib/steps";
import type { Column, Condition, Step } from "@/lib/types";
import { cn, isNumeric } from "@/lib/utils";

function ColumnPicker({ columns, chosen, onChange, label }: { columns: Column[]; chosen: string[]; onChange: (names: string[]) => void; label: string }) {
  const [search, setSearch] = useState("");
  const shown = columns.filter((c) => c.name.toLowerCase().includes(search.toLowerCase()));
  return (
    <fieldset>
      <legend className="mb-1.5 text-sm">{label}</legend>
      {columns.length > 15 && <Input className="mb-2 h-8 max-w-60" placeholder="Find a column" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Find a column" />}
      <div className="flex max-h-44 flex-wrap gap-1.5 overflow-y-auto">
        {shown.map((c) => {
          const on = chosen.includes(c.name);
          return (
            <label key={c.name} className={cn("cursor-pointer rounded-md border px-2 py-1 text-[13px] has-focus-visible:outline-2 has-focus-visible:outline-accent", on ? "border-accent bg-accent/10" : "border-input hover:bg-muted")}>
              <input type="checkbox" className="sr-only" checked={on} onChange={() => onChange(on ? chosen.filter((n) => n !== c.name) : [...chosen, c.name])} />
              {c.name}
            </label>
          );
        })}
        {!shown.length && <p className="text-sm text-muted-foreground">No suitable columns.</p>}
      </div>
    </fieldset>
  );
}

function ColumnSelect({ columns, value, onChange, label }: { columns: Column[]; value: string; onChange: (name: string) => void; label: string }) {
  return (
    <label className="flex items-center gap-2 text-sm">
      {label}
      <Select className="w-52" value={value} onChange={(e) => onChange(e.target.value)}>
        {!columns.some((c) => c.name === value) && <option value={value}>{value || "Choose…"}</option>}
        {columns.map((c) => (
          <option key={c.name}>{c.name}</option>
        ))}
      </Select>
    </label>
  );
}

function Replacements({ step, onChange }: { step: Step; onChange: (s: Step) => void }) {
  // Rows are kept as typed, so that an unfinished row does not disappear from the form.
  const [rows, setRows] = useState<[string, string][]>(() => {
    const entries = Object.entries(step.replacements as Record<string, string | null>);
    return entries.length ? entries.map(([a, b]) => [a, b ?? ""]) : [["", ""]];
  });
  const update = (next: [string, string][]) => {
    setRows(next);
    onChange({ ...step, replacements: Object.fromEntries(next.filter(([from]) => from !== "").map(([from, to]) => [from, to === "" ? null : to])) });
  };
  return (
    <div className="space-y-2">
      {rows.map(([from, to], i) => (
        <div key={i} className="flex items-center gap-2 text-sm">
          <Input className="w-48" value={from} aria-label="Current value" placeholder="Current value" onChange={(e) => update(rows.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} />
          becomes
          <Input className="w-48" value={to} aria-label="New value" placeholder="empty = missing" onChange={(e) => update(rows.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
          <Button type="button" variant="ghost" size="icon" aria-label="Remove replacement" disabled={rows.length === 1} onClick={() => update(rows.filter((_, j) => j !== i))}>
            <X />
          </Button>
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" onClick={() => setRows([...rows, ["", ""]])}>
        <Plus /> Add replacement
      </Button>
    </div>
  );
}

function Formula({ step, columns, set }: { step: Step; columns: Column[]; set: (patch: object) => void }) {
  const meta = useMeta();
  return (
    <div className="space-y-3">
      <label className="flex items-center gap-2 text-sm">
        New column
        <Input className="w-52" value={String(step.name)} onChange={(e) => set({ name: e.target.value })} placeholder="profit" />
      </label>
      <div>
        <Input className="font-mono" value={String(step.formula)} onChange={(e) => set({ formula: e.target.value })} aria-label="Formula" placeholder="[revenue] - [cost]" spellCheck={false} />
        <p className="mt-1.5 text-xs text-muted-foreground">Write column names in square brackets. Click one to insert it:</p>
        <div className="mt-1 flex max-h-24 flex-wrap gap-1 overflow-y-auto">
          {columns.map((c) => (
            <button key={c.name} type="button" className="cursor-pointer rounded bg-muted px-1.5 py-0.5 font-mono text-xs hover:text-accent" onClick={() => set({ formula: `${step.formula}[${c.name}]` })}>
              {c.name}
            </button>
          ))}
        </div>
      </div>
      <details className="text-sm">
        <summary className="cursor-pointer text-accent">Operators and functions</summary>
        <dl className="mt-2 grid gap-x-4 gap-y-1 text-xs sm:grid-cols-[auto_1fr]">
          <dt className="font-mono">+ − * / % ^ &amp;</dt>
          <dd className="text-muted-foreground">Arithmetic; &amp; joins text</dd>
          <dt className="font-mono">= &lt;&gt; &lt; &lt;= &gt; &gt;= and or not</dt>
          <dd className="text-muted-foreground">Comparisons and logic</dd>
          {meta.data?.formula_functions.map((f) => (
            <div key={f.syntax} className="contents">
              <dt className="font-mono">{f.syntax}</dt>
              <dd className="text-muted-foreground">{f.description}</dd>
            </div>
          ))}
        </dl>
      </details>
    </div>
  );
}

const TYPES = [
  ["text", "Text"],
  ["integer", "Whole number"],
  ["decimal", "Decimal number"],
  ["boolean", "True / false"],
  ["date", "Date"],
  ["datetime", "Date and time"],
];

const METHODS = [
  ["trim", "Remove spaces at both ends"],
  ["collapse_spaces", "Reduce repeated spaces to one"],
  ["lowercase", "lowercase"],
  ["uppercase", "UPPERCASE"],
  ["title_case", "Title Case"],
  ["min_max", "Scale numbers to 0–1"],
  ["z_score", "Standardise numbers (z-score)"],
];

/** The form for one cleaning step. */
export function StepEditor({ step, columns, onChange }: { step: Step; columns: Column[]; onChange: (step: Step) => void }) {
  const set = (patch: object) => onChange({ ...step, ...patch });
  const chosen = (step.columns as string[] | undefined) ?? [];
  const pick = (label: string, from = columns) => <ColumnPicker label={label} columns={from} chosen={chosen} onChange={(names) => set({ columns: names })} />;

  switch (step.op) {
    case "remove_duplicates":
      return (
        <div className="space-y-3">
          {pick("Rows count as duplicates when these columns match (none selected = every column):")}
          <label className="flex items-center gap-2 text-sm">
            Keep
            <Select className="w-40" value={String(step.keep)} onChange={(e) => set({ keep: e.target.value })}>
              <option value="first">the first copy</option>
              <option value="last">the last copy</option>
            </Select>
          </label>
        </div>
      );
    case "handle_missing": {
      const options = strategiesFor(columns, chosen);
      return (
        <div className="space-y-3">
          <ColumnPicker
            label="Columns"
            columns={columns}
            chosen={chosen}
            onChange={(names) => set({ columns: names, strategy: strategiesFor(columns, names).some((o) => o.value === step.strategy) ? step.strategy : "drop_rows" })}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Select className="w-64" value={String(step.strategy)} aria-label="What to do" onChange={(e) => onChange({ op: step.op, columns: chosen, strategy: e.target.value })}>
              {options.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </Select>
            {step.strategy === "fill_value" && <Input className="w-48" aria-label="Value to fill in" placeholder="Unknown" value={String(step.value ?? "")} onChange={(e) => set({ value: e.target.value })} />}
          </div>
          {["mean", "median", "mode", "forward", "backward"].includes(String(step.strategy)) && (
            <p className="text-xs text-muted-foreground">Filled values are estimates, not observations. They can make results look more certain than they are.</p>
          )}
        </div>
      );
    }
    case "mark_missing":
      return (
        <div className="space-y-3">
          {pick("Text columns", columns.filter((c) => c.type === "text"))}
          <label className="flex flex-wrap items-center gap-2 text-sm">
            Placeholders
            <Input
              className="w-72"
              defaultValue={(step.tokens as string[]).join("; ")}
              placeholder="N/A; -; unknown"
              onChange={(e) => set({ tokens: e.target.value.split(";").map((t) => t.trim()).filter(Boolean) })}
            />
            <span className="text-xs text-muted-foreground">Separate with semicolons.</span>
          </label>
        </div>
      );
    case "rename_column":
      return (
        <div className="flex flex-wrap items-center gap-3">
          <ColumnSelect label="Column" columns={columns} value={String(step.column)} onChange={(column) => set({ column })} />
          <label className="flex items-center gap-2 text-sm">
            New name
            <Input className="w-52" value={String(step.new_name)} onChange={(e) => set({ new_name: e.target.value })} />
          </label>
        </div>
      );
    case "change_type":
      return (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-3">
            <ColumnSelect label="Column" columns={columns} value={String(step.column)} onChange={(column) => set({ column })} />
            <label className="flex items-center gap-2 text-sm">
              to
              <Select className="w-40" value={String(step.to)} onChange={(e) => set({ to: e.target.value })}>
                {TYPES.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </Select>
            </label>
            {(step.to === "date" || step.to === "datetime") && (
              <label className="flex items-center gap-2 text-sm">
                Dates look like
                <Select className="w-44" value={String(step.date_order)} onChange={(e) => set({ date_order: e.target.value })}>
                  <option value="ymd">2025-03-31</option>
                  <option value="dmy">31/03/2025</option>
                  <option value="mdy">03/31/2025</option>
                </Select>
              </label>
            )}
            {(step.to === "decimal" || step.to === "integer") && (
              <label className="flex items-center gap-2 text-sm">
                Numbers look like
                <Select className="w-36" value={String(step.decimal_separator)} onChange={(e) => set({ decimal_separator: e.target.value })}>
                  <option value=".">1,234.56</option>
                  <option value=",">1.234,56</option>
                </Select>
              </label>
            )}
          </div>
          <label className="flex flex-wrap items-center gap-2 text-sm">
            If a value does not fit
            <Select className="w-64" value={String(step.on_error)} onChange={(e) => set({ on_error: e.target.value })}>
              <option value="fail">stop and tell me</option>
              <option value="missing">make it missing and count it</option>
            </Select>
          </label>
        </div>
      );
    case "filter_rows":
      return (
        <div className="space-y-3">
          <label className="flex items-center gap-2 text-sm">
            <Select className="w-32" value={String(step.action)} onChange={(e) => set({ action: e.target.value })} aria-label="Keep or remove">
              <option value="keep">Keep</option>
              <option value="remove">Remove</option>
            </Select>
            rows where
          </label>
          <FilterEditor columns={columns} conditions={step.conditions as Condition[]} match={step.match as "all" | "any"} onChange={(conditions, match) => set({ conditions, match })} addLabel="Add condition" />
        </div>
      );
    case "sort": {
      const by = step.by as { column: string; descending: boolean }[];
      return (
        <div className="space-y-2">
          {by.map((key, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <ColumnSelect label={i ? "then by" : "Sort by"} columns={columns} value={key.column} onChange={(column) => set({ by: by.map((k, j) => (j === i ? { ...k, column } : k)) })} />
              <Select className="w-48" value={key.descending ? "down" : "up"} aria-label="Direction" onChange={(e) => set({ by: by.map((k, j) => (j === i ? { ...k, descending: e.target.value === "down" } : k)) })}>
                <option value="up">smallest or earliest first</option>
                <option value="down">largest or latest first</option>
              </Select>
              {by.length > 1 && (
                <Button type="button" variant="ghost" size="icon" aria-label="Remove sort column" onClick={() => set({ by: by.filter((_, j) => j !== i) })}>
                  <X />
                </Button>
              )}
            </div>
          ))}
          {by.length < Math.min(5, columns.length) && (
            <Button type="button" variant="outline" size="sm" onClick={() => set({ by: [...by, { column: columns.find((c) => !by.some((k) => k.column === c.name))?.name ?? columns[0].name, descending: false }] })}>
              <Plus /> Add sort column
            </Button>
          )}
        </div>
      );
    }
    case "calculated_column":
      return <Formula step={step} columns={columns} set={set} />;
    case "normalise": {
      const scaling = step.method === "min_max" || step.method === "z_score";
      return (
        <div className="space-y-3">
          <Select className="w-72" value={String(step.method)} aria-label="Method" onChange={(e) => {
            const numbers = e.target.value === "min_max" || e.target.value === "z_score";
            set({ method: e.target.value, columns: numbers === scaling ? chosen : [] });
          }}>
            {METHODS.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
          {pick("Columns", columns.filter((c) => (scaling ? isNumeric(c.type) : c.type === "text")))}
        </div>
      );
    }
    case "replace_values":
      return (
        <div className="space-y-3">
          <ColumnSelect label="Column" columns={columns.filter((c) => c.type === "text")} value={String(step.column)} onChange={(column) => set({ column })} />
          <Replacements step={step} onChange={onChange} />
        </div>
      );
    case "remove_columns":
      return pick("Columns to remove");
    default:
      return null;
  }
}
