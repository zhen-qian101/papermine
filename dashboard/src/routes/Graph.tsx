// /graph: citation map. Papers scored 2-3 plus their core cited works, at the
// precomputed ForceAtlas2 positions from graph.json (scripts/layout.mjs).
// URL state: ?color=variant|community|year|score &size=citations|pagerank
//            &works=0 &key=1 &min=2|3 &node=<id> &view=list   (+ ?sel= opens the drawer)
import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { EmptyState, PageHeader } from "../components/index.ts";
import { useData, useGraph } from "../data/index.ts";
import { fmtInt, plural } from "../lib/format.ts";
import { useResolvedTheme } from "../lib/colors.ts";
import { useParam } from "../lib/urlState.ts";
import { buildMapModel, legendFor, mapPalette, nodeColor, nodeSize, type ColorMode, type MapNode, type SizeMode } from "../features/graph/mapModel.ts";
import { hasWebGL2, MapErrorBoundary, NodeList, NodePanel, NodeSearch } from "../features/graph/MapParts.tsx";
import { CheckField, ControlBar, Legend, Segmented, SelectField, Swatch, useMediaQuery, type LegendItem } from "../features/graph/ui.tsx";
import { IconWarning } from "../components/index.ts";

const SigmaMap = lazy(() => import("../features/graph/SigmaMap.tsx"));

const COLOR_MODES: { value: ColorMode; label: string; title: string }[] = [
  { value: "variant", label: "Variant", title: "Color papers by their main topic variant" },
  { value: "community", label: "Cluster", title: "Color by citation community (Louvain, computed at build time)" },
  { value: "year", label: "Year", title: "Color by publication year (darker = more recent in light mode)" },
  { value: "score", label: "Score", title: "Color papers by relevance score" },
];

export default function GraphPage() {
  const kb = useData();
  const { graph, error, loading } = useGraph();
  const theme = useResolvedTheme();
  const pal = useMemo(() => mapPalette(theme), [theme]);

  const [colorRaw, setColor] = useParam("color");
  const [sizeRaw, setSize] = useParam("size");
  const [worksRaw, setWorks] = useParam("works");
  const [keyRaw, setKey] = useParam("key");
  const [minRaw, setMin] = useParam("min");
  const [nodeParam, setNode] = useParam("node");
  const [viewRaw, setView] = useParam("view");
  const colorMode: ColorMode = COLOR_MODES.some((m) => m.value === colorRaw) ? (colorRaw as ColorMode) : "variant";
  const sizeMode: SizeMode = sizeRaw === "pagerank" ? "pagerank" : "citations";
  const showWorks = worksRaw !== "0";
  const keyOnly = keyRaw === "1";
  const minScore = minRaw === "3" ? 3 : minRaw === "2" ? 2 : 0;

  const wide = useMediaQuery("(min-width: 768px)");
  const webgl = useMemo(() => (typeof document === "undefined" ? false : hasWebGL2()), []);
  const listView = !wide || viewRaw === "list" || !webgl;

  const model = useMemo(() => (graph ? buildMapModel(kb, graph) : null), [kb, graph]);
  const colors = useMemo(() => new Map((model?.nodes ?? []).map((n) => [n.id, nodeColor(n, colorMode, kb, model!, pal)])), [model, colorMode, kb, pal]);
  const sizes = useMemo(() => new Map((model?.nodes ?? []).map((n) => [n.id, nodeSize(n, sizeMode, model!)])), [model, sizeMode]);
  const hidden = useMemo(() => new Set((model?.nodes ?? []).filter((n) => (n.kind === "work" ? !showWorks : (n.score ?? 0) < minScore)).map((n) => n.id)), [model, showWorks, minScore]);
  const visible = useMemo(() => (model?.nodes ?? []).filter((n) => !hidden.has(n.id)), [model, hidden]);
  const visibleEdges = useMemo(() => (model?.edges ?? []).filter((e) => !hidden.has(e.s) && !hidden.has(e.t) && (!keyOnly || e.key)), [model, hidden, keyOnly]);
  const legend = useMemo(() => (model ? legendFor(colorMode, kb, model, pal, visible) : []), [model, colorMode, kb, pal, visible]);

  const selected = nodeParam && model?.byId.has(nodeParam) ? nodeParam : null;
  const selectedNode = selected ? model!.byId.get(selected)! : null;
  const [focus, setFocus] = useState<{ id: string; nonce: number } | null>(() => (nodeParam ? { id: nodeParam, nonce: 1 } : null));
  const [resetNonce, setResetNonce] = useState(0);
  const [hovered, setHovered] = useState<string | null>(null);
  const hoveredNode = hovered ? model?.byId.get(hovered) ?? null : null;

  const select = useCallback((id: string | null) => setNode(id), [setNode]);
  const pickAndFly = useCallback((id: string) => { setNode(id); setFocus({ id, nonce: Date.now() }); }, [setNode]);
  const colorOf = useCallback((id: string) => colors.get(id) ?? pal.ink3, [colors, pal]);

  // Esc closes the side panel (the drawer handles its own Esc first)
  useEffect(() => {
    if (!selected) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || document.querySelector("[aria-modal=true]")) return;
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA")) return;
      setNode(null);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [selected, setNode]);

  const header = (
    <PageHeader
      title="Citation map"
      lede="Papers scored 2 or 3 and the older works they cite most, placed so that papers citing the same things sit close together. Arrows point from the citing paper to the cited one."
    />
  );

  if (loading) return <div className="page">{header}<MapSkeleton /></div>;
  if (error || !graph || !model) {
    return (
      <div className="page">
        {header}
        <EmptyState title="The citation map could not be loaded">
          {error?.message ?? "graph.json is missing."} The map is built from graph.json, which <code className="font-mono text-xs">npm run build</code> creates from papers.json, works.json and edges.json.
        </EmptyState>
      </div>
    );
  }
  if (!model.nodes.length) {
    return (
      <div className="page">
        {header}
        <EmptyState title="No citation map yet">
          The map shows papers with a relevance score of 2 or 3 and the works they cite. This snapshot has no such papers with resolved citations. Run <code className="font-mono text-xs">pm cite</code> and re-export to fill it.
        </EmptyState>
      </div>
    );
  }

  const shownPapers = visible.filter((n) => n.kind === "paper").length;
  const shownWorks = visible.length - shownPapers;
  const shownKey = visibleEdges.filter((e) => e.key).length;

  return (
    <div className="page">
      {header}

      <ControlBar label="Map options">
        <NodeSearch nodes={visible} onPick={pickAndFly} className="w-full sm:w-auto" />
        <Segmented label="Color by" value={colorMode} options={COLOR_MODES} onChange={(v) => setColor(v === "variant" ? null : v)} />
        {!listView ? (
          <SelectField label="Size by" value={sizeMode} onChange={(v) => setSize(v === "citations" ? null : v)}
            options={[{ value: "citations", label: "Citations from KB papers" }, { value: "pagerank", label: "PageRank in the map" }]} />
        ) : null}
        <SelectField label="Papers shown" value={String(minScore)} onChange={(v) => setMin(v === "0" ? null : v)}
          options={[{ value: "0", label: "All on the map" }, { value: "2", label: "Score 2 and 3" }, { value: "3", label: "Score 3 only" }]} />
        <div className="flex flex-wrap items-center gap-x-4">
          <CheckField label="Cited works" checked={showWorks} onChange={(v) => setWorks(v ? null : "0")} hint="Show the older works (foundations) that KB papers cite" />
          {!listView ? <CheckField label="Key citations only" checked={keyOnly} onChange={(v) => setKey(v ? "1" : null)} hint="Only links a summary flagged as a key reference" /> : null}
        </div>
        <div className="flex items-center gap-2 sm:ml-auto">
          {wide && webgl ? (
            <Segmented label="View" hideLabel value={listView ? "list" : "map"} onChange={(v) => setView(v === "list" ? "list" : null)}
              options={[{ value: "map", label: "Map" }, { value: "list", label: "List" }]} />
          ) : null}
          {!listView ? <button type="button" className="btn" onClick={() => { setResetNonce((n) => n + 1); setNode(null); }}>Reset view</button> : null}
        </div>
      </ControlBar>

      <p className="mb-3 text-xs text-ink-3" aria-live="polite">
        {plural(shownPapers, "paper")} · {plural(shownWorks, "cited work")} · {plural(visibleEdges.length, "citation link")}{shownKey ? ` (${fmtInt(shownKey)} key)` : ""}
        {minScore || !showWorks || keyOnly ? " with the current filters" : ""}
      </p>

      {!webgl && wide ? (
        <Notice>This browser cannot draw the interactive map (WebGL 2 is unavailable or turned off), so the nodes are listed instead, ordered by how often KB papers cite them.</Notice>
      ) : null}
      {!wide ? <p className="mb-3 text-xs text-ink-2">On a small screen the map is shown as a list, ordered by how often papers in the knowledge base cite each node. Open the page on a wider screen for the interactive map.</p> : null}

      {listView ? (
        <>
          <Legend items={legend} className="mb-3" label="Color legend" />
          <NodeList nodes={visible} colorOf={colorOf} maxInKb={model.maxInKb} />
        </>
      ) : (
        <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
          <div className="grid min-w-0 gap-3">
          <div className="relative h-[clamp(460px,68vh,780px)] overflow-hidden rounded-lg border border-line bg-surface">
            <MapErrorBoundary onList={() => setView("list")}>
              <Suspense fallback={<MapSkeleton inline />}>
                <SigmaMap
                  model={model}
                  pal={pal}
                  colors={colors}
                  sizes={sizes}
                  hidden={hidden}
                  keyOnly={keyOnly}
                  selected={selected}
                  onSelect={select}
                  focus={focus}
                  resetNonce={resetNonce}
                  onHover={setHovered}
                />
              </Suspense>
            </MapErrorBoundary>
            {hoveredNode ? <HoverCard node={hoveredNode} /> : null}
          </div>
          <MapLegend items={legend} colorLabel={COLOR_MODES.find((m) => m.value === colorMode)?.label ?? ""} sizeMode={sizeMode} />
          </div>
          <aside aria-label="Selected node" className="min-h-[200px] overflow-hidden rounded-lg border border-line bg-surface lg:sticky lg:top-[calc(var(--topbar-h)+12px)] lg:h-[clamp(460px,68vh,780px)]">
            {selectedNode ? (
              <NodePanel kb={kb} model={model} node={selectedNode} onSelect={pickAndFly} onClose={() => setNode(null)} colorOf={colorOf} />
            ) : (
              <MapIntro nodes={visible} onPick={pickAndFly} colorOf={colorOf} />
            )}
          </aside>
        </div>
      )}
    </div>
  );
}

function MapLegend({ items, colorLabel, sizeMode }: { items: LegendItem[]; colorLabel: string; sizeMode: SizeMode }) {
  return (
    <div className="flex flex-wrap items-start gap-x-8 gap-y-2 rounded-lg border border-line px-4 py-3">
      <div className="min-w-0 flex-1">
        <p className="mb-1.5 text-2xs font-medium text-ink-3">Color: {colorLabel}</p>
        <Legend items={items} className="!gap-x-4 !gap-y-1" label="Color legend" />
      </div>
      <div className="text-2xs text-ink-3">
        <p className="mb-1.5 font-medium">Shape and size</p>
        <p className="flex flex-wrap items-center gap-3 text-xs text-ink-2">
          <span className="inline-flex items-center gap-1.5"><Swatch shape="dot" color="var(--ink-3)" size={9} /> KB paper</span>
          <span className="inline-flex items-center gap-1.5"><Swatch shape="square" color="var(--ink-3)" size={9} /> Cited work</span>
        </p>
        <p className="mt-1 text-xs text-ink-2">Size: {sizeMode === "citations" ? "citations from KB papers" : "PageRank in the map"}</p>
      </div>
    </div>
  );
}

function HoverCard({ node }: { node: MapNode }) {
  return (
    <div className="pointer-events-none absolute left-3 top-3 z-10 max-w-[min(380px,calc(100%-72px))] rounded-md border border-line bg-surface px-3 py-2 shadow-[var(--shadow-pop)]" role="status">
      <p className="tnum text-sm font-semibold text-ink">{plural(node.inKb, "citation")} from KB papers</p>
      <p className="mt-0.5 line-clamp-2 text-xs text-ink-2">{node.title}</p>
      <p className="mt-0.5 text-2xs text-ink-3">
        {node.kind === "work" ? "Cited work" : `KB paper · score ${node.score ?? "–"}`}{node.year ? ` · ${node.year}` : ""}
        {node.paper ? ` · ${node.paper.venue}` : node.work?.venue ? ` · ${node.work.venue}` : ""}
      </p>
    </div>
  );
}

function MapIntro({ nodes, onPick, colorOf }: { nodes: MapNode[]; onPick: (id: string) => void; colorOf: (id: string) => string }) {
  const top = [...nodes].sort((a, b) => b.inKb - a.inKb || a.title.localeCompare(b.title)).slice(0, 8);
  return (
    <div className="flex h-full flex-col overflow-y-auto px-4 py-3 text-[0.8125rem]">
      <h2 className="text-sm font-semibold">Reading the map</h2>
      <ul className="mt-1.5 grid list-disc gap-1 pl-4 text-xs leading-relaxed text-ink-2 marker:text-ink-3">
        <li>Circles are papers in the knowledge base; squares are older works they cite.</li>
        <li>Bigger nodes are cited by more KB papers.</li>
        <li>Hover a node to light up its citations; click it for details here.</li>
        <li>Scroll to zoom, drag to pan.</li>
      </ul>
      <h3 className="mt-4 text-xs font-semibold text-ink">Most cited inside the knowledge base</h3>
      <ol className="mt-1.5 grid gap-1">
        {top.map((n) => (
          <li key={n.id}>
            <button type="button" onClick={() => onPick(n.id)} className="flex w-full items-start gap-2 rounded px-1 py-0.5 -mx-1 text-left hover:bg-subtle">
              <span className="mt-[5px]"><Swatch shape={n.kind === "work" ? "square" : "dot"} color={colorOf(n.id)} size={8} /></span>
              <span className="min-w-0 flex-1 text-ink">{n.title}</span>
              <span className="tnum mt-px text-2xs text-ink-3">{n.inKb}</span>
            </button>
          </li>
        ))}
      </ol>
    </div>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return (
    <div className="mb-3 flex items-start gap-2 rounded-md border border-warn-line bg-warn-soft px-3 py-2 text-[0.8125rem] text-ink" role="note">
      <IconWarning className="mt-0.5 shrink-0 text-warn" />
      <p>{children}</p>
    </div>
  );
}

function MapSkeleton({ inline = false }: { inline?: boolean }) {
  return (
    <div className={inline ? "flex h-full items-center justify-center" : "flex h-[clamp(460px,68vh,780px)] items-center justify-center rounded-lg border border-line bg-surface"} role="status">
      <p className="text-sm text-ink-3">Loading the citation map…</p>
    </div>
  );
}
