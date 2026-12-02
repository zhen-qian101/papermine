// /coverage: how complete the knowledge base is. The pipeline funnel (meta.funnel),
// coverage per venue edition (meta.venues) and a screening audit over every
// candidate in screening.json, including the ones scored 0, with the judge's rationale.
//   ?scale=linear  &vsort=<col>:<dir>
//   audit: ?venue=<venue key> &prov=<min 0-3> &glm=any|none|0-3 &final=any|none|0-3 &dis=1 &q= &asort=<col>:<dir>
import { useMemo } from "react";
import { EmptyState, IconDownload, PageHeader, Section, StatTile, type SortDir } from "../components/index.ts";
import { useData } from "../data/index.ts";
import { downloadFile } from "../lib/export.ts";
import { fmtDateTime, fmtInt, fmtPct, plural } from "../lib/format.ts";
import { libraryHref, useParam } from "../lib/urlState.ts";
import {
  agreementMatrix, agreementStats, AUDIT_SORT_KEYS, auditCSV, filterAudit, parseScoreFilter, sortAudit, type AuditSortKey, type ScoreFilter,
} from "../features/coverage/audit.ts";
import { AgreementMatrix, AuditTable } from "../features/coverage/AuditTable.tsx";
import { Funnel, funnelStages, type FunnelScale } from "../features/coverage/Funnel.tsx";
import { CheckField, ControlBar, SearchField, Segmented, SelectField, isOn, useSetParams } from "../features/coverage/ui.tsx";
import { VenueTable, type VenueSortKey } from "../features/coverage/VenueTable.tsx";

const VENUE_SORT_KEYS: VenueSortKey[] = ["label", "year", "papers", "abstract", "candidates", "relevant", "tangential", "yield"];
const SCORE_OPTIONS: { value: ScoreFilter; label: string }[] = [
  { value: "any", label: "Any" }, { value: "3", label: "3 · Core" }, { value: "2", label: "2 · Variant" }, { value: "1", label: "1 · Tangential" },
  { value: "0", label: "0 · Not relevant" }, { value: "none", label: "None" },
];

function parseSort<K extends string>(raw: string | null, keys: readonly K[], fallback: K): { key: K; dir: "asc" | "desc" } {
  const [k, d] = (raw ?? "").split(":");
  const key = (keys as readonly string[]).includes(k) ? (k as K) : fallback;
  return { key, dir: d === "asc" ? "asc" : d === "desc" ? "desc" : key === "label" || key === "title" || key === "venue" ? "asc" : "desc" };
}

export default function Coverage() {
  const kb = useData();
  const m = kb.meta;
  const [scaleRaw, setScale] = useParam("scale");
  const [vsortRaw, setVsort] = useParam("vsort");
  const [venue, setVenue] = useParam("venue");
  const [provRaw, setProv] = useParam("prov");
  const [glmRaw, setGlm] = useParam("glm");
  const [finalRaw, setFinal] = useParam("final");
  const [disRaw, setDis] = useParam("dis");
  const [q, setQ] = useParam("q");
  const [asortRaw, setAsort] = useParam("asort");
  const setParams = useSetParams();

  const scale: FunnelScale = scaleRaw === "linear" ? "linear" : "log";
  const stages = funnelStages(m);
  const vsort = parseSort(vsortRaw, VENUE_SORT_KEYS, "year");
  const asort = parseSort(asortRaw, AUDIT_SORT_KEYS, "final");
  const { key: asortKey, dir: asortDir } = asort;
  const prov = Math.max(0, Math.min(3, Number(provRaw) || 0));
  const glm = parseScoreFilter(glmRaw);
  const final = parseScoreFilter(finalRaw);
  const dis = isOn(disRaw);
  const venueLabel = useMemo(() => (key: string) => kb.venueByKey.get(key)?.label ?? key, [kb]);

  const filtered = useMemo(
    () => filterAudit(kb.screening, { venue: venue ?? "", prov, glm, final, dis, q: q ?? "" }, venueLabel),
    [kb.screening, venue, prov, glm, final, dis, q, venueLabel],
  );
  const sorted = useMemo(() => sortAudit(filtered, asortKey, asortDir, venueLabel), [filtered, asortKey, asortDir, venueLabel]);
  // the matrix ignores its own two filters (glm, final) so it always shows the full picture
  const matrixRows = useMemo(
    () => filterAudit(kb.screening, { venue: venue ?? "", prov, glm: "any", final: "any", dis: false, q: q ?? "" }, venueLabel),
    [kb.screening, venue, prov, q, venueLabel],
  );
  const cells = useMemo(() => agreementMatrix(matrixRows), [matrixRows]);
  const stats = useMemo(() => agreementStats(matrixRows), [matrixRows]);
  const venuesInAudit = useMemo(() => {
    const counts = new Map<string, number>();
    for (const r of kb.screening) counts.set(r.venue_key, (counts.get(r.venue_key) ?? 0) + 1);
    return [...counts].map(([key, n]) => ({ key, n, label: venueLabel(key) })).sort((a, b) => a.label.localeCompare(b.label));
  }, [kb.screening, venueLabel]);
  const anyFilter = Boolean(venue || prov || glm !== "any" || final !== "any" || dis || q);
  const resetKey = [venue, prov, glm, final, dis, q, asortKey, asortDir].join("|");

  const onVenueSort = (k: VenueSortKey, d: SortDir) => setVsort(d ? `${k}:${d}` : null);
  const onAuditSort = (k: AuditSortKey) => {
    const cur = asort.key === k ? asort.dir : null;
    const first = k === "title" || k === "venue" ? "asc" : "desc";
    const next = cur === null ? first : cur === first ? (first === "asc" ? "desc" : "asc") : null;
    setAsort(next ? `${k}:${next}` : null);
  };
  const CLEARED = { venue: null, prov: null, glm: null, final: null, dis: null, q: null };
  const clearAudit = () => setParams(CLEARED);
  const auditVenue = (key: string) => {
    setParams({ ...CLEARED, venue: key });
    requestAnimationFrame(() => document.getElementById("audit")?.scrollIntoView({ block: "start", behavior: "smooth" }));
  };
  const selectCell = (g: string, f: string) => {
    if (glm === g && final === f) setParams({ glm: null, final: null });
    else setParams({ glm: g, final: f, dis: null });
  };

  const relevant = m.counts.score3 + m.counts.score2;
  const withAbstract = m.venues.reduce((s, v) => s + v.with_abstract, 0);
  const papersTotal = m.venues.reduce((s, v) => s + v.papers, 0);

  return (
    <div className="page">
      <PageHeader
        title="Coverage"
        lede={`How complete this knowledge base is: what was searched, what each pipeline stage kept, and the full audit trail of every candidate (flagged by glm or matched by the keyword search), including the ones judged not relevant. Snapshot of ${fmtDateTime(m.generated_at)}.`}
      />

      <div className="mb-8 grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile label="Papers searched" value={fmtInt(m.counts.corpus)} hint={plural(m.counts.venues || m.venues.length, "venue edition")} />
        <StatTile label="With an abstract" value={fmtPct(withAbstract, papersTotal)} hint={`${fmtInt(withAbstract)} of ${fmtInt(papersTotal)}`} />
        <StatTile label="Candidates" value={fmtInt(m.counts.candidates)} hint={`${fmtPct(m.counts.candidates, m.counts.corpus, 2)} of the corpus`} to="#audit" />
        <StatTile label="Relevant (2–3)" value={fmtInt(relevant)} hint={m.counts.candidates ? `${fmtPct(relevant, m.counts.candidates)} of candidates` : undefined} to={libraryHref({ score: [3, 2] })} />
      </div>

      <Section id="funnel" title="Pipeline funnel" description="Papers left after each stage, with the change from the stage before."
        actions={<Segmented label="Bar scale" hideLabel value={scale} onChange={(v) => setScale(v === "log" ? null : v)} options={[{ value: "log", label: "Log" }, { value: "linear", label: "Linear" }]} />}>
        {stages.some((s) => s.count > 0) ? <Funnel stages={stages} scale={scale} /> : <EmptyState title="No funnel counts in this snapshot">Run the pipeline (pm ingest, pm screen) and re-export; the exporter writes the counts to meta.json.</EmptyState>}
      </Section>

      <Section id="venues" title="Per venue edition"
        description="What was ingested from each venue edition and what the screening found there. Venues with few abstracts are searched mostly by title, so they may hide relevant papers. Audit lists that venue's candidates below.">
        <VenueTable venues={m.venues} sortKey={vsort.key} sortDir={vsort.dir} onSort={onVenueSort} onAudit={auditVenue} />
      </Section>

      <Section id="audit" title="Screening audit"
        description="Every candidate with its keyword score (0 when only glm flagged it), the glm pre-screen, the final score and the final judge's rationale. Papers scored 0 never reach the Library; they are listed here so exclusions can be checked."
        actions={<button type="button" className="btn" onClick={() => downloadFile("papermine-screening-audit.csv", "﻿" + auditCSV(sorted, venueLabel), "text/csv;charset=utf-8")}
          disabled={!sorted.length}><IconDownload size={14} />CSV ({fmtInt(sorted.length)})</button>}>
        {kb.screening.length === 0 ? (
          <EmptyState title="No screening rows in this snapshot">Run <code className="font-mono">pm screen</code> and re-export to fill the audit.</EmptyState>
        ) : (
          <>
            <div className="mb-6 grid grid-cols-[minmax(0,1fr)] items-start gap-6 lg:grid-cols-[auto_minmax(0,1fr)]">
              <AgreementMatrix cells={cells} selected={glm !== "any" && final !== "any" ? { row: glm, col: final } : null} onSelect={selectCell} />
              <div className="max-w-md text-[0.8125rem] text-ink-2">
                <h3 className="mb-1 text-sm font-semibold text-ink">Pre-screen against final score</h3>
                {stats.both ? (
                  <p>
                    Of {plural(stats.both, "candidate")} scored by both, the glm pre-screen matches the final score on <span className="font-medium text-ink">{fmtPct(stats.agree, stats.both)}</span> ({fmtInt(stats.agree)})
                    and is within one point on {fmtInt(stats.within1)} ({fmtPct(stats.within1, stats.both, stats.within1 === stats.both ? 0 : 1)}). It scored higher on {fmtInt(stats.higher)} and lower on {fmtInt(stats.lower)}.
                    {stats.self ? <> {plural(stats.self, "candidate")} whose final score is the pre-screen itself {stats.self === 1 ? "is" : "are"} left out.</> : null}
                  </p>
                ) : <p>No candidate has both a pre-screen and a final score yet.</p>}
                <p className="mt-2 text-xs text-ink-3">Click a cell to filter the table; click it again to clear. The grid follows the venue, keyword-score and search filters.</p>
              </div>
            </div>

            <ControlBar label="Audit filters">
              <SearchField className="w-full sm:w-60" label="Search titles and rationales" placeholder="e.g. SciFact, retrieval…" value={q ?? ""} onChange={(v) => setQ(v || null)} pageSearch />
              <SelectField label="Venue" value={venue ?? ""} onChange={(v) => setVenue(v || null)} className="max-w-[200px]"
                options={[{ value: "", label: "All venues" }, ...venuesInAudit.map((v) => ({ value: v.key, label: `${v.label} (${v.n})` }))]} />
              <SelectField label="Keyword score" value={String(prov)} onChange={(v) => setProv(v === "0" ? null : v)}
                options={[{ value: "0", label: "Any" }, { value: "1", label: "1 or more" }, { value: "2", label: "2 or more" }, { value: "3", label: "3" }]} />
              <SelectField label="glm score" value={glm} onChange={(v) => setGlm(v === "any" ? null : v)} options={SCORE_OPTIONS} />
              <SelectField label="Final score" value={final} onChange={(v) => setFinal(v === "any" ? null : v)} options={SCORE_OPTIONS} />
              <CheckField label="Disagreements only" checked={dis} onChange={(v) => setDis(v ? "1" : null)} hint="glm and final scores differ" />
            </ControlBar>
            <p className="mb-2 text-xs text-ink-3" aria-live="polite">
              {sorted.length === kb.screening.length ? plural(sorted.length, "candidate") : `${fmtInt(sorted.length)} of ${plural(kb.screening.length, "candidate")}`}
              {anyFilter ? <> · <button type="button" className="link" onClick={clearAudit}>Clear filters</button></> : null}
            </p>
            <AuditTable rows={sorted} sortKey={asort.key} sortDir={asort.dir} onSort={onAuditSort} resetKey={resetKey} />
          </>
        )}
      </Section>
    </div>
  );
}
