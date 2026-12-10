/** Shapes of the API responses. */

export type Role = "member" | "admin" | "owner";
export type JobStatus = "queued" | "running" | "completed" | "failed";
export type ColumnKind = "text" | "integer" | "decimal" | "boolean" | "date" | "datetime";
export type Cell = string | number | boolean | null;

export interface User {
  id: string;
  email: string;
  full_name: string;
  last_workspace_id: string | null;
  created_at: string;
}

export interface Workspace {
  id: string;
  name: string;
  ai_enabled: boolean;
  ai_share_values: boolean;
  role: Role;
  created_at: string;
}

export interface Member {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  role: Role;
  created_at: string;
}

export interface AuditEvent {
  id: string;
  action: string;
  actor: string | null;
  details: Record<string, unknown> | null;
  created_at: string;
}

interface Counter {
  used: number;
  limit: number;
}

export interface Usage {
  uploads: Counter;
  reports: Counter;
  ai_requests: Counter;
  datasets: Counter;
  storage_bytes: Counter;
}

export interface Meta {
  ai: { configured: boolean; provider: string | null; model: string | null; message: string };
  import: { encodings: string[]; delimiters: string[] };
  formula_functions: { syntax: string; description: string }[];
  limits: Record<string, number>;
}

export interface Column {
  name: string;
  type: ColumnKind;
}

export interface VersionProgress {
  version_id: string;
  number: number;
  status: JobStatus;
  stage: string;
  progress: number;
  error: string;
}

export interface Effect {
  op: string;
  title: string;
  rows_before: number;
  rows_after: number;
  cells_changed: number | null;
  became_missing: number;
  warnings: string[];
}

export interface ImportNote {
  level: "info" | "warning";
  code: string;
  message: string;
}

export interface Version {
  id: string;
  dataset_id: string;
  number: number;
  parent_id: string | null;
  note: string;
  status: JobStatus;
  stage: string;
  progress: number;
  error: string;
  row_count: number | null;
  column_count: number | null;
  size_bytes: number;
  quality_score: number | null;
  effects: Effect[];
  operations: Step[];
  created_by: string | null;
  created_at: string;
  columns: Column[];
  import_notes: ImportNote[];
  current?: boolean;
}

export interface Dataset {
  id: string;
  name: string;
  description: string;
  original_filename: string;
  file_format: "csv" | "xlsx" | "json";
  is_sample: boolean;
  original_size: number;
  status: JobStatus;
  row_count: number | null;
  column_count: number | null;
  quality_score: number | null;
  current_version_id: string | null;
  uploaded_by: string | null;
  can_delete: boolean;
  job: VersionProgress | null;
  created_at: string;
  updated_at: string;
  version?: Version | null;
}

export interface DatasetList {
  total: number;
  items: Dataset[];
}

export interface RowsPage {
  version_id: string;
  columns: Column[];
  rows: Cell[][];
  total: number;
  matching: number;
  limit: number;
  offset: number;
}

export interface TransformPreview {
  effects: Effect[];
  columns: (Column & { new: boolean; changed: boolean })[];
  rows: Cell[][];
  row_count: number;
  rows_before: number;
}

export interface ColumnIssue {
  code: string;
  severity: "info" | "warning" | "error";
  message: string;
  count: number;
  examples: Cell[];
}

export interface ColumnProfile extends Column {
  missing: number;
  missing_pct: number;
  unique: number;
  unique_pct: number;
  identifier: boolean;
  issues: ColumnIssue[];
  min?: Cell;
  max?: Cell;
  mean?: number | null;
  std?: number | null;
  median?: number | null;
  q1?: number | null;
  q3?: number | null;
  sum?: number | null;
  span_days?: number;
  histogram?: { from: number; to: number; count: number }[];
  timeline?: { grain: string; periods: { label: string; count: number }[] };
  top_values?: { value: Cell; count: number }[];
}

export interface Profile {
  version_id: string;
  version: number;
  rows: number;
  columns_count: number;
  cells: number;
  missing_cells: number;
  duplicate_rows: number;
  invalid_values: number;
  inconsistent_values: number;
  outlier_values: number;
  quality: {
    score: number | null;
    method: string;
    components: { key: string; label: string; weight: number; ratio: number; points: number; explanation: string }[];
  };
  columns: ColumnProfile[];
  suggestions: { title: string; reason: string; operation: Step }[];
}

// ---------------------------------------------------------------- cleaning and filters

export type FilterOp =
  | "eq" | "neq" | "gt" | "gte" | "lt" | "lte" | "between" | "in" | "not_in"
  | "contains" | "not_contains" | "starts_with" | "ends_with" | "is_missing" | "not_missing";

export interface Condition {
  column: string;
  op: FilterOp;
  value?: Cell;
  values?: Cell[] | null;
}

export type Step = { op: string; [key: string]: unknown };

// ---------------------------------------------------------------- charts

export type ChartType = "bar" | "line" | "time_series" | "pie" | "scatter" | "histogram";
export type Aggregation = "count" | "sum" | "mean" | "median" | "min" | "max" | "count_distinct" | "std";
export type Grain = "auto" | "day" | "week" | "month" | "quarter" | "year";

export interface ChartSpec {
  type: ChartType;
  x: string;
  y?: string | null;
  aggregation?: Aggregation;
  group?: string | null;
  filters?: Condition[];
  match?: "all" | "any";
  grain?: Grain;
  bins?: number | null;
  limit?: number;
  sort?: "value" | "label";
}

export interface CategoryPoint {
  x: string | number;
  v: (number | null)[];
  share?: number;
}

export interface ScatterPoint {
  x: number;
  y: number;
  s: number;
}

export interface ChartData {
  version?: number;
  type: ChartType;
  x_label: string;
  x_kind: string;
  y_label: string;
  series: string[];
  data: CategoryPoint[] | ScatterPoint[];
  rows_total: number;
  rows_filtered_out: number;
  rows_excluded: { reason: string; count: number }[];
  rows_used: number;
  notes: string[];
  grain?: string;
  correlation?: { r: number | null; n: number };
}

export interface SavedChart {
  id: string;
  dataset_id: string;
  dataset_name: string | null;
  name: string;
  spec: ChartSpec;
  created_by: string | null;
  can_delete: boolean;
  created_at: string;
}

// ---------------------------------------------------------------- analyst and reports

export interface QueryResult {
  op: string;
  title: string;
  columns: string[];
  rows: Cell[][];
  facts: string[];
  notes: string[];
  chart: ChartSpec | null;
  chart_data?: ChartData;
}

export interface Statement {
  kind: "fact" | "interpretation";
  source?: "computed" | "ai";
  text: string;
}

export interface Answer {
  planner: "ai" | "rules";
  provider: string | null;
  model: string | null;
  interpretation: string;
  status: "answered" | "cannot_answer";
  reason: string;
  notes: string[];
  results: QueryResult[];
  statements: Statement[];
}

export interface Conversation {
  id: string;
  dataset_id: string;
  title: string;
  created_by: string | null;
  updated_at: string;
  can_delete?: boolean;
  messages?: Message[];
}

export interface Message {
  id: string;
  conversation_id: string;
  question: string;
  answer: Answer;
  version_number: number | null;
  created_at: string;
}

export interface ReportContent {
  generated_at: string;
  dataset: { name: string; version: number; rows: number; columns: number; is_sample: boolean };
  columns: { measure: string | null; date: string | null; category: string | null };
  quality: Profile["quality"];
  highlights: string[];
  sections: { key: string; title: string; results: QueryResult[] }[];
  ai: { status: "off" | "used" | "unavailable"; provider: string | null; model: string | null; statements: Statement[]; note: string };
  limitations: string[];
}

export interface Report {
  id: string;
  dataset_id: string;
  dataset_name: string | null;
  title: string;
  status: JobStatus;
  stage: string;
  progress: number;
  error: string;
  can_delete: boolean;
  created_at: string;
  finished_at: string | null;
  content?: ReportContent | null;
}
