// Citation map pieces that do not need sigma: node search, side panel, list
// fallback, WebGL detection and the error boundary around the canvas.
import { Component, useId, useMemo, useRef, useState, type ErrorInfo, type ReactNode } from "react";
import { Link } from "react-router";
import { AIProvenance, ExternalLink, IconSearch, MiniBar, ScoreBadge, VariantChip, VenueChip } from "../../components/index.ts";
import type { KB } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { doiUrl, fmtAuthors, fmtCompact, fmtInt, plural, safeUrl, truncate } from "../../lib/format.ts";
import { INTENT_LABEL, label as enumLabel } from "../../lib/labels.ts";
import { usePaperSelection, workHref } from "../../lib/urlState.ts";
import type { MapModel, MapNode } from "./mapModel.ts";
import { Swatch } from "./ui.tsx";

// ---------------------------------------------------------------- WebGL support
let webgl2: boolean | null = null;
/** True when the browser can create a WebGL 2 context (sigma 4 needs it). */
export function hasWebGL2(): boolean {
  if (webgl2 !== null) return webgl2;
  try {
    const c = document.createElement("canvas");
    const gl = c.getContext("webgl2");
    webgl2 = Boolean(gl);
    (gl as WebGL2RenderingContext | null)?.getExtension("WEBGL_lose_context")?.loseContext();
  } catch {
    webgl2 = false;
  }
  return webgl2;
}

/** Catches a sigma/WebGL failure and shows a message (and a way to the list) instead of a blank page. */
export class MapErrorBoundary extends Component<{ onList: () => void; children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null };
  static getDerivedStateFromError(error: Error) { return { error }; }
  componentDidCatch(error: Error, info: ErrorInfo) { console.warn("papermine: the citation map could not render", error, info.componentStack); }
  render() { return this.state.error ? <MapFailed message={this.state.error.message} onList={this.props.onList} /> : this.props.children; }
}

function MapFailed({ message, onList }: { message: string; onList: () => void }) {
  return (
    <div className="flex h-full items-center justify-center p-6" role="alert">
      <div className="max-w-md text-center">
        <p className="text-sm font-semibold text-ink">The interactive map could not start</p>
        <p className="mt-1 text-[0.8125rem] text-ink-2">
          Drawing the map needs WebGL 2, which this browser or device did not provide{message ? ` (${truncate(message.replace(/^Sigma:\s*/, ""), 160)})` : ""}. The same nodes are available as a list.
        </p>
        <button type="button" className="btn mt-3" onClick={onList}>Show as a list</button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- search (combobox)
function matches(n: MapNode, tokens: string[]): boolean {
  const hay = `${n.title} ${n.id} ${n.year ?? ""} ${n.paper?.venue ?? n.work?.venue ?? ""}`.toLowerCase();
  return tokens.every((t) => hay.includes(t));
}

export function NodeSearch({ nodes, onPick, className }: { nodes: MapNode[]; onPick: (id: string) => void; className?: string }) {
  const id = useId();
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const results = useMemo(() => {
    const tokens = q.toLowerCase().split(/\s+/).filter(Boolean);
    if (!tokens.length) return [];
    return nodes.filter((n) => matches(n, tokens)).sort((a, b) => b.inKb - a.inKb || a.title.localeCompare(b.title)).slice(0, 8);
  }, [q, nodes]);
  const pick = (n: MapNode) => { onPick(n.id); setQ(n.title); setOpen(false); };
  const listId = `${id}-list`;
  const show = open && q.trim().length > 0;
  return (
    <div className={cx("relative flex min-w-0 flex-col gap-1", className)}>
      <label htmlFor={id} className="text-2xs font-medium text-ink-3">Find a node</label>
      <div className="relative">
        <IconSearch size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-3" />
        <input
          ref={inputRef}
          id={id}
          type="search"
          role="combobox"
          aria-expanded={show}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={show && results[active] ? `${listId}-${active}` : undefined}
          value={q}
          placeholder="Title, year or venue"
          data-page-search=""
          autoComplete="off"
          spellCheck={false}
          onChange={(e) => { setQ(e.target.value); setOpen(true); setActive(0); }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 120)}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setActive((a) => Math.min(results.length - 1, a + 1)); }
            else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => Math.max(0, a - 1)); }
            else if (e.key === "Enter" && results[active]) { e.preventDefault(); pick(results[active]); }
            else if (e.key === "Escape" && (open || q)) { e.stopPropagation(); if (open) setOpen(false); else setQ(""); }
          }}
          className="h-[30px] w-full rounded-md border border-line-2 bg-surface pl-8 pr-2 text-[0.8125rem] text-ink placeholder:text-ink-3 sm:w-[280px]"
        />
      </div>
      {show ? (
        <ul id={listId} role="listbox" aria-label="Matching nodes"
          className="pm-pop-in absolute left-0 top-full z-30 mt-1 max-h-[320px] w-[min(420px,calc(100vw-32px))] overflow-y-auto rounded-md border border-line bg-surface p-1 shadow-[var(--shadow-pop)]">
          {results.length ? results.map((n, i) => (
            <li
              key={n.id}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              onMouseDown={(e) => { e.preventDefault(); pick(n); }}
              onMouseEnter={() => setActive(i)}
              className={cx("flex cursor-pointer items-start gap-2 rounded px-2 py-1.5 text-[0.8125rem]", i === active && "bg-accent-soft")}
            >
              <span className="mt-1"><Swatch shape={n.kind === "work" ? "square" : "dot"} color="var(--ink-3)" size={8} /></span>
              <span className="min-w-0 flex-1">
                <span className="line-clamp-2 text-ink">{n.title}</span>
                <span className="block text-2xs text-ink-3">{n.kind === "work" ? "Cited work" : "KB paper"}{n.year ? ` · ${n.year}` : ""} · {plural(n.inKb, "KB citation")}</span>
              </span>
            </li>
          )) : <li className="px-2 py-3 text-center text-xs text-ink-2">No node matches. Hidden nodes (filters) are not searched.</li>}
        </ul>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------- side panel
export function NodePanel({ kb, model, node, onSelect, onClose, colorOf }: {
  kb: KB; model: MapModel; node: MapNode; onSelect: (id: string) => void; onClose: () => void; colorOf: (id: string) => string;
}) {
  const { hrefFor } = usePaperSelection();
  const p = node.paper;
  const w = node.work;
  const citesOnMap = model.edges.filter((e) => e.s === node.id).map((e) => e.t);
  const citedByOnMap = model.edges.filter((e) => e.t === node.id).map((e) => e.s);
  // every KB paper that cites this node (also those below the map's score threshold)
  const citers = useMemo(() => {
    const ids = new Set<string>([...(w?.citing ?? []), ...(p?.cited_by ?? []), ...(kb.edgesTo.get(node.id) ?? []).map((e) => e.s)]);
    return [...ids].map((id) => kb.paperById.get(id)).filter((x): x is NonNullable<typeof x> => Boolean(x))
      .sort((a, b) => b.judgment.score - a.judgment.score || (b.pub_date ?? "").localeCompare(a.pub_date ?? "") || a.id.localeCompare(b.id));
  }, [kb, node.id, p, w]);
  const intentOf = (citer: string) => (kb.edgesFrom.get(citer) ?? []).find((e) => e.t === node.id)?.intent ?? null;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-start gap-2 border-b border-line px-4 py-3">
        <div className="min-w-0 flex-1">
          <p className="flex items-center gap-1.5 text-2xs font-medium text-ink-3">
            <Swatch shape={node.kind === "work" ? "square" : "dot"} color={colorOf(node.id)} size={9} />
            {node.kind === "work" ? "Cited work (foundation)" : "Paper in the knowledge base"}
          </p>
          <h2 className="mt-1 text-[0.9375rem] font-semibold leading-snug">{node.title}</h2>
        </div>
        <button type="button" className="btn btn-ghost btn-icon -mr-2 -mt-1" onClick={onClose} aria-label="Close panel" title="Close (Esc)">
          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="m4 4 8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3 text-[0.8125rem]">
        {p ? (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <ScoreBadge score={p.judgment.score} judge={p.judgment.judge} />
              <VenueChip venueKey={p.venue_key} label={p.venue} tier={p.tier} />
            </div>
            <p className="mt-2 text-xs text-ink-2">{fmtAuthors(p.authors)}</p>
            {p.judgment.variants.length ? (
              <div className="mt-2 flex flex-wrap gap-1.5">{p.judgment.variants.slice(0, 4).map((v) => <VariantChip key={v} variant={v} display="code" />)}</div>
            ) : null}
            {p.summary?.tldr ? (
              <div className="mt-3">
                <p className="leading-relaxed text-ink">{truncate(p.summary.tldr, 360)}</p>
                <AIProvenance className="mt-1.5" model={p.summary.model} date={p.summary.created_at} detail={p.summary.level === "fulltext" ? "full text" : "abstract only"} />
              </div>
            ) : p.abstract ? (
              <p className="mt-3 leading-relaxed text-ink-2"><span className="mr-1 text-2xs font-medium text-ink-3">Abstract</span>{truncate(p.abstract, 320)}</p>
            ) : <p className="mt-3 text-ink-3">No summary or abstract in this snapshot.</p>}
            <div className="mt-3 flex flex-wrap gap-2">
              <Link to={hrefFor(p.id)} preventScrollReset className="btn btn-primary">Open details</Link>
              {w ? <Link to={workHref(w.key)} className="btn">In Foundations</Link> : null}
            </div>
          </>
        ) : w ? (
          <>
            <p className="text-xs text-ink-2">{[w.venue, w.year].filter(Boolean).join(" · ") || "Venue and year unknown"}</p>
            <dl className="mt-3 grid grid-cols-2 gap-2">
              <Fact label="Cited by KB papers" value={fmtInt(w.kb_in_degree)} />
              <Fact label="Citations overall" value={fmtCompact(w.cited_by_global)} />
              <Fact label="Flagged as key" value={fmtInt(w.key_mentions)} />
            </dl>
            <div className="mt-3 flex flex-wrap items-center gap-3">
              <Link to={workHref(w.key)} className="btn">In Foundations</Link>
              {safeUrl(w.url) ? <ExternalLink href={w.url}>Source</ExternalLink> : doiUrl(w.doi) ? <ExternalLink href={doiUrl(w.doi)}>DOI</ExternalLink> : null}
            </div>
          </>
        ) : null}

        {node.kind === "paper" && citesOnMap.length ? (
          <NeighborList title={`Cites on the map (${citesOnMap.length})`} ids={citesOnMap} model={model} onSelect={onSelect} colorOf={colorOf} />
        ) : null}

        {citers.length ? (
          <div className="mt-4">
            <h3 className="text-xs font-semibold text-ink">Cited by {plural(citers.length, "KB paper")}</h3>
            <ul className="mt-1.5 divide-y divide-line">
              {citers.slice(0, 40).map((c) => {
                const onMap = model.byId.has(c.id);
                const intent = intentOf(c.id);
                return (
                  <li key={c.id} className="flex items-start gap-2 py-1.5">
                    <ScoreBadge score={c.judgment.score} variant="meter" size="sm" className="mt-1" />
                    <div className="min-w-0 flex-1">
                      {onMap ? (
                        <button type="button" onClick={() => onSelect(c.id)} className="text-left text-ink hover:text-accent">{truncate(c.title, 110)}</button>
                      ) : <Link to={hrefFor(c.id)} preventScrollReset className="text-ink hover:text-accent">{truncate(c.title, 110)}</Link>}
                      <p className="text-2xs text-ink-3">{c.venue}{intent ? ` · ${enumLabel(INTENT_LABEL, intent)}` : ""}{onMap ? "" : " · not on the map"}</p>
                    </div>
                  </li>
                );
              })}
            </ul>
            {citers.length > 40 ? <p className="mt-1 text-2xs text-ink-3">and {citers.length - 40} more; see Foundations.</p> : null}
          </div>
        ) : citedByOnMap.length === 0 && node.kind === "paper" ? (
          <p className="mt-4 text-xs text-ink-3">No paper in the knowledge base cites this one yet.</p>
        ) : null}
      </div>
    </div>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border border-line px-2.5 py-1.5">
      <dt className="text-2xs text-ink-3">{label}</dt>
      <dd className="tnum text-sm font-semibold text-ink">{value}</dd>
    </div>
  );
}

function NeighborList({ title, ids, model, onSelect, colorOf }: { title: string; ids: string[]; model: MapModel; onSelect: (id: string) => void; colorOf: (id: string) => string }) {
  const nodes = ids.map((id) => model.byId.get(id)).filter((n): n is MapNode => Boolean(n)).sort((a, b) => b.inKb - a.inKb);
  return (
    <div className="mt-4">
      <h3 className="text-xs font-semibold text-ink">{title}</h3>
      <ul className="mt-1.5 grid gap-1">
        {nodes.slice(0, 12).map((n) => (
          <li key={n.id}>
            <button type="button" onClick={() => onSelect(n.id)} className="flex w-full items-start gap-2 rounded px-1 py-0.5 -mx-1 text-left hover:bg-subtle">
              <span className="mt-[5px]"><Swatch shape={n.kind === "work" ? "square" : "dot"} color={colorOf(n.id)} size={8} /></span>
              <span className="min-w-0 flex-1 text-ink">{truncate(n.title, 90)}{n.year ? <span className="text-ink-3"> · {n.year}</span> : null}</span>
            </button>
          </li>
        ))}
      </ul>
      {nodes.length > 12 ? <p className="mt-1 text-2xs text-ink-3">and {nodes.length - 12} more</p> : null}
    </div>
  );
}

// ---------------------------------------------------------------- list fallback
export function NodeList({ nodes, colorOf, maxInKb, onPickPaper, emptyNote }: {
  nodes: MapNode[]; colorOf: (id: string) => string; maxInKb: number; onPickPaper?: (id: string) => void; emptyNote?: ReactNode;
}) {
  const { hrefFor } = usePaperSelection();
  const [limit, setLimit] = useState(40);
  const sorted = useMemo(() => [...nodes].sort((a, b) => b.inKb - a.inKb || (b.score ?? -1) - (a.score ?? -1) || a.title.localeCompare(b.title)), [nodes]);
  if (!sorted.length) return <p className="py-6 text-center text-sm text-ink-2">{emptyNote ?? "No nodes match the current filters."}</p>;
  return (
    <div>
      <ol className="divide-y divide-line rounded-lg border border-line bg-surface">
        {sorted.slice(0, limit).map((n, i) => (
          <li key={n.id} className="flex items-start gap-3 px-3 py-2.5">
            <span className="tnum mt-0.5 w-6 shrink-0 text-right text-2xs text-ink-3">{i + 1}</span>
            <span className="mt-[5px]"><Swatch shape={n.kind === "work" ? "square" : "dot"} color={colorOf(n.id)} size={9} /></span>
            <div className="min-w-0 flex-1">
              {n.kind === "paper" ? (
                <Link to={hrefFor(n.id)} preventScrollReset onClick={() => onPickPaper?.(n.id)} className="text-[0.8125rem] font-medium leading-snug text-ink hover:text-accent">{n.title}</Link>
              ) : (
                <Link to={workHref(n.work?.key ?? n.id)} className="text-[0.8125rem] font-medium leading-snug text-ink hover:text-accent">{n.title}</Link>
              )}
              <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-2xs text-ink-3">
                <span>{n.kind === "work" ? "Cited work" : "KB paper"}</span>
                {n.year ? <span>{n.year}</span> : null}
                {n.kind === "paper" && n.score !== null ? <ScoreBadge score={n.score} variant="number" size="sm" /> : null}
              </p>
            </div>
            <MiniBar value={n.inKb} max={Math.max(1, maxInKb)} width={56} title={`${plural(n.inKb, "citation")} from KB papers`} className="mt-0.5 shrink-0" />
          </li>
        ))}
      </ol>
      {sorted.length > limit ? (
        <div className="mt-2 flex justify-center">
          <button type="button" className="btn" onClick={() => setLimit((l) => l + 60)}>Show more ({sorted.length - limit} left)</button>
        </div>
      ) : null}
    </div>
  );
}
