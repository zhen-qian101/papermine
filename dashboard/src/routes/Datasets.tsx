// /datasets: the datasets and benchmarks atlas. Which datasets the knowledge base
// uses, in what role (introduced, curated, reused), since when, for which domain and
// modality; plus a dataset x topic-variant grid. Clicks lead into the filtered Library.
//   ?q= &domain= &modality= &role=new|curated|existing|unknown &core=1 &view=cards &sort=total:desc &ds=<dataset name>
import { useMemo } from "react";
import { EmptyState, PageHeader, Section, StatTile, type SortDir } from "../components/index.ts";
import { findDataset, useData } from "../data/index.ts";
import { fmtInt, plural } from "../lib/format.ts";
import { humanize } from "../lib/labels.ts";
import { datasetHref, libraryHref, useParam } from "../lib/urlState.ts";
import { CheckField, ControlBar, SearchField, Segmented, SelectField, isOn, TextValue, useSetParams } from "../features/coverage/ui.tsx";
import { buildDatasetRows, distinctValues, filterDatasetRows, sortDatasetRows, type DatasetSortKey } from "../features/datasets/model.ts";
import { DatasetCards, DatasetDetail, DatasetTable, DatasetVariantHeatmap, RoleLegend } from "../features/datasets/parts.tsx";

const SORT_KEYS: DatasetSortKey[] = ["total", "name", "year", "new", "domain"];

function parseSort(raw: string | null): { key: DatasetSortKey; dir: "asc" | "desc" } {
  const [k, d] = (raw ?? "").split(":");
  const key = (SORT_KEYS as string[]).includes(k) ? (k as DatasetSortKey) : "total";
  return { key, dir: d === "asc" || d === "desc" ? d : key === "name" ? "asc" : "desc" };
}

export default function Datasets() {
  const kb = useData();
  const [q, setQ] = useParam("q");
  const [domain, setDomain] = useParam("domain");
  const [modality, setModality] = useParam("modality");
  const [role, setRole] = useParam("role");
  const [core, setCore] = useParam("core");
  const [view, setView] = useParam("view");
  const [sortRaw, setSort] = useParam("sort");
  const [ds, setDs] = useParam("ds");
  const setParams = useSetParams();

  const all = useMemo(() => buildDatasetRows(kb), [kb]);
  const domains = useMemo(() => distinctValues(all, "domain"), [all]);
  const modalities = useMemo(() => distinctValues(all, "modality"), [all]);
  const sort = parseSort(sortRaw);
  const { key: sortKey, dir: sortDir } = sort;
  const fq = q ?? "", fDomain = domain ?? "", fModality = modality ?? "", fRole = role ?? "", fCore = isOn(core);
  const filters = { q: fq, domain: fDomain, modality: fModality, role: fRole, core: fCore };
  const filtered = useMemo(
    () => filterDatasetRows(all, { q: fq, domain: fDomain, modality: fModality, role: fRole, core: fCore }),
    [all, fq, fDomain, fModality, fRole, fCore],
  );
  const rows = useMemo(() => sortDatasetRows(filtered, sortKey, sortDir), [filtered, sortKey, sortDir]);
  const selectedEntry = ds ? findDataset(kb, ds) : undefined;
  const selected = selectedEntry ? all.find((r) => r.entry === selectedEntry) : undefined;
  const anyFilter = Boolean(filters.q || filters.domain || filters.modality || filters.role || filters.core);

  const introduced = all.filter((r) => r.byRole.new > 0).length;
  const coreCount = all.filter((r) => r.entry.core).length;
  const top = [...all].sort((a, b) => b.total - a.total)[0];

  const onSort = (key: DatasetSortKey, dir: SortDir) => setSort(dir ? `${key}:${dir}` : null);
  const showDetails = (name: string) => {
    setDs(name, { replace: false });
    requestAnimationFrame(() => document.getElementById("dataset-detail")?.scrollIntoView({ block: "start", behavior: "smooth" }));
  };
  const clear = () => setParams({ q: null, domain: null, modality: null, role: null, core: null });

  if (!all.length) {
    return (
      <div className="page">
        <PageHeader title="Datasets" lede="Benchmarks used across the knowledge base: which papers introduced, reused or curated them." />
        <EmptyState title="No datasets in this snapshot">
          Datasets are extracted from the full-paper summaries and the relevance judgments. Run <code className="font-mono">pm summarize</code> and re-export to fill this page.
        </EmptyState>
      </div>
    );
  }

  return (
    <div className="page">
      <PageHeader
        title="Datasets"
        lede="Benchmarks used across the knowledge base: which papers introduced, curated or simply reused them, how old they are and what kind of evidence they hold. Click a name to see its papers in the Library."
      />

      <div className="mb-8 grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile label="Datasets" value={fmtInt(all.length)} hint="Distinct names after alias merging" />
        <StatTile label="Introduced here" value={fmtInt(introduced)} hint="New in at least one paper" to={libraryHref({ role: ["new"] })} />
        <StatTile label="Core benchmarks" value={fmtInt(coreCount)} hint="From the topic vocabulary" to={`/datasets?core=1`} />
        {top ? <StatTile label="Most used" value={<TextValue>{top.name}</TextValue>} hint={plural(top.total, "paper")} to={datasetHref(top.name)} /> : null}
      </div>

      <div id="dataset-detail" className="scroll-mt-20">
        {ds && selected ? <DatasetDetail row={selected} onClose={() => setDs(null)} /> : null}
        {ds && !selected ? (
          <EmptyState className="mb-6" title="That dataset is not in this snapshot" action={<button type="button" className="btn" onClick={() => setDs(null)}>Dismiss</button>}>
            No dataset or alias matches “{ds}”.
          </EmptyState>
        ) : null}
      </div>

      <Section id="atlas" title="Atlas" description="Each paper counts once per dataset, under its strongest role: introduced, then curated (re-annotated or extended), then reused as published. “Unknown” means the dataset was named in the relevance judgment but no summary recorded how it was used.">
        <ControlBar>
          <SearchField className="w-full sm:w-64" label="Search datasets" placeholder="Name, alias, domain…" value={q ?? ""} onChange={(v) => setQ(v || null)} pageSearch />
          <SelectField label="Domain" value={domain ?? ""} onChange={(v) => setDomain(v || null)}
            options={[{ value: "", label: "All domains" }, ...domains.map((d) => ({ value: d.value, label: `${humanize(d.value)} (${d.count})` }))]} />
          <SelectField label="Modality" value={modality ?? ""} onChange={(v) => setModality(v || null)}
            options={[{ value: "", label: "All modalities" }, ...modalities.map((d) => ({ value: d.value, label: `${humanize(d.value)} (${d.count})` }))]} />
          <SelectField label="Role" value={role ?? ""} onChange={(v) => setRole(v || null)}
            options={[{ value: "", label: "Any role" }, { value: "new", label: "Introduced" }, { value: "curated", label: "Curated" }, { value: "existing", label: "Reused" }, { value: "unknown", label: "Role unknown" }]} />
          <CheckField label="Core only" checked={isOn(core)} onChange={(v) => setCore(v ? "1" : null)} hint="Only datasets from the topic's core list" />
          <Segmented label="View" value={view === "cards" ? "cards" : "table"} onChange={(v) => setView(v === "table" ? null : v)}
            options={[{ value: "table", label: "Table" }, { value: "cards", label: "Cards" }]} />
        </ControlBar>
        <div className="mb-3 flex flex-wrap items-center gap-x-6 gap-y-2">
          <RoleLegend />
          <p className="text-xs text-ink-3" aria-live="polite">
            {rows.length === all.length ? plural(all.length, "dataset") : `${fmtInt(rows.length)} of ${plural(all.length, "dataset")}`}
            {anyFilter ? <> · <button type="button" className="link" onClick={clear}>Clear filters</button></> : null}
          </p>
        </div>
        {rows.length === 0 ? (
          <EmptyState title="No dataset matches these filters" action={<button type="button" className="btn" onClick={clear}>Clear filters</button>}>
            Try a shorter name or remove a filter.
          </EmptyState>
        ) : view === "cards" ? (
          <DatasetCards rows={rows} onDetails={showDetails} />
        ) : (
          <DatasetTable rows={rows} sortKey={sort.key} sortDir={sort.dir} onSort={onSort} onDetails={showDetails} selected={selected?.name ?? null} />
        )}
      </Section>

      <Section id="by-variant" title="Datasets by topic variant" description="Number of papers using each dataset, split by the topic variants those papers were judged under. The filters above apply here too; rows are the most used datasets first.">
        <DatasetVariantHeatmap rows={filtered} />
      </Section>
    </div>
  );
}
