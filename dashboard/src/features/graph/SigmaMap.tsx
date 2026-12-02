// WebGL citation map (sigma 4 via @react-sigma/core). Loaded lazily by the
// /graph route so the list fallback never downloads sigma.
//
// Positions come precomputed from graph.json (scripts/layout.mjs), so the map is
// the same on every visit. Every dynamic encoding (color mode, size mode,
// filters, hover/selection highlight) is applied by stable node/edge reducers
// that read a ref; changing them only calls sigma.refresh(). Sigma is rebuilt
// only when the theme changes (label/backdrop colors are part of its options).
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import Graph from "graphology";
import { SigmaContainer, useSigma } from "@react-sigma/core";
import { extremityArrow, layerFill, layerPlain, pathLine, pathLoop, sdfCircle, sdfSquare } from "sigma/rendering";
import type { EdgeDisplayData, NodeDisplayData, SigmaOptions } from "sigma/types";
import type { MapModel, MapPalette } from "./mapModel.ts";

export interface SigmaMapProps {
  model: MapModel;
  pal: MapPalette;
  colors: Map<string, string>;
  sizes: Map<string, number>;
  hidden: Set<string>;
  keyOnly: boolean;
  selected: string | null;
  onSelect: (id: string | null) => void;
  /** change the nonce to fly the camera to a node */
  focus: { id: string; nonce: number } | null;
  /** change to reset the camera */
  resetNonce: number;
  /** reports the node under the pointer (for the hover readout) */
  onHover?: (id: string | null) => void;
}

interface LiveState {
  colors: Map<string, string>;
  sizes: Map<string, number>;
  hidden: Set<string>;
  keyOnly: boolean;
  selected: string | null;
  hovered: string | null;
  neighbors: Map<string, Set<string>>;
  pal: MapPalette;
}

/** Mutable view state read by the reducers (outside React's render data flow on purpose). */
class Live {
  private s: LiveState;
  constructor(init: LiveState) { this.s = init; }
  get state(): LiveState { return this.s; }
  update(patch: Partial<LiveState>): void {
    Object.assign(this.s, patch);
    if (this.s.hovered && this.s.hidden.has(this.s.hovered)) this.s.hovered = null;
  }
}

type NodeAttrs = { x: number; y: number; label: string; kind: "paper" | "work"; size: number; color: string; shape: string };
type EdgeAttrs = { key: boolean; size: number; color: string };

const FONT = 'ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';

/** Mix hex color a toward b by t (0 = a, 1 = b). */
function mix(a: string, b: string, t: number): string {
  const pa = parseHex(a), pb = parseHex(b);
  if (!pa || !pb) return a;
  const c = pa.map((v, i) => Math.round(v + (pb[i] - v) * t));
  return `#${c.map((v) => v.toString(16).padStart(2, "0")).join("")}`;
}
function parseHex(h: string): [number, number, number] | null {
  const m = /^#?([0-9a-f]{6})$/i.exec(h.trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function buildGraph(model: MapModel): Graph<NodeAttrs, EdgeAttrs> {
  const g = new Graph<NodeAttrs, EdgeAttrs>({ type: "directed", multi: false, allowSelfLoops: false });
  for (const n of model.nodes) {
    g.addNode(n.id, { x: n.x, y: n.y, label: n.label, kind: n.kind, size: 4, color: "#888888", shape: n.kind === "work" ? "square" : "circle" });
  }
  for (const e of model.edges) {
    if (!g.hasEdge(e.s, e.t)) g.addDirectedEdge(e.s, e.t, { key: e.key, size: e.key ? 0.9 : 0.6, color: "#cccccc" });
  }
  return g;
}

function makeOptions(live: Live, pal: MapPalette): Partial<SigmaOptions> {
  const edgeBase = mix(pal.line2, pal.surface, 0.15);
  const edgeKey = mix(pal.ink3, pal.surface, 0.35);
  const focusEdge = mix(pal.ink2, pal.surface, 0.25);
  const nodeReducer = (key: string, _data: NodeDisplayData, attrs: Record<string, unknown>): Partial<NodeDisplayData> => {
    const L = live.state;
    if (L.hidden.has(key)) return { visibility: "hidden", label: null };
    const color = L.colors.get(key) ?? L.pal.ink3;
    const size = L.sizes.get(key) ?? 4;
    const out: Partial<NodeDisplayData> = { color, size, shape: attrs.kind === "work" ? "square" : "circle" };
    const focus = L.hovered ?? L.selected;
    if (focus && !L.hidden.has(focus)) {
      if (key === focus) {
        Object.assign(out, { zIndex: 3, depth: "topNodes", labelDepth: "topNodes", labelVisibility: "visible", backdropVisibility: "visible", size: size + 1.5 });
      } else if (L.neighbors.get(focus)?.has(key)) {
        Object.assign(out, { zIndex: 2, depth: "topNodes", labelDepth: "topNodes" });
      } else {
        Object.assign(out, { color: mix(color, L.pal.surface, 0.8), zIndex: 0, labelVisibility: "hidden" });
      }
    }
    if (key === L.selected && key !== focus) Object.assign(out, { labelVisibility: "visible", zIndex: 3, depth: "topNodes", labelDepth: "topNodes" });
    return out;
  };
  const edgeReducer = (key: string, _data: EdgeDisplayData, attrs: Record<string, unknown>, _state: unknown, _gs: unknown, graph: { source(k: string): string; target(k: string): string }): Partial<EdgeDisplayData> => {
    const L = live.state;
    const s = graph.source(key), t = graph.target(key);
    const isKey = attrs.key === true;
    if (L.hidden.has(s) || L.hidden.has(t) || (L.keyOnly && !isKey)) return { visibility: "hidden" };
    const focus = L.hovered ?? L.selected;
    if (focus && !L.hidden.has(focus)) {
      if (s === focus || t === focus) return { color: focusEdge, size: isKey ? 1.2 : 0.8, depth: "topEdges", labelDepth: "topEdges", zIndex: 2 };
      return { color: mix(edgeBase, L.pal.surface, 0.65), size: 0.5 };
    }
    return { color: isKey ? edgeKey : edgeBase, size: isKey ? 0.9 : 0.6 };
  };
  return {
    primitives: {
      nodes: {
        shapes: [sdfCircle(), sdfSquare({ cornerRadius: 0.18 })],
        layers: [layerFill()],
        label: { font: { family: FONT, size: 12, weight: "500" }, color: pal.ink, margin: 4 },
      },
      edges: {
        paths: [pathLine(), pathLoop()],
        extremities: [extremityArrow({ lengthRatio: 3.5, widthRatio: 3 })],
        layers: [layerPlain()],
        defaultHead: "arrow",
      },
    },
    styles: {
      nodes: {
        x: { attribute: "x" },
        y: { attribute: "y" },
        size: { attribute: "size", defaultValue: 4 },
        color: { attribute: "color", defaultValue: pal.ink3 },
        shape: { attribute: "shape", defaultValue: "circle" },
        label: { attribute: "label" },
        labelColor: pal.ink,
        labelSize: 12,
        labelFont: FONT,
        visibility: "visible",
        labelVisibility: { whenState: "isHovered", then: "visible", else: "auto" },
        depth: { whenState: "isHovered", then: "topNodes", else: "nodes" },
        backdropVisibility: { whenState: "isHovered", then: "visible", else: "hidden" },
        backdropColor: pal.surface,
        backdropShadowColor: pal.theme === "dark" ? "rgba(0, 0, 0, 0.7)" : "rgba(16, 24, 40, 0.28)",
        backdropShadowBlur: 10,
        backdropPadding: 5,
        backdropBorderColor: pal.line2,
        backdropBorderWidth: 1,
        backdropCornerRadius: 6,
        cursor: "pointer",
      },
      edges: {
        size: { attribute: "size", defaultValue: 0.6 },
        color: { attribute: "color", defaultValue: edgeBase },
        head: "arrow",
        visibility: "visible",
        depth: "edges",
      },
    },
    settings: {
      labelRenderedSizeThreshold: 10,
      labelDensity: 0.35,
      labelGridCellSize: 140,
      stagePadding: 24,
      zIndex: true,
      minCameraRatio: 0.08,
      maxCameraRatio: 4,
      hideEdgesOnMove: false,
      enableEdgeEvents: false,
      nodePickingPadding: 4,
    } as Partial<SigmaOptions["settings"]> & Record<string, unknown>,
    nodeReducer: nodeReducer as SigmaOptions["nodeReducer"],
    edgeReducer: edgeReducer as unknown as SigmaOptions["edgeReducer"],
  };
}

export default function SigmaMap(props: SigmaMapProps) {
  const { model, pal } = props;
  const graph = useMemo(() => buildGraph(model), [model]);
  // Mutable view state read by the reducers. Held in state (not a ref) so it can be
  // handed to sigma's options once; Controller keeps it in sync after each render.
  const [live] = useState(() => new Live({
    colors: props.colors, sizes: props.sizes, hidden: props.hidden, keyOnly: props.keyOnly, selected: props.selected,
    hovered: null, neighbors: model.neighbors, pal,
  }));
  // `pal` only changes identity with the theme, which is when sigma must be rebuilt
  const options = useMemo(() => makeOptions(live, pal), [live, pal]);
  return (
    <SigmaContainer
      graph={graph}
      options={options}
      className="[&_.sigma-container]:h-full [&_.sigma-container]:w-full"
      style={{ position: "relative", width: "100%", height: "100%", background: "transparent" }}
    >
      <Controller live={live} {...props} />
    </SigmaContainer>
  );
}

function Controller({ live, model, pal, colors, sizes, hidden, keyOnly, selected, onSelect, focus, resetNonce, onHover }: SigmaMapProps & { live: Live }) {
  const sigma = useSigma();
  const onSelectRef = useRef(onSelect);
  const onHoverRef = useRef(onHover);

  // sync view state, then re-run the reducers (cheap at this graph size)
  useLayoutEffect(() => {
    onSelectRef.current = onSelect;
    onHoverRef.current = onHover;
    live.update({ colors, sizes, hidden, keyOnly, selected, neighbors: model.neighbors, pal });
    sigma.refresh();
  });

  // events
  useEffect(() => {
    const enter = ({ node }: { node: string }) => { live.update({ hovered: node }); onHoverRef.current?.(node); sigma.refresh({ skipIndexation: true }); };
    const leave = () => { live.update({ hovered: null }); onHoverRef.current?.(null); sigma.refresh({ skipIndexation: true }); };
    const click = ({ node }: { node: string }) => onSelectRef.current(node);
    const clickStage = () => onSelectRef.current(null);
    sigma.on("enterNode", enter);
    sigma.on("leaveNode", leave);
    sigma.on("clickNode", click);
    sigma.on("clickStage", clickStage);
    return () => {
      sigma.off("enterNode", enter);
      sigma.off("leaveNode", leave);
      sigma.off("clickNode", click);
      sigma.off("clickStage", clickStage);
    };
  }, [sigma, live]);

  // fly to a node (search result, list click, ?node= on load)
  useEffect(() => {
    if (!focus) return;
    const d = sigma.getNodeDisplayData(focus.id);
    if (!d) return;
    const cam = sigma.getCamera();
    void cam.animate({ x: d.x, y: d.y, ratio: Math.min(cam.getState().ratio, 0.45) }, { duration: 450 });
  }, [sigma, focus]);

  useEffect(() => {
    if (resetNonce > 0) void sigma.getCamera().reset({ duration: 400 });
  }, [sigma, resetNonce]);

  return <ZoomButtons />;
}

function ZoomButtons() {
  const sigma = useSigma();
  const zoom = (f: number) => {
    const cam = sigma.getCamera();
    void cam.animate({ ratio: Math.max(0.08, Math.min(4, cam.getState().ratio / f)) }, { duration: 220 });
  };
  const btn = "flex h-8 w-8 items-center justify-center text-ink-2 hover:bg-subtle hover:text-ink";
  return (
    <div className="absolute right-3 top-3 z-10 flex flex-col overflow-hidden rounded-md border border-line-2 bg-surface shadow-sm">
      <button type="button" className={btn} onClick={() => zoom(1.5)} aria-label="Zoom in" title="Zoom in">
        <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v10M3 8h10" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
      </button>
      <button type="button" className={`${btn} border-t border-line`} onClick={() => zoom(1 / 1.5)} aria-label="Zoom out" title="Zoom out">
        <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8h10" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
      </button>
    </div>
  );
}
