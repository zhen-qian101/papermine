// Local 1-hop citation graph as a small deterministic SVG: the paper in the centre,
// KB papers on the inner ring (filled by relevance score), foundation works on the
// outer ring (hollow squares). Arrows point from citing to cited. Nodes are links.
import { useId, useState } from "react";
import { useNavigate } from "react-router";
import { scoreVar } from "../../lib/colors.ts";
import { fmtInt } from "../../lib/format.ts";
import { scoreLabel } from "../../lib/labels.ts";
import type { Neighbor } from "./related.ts";

const W = 460, H = 330, CX = W / 2, CY = H / 2, R_PAPER = 84, R_WORK = 128;

interface Placed extends Neighbor { x: number; y: number; angle: number; r: number }

function ring(nodes: Neighbor[], radius: number, offset: number): Placed[] {
  const n = nodes.length;
  return nodes.map((nd, i) => {
    const angle = -Math.PI / 2 + offset + (2 * Math.PI * i) / Math.max(1, n);
    return { ...nd, angle, r: radius, x: CX + radius * Math.cos(angle), y: CY + radius * Math.sin(angle) };
  });
}

function relation(n: Neighbor): string {
  if (n.kind === "work") return `foundation cited by this paper${n.inDegree !== null ? ` and ${fmtInt(n.inDegree)} KB papers` : ""}`;
  return n.dir === "out" ? "cited by this paper" : n.dir === "in" ? "cites this paper" : "cites and is cited by this paper";
}

export function MiniGraph({ centerLabel, centerScore, nodes, hidden, paperHref, workHref }: {
  centerLabel: string;
  centerScore: number;
  nodes: Neighbor[];
  hidden: number;
  paperHref: (id: string) => string;
  workHref: (key: string) => string;
}) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const navigate = useNavigate();
  const [hover, setHover] = useState<string | null>(null);
  const papers = nodes.filter((n) => n.kind === "paper");
  const works = nodes.filter((n) => n.kind === "work");
  const placed = [...ring(papers, R_PAPER, 0), ...ring(works, R_WORK, works.length ? Math.PI / works.length : 0)];
  const showLabels = placed.length <= 16;
  const hovered = placed.find((n) => n.id === hover) ?? null;
  const go = (n: Neighbor) => navigate(n.kind === "paper" ? paperHref(n.id) : workHref(n.id), { preventScrollReset: true });

  if (!nodes.length) {
    return <p className="text-[0.8125rem] text-ink-2">No citation links to other papers or foundations are recorded for this paper yet.</p>;
  }

  const arrowOut = `url(#${uid}-arr)`;
  return (
    <figure className="m-0">
      <div className="overflow-hidden rounded-lg border border-line bg-surface">
        <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="group" aria-label={`Citation neighbourhood: ${papers.length} KB papers and ${works.length} foundations`} className="block max-h-[360px] text-[10px]">
          <defs>
            <marker id={`${uid}-arr`} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M0 0 8 4 0 8z" fill="var(--ink-3)" />
            </marker>
          </defs>
          <circle cx={CX} cy={CY} r={R_PAPER} fill="none" stroke="var(--line)" strokeDasharray="2 4" />
          {works.length ? <circle cx={CX} cy={CY} r={R_WORK} fill="none" stroke="var(--line)" strokeDasharray="2 4" /> : null}
          {placed.map((n) => {
            const nodeR = n.kind === "paper" ? 8 : 6;
            const dx = Math.cos(n.angle), dy = Math.sin(n.angle);
            const x1 = CX + dx * 14, y1 = CY + dy * 14;
            const x2 = n.x - dx * (nodeR + 3), y2 = n.y - dy * (nodeR + 3);
            const hot = hover === n.id;
            const stroke = hot ? "var(--ink)" : n.key ? "var(--ink-2)" : "var(--line-2)";
            return (
              <line key={`e-${n.id}`} x1={x1} y1={y1} x2={x2} y2={y2} stroke={stroke} strokeWidth={n.key || hot ? 1.6 : 1}
                markerEnd={n.dir !== "in" ? arrowOut : undefined} markerStart={n.dir !== "out" ? arrowOut : undefined} />
            );
          })}
          <circle cx={CX} cy={CY} r={11} fill={scoreVar(centerScore)} stroke="var(--ink)" strokeWidth={2} />
          <text x={CX} y={CY + 25} textAnchor="middle" fill="var(--ink)" fontWeight={600} paintOrder="stroke" stroke="var(--surface)" strokeWidth={4} strokeLinejoin="round">{centerLabel}</text>
          {placed.map((n) => {
            const hot = hover === n.id;
            const right = Math.cos(n.angle) > 0.2, left = Math.cos(n.angle) < -0.2;
            const lx = n.x + Math.cos(n.angle) * 12, ly = n.y + Math.sin(n.angle) * 12;
            const name = `${n.title}${n.year ? ` (${n.year})` : ""}: ${relation(n)}${n.score !== null ? `, relevance ${n.score} ${scoreLabel(n.score)}` : ""}`;
            return (
              <g
                key={n.id}
                role="link"
                tabIndex={0}
                aria-label={name}
                className="cursor-pointer outline-none"
                onMouseEnter={() => setHover(n.id)}
                onMouseLeave={() => setHover(null)}
                onFocus={() => setHover(n.id)}
                onBlur={() => setHover(null)}
                onClick={() => go(n)}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(n); } }}
              >
                <title>{name}</title>
                <circle cx={n.x} cy={n.y} r={14} fill="transparent" />
                {n.kind === "paper" ? (
                  <circle cx={n.x} cy={n.y} r={hot ? 9.5 : 8} fill={scoreVar(n.score)} stroke={hot ? "var(--ink)" : "var(--surface)"} strokeWidth={2} />
                ) : (
                  <rect x={n.x - 6} y={n.y - 6} width={12} height={12} rx={2.5} fill="var(--surface)" stroke={hot ? "var(--ink)" : "var(--ink-3)"} strokeWidth={hot ? 2 : 1.4} />
                )}
                {showLabels || hot ? (
                  <text x={lx} y={!right && !left ? (Math.sin(n.angle) < 0 ? ly - 2 : ly + 9) : ly} dy={!right && !left ? undefined : "0.35em"}
                    textAnchor={right ? "start" : left ? "end" : "middle"}
                    fill={hot ? "var(--ink)" : "var(--ink-2)"} fontWeight={hot ? 600 : 400}
                    paintOrder="stroke" stroke="var(--surface)" strokeWidth={3} strokeLinejoin="round">
                    {n.label}
                  </text>
                ) : null}
              </g>
            );
          })}
        </svg>
      </div>
      <figcaption className="mt-2 min-h-[2.5em] text-xs text-ink-2" aria-live="polite">
        {hovered ? (
          <><span className="font-medium text-ink">{hovered.title}</span>{hovered.year ? ` (${hovered.year})` : ""}: {relation(hovered)}.</>
        ) : (
          <>Hover or focus a node to see its title; click to open it. {hidden > 0 ? `${fmtInt(hidden)} more links are listed below but not drawn.` : ""}</>
        )}
      </figcaption>
      <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-2xs text-ink-3" aria-label="Legend">
        <li className="flex items-center gap-1.5"><svg width="12" height="12" aria-hidden="true"><circle cx="6" cy="6" r="5" fill="var(--score-3)" /></svg>KB paper, filled by relevance</li>
        <li className="flex items-center gap-1.5"><svg width="12" height="12" aria-hidden="true"><rect x="1" y="1" width="10" height="10" rx="2" fill="none" stroke="var(--ink-3)" strokeWidth="1.4" /></svg>Foundation work</li>
        <li className="flex items-center gap-1.5"><svg width="22" height="8" aria-hidden="true"><path d="M1 4h15" stroke="var(--ink-3)" /><path d="M14 1l6 3-6 3z" fill="var(--ink-3)" /></svg>Arrow points to the cited work</li>
        <li className="flex items-center gap-1.5"><svg width="18" height="8" aria-hidden="true"><path d="M1 4h16" stroke="var(--ink-2)" strokeWidth="1.8" /></svg>Darker line: key reference</li>
      </ul>
    </figure>
  );
}
