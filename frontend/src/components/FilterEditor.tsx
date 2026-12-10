import { Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/primitives";
import type { Cell, Column, ColumnKind, Condition, FilterOp } from "@/lib/types";
import { isNumeric, isTemporal } from "@/lib/utils";

const LABEL: Record<FilterOp, string> = {
  eq: "is",
  neq: "is not",
  gt: "is more than",
  gte: "is at least",
  lt: "is less than",
  lte: "is at most",
  between: "is between",
  in: "is one of",
  not_in: "is not one of",
  contains: "contains",
  not_contains: "does not contain",
  starts_with: "starts with",
  ends_with: "ends with",
  is_missing: "is missing",
  not_missing: "is not missing",
};

export function operatorsFor(kind: ColumnKind): FilterOp[] {
  if (kind === "boolean") return ["eq", "is_missing", "not_missing"];
  if (kind === "text") return ["eq", "neq", "in", "not_in", "contains", "not_contains", "starts_with", "ends_with", "is_missing", "not_missing"];
  return ["eq", "neq", "gt", "gte", "lt", "lte", "between", "is_missing", "not_missing"];
}

/** Turns what was typed into the value the API expects. Text stays text: "007" must not become 7. */
export function readValue(text: string, kind: ColumnKind): Cell {
  if (kind === "boolean") return text === "true";
  if (isNumeric(kind) && /^-?\d+$/.test(text) && Number.isSafeInteger(Number(text))) return Number(text);
  return text;
}

export function isComplete(c: Condition): boolean {
  if (c.op === "is_missing" || c.op === "not_missing") return true;
  if (c.op === "between") return (c.values ?? []).length === 2 && (c.values ?? []).every((v) => v !== "" && v !== null);
  if (c.op === "in" || c.op === "not_in") return (c.values ?? []).some((v) => v !== "");
  return c.value !== undefined && c.value !== null && c.value !== "";
}

function ValueInput({ kind, value, onChange, label }: { kind: ColumnKind; value: Cell | undefined; onChange: (v: Cell) => void; label: string }) {
  if (kind === "boolean")
    return (
      <Select value={String(value ?? "true")} onChange={(e) => onChange(readValue(e.target.value, kind))} aria-label={label} className="w-28">
        <option value="true">true</option>
        <option value="false">false</option>
      </Select>
    );
  return (
    <Input
      type={kind === "date" ? "date" : kind === "datetime" ? "datetime-local" : "text"}
      inputMode={isNumeric(kind) ? "decimal" : undefined}
      value={value === undefined || value === null ? "" : String(value)}
      onChange={(e) => onChange(readValue(e.target.value, kind))}
      aria-label={label}
      className={isTemporal(kind) ? "w-44" : "w-40"}
    />
  );
}

export function FilterEditor({
  columns,
  conditions,
  match,
  onChange,
  addLabel = "Add filter",
}: {
  columns: Column[];
  conditions: Condition[];
  match: "all" | "any";
  onChange: (conditions: Condition[], match: "all" | "any") => void;
  addLabel?: string;
}) {
  const kindOf = (name: string): ColumnKind => columns.find((c) => c.name === name)?.type ?? "text";
  const set = (i: number, c: Condition) => onChange(conditions.map((old, j) => (j === i ? c : old)), match);
  const fresh = (column: string): Condition => ({ column, op: "eq", ...(kindOf(column) === "boolean" ? { value: true } : {}) });
  return (
    <div className="space-y-2">
      {conditions.map((c, i) => {
        const kind = kindOf(c.column);
        const list = c.op === "in" || c.op === "not_in";
        return (
          <div key={i} className="flex flex-wrap items-center gap-2">
            <Select className="w-44" value={c.column} onChange={(e) => set(i, fresh(e.target.value))} aria-label="Filter column">
              {columns.map((col) => (
                <option key={col.name}>{col.name}</option>
              ))}
            </Select>
            <Select
              className="w-40"
              value={c.op}
              aria-label="Filter condition"
              onChange={(e) => {
                const op = e.target.value as FilterOp;
                const needsList = op === "in" || op === "not_in" || op === "between";
                const single = c.value ?? c.values?.[0] ?? (kind === "boolean" ? true : "");
                if (op === "is_missing" || op === "not_missing") set(i, { column: c.column, op });
                else if (needsList) set(i, { column: c.column, op, values: op === "between" ? [single, ""] : [single] });
                else set(i, { column: c.column, op, value: single });
              }}
            >
              {operatorsFor(kind).map((op) => (
                <option key={op} value={op}>
                  {LABEL[op]}
                </option>
              ))}
            </Select>
            {c.op === "between" &&
              [0, 1].map((n) => (
                <ValueInput
                  key={n}
                  kind={kind}
                  value={c.values?.[n]}
                  label={n ? "To" : "From"}
                  onChange={(v) => set(i, { ...c, values: [n ? (c.values?.[0] ?? "") : v, n ? v : (c.values?.[1] ?? "")] })}
                />
              ))}
            {list && (
              <Input
                className="w-64"
                placeholder="North; South"
                aria-label="Values, separated by semicolons"
                defaultValue={(c.values ?? []).join("; ")}
                onChange={(e) => set(i, { ...c, values: e.target.value.split(";").map((v) => v.trim()).filter(Boolean) })}
              />
            )}
            {!list && !["between", "is_missing", "not_missing"].includes(c.op) && <ValueInput kind={kind} value={c.value} label="Value" onChange={(value) => set(i, { ...c, value })} />}
            <Button type="button" variant="ghost" size="icon" aria-label="Remove filter" onClick={() => onChange(conditions.filter((_, j) => j !== i), match)}>
              <X />
            </Button>
          </div>
        );
      })}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" variant="outline" size="sm" disabled={!columns.length || conditions.length >= 20} onClick={() => onChange([...conditions, fresh(columns[0].name)], match)}>
          <Plus /> {addLabel}
        </Button>
        {conditions.length > 1 && (
          <label className="flex items-center gap-2 text-sm">
            Rows must match
            <Select className="h-8 w-40" value={match} onChange={(e) => onChange(conditions, e.target.value as "all" | "any")}>
              <option value="all">all filters</option>
              <option value="any">any filter</option>
            </Select>
          </label>
        )}
      </div>
    </div>
  );
}
