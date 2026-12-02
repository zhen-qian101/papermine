// /foundations: the older works the knowledge base builds on ("core works": cited
// by at least three relevant papers, or two when a summary flagged them as key).
// URL state: ?work=<works key> highlights and expands a row (?sel=<works key> is
// accepted too and rewritten to ?work=, because ?sel= is reserved for papers);
// ?sort=<col>:<dir>; ?q=<filter>.
import { Fragment, useLayoutEffect, useMemo, useRef } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import {
  EmptyState, ExternalLink, MiniBar, PageHeader, ScoreBadge, StatTile, Table, TableNote, TableScroll, Td, Th, THead, Tr, nextSort, type SortDir,
} from "../components/index.ts";
import { useData, type KB } from "../data/index.ts";
import { cx } from "../lib/cx.ts";
import { arxivUrl, doiUrl, fmtCompact, fmtInt, fmtPct, plural, safeUrl } from "../lib/format.ts";
import { INTENT_LABEL, STANCE_LABEL, label as enumLabel } from "../lib/labels.ts";
import { usePaperSelection, useParam } from "../lib/urlState.ts";
import type { Work } from "../types.ts";
import { citersOf, intentCounts, INTENT_ORDER, workTarget, type Citer } from "../features/graph/citations.ts";
import { SearchField } from "../features/graph/ui.tsx";

type SortKey = "kb" | "year" | "global" | "key" | "title";
const SORTS: SortKey[] = ["kb", "year", "global", "key", "title"];

interface Row { work: Work; citers: Citer[]; intents: Map<string, number>; topIntent: [string, number] | null }

export default function Foundations() {
  const kb = useData();
  const navigate = useNavigate();
  const location = useLocation();
  const [workParam, setWork] = useParam("work");
  const [q, setQ] = useParam("q");
  const [sortRaw, setSort] = useParam("sort");

  // ?sel= is the paper drawer's parameter; a works key there would open an empty drawer.
  useLayoutEffect(() => {
    const sp = new URLSearchParams(location.search);
    const sel = sp.get("sel");
    if (sel && !kb.paperById.has(sel) && kb.workByKey.has(sel)) {
      sp.delete("sel");
      sp.set("work", sel);
      navigate(`${location.pathname}?${sp.toString()}`, { replace: true, preventScrollReset: true });
    }
  }, [location.pathname, location.search, kb, navigate]);

  const rows: Row[] = useMemo(() => kb.works.map((w) => {
    const citers = citersOf(kb, w);
    const intents = intentCounts(citers);
    const known = [...intents.entries()].filter(([k]) => k !== "unknown").sort((a, b) => b[1] - a[1]);
    return { work: w, citers, intents, topIntent: known[0] ?? null };
  }), [kb]);

  const [sortKey, sortDir] = useMemo((): [SortKey, Exclude<SortDir, null>] => {
    const [k, d] = (sortRaw ?? "").split(":");
    return [SORTS.includes(k as SortKey) ? (k as SortKey) : "kb", d === "asc" ? "asc" : "desc"];
  }, [sortRaw]);

  const filtered = useMemo(() => {
    const tokens = (q ?? "").toLowerCase().split(/\s+/).filter(Boolean);
    const list = tokens.length
      ? rows.filter((r) => { const hay = `${r.work.title} ${r.work.venue ?? ""} ${r.work.year ?? ""}`.toLowerCase(); return tokens.every((t) => hay.includes(t)); })
      : rows;
    const val = (r: Row): number | string => {
      switch (sortKey) {
        case "year": return r.work.year ?? -Infinity;
        case "global": return r.work.cited_by_global ?? -Infinity;
        case "key": return r.work.key_mentions;
        case "title": return r.work.title.toLowerCase();
        default: return r.work.kb_in_degree;
      }
    };
    const dir = sortDir === "asc" ? 1 : -1;
    return [...list].sort((a, b) => {
      const va = val(a), vb = val(b);
      const c = va < vb ? -1 : va > vb ? 1 : 0;
      return c * dir || b.work.kb_in_degree - a.work.kb_in_degree || a.work.key.localeCompare(b.work.key);
    });
  }, [rows, q, sortKey, sortDir]);

  const totals = useMemo(() => {
    const citing = new Set<string>();
    const intents = new Map<string, number>();
    for (const r of rows) {
      for (const c of r.citers) citing.add(c.paper.id);
      for (const [k, v] of r.intents) intents.set(k, (intents.get(k) ?? 0) + v);
    }
    const years = rows.map((r) => r.work.year).filter((y): y is number => typeof y === "number").sort((a, b) => a - b);
    const median = years.length ? years[Math.floor(years.length / 2)] : null;
    const known = [...intents.entries()].filter(([k]) => k !== "unknown");
    const knownTotal = known.reduce((a, [, v]) => a + v, 0);
    const top = known.sort((a, b) => b[1] - a[1])[0] ?? null;
    return { citing: citing.size, median, top, knownTotal };
  }, [rows]);

  const maxIn = Math.max(1, ...rows.map((r) => r.work.kb_in_degree));
  const selected = workParam && kb.workByKey.has(workParam) ? workParam : null;
  const sortProps = (k: SortKey, first: "asc" | "desc" = "desc") => ({
    sort: (sortKey === k ? sortDir : null) as SortDir,
    onSort: () => {
      const next = nextSort(sortKey === k ? sortDir : null, first);
      setSort(next === null || (k === "kb" && next === "desc") ? null : `${k}:${next}`);
    },
  });

  return (
    <div className="page">
      <PageHeader
        title="Foundations"
        lede="The older works that papers in the knowledge base cite again and again: datasets, methods and surveys the field is built on. A work counts as a foundation when at least three relevant papers cite it, or two when a summary named it a key reference."
      />

      {rows.length === 0 ? (
        <EmptyState title="No foundations in this snapshot">
          Foundations come from the reference lists of papers scored 2 or 3. Run <code className="font-mono text-xs">pm cite</code> and re-export the data to fill this page.
        </EmptyState>
      ) : (
        <>
          <div className="mb-8 grid grid-cols-2 gap-3 md:grid-cols-4">
            <StatTile value={fmtInt(rows.length)} label="Core works" hint={`cited by ${fmtInt(totals.citing)} KB papers`} />
            <StatTile value={fmtInt(rows[0] ? Math.max(...rows.map((r) => r.work.kb_in_degree)) : 0)} label="Most citations from KB papers" hint={truncateTitle(rows.slice().sort((a, b) => b.work.kb_in_degree - a.work.kb_in_degree)[0]?.work.title)} />
            <StatTile value={totals.median ? String(totals.median) : "—"} label="Median publication year" hint="of the core works" />
            <StatTile value={totals.top ? fmtPct(totals.top[1], totals.knownTotal) : "—"} label={totals.top ? `Cited as "${enumLabel(INTENT_LABEL, totals.top[0]).toLowerCase()}"` : "Citation intent"} hint="share of citations with a known intent" />
          </div>

          <div className="mb-3 flex flex-wrap items-end gap-3">
            <SearchField label="Filter works" value={q ?? ""} onChange={(v) => setQ(v || null)} placeholder="Title, venue or year" pageSearch className="w-full sm:w-[320px]" />
            <p className="pb-1.5 text-xs text-ink-3">Click a row to see which papers cite the work and why.</p>
          </div>

          <TableScroll maxHeight="none">
            <Table className="min-w-[860px]">
              <THead>
                <tr>
                  <Th className="w-8" aria-label="Expand" />
                  <Th {...sortProps("title", "asc")}>Work</Th>
                  <Th align="right" {...sortProps("year")}>Year</Th>
                  <Th {...sortProps("kb")}>Cited by KB papers</Th>
                  <Th align="right" {...sortProps("global")}>Citations overall</Th>
                  <Th align="right" {...sortProps("key")} title="How many paper summaries named this work as a key reference">Key mentions</Th>
                  <Th>Mostly cited as</Th>
                </tr>
              </THead>
              <tbody>
                {filtered.map((r) => (
                  <WorkRow key={r.work.key} kb={kb} row={r} maxIn={maxIn} open={selected === r.work.key}
                    onToggle={() => setWork(selected === r.work.key ? null : r.work.key)} />
                ))}
              </tbody>
            </Table>
            {filtered.length === 0 ? <p className="px-4 py-8 text-center text-sm text-ink-2">No work matches “{q}”.</p> : null}
          </TableScroll>
          <TableNote>
            {filtered.length === rows.length ? `${plural(rows.length, "core work")}.` : `Showing ${fmtInt(filtered.length)} of ${plural(rows.length, "core work")}.`}{" "}
            “Citations overall” is the global count from OpenAlex or Semantic Scholar at export time.
          </TableNote>
        </>
      )}
    </div>
  );
}

function truncateTitle(t: string | undefined): string | undefined {
  if (!t) return undefined;
  return t.length > 48 ? `${t.slice(0, 47).trimEnd()}…` : t;
}

function WorkRow({ kb, row, maxIn, open, onToggle }: { kb: KB; row: Row; maxIn: number; open: boolean; onToggle: () => void }) {
  const { work: w, citers, topIntent } = row;
  const ref = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (open) ref.current?.closest("tr")?.scrollIntoView({ block: "nearest" });
  }, [open]);
  const panelId = `work-${w.key.replace(/[^A-Za-z0-9_-]/g, "_")}`;
  const known = citers.filter((c) => c.edge?.intent).length;
  return (
    <Fragment>
      <Tr interactive selected={open} onClick={onToggle} className="group">
        <Td className="!pr-0">
          <button ref={ref} type="button" aria-expanded={open} aria-controls={panelId} onClick={(e) => { e.stopPropagation(); onToggle(); }}
            className="flex h-6 w-6 items-center justify-center rounded text-ink-3 hover:bg-sunken hover:text-ink" aria-label={open ? "Hide citing papers" : "Show citing papers"}>
            <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" className={cx("transition-transform", open && "rotate-90")}><path d="m3.5 2 3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>
          </button>
        </Td>
        <Td className="min-w-[280px]">
          <span className="font-medium leading-snug text-ink">{w.title}</span>
          <span className="mt-0.5 flex flex-wrap items-center gap-x-2 text-2xs text-ink-3">
            {w.venue ? <span>{w.venue}</span> : null}
            {w.in_kb ? <span className="rounded border border-[color:var(--accent)] px-1 text-accent">also in the KB</span> : null}
          </span>
        </Td>
        <Td align="right" muted wrap={false}>{w.year ?? "—"}</Td>
        <Td wrap={false}><MiniBar value={w.kb_in_degree} max={maxIn} width={96} title={`${plural(w.kb_in_degree, "paper")} in the knowledge base cite this work`} /></Td>
        <Td align="right" muted wrap={false}>{fmtCompact(w.cited_by_global)}</Td>
        <Td align="right" muted wrap={false}>{w.key_mentions ? fmtInt(w.key_mentions) : "—"}</Td>
        <Td muted wrap={false}>
          {topIntent ? <span>{enumLabel(INTENT_LABEL, topIntent[0])} <span className="tnum text-ink-3">{fmtPct(topIntent[1], known)}</span></span> : <span className="text-ink-3">—</span>}
        </Td>
      </Tr>
      {open ? (
        <tr id={panelId}>
          <td colSpan={7} className="border-b border-line bg-subtle px-3 py-3 sm:px-4">
            <WorkDetail kb={kb} row={row} />
          </td>
        </tr>
      ) : null}
    </Fragment>
  );
}

function WorkDetail({ kb, row }: { kb: KB; row: Row }) {
  const { work: w, citers, intents } = row;
  const { hrefFor } = usePaperSelection();
  const target = workTarget(w);
  const links = [
    { label: "Source", href: safeUrl(w.url) },
    { label: "DOI", href: doiUrl(w.doi) },
    { label: "arXiv", href: arxivUrl(w.arxiv) },
  ].filter((l, i, arr) => l.href && arr.findIndex((x) => x.href === l.href) === i);
  return (
    <div className="grid gap-4 lg:grid-cols-[220px_minmax(0,1fr)]">
      <div className="text-xs">
        <p className="font-medium text-ink">How KB papers cite it</p>
        <ul className="mt-1.5 grid gap-1">
          {[...INTENT_ORDER, "unknown"].filter((k) => intents.get(k)).map((k) => (
            <li key={k} className="flex items-center justify-between gap-3 text-ink-2">
              <span>{k === "unknown" ? "Intent not recorded" : enumLabel(INTENT_LABEL, k)}</span>
              <span className="tnum text-ink">{fmtInt(intents.get(k) ?? 0)}</span>
            </li>
          ))}
          {[...intents.keys()].filter((k) => !(INTENT_ORDER as readonly string[]).includes(k) && k !== "unknown").map((k) => (
            <li key={k} className="flex items-center justify-between gap-3 text-ink-2"><span>{enumLabel(INTENT_LABEL, k)}</span><span className="tnum text-ink">{fmtInt(intents.get(k) ?? 0)}</span></li>
          ))}
        </ul>
        <div className="mt-3 flex flex-wrap gap-x-3 gap-y-1">
          {links.map((l) => <ExternalLink key={l.label} href={l.href}>{l.label}</ExternalLink>)}
        </div>
        <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
          <Link className="link" to={`/graph?node=${encodeURIComponent(target)}`}>Show on the citation map</Link>
          {w.in_kb && kb.paperById.has(w.in_kb) ? <Link className="link" to={hrefFor(w.in_kb)} preventScrollReset>Open as a KB paper</Link> : null}
        </div>
      </div>
      <div className="min-w-0">
        <p className="text-xs font-medium text-ink">Cited by {plural(citers.length, "paper")} in the knowledge base</p>
        {citers.length ? (
          <ul className="mt-1.5 divide-y divide-line rounded-md border border-line bg-surface">
            {citers.map(({ paper: p, edge }) => (
              <li key={p.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-3 py-2">
                <ScoreBadge score={p.judgment.score} variant="meter" size="sm" className="mt-1" />
                <div className="min-w-0 flex-1 basis-[240px]">
                  <Link to={hrefFor(p.id)} preventScrollReset className="text-[0.8125rem] leading-snug text-ink hover:text-accent">{p.title}</Link>
                  <p className="text-2xs text-ink-3">{p.venue}</p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                  {edge?.intent ? <span className="chip h-5">{enumLabel(INTENT_LABEL, edge.intent)}</span> : null}
                  {edge?.stance && edge.stance !== "neutral" ? <span className="chip h-5">{enumLabel(STANCE_LABEL, edge.stance)}</span> : null}
                  {edge?.key ? <span className="chip h-5 border-[color:var(--accent)] text-accent" title="A summary named this work as a key reference">Key</span> : null}
                </div>
              </li>
            ))}
          </ul>
        ) : <p className="mt-1.5 text-xs text-ink-3">No citing paper is in the current snapshot.</p>}
      </div>
    </div>
  );
}
