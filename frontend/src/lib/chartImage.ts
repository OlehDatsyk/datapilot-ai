/** Saves a drawn chart as SVG or PNG, entirely in the browser. */

import { accounting } from "./charts";
import type { ChartData } from "./types";

const NS = "http://www.w3.org/2000/svg";
const COPIED = ["fill", "fill-opacity", "stroke", "stroke-width", "stroke-dasharray", "stroke-opacity", "opacity", "font-size", "font-weight", "text-anchor"];

/** The picture must look the same outside the page, so theme variables are replaced by their actual colours. */
function inlineStyles(from: Element, to: Element) {
  const style = getComputedStyle(from);
  for (const name of COPIED) {
    const value = style.getPropertyValue(name);
    if (value) to.setAttribute(name, value);
  }
  to.removeAttribute("class");
  to.removeAttribute("style");
  Array.from(from.children).forEach((child, i) => {
    if (to.children[i]) inlineStyles(child, to.children[i]);
  });
}

function text(x: number, y: number, content: string, size: number, fill: string, weight = "400") {
  const el = document.createElementNS(NS, "text");
  for (const [k, v] of Object.entries({ x, y, "font-size": size, "font-weight": weight, fill })) el.setAttribute(k, String(v));
  el.textContent = content;
  return el;
}

export function buildSvg(container: HTMLElement, chart: ChartData, title: string): { svg: string; width: number; height: number } {
  const source = container.querySelector("svg.recharts-surface");
  if (!source) throw new Error("There is no chart to save.");
  const box = source.getBoundingClientRect();
  const theme = getComputedStyle(document.documentElement);
  const color = (name: string) => theme.getPropertyValue(name).trim();
  const pad = 20;
  const names = chart.type === "pie" ? (chart.data as { x: unknown; share?: number }[]).map((d) => `${d.x} (${(d.share ?? 0).toFixed(1)}%)`) : chart.series;
  const legend = names.length > 1 ? names : [];
  const width = Math.max(Math.round(box.width), 420) + pad * 2;
  const top = 44 + legend.length * 18;
  const notes = accounting(chart);
  const height = Math.round(box.height) + top + 14 + notes.length * 16 + pad;

  const root = document.createElementNS(NS, "svg");
  root.setAttribute("xmlns", NS);
  root.setAttribute("width", String(width));
  root.setAttribute("height", String(height));
  root.setAttribute("viewBox", `0 0 ${width} ${height}`);
  root.setAttribute("font-family", "Segoe UI, Roboto, Helvetica, Arial, sans-serif");
  const background = document.createElementNS(NS, "rect");
  background.setAttribute("width", "100%");
  background.setAttribute("height", "100%");
  background.setAttribute("fill", color("--card"));
  root.append(background, text(pad, 28, title, 15, color("--foreground"), "600"));
  legend.forEach((name, i) => {
    const dot = document.createElementNS(NS, "rect");
    for (const [k, v] of Object.entries({ x: pad, y: 40 + i * 18, width: 10, height: 10, rx: 3, fill: color(`--chart-${(i % 8) + 1}`) })) dot.setAttribute(k, String(v));
    root.append(dot, text(pad + 16, 49 + i * 18, name, 12, color("--foreground")));
  });
  const copy = source.cloneNode(true) as SVGElement;
  inlineStyles(source, copy);
  for (const [k, v] of Object.entries({ x: pad, y: top, width: box.width, height: box.height })) copy.setAttribute(k, String(v));
  root.append(copy);
  // An exported picture must also say which rows it leaves out.
  notes.forEach((note, i) => root.append(text(pad, top + box.height + 22 + i * 16, note, 11, color("--muted-foreground"))));
  return { svg: new XMLSerializer().serializeToString(root), width, height };
}

export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename.replace(/[\\/:*?"<>|]+/g, "_");
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export async function saveChart(container: HTMLElement, chart: ChartData, title: string, format: "svg" | "png") {
  const { svg, width, height } = buildSvg(container, chart, title);
  const blob = new Blob([svg], { type: "image/svg+xml;charset=utf-8" });
  if (format === "svg") return saveBlob(blob, `${title}.svg`);
  const url = URL.createObjectURL(blob);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = width * 2;
    canvas.height = height * 2;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("This browser cannot create images.");
    context.scale(2, 2);
    context.drawImage(image, 0, 0);
    const png = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
    if (!png) throw new Error("This browser could not create the image.");
    saveBlob(png, `${title}.png`);
  } finally {
    URL.revokeObjectURL(url);
  }
}
