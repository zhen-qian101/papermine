// / — Overview: headline numbers (each a pre-filtered Library link), the most
// relevant recent papers, relevant papers per venue edition, the foundations the
// field builds on, the newest datasets, and variants to browse by.
import { Link } from "react-router";
import { EmptyState, MiniBar, PageHeader, PaperCard, Section, StatTile } from "../components/index.ts";
import { useData, datasetPaperIds, variantColor, type KB } from "../data/index.ts";
import { fmtDate, fmtDateTime, fmtInt, fmtPct, plural } from "../lib/format.ts";
import { humanize, SCORE_LABEL, variantCode } from "../lib/labels.ts";
import { isNewSince, usePreviousVisit } from "../lib/storage.ts";
import { datasetHref, libraryHref, usePaperSelection, workHref } from "../lib/urlState.ts";
import type { Paper } from "../types.ts";

const byDateDesc = (a: Paper, b: Paper) => (b.pub_date ?? `${b.year}`).localeCompare(a.pub_date ?? `${a.year}`) || a.id.localeCompare(b.id);

export default function Overview() {
  const kb = useData();
  const m = kb.meta;
  const papers = kb.papers;
  const n3 = papers.filter((p) => p.judgment.score === 3).length;
  const n2 = papers.filter((p) => p.judgment.score === 2).length;
  const n1 = papers.filter((p) => p.judgment.score === 1).length;
  const summarized = papers.filter((p) => p.summary).length;
  const { previousVisit } = usePreviousVisit();
  const fresh = previousVisit ? papers.filter((p) => isNewSince(p.added_at, previousVisit)).length : 0;

  const top = papers.filter((p) => p.judgment.score === 3).sort(byDateDesc);
  const recent = (top.length ? top : [...papers].sort((a, b) => b.judgment.score - a.judgment.score || byDateDesc(a, b))).slice(0, 6);

  return (
    <div className="page">
      <title>{`${m.topic.label} · papermine`}</title>
      <PageHeader title={m.topic.label} lede={m.topic.description}>
        <p className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-3">
          <span>Data as of <span className="tnum text-ink-2">{fmtDateTime(m.generated_at)}</span></span>
          <span>Summaries by <span className="text-ink-2">{m.models.summarizer}</span></span>
          <span>Pre-screen by <span className="text-ink-2">{m.models.screener}</span></span>
          <span>Final relevance by <span className="text-ink-2">{m.models.judge}</span></span>
          <Link to="/about" className="link">How it works</Link>
        </p>
      </PageHeader>

      <div className="mb-6 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
        <StatTile label="Core papers" value={fmtInt(n3)} hint="Relevance 3" to={libraryHref({ score: [3] })} />
        <StatTile label="Variant papers" value={fmtInt(n2)} hint="Relevance 2" to={libraryHref({ score: [2] })} />
        <StatTile label="Tangential" value={fmtInt(n1)} hint="Relevance 1" to={libraryHref({ score: [1] })} />
        <StatTile label="With AI summary" value={fmtInt(summarized)} hint={papers.length ? `${fmtPct(summarized, papers.length)} of the library` : "None yet"} to={libraryHref({ summary: "yes" })} />
        <StatTile label="Foundations" value={fmtInt(kb.works.length)} hint="Older works cited by many" to="/foundations" />
        <StatTile label="Papers screened" value={fmtInt(m.counts.corpus)} hint={`${plural(m.counts.venues || m.venues.length, "venue edition")}`} to="/coverage" />
      </div>

      {fresh > 0 ? (
        <p className="mb-8 flex flex-wrap items-center gap-2 rounded-lg border border-line bg-accent-soft px-4 py-2.5 text-[0.8125rem] text-ink">
          <span className="font-semibold">{plural(fresh, "paper")} added since your last visit</span>
          <span className="text-ink-2">({fmtDate(previousVisit)})</span>
          <Link to="/new" className="link ml-auto">See what's new</Link>
        </p>
      ) : <div className="mb-8" />}

      {!papers.length ? (
        <EmptyState title="No relevant papers in this snapshot yet" action={<Link className="btn" to="/coverage">See screening coverage</Link>}>
          {fmtInt(m.counts.corpus)} papers were screened, but none has a final relevance score of 1 or more in this export.
        </EmptyState>
      ) : (
        <>
          <Section
            title={top.length ? "Most relevant, most recent" : "Most relevant papers"}
            description={top.length ? "Core papers (relevance 3), newest first." : "No paper is scored 3 yet; these are the highest-scored ones."}
            actions={<Link to={libraryHref({ score: top.length ? [3] : undefined, sort: "date:desc" })} className="link text-[0.8125rem]">All {top.length ? "core papers" : "papers"} by date</Link>}
          >
            <div className="grid gap-3 md:grid-cols-2">
              {recent.map((p) => <PaperCard key={p.id} paper={p} />)}
            </div>
          </Section>

          <div className="grid gap-x-10 lg:grid-cols-2">
            <Section title="Relevant papers per venue edition" description="Bars split by final relevance; click a venue to open it in the Library.">
              <VenueBars kb={kb} />
            </Section>
            <Section title="Foundations" description="Older works cited by the most papers in the knowledge base." actions={<Link to="/foundations" className="link text-[0.8125rem]">All foundations</Link>}>
              <FoundationsList kb={kb} />
            </Section>
          </div>

          <Section title="Newest datasets" description="Datasets introduced by papers in the knowledge base, by the introducing paper's date." actions={<Link to="/datasets" className="link text-[0.8125rem]">Dataset atlas</Link>}>
            <NewestDatasets kb={kb} />
          </Section>

          <Section title="Browse by topic variant" description="Each relevant paper is tagged with the variants of the topic it addresses." actions={<Link to="/relevance" className="link text-[0.8125rem]">Variants and rubric</Link>}>
            <VariantList kb={kb} />
          </Section>
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- venue x relevance bars
const SCORES = [3, 2, 1] as const;

function VenueBars({ kb }: { kb: KB }) {
  const keys = new Set([...kb.meta.venues.map((v) => v.key), ...kb.papersByVenue.keys()]);
  const rows = [...keys].map((key) => {
    const ps = kb.papersByVenue.get(key) ?? [];
    const v = kb.venueByKey.get(key);
    const counts = SCORES.map((s) => ps.filter((p) => p.judgment.score === s).length);
    return { key, label: v?.label ?? ps[0]?.venue ?? key, year: v?.year ?? ps[0]?.year ?? 0, counts, total: counts.reduce((a, b) => a + b, 0), screened: v?.papers ?? null };
  });
  const withPapers = rows.filter((r) => r.total > 0).sort((a, b) => b.year - a.year || b.total - a.total || a.label.localeCompare(b.label));
  const empty = rows.length - withPapers.length;
  const max = Math.max(1, ...withPapers.map((r) => r.total));
  if (!withPapers.length) return <p className="text-[0.8125rem] text-ink-2">No venue has relevant papers yet.</p>;
  return (
    <div>
      <ul className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2" aria-label="Legend">
        {SCORES.map((s) => (
          <li key={s} className="flex items-center gap-1.5"><span aria-hidden="true" className="h-2.5 w-2.5 rounded-[2px]" style={{ background: `var(--score-${s})` }} />{s} · {SCORE_LABEL[s]}</li>
        ))}
      </ul>
      <ul className="grid gap-1">
        {withPapers.map((r) => {
          const tip = `${r.label}: ${SCORES.map((s, i) => `${r.counts[i]} ${SCORE_LABEL[s].toLowerCase()}`).join(", ")}${r.screened !== null ? ` (of ${fmtInt(r.screened)} papers screened)` : ""}`;
          return (
            <li key={r.key}>
              <Link to={libraryHref({ venue: [r.key] })} className="group grid grid-cols-[minmax(0,8.5rem)_1fr_2.5rem] items-center gap-3 rounded px-1 py-1 hover:bg-subtle" title={tip}>
                <span className="truncate text-[0.8125rem] text-ink group-hover:text-accent">{r.label}</span>
                <span className="flex h-3 items-stretch gap-[2px]" style={{ width: `${(100 * r.total) / max}%` }} aria-hidden="true">
                  {SCORES.map((s, i) => r.counts[i] > 0 ? (
                    <span key={s} className="first:rounded-l-[3px] last:rounded-r-[3px]" style={{ flexGrow: r.counts[i], flexBasis: 0, background: `var(--score-${s})` }} />
                  ) : null)}
                </span>
                <span className="tnum text-right text-xs text-ink-2"><span className="sr-only">{tip}. Total </span>{r.total}</span>
              </Link>
            </li>
          );
        })}
      </ul>
      {empty > 0 ? <p className="mt-2 text-xs text-ink-3">{plural(empty, "other venue edition")} screened with no relevant papers. <Link to="/coverage" className="link">Coverage</Link></p> : null}
    </div>
  );
}

// ---------------------------------------------------------------- foundations
function FoundationsList({ kb }: { kb: KB }) {
  const { hrefFor } = usePaperSelection();
  const works = [...kb.works].sort((a, b) => b.kb_in_degree - a.kb_in_degree || a.key.localeCompare(b.key)).slice(0, 8);
  if (!works.length) return <p className="text-[0.8125rem] text-ink-2">No foundation works have been resolved yet (run the citation step).</p>;
  const max = Math.max(1, ...works.map((w) => w.kb_in_degree));
  return (
    <ol className="grid gap-2.5">
      {works.map((w, i) => {
        const inKb = w.in_kb && kb.paperById.has(w.in_kb) ? w.in_kb : null;
        return (
          <li key={w.key} className="grid grid-cols-[1.25rem_1fr] gap-x-2">
            <span className="tnum pt-px text-right text-xs text-ink-3">{i + 1}</span>
            <div className="min-w-0">
              <Link to={inKb ? hrefFor(inKb) : workHref(w.key)} preventScrollReset className="link text-[0.8125rem] font-medium">{w.title}</Link>
              <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-ink-3">
                <span>{[w.year, w.venue].filter(Boolean).join(" · ") || "Year unknown"}</span>
                <MiniBar value={w.kb_in_degree} max={max} width={64} label={`${fmtInt(w.kb_in_degree)} KB papers`} title={`Cited by ${fmtInt(w.kb_in_degree)} papers in the knowledge base`} />
                {inKb ? <span className="chip h-5 text-2xs">In KB</span> : null}
              </div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

// ---------------------------------------------------------------- newest datasets
function NewestDatasets({ kb }: { kb: KB }) {
  const { hrefFor } = usePaperSelection();
  const rows = kb.datasets
    .map((d) => {
      const intro = d.new_in.map((id) => kb.paperById.get(id)).filter((p): p is Paper => Boolean(p)).sort(byDateDesc);
      return { d, intro, first: intro[intro.length - 1] ?? null, latest: intro[0] ?? null };
    })
    .filter((r) => r.first)
    .sort((a, b) => byDateDesc(a.first as Paper, b.first as Paper))
    .slice(0, 6);
  if (!rows.length) return <p className="text-[0.8125rem] text-ink-2">No paper in the knowledge base introduces a new dataset yet.</p>;
  return (
    <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      {rows.map(({ d, first }) => {
        const p = first as Paper;
        const used = datasetPaperIds(d).length;
        return (
          <li key={d.name} className="min-w-0 rounded-lg border border-line bg-surface px-4 py-3">
            <div className="flex items-baseline justify-between gap-2">
              <Link to={datasetHref(d.name)} className="truncate text-[0.9375rem] font-semibold text-ink hover:text-accent">{d.name}</Link>
              <span className="tnum shrink-0 text-xs text-ink-3">{fmtDate(p.pub_date, String(p.year || ""))}</span>
            </div>
            <p className="mt-0.5 text-xs text-ink-3">{[d.domain, d.modality].filter(Boolean).map((s) => humanize(s)).join(" · ") || "Domain not recorded"}{d.core ? " · core benchmark" : ""}</p>
            <p className="mt-2 text-[0.8125rem] leading-snug text-ink-2">
              Introduced by <Link to={hrefFor(p.id)} preventScrollReset className="link">{p.title}</Link>
            </p>
            <p className="mt-1.5 text-xs text-ink-3">
              <Link to={libraryHref({ dataset: [d.name] })} className="hover:text-ink">Used by {plural(used, "paper")} in the library</Link>
            </p>
          </li>
        );
      })}
    </ul>
  );
}

// ---------------------------------------------------------------- variants
function VariantList({ kb }: { kb: KB }) {
  const variants = [...kb.variantIndex.entries()].sort((a, b) => a[1] - b[1]).map(([key]) => ({
    key, v: kb.variantByKey.get(key), n: kb.papersByVariant.get(key)?.length ?? 0,
  }));
  if (!variants.length) return <p className="text-[0.8125rem] text-ink-2">The topic defines no variants.</p>;
  const max = Math.max(1, ...variants.map((x) => x.n));
  return (
    <ul className="grid gap-x-8 gap-y-1 sm:grid-cols-2 xl:grid-cols-3">
      {variants.map(({ key, v, n }) => (
        <li key={key}>
          <Link to={libraryHref({ variant: [key] })} className="group grid grid-cols-[auto_1fr_auto] items-center gap-2 rounded px-1 py-1.5 hover:bg-subtle" title={v?.definition ?? key}>
            <span aria-hidden="true" className="h-2.5 w-2.5 rounded-[2px]" style={{ background: variantColor(kb, key) }} />
            <span className="min-w-0 truncate text-[0.8125rem]">
              <span className="tnum font-medium text-ink">{variantCode(key)}</span>{" "}
              <span className="text-ink-2 group-hover:text-ink">{v?.label ?? key}</span>
              {v ? <span className="ml-1 text-2xs text-ink-3">ring {v.ring}</span> : null}
            </span>
            <MiniBar value={n} max={max} width={48} label={fmtInt(n)} title={`${plural(n, "paper")} tagged ${v?.label ?? key}`} />
          </Link>
        </li>
      ))}
    </ul>
  );
}
