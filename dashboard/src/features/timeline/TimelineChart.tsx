// Observable Plot timeline rendered into a ref. Re-renders when the data, the
// view options, the theme or the container width change. Plot draws every data
// string as SVG text (no HTML), so titles from the data stay inert.
import * as Plot from "@observablehq/plot";
import { useEffect, useRef } from "react";
import { CHROME, type ResolvedTheme } from "../../lib/colors.ts";
import { SCORE_LABEL } from "../../lib/labels.ts";
import { truncate } from "../../lib/format.ts";
import { useElementWidth } from "../graph/ui.tsx";
import type { TLink, TPoint, YMode } from "./model.ts";

export interface LaneTick { index: number; label: string; short: string }

export interface TimelineChartProps {
  points: TPoint[];
  links: TLink[];
  lanes: LaneTick[];
  mode: YMode;
  swim: boolean;
  showLinks: boolean;
  maxInKb: number;
  theme: ResolvedTheme;
  colorOf: (lane: string) => string;
  /** lane (variant) to emphasise; others fade */
  focusLane: string | null;
  selected: string | null;
  onSelect: (id: string) => void;
  /** accessible name of the figure */
  label: string;
}

const fmtMonth = new Intl.DateTimeFormat("en", { month: "short", year: "numeric", timeZone: "UTC" });

function mix(a: string, b: string, t: number): string {
  const pa = [1, 3, 5].map((i) => parseInt(a.slice(i, i + 2), 16));
  const pb = [1, 3, 5].map((i) => parseInt(b.slice(i, i + 2), 16));
  return `#${pa.map((v, i) => Math.round(v + (pb[i] - v) * t).toString(16).padStart(2, "0")).join("")}`;
}

/** Month-start ticks every 1/3/6/12 months, at most ~maxTicks of them, over the points' date range. */
function monthTicks(points: TPoint[], maxTicks: number): Date[] {
  let lo = Infinity, hi = -Infinity;
  for (const p of points) { const t = p.date.getTime(); if (t < lo) lo = t; if (t > hi) hi = t; }
  if (!Number.isFinite(lo)) return [];
  const a = new Date(lo), b = new Date(hi);
  const span = (b.getUTCFullYear() - a.getUTCFullYear()) * 12 + b.getUTCMonth() - a.getUTCMonth() + 1;
  const step = [1, 3, 6, 12, 24, 60].find((s) => span / s <= maxTicks) ?? 120;
  const out: Date[] = [];
  for (let y = a.getUTCFullYear(), m = 0; ; m += step) {
    const d = new Date(Date.UTC(y, m, 1));
    if (d.getTime() > hi) break;
    if (d.getTime() >= Date.UTC(a.getUTCFullYear(), a.getUTCMonth(), 1)) out.push(d);
  }
  return out;
}

function tipText(d: TPoint): string {
  const lines = [
    truncate(d.paper.title, 90),
    `${d.paper.venue} · ${fmtMonth.format(d.date)}${d.estimated ? " (venue date)" : ""}`,
    `Score ${d.score} ${SCORE_LABEL[d.score as 1 | 2 | 3] ?? ""} · cited by ${d.inKb} KB ${d.inKb === 1 ? "paper" : "papers"}`,
    "Click to open",
  ];
  return lines.join("\n");
}

export default function TimelineChart(props: TimelineChartProps) {
  const { points, links, lanes, mode, swim, showLinks, maxInKb, theme, colorOf, focusLane, selected, onSelect, label } = props;
  const wrapRef = useRef<HTMLDivElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const width = useElementWidth(wrapRef);

  useEffect(() => {
    const host = hostRef.current;
    if (!host || width < 40 || points.length === 0) return;
    const c = CHROME[theme];
    const narrow = width < 640;
    const faded = (col: string) => mix(col, c.surface, theme === "dark" ? 0.78 : 0.82);
    const isFocus = (d: TPoint) => focusLane === null || d.lane === focusLane;
    const fillOf = (d: TPoint) => {
      const col = isFocus(d) ? colorOf(d.lane) : faded(colorOf(d.lane));
      return d.estimated ? c.surface : col;
    };
    const strokeOf = (d: TPoint) => (d.estimated ? (isFocus(d) ? colorOf(d.lane) : faded(colorOf(d.lane))) : c.surface);

    const sel = selected ? points.find((p) => p.id === selected) ?? null : null;
    const selLinks = sel ? links.filter((l) => l.s === sel || l.t === sel) : [];
    const baseLinks = showLinks ? links.filter((l) => !sel || (l.s !== sel && l.t !== sel)) : [];
    const linkStroke = mix(c.ink3, c.surface, theme === "dark" ? 0.35 : 0.25);
    const linkOpacity = focusLane !== null ? 0.1 : sel ? 0.16 : 0.26;

    const laneLabel = new Map(lanes.map((l) => [l.index, narrow ? l.short : l.label]));
    const marginLeft = swim ? (narrow ? 44 : 196) : narrow ? 40 : 96;
    const height = swim ? Math.max(300, lanes.length * (narrow ? 30 : 34) + 56) : narrow ? 380 : 440;

    const y: Plot.ScaleOptions = swim
      ? { domain: [lanes.length - 0.5, -0.5], ticks: lanes.map((l) => l.index), tickFormat: (i: number) => laneLabel.get(i) ?? "", label: null, tickSize: 0 }
      : mode === "score"
        ? { domain: [0.6, 3.4], ticks: [1, 2, 3], tickFormat: (s: number) => (narrow ? String(s) : `${s} ${SCORE_LABEL[s as 1 | 2 | 3]}`), label: null, tickSize: 0 }
        : { domain: [-0.6, Math.max(3, maxInKb) + 0.6], nice: false, label: "Cited by KB papers", tickSize: 0, labelAnchor: "top", labelArrow: "none" };

    const marks: Plot.Markish[] = [];
    if (swim) marks.push(Plot.ruleY(lanes.slice(1).map((l) => l.index - 0.5), { stroke: c.line, strokeWidth: 1 }));
    else if (mode === "score") marks.push(Plot.ruleY([1.5, 2.5], { stroke: c.line, strokeWidth: 1 }));
    else marks.push(Plot.gridY({ stroke: c.line, strokeOpacity: 1, strokeWidth: 1 }));
    marks.push(Plot.gridX({ stroke: c.line, strokeOpacity: 1, strokeWidth: 1 }));

    const arrowOpts = (stroke: string, opacity: number, sw: number): Plot.ArrowOptions => ({
      x1: (l: TLink) => l.s.date, y1: (l: TLink) => l.s.y, x2: (l: TLink) => l.t.date, y2: (l: TLink) => l.t.y,
      bend: true, stroke, strokeOpacity: opacity, strokeWidth: sw, headLength: 5, insetStart: 5.5, insetEnd: 6.5,
    });
    if (focusLane !== null) {
      // links touching the highlighted variant stay readable, the rest fade
      const near = (l: TLink) => l.s.lane === focusLane || l.t.lane === focusLane;
      const rest = baseLinks.filter((l) => !near(l)), mine = baseLinks.filter(near);
      if (rest.length) marks.push(Plot.arrow(rest, arrowOpts(linkStroke, linkOpacity, 1)));
      if (mine.length) marks.push(Plot.arrow(mine, arrowOpts(linkStroke, 0.55, 1)));
    } else if (baseLinks.length) marks.push(Plot.arrow(baseLinks, arrowOpts(linkStroke, linkOpacity, 1)));
    if (selLinks.length) marks.push(Plot.arrow(selLinks, arrowOpts(c.ink2, 0.9, 1.25)));

    marks.push(Plot.dot(points, {
      x: "date", y: "y", r: 4.5,
      fill: fillOf, stroke: strokeOf, strokeWidth: (d: TPoint) => (d.estimated ? 1.6 : 1),
      sort: (d: TPoint) => (isFocus(d) ? 1 : 0),
    }));
    if (sel) marks.push(Plot.dot([sel], { x: "date", y: "y", r: 8.5, fill: "none", stroke: c.ink, strokeWidth: 2 }));
    marks.push(Plot.dot(points, Plot.pointer({ x: "date", y: "y", r: 7.5, fill: "none", stroke: c.ink, strokeWidth: 1.5, maxRadius: 24 })));
    marks.push(Plot.tip(points, Plot.pointer({
      x: "date", y: "y", title: tipText, maxRadius: 24,
      fill: c.surface, stroke: c.line2, textPadding: 8, lineHeight: 1.3, fontSize: 11,
    })));

    const plot = Plot.plot({
      width, height, marginLeft, marginRight: 16, marginTop: mode === "citations" && !swim ? 24 : 12, marginBottom: 28,
      style: `--plot-background: ${c.surface}; background: transparent; color: ${c.ink3}; font-family: inherit; font-size: 11px; overflow: visible;`,
      ariaLabel: label,
      color: { type: "identity" },
      x: { type: "utc", label: null, tickSize: 0, inset: 14, ticks: monthTicks(points, narrow ? 4 : Math.max(4, Math.floor((width - marginLeft) / 110))), tickFormat: (d: Date) => fmtMonth.format(d) },
      y,
      marks,
    }) as (SVGSVGElement | HTMLElement) & { value?: TPoint | null };

    const onClick = () => { const v = plot.value; if (v) onSelect(v.id); };
    const onInput = () => { plot.style.cursor = plot.value ? "pointer" : "default"; };
    plot.addEventListener("click", onClick);
    plot.addEventListener("input", onInput);
    host.replaceChildren(plot);
    return () => {
      plot.removeEventListener("click", onClick);
      plot.removeEventListener("input", onInput);
      plot.remove();
    };
  }, [points, links, lanes, mode, swim, showLinks, maxInKb, theme, colorOf, focusLane, selected, onSelect, label, width]);

  return (
    <div ref={wrapRef} className="w-full min-w-0">
      <div ref={hostRef} role="figure" aria-label={label} className="[&_svg]:block [&_svg]:max-w-full" />
    </div>
  );
}
