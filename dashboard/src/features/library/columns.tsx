// Library table columns: TanStack column defs plus display metadata (width,
// alignment, first sort direction, picker label, default visibility).
import { createColumnHelper, type ColumnDef } from "@tanstack/react-table";
import { PdfChip, ScoreBadge, VariantChip } from "../../components/index.ts";
import { agreement, type KB } from "../../data/index.ts";
import { fmtAuthors, fmtDate } from "../../lib/format.ts";
import { label, METHOD_FAMILY_LABEL, ROLE_LABEL, TIER_LABEL } from "../../lib/labels.ts";
import type { Paper } from "../../types.ts";

export interface ColMeta {
  id: string;
  label: string;
  width: number;
  align?: "left" | "right" | "center";
  /** first direction when the header is clicked */
  firstDesc: boolean;
  sortable: boolean;
  /** can be hidden from the column picker */
  hideable: boolean;
  defaultVisible: boolean;
}

export const COLS: ColMeta[] = [
  { id: "select", label: "Select", width: 36, firstDesc: false, sortable: false, hideable: false, defaultVisible: true },
  { id: "score", label: "Score", width: 64, firstDesc: true, sortable: true, hideable: false, defaultVisible: true },
  { id: "title", label: "Title", width: 340, firstDesc: false, sortable: true, hideable: false, defaultVisible: true },
  { id: "pdf", label: "PDF", width: 72, firstDesc: true, sortable: true, hideable: true, defaultVisible: true },
  { id: "venue", label: "Venue", width: 150, firstDesc: false, sortable: true, hideable: true, defaultVisible: true },
  { id: "date", label: "Published", width: 104, firstDesc: true, sortable: true, hideable: true, defaultVisible: true },
  { id: "year", label: "Year", width: 64, align: "right", firstDesc: true, sortable: true, hideable: true, defaultVisible: false },
  { id: "variants", label: "Variants", width: 150, firstDesc: false, sortable: true, hideable: true, defaultVisible: true },
  { id: "family", label: "Method family", width: 150, firstDesc: false, sortable: true, hideable: true, defaultVisible: true },
  { id: "datasets", label: "Datasets", width: 200, firstDesc: true, sortable: true, hideable: true, defaultVisible: true },
  { id: "frameworks", label: "Frameworks", width: 180, firstDesc: true, sortable: true, hideable: true, defaultVisible: false },
  { id: "glm", label: "glm pre-screen", width: 112, firstDesc: true, sortable: true, hideable: true, defaultVisible: true },
  { id: "citedby", label: "Cited in KB", width: 92, align: "right", firstDesc: true, sortable: true, hideable: true, defaultVisible: true },
  { id: "cites", label: "Cites in KB", width: 92, align: "right", firstDesc: true, sortable: true, hideable: true, defaultVisible: false },
  { id: "foundations", label: "Foundations", width: 100, align: "right", firstDesc: true, sortable: true, hideable: true, defaultVisible: false },
  { id: "summary", label: "Summary", width: 96, firstDesc: true, sortable: true, hideable: true, defaultVisible: false },
  { id: "added", label: "Added", width: 104, firstDesc: true, sortable: true, hideable: true, defaultVisible: false },
  { id: "id", label: "ID", width: 220, firstDesc: false, sortable: true, hideable: true, defaultVisible: false },
];
export const COL_BY_ID = new Map(COLS.map((c) => [c.id, c]));
export const DEFAULT_VISIBILITY: Record<string, boolean> = Object.fromEntries(COLS.map((c) => [c.id, c.defaultVisible]));

const ch = createColumnHelper<Paper>();
const SUMMARY_RANK: Record<string, number> = { fulltext: 2, abstract: 1 };

/** Agreement glyph + text for the glm column. */
export function GlmCell({ p }: { p: Paper }) {
  const a = agreement(p);
  if (!p.llm_judgment) return <span className="text-xs text-ink-3" title="Not pre-screened by glm">—</span>;
  const g = p.llm_judgment.score;
  const tip = a === "agree" ? `glm agrees with the final score (${g})` : a === "disagree" ? `glm scored ${g}; final score ${p.judgment.score}` : "Final score is glm's (no curated judgment yet)";
  return (
    <span className="inline-flex items-center gap-1.5" title={tip}>
      <ScoreBadge score={g} variant="number" size="sm" />
      {a === "agree" ? <span className="text-xs text-ok" aria-label="agrees">✓ agrees</span> : null}
      {a === "disagree" ? <span className="text-xs font-medium text-warn" aria-label="disagrees">≠ {g > p.judgment.score ? "higher" : "lower"}</span> : null}
      {a === "glm-only" ? <span className="text-xs text-ink-3">final</span> : null}
    </span>
  );
}

export function buildColumns(kb: KB): ColumnDef<Paper, any>[] {
  const venueLabel = (p: Paper) => kb.venueByKey.get(p.venue_key)?.label ?? p.venue;
  return [
    ch.display({ id: "select", enableSorting: false, header: () => null, cell: () => null }),
    ch.accessor((p) => p.judgment.score, {
      id: "score", sortingFn: "basic",
      cell: (c) => <ScoreBadge score={c.getValue() as number} variant="number" judge={c.row.original.judgment.judge} />,
    }),
    ch.accessor((p) => p.title, { id: "title", sortingFn: "text", cell: () => null /* rendered by the table (needs links) */ }),
    ch.accessor((p) => (p.pdf_key ? 1 : undefined), {
      id: "pdf", sortingFn: "basic", sortUndefined: "last",
      cell: (c) => (c.row.original.pdf_key ? <PdfChip pdfKey={c.row.original.pdf_key} /> : <span className="text-ink-3" title="No private copy">—</span>),
    }),
    ch.accessor((p) => venueLabel(p), {
      id: "venue", sortingFn: "text",
      cell: (c) => {
        const p = c.row.original;
        const sub = [p.tier !== "main" ? label(TIER_LABEL, p.tier) : null, p.track]
          .filter((x, i, a): x is string => !!x && a.findIndex((y) => y?.toLowerCase() === x.toLowerCase()) === i).join(" · ");
        return (
          <span className="block" title={`${venueLabel(p)}${sub ? ` · ${sub}` : ""}`}>
            <span className="block truncate text-ink">{venueLabel(p)}</span>
            {sub ? <span className="block truncate text-xs text-ink-3">{sub}</span> : null}
          </span>
        );
      },
    }),
    ch.accessor((p) => p.pub_date ?? undefined, {
      id: "date", sortingFn: "text", sortUndefined: "last",
      cell: (c) => <span className="tnum text-ink-2">{fmtDate(c.row.original.pub_date, c.row.original.year ? String(c.row.original.year) : "—")}</span>,
    }),
    ch.accessor((p) => p.year || undefined, { id: "year", sortingFn: "basic", sortUndefined: "last", cell: (c) => <span className="tnum">{c.row.original.year || "—"}</span> }),
    ch.accessor((p) => (p.judgment.variants.length ? Math.min(...p.judgment.variants.map((v) => kb.variantIndex.get(v) ?? 99)) : undefined), {
      id: "variants", sortingFn: "basic", sortUndefined: "last",
      cell: (c) => {
        const vs = c.row.original.judgment.variants;
        if (!vs.length) return <span className="text-ink-3">—</span>;
        return (
          <span className="flex items-center gap-1 overflow-hidden">
            {vs.slice(0, 2).map((v) => <VariantChip key={v} variant={v} display="code" />)}
            {vs.length > 2 ? <span className="text-xs text-ink-3" title={vs.slice(2).map((v) => kb.variantByKey.get(v)?.label ?? v).join(", ")}>+{vs.length - 2}</span> : null}
          </span>
        );
      },
    }),
    ch.accessor((p) => (p.summary?.method_family ? label(METHOD_FAMILY_LABEL, p.summary.method_family) : undefined), {
      id: "family", sortingFn: "text", sortUndefined: "last",
      cell: (c) => {
        const v = c.getValue() as string | undefined;
        return v ? <span className="block truncate" title={v}>{v}</span> : <span className="text-ink-3">—</span>;
      },
    }),
    ch.accessor((p) => p.datasets.length || undefined, {
      id: "datasets", sortingFn: "basic", sortUndefined: "last",
      cell: (c) => {
        const ds = c.row.original.datasets;
        if (!ds.length) return <span className="text-ink-3">—</span>;
        const tip = ds.map((d) => `${d.name} (${label(ROLE_LABEL, d.role).toLowerCase()})`).join("\n");
        return (
          <span className="block truncate" title={tip}>
            {ds.map((d, i) => (
              <span key={`${d.name}-${i}`}>
                {i ? ", " : ""}
                {d.role === "new" ? <span className="font-medium text-ink">{d.name}<span className="text-accent" aria-label=" (new)">*</span></span> : <span>{d.name}</span>}
              </span>
            ))}
          </span>
        );
      },
    }),
    ch.accessor((p) => p.frameworks.length || undefined, {
      id: "frameworks", sortingFn: "basic", sortUndefined: "last",
      cell: (c) => {
        const fs = c.row.original.frameworks;
        return fs.length ? <span className="block truncate" title={fs.join(", ")}>{fs.join(", ")}</span> : <span className="text-ink-3">—</span>;
      },
    }),
    ch.accessor((p) => p.llm_judgment?.score ?? undefined, { id: "glm", sortingFn: "basic", sortUndefined: "last", cell: (c) => <GlmCell p={c.row.original} /> }),
    ch.accessor((p) => p.cited_by.length, { id: "citedby", sortingFn: "basic", cell: (c) => <span className="tnum">{(c.getValue() as number) || <span className="text-ink-3">0</span>}</span> }),
    ch.accessor((p) => p.cites.length, { id: "cites", sortingFn: "basic", cell: (c) => <span className="tnum">{(c.getValue() as number) || <span className="text-ink-3">0</span>}</span> }),
    ch.accessor((p) => p.core_refs.length, { id: "foundations", sortingFn: "basic", cell: (c) => <span className="tnum">{(c.getValue() as number) || <span className="text-ink-3">0</span>}</span> }),
    ch.accessor((p) => (p.summary ? SUMMARY_RANK[p.summary.level] ?? 1 : undefined), {
      id: "summary", sortingFn: "basic", sortUndefined: "last",
      cell: (c) => {
        const s = c.row.original.summary;
        if (!s) return <span className="text-ink-3">None</span>;
        return <span title={`AI summary by ${s.model}`}>{s.level === "fulltext" ? "Full text" : "Abstract"}</span>;
      },
    }),
    ch.accessor((p) => p.added_at || undefined, { id: "added", sortingFn: "text", sortUndefined: "last", cell: (c) => <span className="tnum text-ink-2">{fmtDate(c.row.original.added_at)}</span> }),
    ch.accessor((p) => p.id, { id: "id", sortingFn: "text", cell: (c) => <span className="id block truncate" title={c.row.original.id}>{c.row.original.id}</span> }),
  ];
}

/** Second line under the title. */
export const titleSubline = (p: Paper): string => fmtAuthors(p.authors, 3);
