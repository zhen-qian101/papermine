// Datasets atlas building blocks: role bar + legend, table, cards, detail panel, heatmap.
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import {
  DatasetRoleChip, EmptyState, Heatmap, IconChevronRight, IconClose, MiniBar, ScoreBadge, Table, TableScroll, Td, Th, THead, Tr, nextSort, type SortDir,
} from "../../components/index.ts";
import { useData, type KB } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { fmtInt, plural, truncate } from "../../lib/format.ts";
import { humanize, ROLE_DESCRIPTION, ROLE_LABEL, variantCode } from "../../lib/labels.ts";
import { libraryHref, usePaperSelection } from "../../lib/urlState.ts";
import type { DatasetRole } from "../../types.ts";
import { Legend } from "../coverage/ui.tsx";
import { ROLE_COLOR, ROLE_ORDER, ROLE_SHORT, type DatasetRow, type DatasetSortKey } from "./model.ts";

// ---------------------------------------------------------------- role bar
export function RoleLegend({ className }: { className?: string }) {
  return (
    <Legend
      label="Dataset roles"
      className={className}
      items={ROLE_ORDER.map((r) => ({ key: r, color: ROLE_COLOR[r], label: r === "existing" ? "Reused (existing)" : ROLE_LABEL[r], title: ROLE_DESCRIPTION[r] }))}
    />
  );
}

export function roleSummary(byRole: Record<DatasetRole, number>): string {
  return ROLE_ORDER.filter((r) => byRole[r] > 0).map((r) => `${fmtInt(byRole[r])} ${ROLE_SHORT[r]}`).join(" · ");
}

export function RoleBar({ row, max, width = 96 }: { row: DatasetRow; max: number; width?: number }) {
  return (
    <MiniBar
      value={row.total}
      max={max}
      width={width}
      segments={ROLE_ORDER.map((r) => ({ value: row.byRole[r], color: ROLE_COLOR[r], label: ROLE_LABEL[r] }))}
      title={`${row.name}: ${plural(row.total, "paper")} (${roleSummary(row.byRole)})`}
    />
  );
}

function CoreFlag({ core }: { core: boolean }) {
  if (!core) return <span className="text-ink-3" aria-label="Not a core benchmark">–</span>;
  return (
    <span className="inline-flex items-center gap-1 rounded border border-line-2 px-1.5 py-px text-2xs font-semibold uppercase tracking-wide text-ink-2"
      title="Core benchmark for the topic (listed in the topic vocabulary)">
      Core
    </span>
  );
}

const yearText = (y: number | null) => (y ? String(y) : "—");

// ---------------------------------------------------------------- table
const COLS: { key: DatasetSortKey | null; label: string; align?: "left" | "right"; first: "asc" | "desc" }[] = [
  { key: "name", label: "Dataset", first: "asc" },
  { key: "total", label: "Papers by role", first: "desc" },
  { key: "new", label: "Introduced", align: "right", first: "desc" },
  { key: "year", label: "First year", align: "right", first: "asc" },
  { key: "domain", label: "Domain · modality", first: "asc" },
  { key: null, label: "Core", first: "desc" },
];

export function DatasetTable({ rows, sortKey, sortDir, onSort, onDetails, selected }: {
  rows: DatasetRow[]; sortKey: DatasetSortKey; sortDir: "asc" | "desc"; onSort: (key: DatasetSortKey, dir: SortDir) => void;
  onDetails: (name: string) => void; selected: string | null;
}) {
  const max = Math.max(1, ...rows.map((r) => r.total));
  return (
    <TableScroll maxHeight="72vh" aria-label="Datasets table">
      <Table className="min-w-[760px]">
        <THead>
          <tr>
            {COLS.map((c) => (
              <Th key={c.label} align={c.align}
                sort={c.key && c.key === sortKey ? sortDir : null}
                onSort={c.key ? () => onSort(c.key as DatasetSortKey, nextSort(c.key === sortKey ? sortDir : null, c.first)) : undefined}>
                {c.label}
              </Th>
            ))}
            <Th><span className="sr-only">Details</span></Th>
          </tr>
        </THead>
        <tbody>
          {rows.map((r) => (
            <Tr key={r.name} selected={selected === r.name}>
              <Td className="min-w-[200px] max-w-[300px]">
                <Link to={libraryHref({ dataset: [r.name] })} className="font-medium text-ink hover:text-accent hover:underline" title={`Open the Library filtered to ${r.name}`}>
                  {r.name}
                </Link>
                {r.entry.aliases.length ? <p className="mt-0.5 truncate text-2xs text-ink-3" title={`Also written as: ${r.entry.aliases.join(", ")}`}>aka {r.entry.aliases.join(", ")}</p> : null}
              </Td>
              <Td wrap={false}>
                <RoleBar row={r} max={max} />
                <p className="mt-0.5 text-2xs text-ink-3">{roleSummary(r.byRole) || "no uses"}</p>
              </Td>
              <Td align="right">{r.byRole.new ? fmtInt(r.byRole.new) : <span className="text-ink-3">–</span>}</Td>
              <Td align="right" muted>{yearText(r.entry.first_year)}</Td>
              <Td muted className="min-w-[140px]">
                {[r.entry.domain, r.entry.modality].filter(Boolean).map((s) => humanize(s)).join(" · ") || <span className="text-ink-3">—</span>}
              </Td>
              <Td><CoreFlag core={r.entry.core} /></Td>
              <Td align="right" className="w-10 px-1.5">
                <button type="button" className="btn btn-ghost btn-icon" onClick={() => onDetails(r.name)}
                  aria-label={`Show papers using ${r.name}`} title="Show the papers that use it">
                  <IconChevronRight />
                </button>
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
    </TableScroll>
  );
}

// ---------------------------------------------------------------- cards
export function DatasetCards({ rows, onDetails }: { rows: DatasetRow[]; onDetails: (name: string) => void }) {
  const max = Math.max(1, ...rows.map((r) => r.total));
  return (
    <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      {rows.map((r) => {
        const intro = r.papers.find((x) => x.role === "new")?.paper;
        return (
          <li key={r.name} className="card flex min-w-0 flex-col px-4 py-3">
            <div className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <Link to={libraryHref({ dataset: [r.name] })} className="text-[0.9375rem] font-semibold leading-snug text-ink hover:text-accent">
                  {r.name}
                </Link>
                {r.entry.aliases.length ? <p className="truncate text-2xs text-ink-3">aka {r.entry.aliases.join(", ")}</p> : null}
              </div>
              <CoreFlag core={r.entry.core} />
            </div>
            <p className="mt-1.5 text-xs text-ink-2">
              {[r.entry.domain, r.entry.modality].filter(Boolean).map((s) => humanize(s)).join(" · ") || "Domain not recorded"}
              {r.entry.first_year ? <span className="text-ink-3"> · since {r.entry.first_year}</span> : null}
            </p>
            <div className="mt-2.5"><RoleBar row={r} max={max} width={120} /></div>
            <p className="mt-0.5 text-2xs text-ink-3">{roleSummary(r.byRole) || "no uses"}</p>
            {intro ? <p className="mt-2 text-xs text-ink-2">Introduced in <span className="text-ink">{truncate(intro.title, 90)}</span></p> : null}
            <div className="mt-auto flex flex-wrap gap-2 pt-3">
              <Link to={libraryHref({ dataset: [r.name] })} className="btn">Open in Library</Link>
              <button type="button" className="btn btn-ghost" onClick={() => onDetails(r.name)}>Papers</button>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

// ---------------------------------------------------------------- detail panel (?ds=)
export function DatasetDetail({ row, onClose }: { row: DatasetRow; onClose: () => void }) {
  const kb = useData();
  const { hrefFor } = usePaperSelection();
  const missing = row.total - row.papers.length;
  const groups = ROLE_ORDER.map((role) => ({ role, items: row.papers.filter((x) => x.role === role) })).filter((g) => g.items.length);
  return (
    <section aria-label={`Dataset ${row.name}`} className="card mb-6 px-4 py-4 sm:px-5">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <p className="text-2xs font-medium uppercase tracking-wide text-ink-3">Dataset</p>
          <h2 className="text-lg font-semibold leading-snug">{row.name}</h2>
          <p className="mt-0.5 text-xs text-ink-2">
            {[row.entry.domain && humanize(row.entry.domain), row.entry.modality && humanize(row.entry.modality),
              row.entry.first_year ? `first released ${row.entry.first_year}` : null, row.entry.core ? "core benchmark" : null].filter(Boolean).join(" · ") || "No metadata recorded"}
            {row.entry.aliases.length ? <span className="text-ink-3"> · also written {row.entry.aliases.join(", ")}</span> : null}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link to={libraryHref({ dataset: [row.name] })} className="btn btn-primary">Open in Library</Link>
          <button type="button" className="btn btn-ghost btn-icon" onClick={onClose} aria-label="Close dataset details"><IconClose /></button>
        </div>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1">
        <RoleBar row={row} max={row.total} width={180} />
        <span className="text-xs text-ink-2">{roleSummary(row.byRole)}</span>
      </div>
      {groups.length ? (
        <div className="mt-4 grid gap-x-8 gap-y-4 lg:grid-cols-2">
          {groups.map((g) => (
            <div key={g.role} className="min-w-0">
              <h3 className="mb-1.5 flex items-center gap-2 text-xs font-medium text-ink-2">
                <DatasetRoleChip role={g.role} />
                <span className="text-ink-3">{plural(g.items.length, "paper")}</span>
              </h3>
              <ul className="grid grid-cols-1 gap-1">
                {g.items.slice(0, 40).map(({ paper: p }) => (
                  <li key={p.id} className="flex min-w-0 items-baseline gap-2 text-[0.8125rem]">
                    <ScoreBadge score={p.judgment.score} variant="number" size="sm" judge={p.judgment.judge} />
                    <Link to={hrefFor(p.id)} preventScrollReset className="min-w-0 flex-1 truncate text-ink hover:text-accent" title={p.title}>{p.title}</Link>
                    <span className="shrink-0 text-2xs text-ink-3">{kb.venueByKey.get(p.venue_key)?.label ?? p.venue}</span>
                  </li>
                ))}
                {g.items.length > 40 ? <li className="text-xs text-ink-3">and {fmtInt(g.items.length - 40)} more in the Library</li> : null}
              </ul>
            </div>
          ))}
        </div>
      ) : (
        <p className="mt-3 text-[0.8125rem] text-ink-2">None of the papers that use it are in this snapshot.</p>
      )}
      {missing > 0 && groups.length ? <p className="mt-3 text-2xs text-ink-3">{plural(missing, "paper")} listed for this dataset {missing === 1 ? "is" : "are"} not in the snapshot (scored 0 or removed).</p> : null}
    </section>
  );
}

// ---------------------------------------------------------------- dataset x variant heatmap
export function DatasetVariantHeatmap({ rows, limit = 15 }: { rows: DatasetRow[]; limit?: number }) {
  const kb = useData();
  const navigate = useNavigate();
  const [all, setAll] = useState(false);
  const shown = useMemo(() => [...rows].sort((a, b) => b.papers.length - a.papers.length || a.name.localeCompare(b.name)).filter((r) => r.papers.length > 0), [rows]);
  const visible = all ? shown : shown.slice(0, limit);
  const cols = useMemo(() => variantColumns(kb, visible), [kb, visible]);
  const byName = useMemo(() => new Map(visible.map((r) => [r.name, r])), [visible]);
  if (!visible.length || !cols.length) {
    return <EmptyState title="No dataset is linked to a judged paper yet">Once papers that use these datasets are judged, this grid shows which topic variants each dataset serves.</EmptyState>;
  }
  return (
    <div>
      <Heatmap
        label="Papers per dataset and topic variant"
        rows={visible.map((r) => ({ key: r.name, label: r.name, title: `${r.name}: ${plural(r.papers.length, "paper")}` }))}
        cols={cols}
        value={(ds, v) => byName.get(ds)?.variants.get(v) ?? 0}
        cellWidth={42}
        cellHeight={26}
        rowLabelWidth={168}
        cellTitle={(r, c, v) => `${r.label} · ${c.title ?? c.label}: ${plural(v, "paper")}`}
        onCellClick={(ds, v) => navigate(libraryHref({ dataset: [ds], variant: [v] }))}
      />
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-3">
        <span>A paper counts once for each variant it was judged under. Click a cell to list those papers.</span>
        {shown.length > limit ? (
          <button type="button" className="link text-xs" onClick={() => setAll((a) => !a)}>
            {all ? `Show the top ${limit}` : `Show all ${fmtInt(shown.length)} datasets`}
          </button>
        ) : null}
      </div>
      <VariantKey keys={cols.map((c) => c.key)} className="mt-3" />
    </div>
  );
}

function variantColumns(kb: KB, rows: DatasetRow[]) {
  const used = new Set<string>();
  for (const r of rows) for (const [v, n] of r.variants) if (n > 0) used.add(v);
  return [...used]
    .sort((a, b) => (kb.variantIndex.get(a) ?? 99) - (kb.variantIndex.get(b) ?? 99) || a.localeCompare(b))
    .map((v) => ({ key: v, label: variantCode(v), title: kb.variantByKey.get(v)?.label ?? v }));
}

/** Compact "V0 = label" key for grids that use variant codes as column labels. */
export function VariantKey({ keys, className }: { keys: string[]; className?: string }) {
  const kb = useData();
  if (!keys.length) return null;
  return (
    <details className={cx("group", className)}>
      <summary className="cursor-pointer text-xs font-medium text-ink-2 hover:text-ink">Variant codes</summary>
      <dl className="mt-2 grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2 lg:grid-cols-3">
        {keys.map((k) => (
          <div key={k} className="flex min-w-0 gap-2">
            <dt className="tnum w-8 shrink-0 font-medium text-ink">{variantCode(k)}</dt>
            <dd className="min-w-0 truncate text-ink-2" title={kb.variantByKey.get(k)?.definition}>{kb.variantByKey.get(k)?.label ?? k}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}
