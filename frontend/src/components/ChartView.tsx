import { useMemo } from "react";
import { Bar, BarChart, CartesianGrid, Cell, Line, LineChart, Pie, PieChart, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis } from "recharts";
import { chartTitle } from "@/lib/charts";
import type { CategoryPoint, ChartData, ScatterPoint } from "@/lib/types";
import { compactNumber, formatNumber } from "@/lib/utils";

/** Series colours in a fixed order. The API never returns more than 8 series. */
export const seriesColor = (i: number) => `var(--chart-${(i % 8) + 1})`;

const AXIS = { fontSize: 12, fill: "var(--muted-foreground)" };
const short = (value: unknown, max = 22) => {
  const text = String(value);
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
};

interface TooltipEntry {
  name?: string | number;
  value?: unknown;
  color?: string;
  dataKey?: unknown;
  payload?: Record<string, unknown>;
}

function ChartTooltip({ active, payload, title, rows }: { active?: boolean; payload?: readonly TooltipEntry[]; title: (p: TooltipEntry) => string; rows: (p: readonly TooltipEntry[]) => { label: string; value: string; color?: string }[] }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="max-w-72 rounded-md border border-border bg-card px-3 py-2 text-xs shadow-lg">
      <p className="mb-1 break-words font-medium">{title(payload[0])}</p>
      {rows(payload).map((r) => (
        <p key={r.label} className="flex items-center gap-2">
          {r.color && <span className="size-2 shrink-0 rounded-full" style={{ backgroundColor: r.color }} aria-hidden />}
          <span className="min-w-0 flex-1 truncate text-muted-foreground">{r.label}</span>
          <span className="tabular-nums">{r.value}</span>
        </p>
      ))}
    </div>
  );
}

export function Legend({ names }: { names: string[] }) {
  if (names.length < 2) return null;
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 pb-2 text-xs" aria-label="Legend">
      {names.map((name, i) => (
        <li key={name} className="flex items-center gap-1.5">
          <span className="size-2.5 rounded-[3px]" style={{ backgroundColor: seriesColor(i) }} aria-hidden />
          <span className="max-w-48 truncate" title={name}>
            {name}
          </span>
        </li>
      ))}
    </ul>
  );
}

const valueOrMissing = (v: unknown) => (typeof v === "number" ? formatNumber(v) : "no data");

/** Parts may only be stacked when their sum means something: counts and sums without negative values. */
export function canStack(chart: ChartData): boolean {
  const additive = /^(Number of rows|Sum of )/.test(chart.y_label);
  return chart.series.length > 1 && additive && (chart.data as CategoryPoint[]).every((d) => d.v.every((v) => v === null || v >= 0));
}

function Bars({ chart }: { chart: ChartData }) {
  const data = chart.data as CategoryPoint[];
  const stacked = canStack(chart);
  const n = chart.series.length;
  const row = stacked || n === 1 ? 32 : Math.max(32, n * 12 + 10);
  const longest = Math.max(...data.map((d) => short(d.x).length), 4);
  return (
    <ResponsiveContainer width="100%" height={data.length * row + 34}>
      <BarChart data={data} layout="vertical" margin={{ left: 0, right: 48, top: 0, bottom: 0 }} barCategoryGap={stacked || n === 1 ? 8 : 5} barGap={2}>
        <CartesianGrid horizontal={false} stroke="var(--chart-grid)" />
        <XAxis type="number" tick={AXIS} tickFormatter={compactNumber} axisLine={false} tickLine={false} />
        <YAxis type="category" dataKey="x" tick={{ ...AXIS, fill: "var(--foreground)" }} tickFormatter={(v) => short(v)} width={Math.min(170, longest * 7 + 14)} axisLine={false} tickLine={false} interval={0} />
        <Tooltip
          cursor={{ fill: "var(--muted)", opacity: 0.6 }}
          isAnimationActive={false}
          content={<ChartTooltip title={(p) => String(p.payload?.x)} rows={(items) => items.map((p, i) => ({ label: chart.series[i], value: valueOrMissing(p.value), color: n > 1 ? p.color : undefined }))} />}
        />
        {chart.series.map((name, i) => (
          <Bar
            key={name}
            dataKey={(d: CategoryPoint) => d.v[i]}
            name={name}
            fill={seriesColor(i)}
            stackId={stacked ? "all" : undefined}
            radius={stacked ? 0 : [0, 4, 4, 0]}
            stroke={stacked ? "var(--card)" : undefined}
            strokeWidth={stacked ? 1 : 0}
            maxBarSize={22}
            isAnimationActive={false}
            label={n === 1 && data.length <= 25 ? { position: "right", fontSize: 12, fill: "var(--muted-foreground)", formatter: (v: unknown) => (typeof v === "number" ? compactNumber(v) : "") } : false}
          />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

function Lines({ chart }: { chart: ChartData }) {
  const data = chart.data as CategoryPoint[];
  return (
    <ResponsiveContainer width="100%" height={320}>
      <LineChart data={data} margin={{ left: 0, right: 16, top: 8, bottom: 0 }}>
        <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
        <XAxis dataKey="x" tick={AXIS} tickFormatter={(v) => short(v, 14)} axisLine={false} tickLine={false} minTickGap={28} />
        <YAxis tick={AXIS} tickFormatter={compactNumber} axisLine={false} tickLine={false} width={52} />
        <Tooltip
          cursor={{ stroke: "var(--input)" }}
          isAnimationActive={false}
          content={<ChartTooltip title={(p) => String(p.payload?.x)} rows={(items) => items.map((p) => ({ label: String(p.name), value: valueOrMissing(p.value), color: p.color }))} />}
        />
        {chart.series.map((name, i) => (
          <Line
            key={name}
            type="linear"
            dataKey={(d: CategoryPoint) => d.v[i]}
            name={name}
            stroke={seriesColor(i)}
            strokeWidth={2}
            dot={data.length <= 40 ? { r: 2.5, fill: seriesColor(i), strokeWidth: 0 } : false}
            activeDot={{ r: 5, stroke: "var(--card)", strokeWidth: 2 }}
            connectNulls={false}
            isAnimationActive={false}
          />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}

function Histogram({ chart }: { chart: ChartData }) {
  return (
    <ResponsiveContainer width="100%" height={300}>
      <BarChart data={chart.data as CategoryPoint[]} margin={{ left: 0, right: 8, top: 8, bottom: 0 }} barCategoryGap={1}>
        <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
        <XAxis dataKey="x" tick={AXIS} tickFormatter={(v) => short(v, 18)} axisLine={false} tickLine={false} minTickGap={24} />
        <YAxis tick={AXIS} tickFormatter={compactNumber} axisLine={false} tickLine={false} width={52} />
        <Tooltip
          cursor={{ fill: "var(--muted)", opacity: 0.6 }}
          isAnimationActive={false}
          content={<ChartTooltip title={(p) => String(p.payload?.x)} rows={(items) => items.map((p) => ({ label: chart.y_label, value: valueOrMissing(p.value) }))} />}
        />
        <Bar dataKey={(d: CategoryPoint) => d.v[0]} name={chart.y_label} fill={seriesColor(0)} radius={[3, 3, 0, 0]} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer>
  );
}

function Donut({ chart }: { chart: ChartData }) {
  const data = (chart.data as CategoryPoint[]).map((d) => ({ name: String(d.x), value: d.v[0] ?? 0, share: d.share ?? 0 }));
  return (
    <div className="flex flex-col items-center gap-6 sm:flex-row">
      <div className="h-64 w-64 shrink-0">
        <ResponsiveContainer width="100%" height="100%">
          <PieChart>
            <Pie data={data} dataKey="value" nameKey="name" innerRadius="55%" outerRadius="95%" stroke="var(--card)" strokeWidth={2} startAngle={90} endAngle={-270} isAnimationActive={false}>
              {data.map((d, i) => (
                <Cell key={d.name} fill={seriesColor(i)} />
              ))}
            </Pie>
            <Tooltip
              isAnimationActive={false}
              content={<ChartTooltip title={(p) => String(p.name)} rows={(items) => [{ label: chart.y_label, value: valueOrMissing(items[0].value) }, { label: "Share", value: `${formatNumber(Number(items[0].payload?.share))}%` }]} />}
            />
          </PieChart>
        </ResponsiveContainer>
      </div>
      <ul className="w-full max-w-sm space-y-1.5 text-sm">
        {data.map((d, i) => (
          <li key={d.name} className="flex items-center gap-2">
            <span className="size-2.5 shrink-0 rounded-[3px]" style={{ backgroundColor: seriesColor(i) }} aria-hidden />
            <span className="min-w-0 flex-1 truncate" title={d.name}>
              {d.name}
            </span>
            <span className="tabular-nums text-muted-foreground">{compactNumber(d.value)}</span>
            <span className="w-14 text-right tabular-nums">{d.share.toFixed(1)}%</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Dots({ chart }: { chart: ChartData }) {
  const points = chart.data as ScatterPoint[];
  const groups = useMemo(() => chart.series.map((_, s) => points.filter((p) => p.s === s)), [chart.series, points]);
  return (
    <ResponsiveContainer width="100%" height={360}>
      <ScatterChart margin={{ left: 0, right: 16, top: 8, bottom: 16 }}>
        <CartesianGrid stroke="var(--chart-grid)" />
        <XAxis type="number" dataKey="x" name={chart.x_label} tick={AXIS} tickFormatter={compactNumber} axisLine={false} tickLine={false} domain={["auto", "auto"]} label={{ value: short(chart.x_label, 40), position: "insideBottom", offset: -10, fontSize: 12, fill: "var(--muted-foreground)" }} />
        <YAxis type="number" dataKey="y" name={chart.y_label} tick={AXIS} tickFormatter={compactNumber} axisLine={false} tickLine={false} width={52} domain={["auto", "auto"]} />
        <Tooltip
          isAnimationActive={false}
          cursor={{ stroke: "var(--input)", strokeDasharray: "3 3" }}
          content={
            <ChartTooltip
              title={(p) => (chart.series.length > 1 ? chart.series[Number(p.payload?.s)] : "Record")}
              rows={(items) => [
                { label: chart.x_label, value: valueOrMissing(items[0].payload?.x) },
                { label: chart.y_label, value: valueOrMissing(items[0].payload?.y) },
              ]}
            />
          }
        />
        {groups.map((data, i) => (
          <Scatter key={chart.series[i]} name={chart.series[i]} data={data} fill={seriesColor(i)} fillOpacity={0.55} isAnimationActive={false} />
        ))}
      </ScatterChart>
    </ResponsiveContainer>
  );
}

/** Draws computed chart data. All aggregation happens on the server; nothing is dropped or re-scaled here. */
export default function ChartView({ chart }: { chart: ChartData }) {
  return (
    <div role="img" aria-label={`${chartTitle(chart)}. The same data is available as a table.`}>
      {chart.type !== "pie" && <Legend names={chart.series} />}
      {chart.type === "bar" && <Bars chart={chart} />}
      {(chart.type === "line" || chart.type === "time_series") && <Lines chart={chart} />}
      {chart.type === "histogram" && <Histogram chart={chart} />}
      {chart.type === "pie" && <Donut chart={chart} />}
      {chart.type === "scatter" && <Dots chart={chart} />}
    </div>
  );
}
