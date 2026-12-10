/** Cleaning steps as the editor sees them: defaults, and which columns exist after each step. */

import type { Column, ColumnKind, Step } from "./types";
import { isNumeric } from "./utils";

export const STEP_TYPES: { op: string; label: string; hint: string }[] = [
  { op: "remove_duplicates", label: "Remove duplicates", hint: "Delete repeated rows" },
  { op: "handle_missing", label: "Handle missing values", hint: "Fill gaps or drop rows" },
  { op: "mark_missing", label: "Mark placeholders as missing", hint: "Turn “N/A” or “-” into real gaps" },
  { op: "normalise", label: "Normalise values", hint: "Trim spaces, unify case, scale numbers" },
  { op: "replace_values", label: "Replace values", hint: "Map spellings to one value" },
  { op: "change_type", label: "Change column type", hint: "Text to number or date, and back" },
  { op: "calculated_column", label: "Add calculated column", hint: "Create a column from a formula" },
  { op: "filter_rows", label: "Filter rows", hint: "Keep or remove matching rows" },
  { op: "sort", label: "Sort rows", hint: "Order by up to five columns" },
  { op: "rename_column", label: "Rename column", hint: "Give a column a clearer name" },
  { op: "remove_columns", label: "Remove columns", hint: "Drop what you do not need" },
];

export const stepLabel = (op: string) => STEP_TYPES.find((s) => s.op === op)?.label ?? op;

export function defaultStep(op: string, columns: Column[]): Step {
  const first = columns[0]?.name ?? "";
  const text = columns.find((c) => c.type === "text")?.name ?? first;
  switch (op) {
    case "remove_duplicates":
      return { op, columns: [], keep: "first" };
    case "handle_missing":
      return { op, columns: [], strategy: "drop_rows" };
    case "mark_missing":
      return { op, columns: columns.filter((c) => c.type === "text").map((c) => c.name), tokens: ["N/A"] };
    case "rename_column":
      return { op, column: first, new_name: "" };
    case "change_type":
      return { op, column: text, to: "decimal", date_order: "ymd", decimal_separator: ".", on_error: "fail" };
    case "filter_rows":
      return { op, conditions: [], match: "all", action: "keep" };
    case "sort":
      return { op, by: [{ column: first, descending: false }] };
    case "calculated_column":
      return { op, name: "", formula: "" };
    case "normalise":
      return { op, columns: [], method: "trim" };
    case "replace_values":
      return { op, column: text, replacements: {} };
    default:
      return { op, columns: [] };
  }
}

/** The columns a step can work with, given all steps before it. */
export function columnsAfter(columns: Column[], steps: Step[]): Column[] {
  return steps.reduce<Column[]>((current, step) => {
    if (step.op === "rename_column" && step.new_name) return current.map((c) => (c.name === step.column ? { ...c, name: String(step.new_name).trim() } : c));
    if (step.op === "remove_columns") return current.filter((c) => !(step.columns as string[]).includes(c.name));
    if (step.op === "change_type") return current.map((c) => (c.name === step.column ? { ...c, type: step.to as ColumnKind } : c));
    if (step.op === "calculated_column" && step.name) {
      const name = String(step.name).trim();
      // The real type is decided by the server; "decimal" only controls which steps offer the column.
      return current.some((c) => c.name === name) ? current : [...current, { name, type: "decimal" }];
    }
    return current;
  }, columns);
}

/** What is still missing in a step before it can be sent, or null when it is complete. */
export function stepProblem(step: Step): string | null {
  const list = (key: string) => (step[key] as unknown[] | undefined) ?? [];
  switch (step.op) {
    case "handle_missing":
      if (!list("columns").length) return "Choose at least one column.";
      return step.strategy === "fill_value" && (step.value === undefined || step.value === "") ? "Enter the value to fill in." : null;
    case "normalise":
    case "remove_columns":
      return list("columns").length ? null : "Choose at least one column.";
    case "mark_missing":
      return !list("columns").length ? "Choose at least one column." : list("tokens").length ? null : "Enter at least one placeholder.";
    case "rename_column":
      return String(step.new_name ?? "").trim() ? null : "Enter the new name.";
    case "calculated_column":
      return !String(step.name ?? "").trim() ? "Name the new column." : String(step.formula ?? "").trim() ? null : "Enter a formula.";
    case "filter_rows":
      return list("conditions").length ? null : "Add at least one condition.";
    case "replace_values":
      return Object.keys((step.replacements as object) ?? {}).length ? null : "Add at least one replacement.";
    default:
      return null;
  }
}

export const strategiesFor = (columns: Column[], chosen: string[]) => {
  const kinds = columns.filter((c) => chosen.includes(c.name)).map((c) => c.type);
  const numeric = kinds.length > 0 && kinds.every((k) => isNumeric(k));
  return [
    { value: "drop_rows", label: "Remove rows with gaps" },
    { value: "fill_value", label: "Fill with a fixed value" },
    { value: "mode", label: "Fill with the most common value" },
    ...(numeric
      ? [
          { value: "mean", label: "Fill with the average" },
          { value: "median", label: "Fill with the median" },
        ]
      : []),
    { value: "forward", label: "Copy the value above" },
    { value: "backward", label: "Copy the value below" },
  ];
};
