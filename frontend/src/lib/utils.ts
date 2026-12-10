import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";
import type { ColumnKind } from "./types";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "—";
  const seconds = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  const steps: [number, Intl.RelativeTimeFormatUnit][] = [
    [60, "second"],
    [3600, "minute"],
    [86400, "hour"],
    [604800, "day"],
    [2629800, "week"],
    [31557600, "month"],
  ];
  let unit: Intl.RelativeTimeFormatUnit = "year";
  let divisor = 31557600;
  let previous = 1;
  for (const [limit, name] of steps) {
    if (Math.abs(seconds) < limit) {
      unit = name;
      divisor = previous;
      break;
    }
    previous = limit;
  }
  return rtf.format(-Math.round(seconds / divisor), unit);
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function pluralize(n: number, word: string, plural = `${word}s`): string {
  return `${new Intl.NumberFormat().format(n)} ${n === 1 ? word : plural}`;
}

export function humanize(key: string): string {
  return key.replace(/[_.]/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export const isNumeric = (kind: ColumnKind | undefined) => kind === "integer" || kind === "decimal";
export const isTemporal = (kind: ColumnKind | undefined) => kind === "date" || kind === "datetime";

const SHORT = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const COMPACT = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

/** A computed figure, rounded to two decimals. Very small values switch to scientific notation. */
export function formatNumber(value: number): string {
  if (value !== 0 && Math.abs(value) < 0.005) return value.toExponential(2);
  return SHORT.format(value);
}

export const compactNumber = (value: number) => (Math.abs(value) < 1000 ? SHORT.format(value) : COMPACT.format(value));

/** A value from the dataset, exactly as stored: no rounding, and no separators that would turn the year 2025
 *  into "2,025". Missing values become an empty string; tables mark them separately. */
export function cellText(value: unknown): string {
  if (value === null || value === undefined) return "";
  return String(value);
}
