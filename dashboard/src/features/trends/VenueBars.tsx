// Stacked horizontal bars of relevant papers per venue edition, one small multiple per
// year on a shared x scale (Observable Plot). Segments are links into the filtered
// Library (intercepted for client-side navigation) and carry an aria-label that also
// drives the hover/focus tooltip. Colors are literal hex from the active theme.
import * as Plot from "@observablehq/plot";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { usePalette } from "../../lib/colors.ts";
import { fmtInt, plural } from "../../lib/format.ts";
import type { Group, Measure, Segment, StackData, VenueRow } from "./model.ts";

const XLINK = "http://www.w3.org/1999/xlink";

export interface Tip { value: string; label: string; sub?: string }

/** Width of an element, tracked with ResizeObserver. */
export function useElementWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    setWidth(Math.floor(el.getBoundingClientRect().width));
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const w = Math.floor(entries[0]?.contentRect.width ?? 0);
      setWidth((prev) => (Math.abs(prev - w) >= 1 ? w : prev));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

const fmtValue = (v: number, measure: Measure) => (measure === "rate" ? (v === 0 ? "0" : v < 10 ? v.toFixed(1) : String(Math.round(v))) : fmtInt(v));

export function VenueBars({ data, measure, hrefFor }: {
  data: StackData; measure: Measure; hrefFor: (venueKey: string, group: Group) => string;
}) {
  const [ref, width] = useElementWidth<HTMLDivElement>();
  return (
    <div ref={ref} className="grid grid-cols-1 gap-6">
      {width > 0 ? data.years.map((y) => (
        <YearPanel key={y.year} year={y.year} rows={y.rows} segments={y.segments} groups={data.groups} max={data.max} width={width} measure={measure} hrefFor={hrefFor} />
      )) : <div style={{ height: 320 }} />}
    </div>
  );
}

function YearPanel({ year, rows, segments, groups, max, width, measure, hrefFor }: {
  year: number; rows: VenueRow[]; segments: Segment[]; groups: Group[]; max: number; width: number; measure: Measure;
  hrefFor: (venueKey: string, group: Group) => string;
}) {
  // destructure to strings: usePalette() returns a new object each render, the strings are stable
  const { ink2, ink3, line, line2, surface } = usePalette();
  const navigate = useNavigate();
  const host = useRef<HTMLDivElement>(null);
  const [tip, setTip] = useState<(Tip & { x: number; y: number }) | null>(null);
  const groupByKey = useMemo(() => new Map(groups.map((g) => [g.key, g])), [groups]);
  const rowByKey = useMemo(() => new Map(rows.map((r) => [r.venueKey, r])), [rows]);
  const total = rows.reduce((s, r) => s + r.count, 0);

  // aria-label (unique per segment) -> tooltip content
  const tips = useMemo(() => {
    const m = new Map<string, Tip>();
    for (const s of segments) {
      const g = groupByKey.get(s.group);
      const r = rowByKey.get(s.venueKey);
      const label = `${r?.label ?? s.venue} · ${g?.label ?? s.group}`;
      const value = measure === "rate" ? `${fmtValue(s.value, measure)} per 1,000` : plural(s.count, "paper");
      const sub = measure === "rate" ? plural(s.count, "relevant paper") + (r?.papers ? ` of ${fmtInt(r.papers)} in the venue` : "") : `of ${fmtInt(r?.count ?? 0)} in this venue edition`;
      m.set(`${label}: ${value}`, { value, label, sub });
    }
    return m;
  }, [segments, groupByKey, rowByKey, measure]);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const maxLabel = Math.max(4, ...rows.map((r) => r.short.length));
    const marginLeft = Math.min(160, 14 + maxLabel * 6.4);
    const ariaFor = (s: Segment) => {
      const g = groupByKey.get(s.group);
      const r = rowByKey.get(s.venueKey);
      const value = measure === "rate" ? `${fmtValue(s.value, measure)} per 1,000` : plural(s.count, "paper");
      return `${r?.label ?? s.venue} · ${g?.label ?? s.group}: ${value}`;
    };
    const color = (s: Segment) => groupByKey.get(s.group)?.color ?? line2;
    const href = (s: Segment) => { const g = groupByKey.get(s.group); return g ? hrefFor(s.venueKey, g) : null; };
    const barOpts = { x1: "x1", x2: "x2", y: "venue", fill: color, insetLeft: 1, insetRight: 1, ariaLabel: ariaFor, href } as const;
    const chart = Plot.plot({
      width,
      height: rows.length * 24 + 40,
      marginLeft,
      marginRight: 40,
      marginTop: 4,
      marginBottom: 32,
      style: `background: transparent; color: ${ink3}; font-family: var(--font-sans); font-size: 11px; overflow: visible; --plot-background: ${surface};`,
      color: { type: "identity" },
      x: { domain: [0, Math.max(1, max)], nice: true, label: measure === "rate" ? "Relevant papers per 1,000 papers in the venue →" : "Relevant papers →", labelAnchor: "right", labelOffset: 28, tickSize: 0 },
      y: { domain: rows.map((r) => r.short), padding: 0.2, label: null, tickSize: 0 },
      marks: [
        Plot.gridX({ stroke: line, strokeOpacity: 1, strokeWidth: 1 }),
        Plot.barX(segments.filter((s) => !s.last), barOpts),
        Plot.barX(segments.filter((s) => s.last), { ...barOpts, rx2: 4 }),
        Plot.ruleX([0], { stroke: line2 }),
        Plot.axisY({ tickSize: 0, tickPadding: 8, fill: ink2, label: null }),
        Plot.text(rows, { x: "value", y: "short", text: (r: VenueRow) => fmtValue(r.value, measure), dx: 6, textAnchor: "start", fill: ink2, fontVariant: "tabular-nums" }),
      ],
    });
    chart.setAttribute("aria-label", `Relevant papers per venue edition in ${year}`);
    el.replaceChildren(chart);
    return () => { chart.remove(); };
  }, [rows, segments, groupByKey, rowByKey, max, width, measure, ink2, ink3, line, line2, surface, year, hrefFor]);

  const locate = (target: EventTarget | null): string | null => {
    const node = target instanceof Element ? target : null;
    const a = node?.closest("a");
    const labelled = (a?.querySelector("[aria-label]") ?? node?.closest("[aria-label]")) as Element | null;
    const lab = labelled?.getAttribute("aria-label") ?? null;
    return lab && tips.has(lab) ? lab : null;
  };
  const showAt = (lab: string | null, clientX: number, clientY: number) => {
    const box = host.current?.getBoundingClientRect();
    if (!lab || !box) { setTip(null); return; }
    const t = tips.get(lab);
    if (t) setTip({ ...t, x: Math.min(clientX - box.left + 12, box.width - 220), y: clientY - box.top + 14 });
  };

  return (
    <figure className="m-0">
      <figcaption className="mb-1 flex items-baseline gap-2">
        <span className="text-[0.9375rem] font-semibold text-ink">{year}</span>
        <span className="text-xs text-ink-3">{plural(total, "relevant paper")} across {plural(rows.length, "venue edition")}</span>
      </figcaption>
      <div
        className="relative"
        onPointerMove={(e) => showAt(locate(e.target), e.clientX, e.clientY)}
        onPointerLeave={() => setTip(null)}
        onFocus={(e) => {
          const lab = locate(e.target);
          const r = (e.target as Element).getBoundingClientRect?.();
          if (lab && r) showAt(lab, r.left + r.width / 2, r.top + r.height / 2); else setTip(null);
        }}
        onBlur={() => setTip(null)}
        onClick={(e) => {
          const a = (e.target as Element).closest?.("a");
          const h = a?.getAttribute("href") ?? a?.getAttributeNS(XLINK, "href");
          if (!h || !h.startsWith("/") || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          navigate(h);
        }}
      >
        <div ref={host} />
        {tip ? (
          <div role="status" className="pointer-events-none absolute z-10 w-max max-w-[260px] rounded-md border border-line bg-surface px-2.5 py-1.5 text-xs shadow-[var(--shadow-pop)]"
            style={{ left: Math.max(0, tip.x), top: tip.y }}>
            <div className="tnum text-[0.8125rem] font-semibold text-ink">{tip.value}</div>
            <div className="text-ink-2">{tip.label}</div>
            {tip.sub ? <div className="text-ink-3">{tip.sub}</div> : null}
            <div className="mt-0.5 text-2xs text-ink-3">Click to open in the Library</div>
          </div>
        ) : null}
      </div>
    </figure>
  );
}
