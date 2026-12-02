// /compare?ids=a,b,c — two to six papers side by side. Values that appear in two
// or more of the compared papers are highlighted (border + dot + "shared" label,
// not color alone). Papers can be added with the search box or removed per column.
import { useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { EmptyState, IconClose, IconDownload, IconExpand, PageHeader, ScoreBadge, TableScroll, VariantChip } from "../components/index.ts";
import { agreement, normName, useData, type KB } from "../data/index.ts";
import { cx } from "../lib/cx.ts";
import { downloadBibtex, downloadCSV } from "../lib/export.ts";
import { fmtAuthors, fmtDate, fmtInt, paperLinks, truncate } from "../lib/format.ts";
import { label, METHOD_FAMILY_LABEL, PIPELINE_STAGE_LABEL, ROLE_LABEL } from "../lib/labels.ts";
import { compareHref, libraryHref, paperHref, splitList, usePaperSelection, workHref } from "../lib/urlState.ts";
import type { Paper } from "../types.ts";
import { canonDataset, fold } from "../features/library/facets.ts";
import { txt } from "../features/paper/related.ts";

const MAX = 6;
const LETTERS = "ABCDEF";

type Counter = Map<string, number>;
function countShared(lists: string[][]): Counter {
  const m: Counter = new Map();
  for (const l of lists) for (const v of new Set(l)) m.set(v, (m.get(v) ?? 0) + 1);
  return m;
}

interface Ctx {
  kb: KB;
  n: number;
  variants: Counter; families: Counter; stages: Counter; datasets: Counter; frameworks: Counter; methods: Counter; refs: Counter;
  idx: Map<string, number>;
  hrefFor: (id: string) => string;
}

function Val({ shared, n, children, title, href }: { shared: number; n: number; children: ReactNode; title?: string; href?: string }) {
  const isShared = n > 1 && shared >= 2;
  const cls = cx("chip h-auto min-h-[22px] max-w-full whitespace-normal py-0.5 text-left leading-snug", isShared && "border-[color:var(--accent)] bg-accent-soft text-ink");
  const tip = [title, isShared ? `Shared by ${shared} of ${n} papers` : null].filter(Boolean).join(" · ") || undefined;
  const body = (
    <>
      {isShared ? <span aria-hidden="true" className="text-accent">●</span> : null}
      <span className="min-w-0 break-words">{children}</span>
      {isShared ? <span className="sr-only"> (shared by {shared} of {n})</span> : null}
    </>
  );
  return href ? <Link to={href} className={cls} title={tip}>{body}</Link> : <span className={cls} title={tip}>{body}</span>;
}

const None = () => <span className="text-xs text-ink-3">—</span>;
const Wrap = ({ children }: { children: ReactNode }) => <div className="flex flex-wrap gap-1">{children}</div>;
const Text = ({ value }: { value: unknown }) => { const t = txt(value); return t ? <p className="text-[0.8125rem] leading-relaxed text-ink">{t}</p> : <None />; };

interface RowDef { key: string; label: string; group: string; render: (p: Paper, c: Ctx) => ReactNode; sharedOf?: (c: Ctx) => number }

const sharedIn = (m: Counter) => [...m.values()].filter((v) => v >= 2).length;

const ROWS: RowDef[] = [
  { key: "score", label: "Final relevance", group: "Relevance", render: (p) => (
    <div className="grid gap-1">
      <ScoreBadge score={p.judgment.score} judge={p.judgment.judge} />
      <span className="text-2xs text-ink-3">{p.judgment.judge}</span>
    </div>
  ) },
  { key: "glm", label: "glm pre-screen", group: "Relevance", render: (p) => {
    if (!p.llm_judgment) return <None />;
    const a = agreement(p);
    return (
      <span className="inline-flex flex-wrap items-center gap-1.5">
        <ScoreBadge score={p.llm_judgment.score} variant="number" size="sm" />
        <span className={cx("text-xs", a === "agree" ? "text-ok" : a === "disagree" ? "font-medium text-warn" : "text-ink-3")}>
          {a === "agree" ? "✓ agrees" : a === "disagree" ? `≠ differs by ${Math.abs(p.llm_judgment.score - p.judgment.score)}` : a === "glm-only" ? "final (not reviewed)" : ""}
        </span>
      </span>
    );
  } },
  { key: "variants", label: "Variants", group: "Relevance", sharedOf: (c) => sharedIn(c.variants), render: (p, c) => p.judgment.variants.length ? (
    <Wrap>{p.judgment.variants.map((v) => {
      const s = c.variants.get(v) ?? 0;
      return c.n > 1 && s >= 2
        ? <span key={v} className="inline-flex min-w-0 max-w-full items-center gap-1 rounded border border-[color:var(--accent)] bg-accent-soft pl-1.5" title={`Shared by ${s} of ${c.n} papers`}><span aria-hidden="true" className="text-xs text-accent">●</span><VariantChip variant={v} className="border-transparent bg-transparent" /><span className="sr-only"> (shared by {s} of {c.n})</span></span>
        : <VariantChip key={v} variant={v} />;
    })}</Wrap>
  ) : <None /> },
  { key: "dmf", label: "D · M · F", group: "Relevance", render: (p) => {
    const f = (x: number | null) => (x === null ? "–" : String(x));
    return <span className="tnum text-[0.8125rem] text-ink" title="Dataset · Method · Framework sub-scores (0-3)">{f(p.judgment.d)} · {f(p.judgment.m)} · {f(p.judgment.f)}</span>;
  } },
  { key: "rationale", label: "Rationale", group: "Relevance", render: (p) => <Text value={p.judgment.rationale} /> },

  { key: "family", label: "Method family", group: "Approach", sharedOf: (c) => sharedIn(c.families), render: (p, c) => {
    const f = txt(p.summary?.method_family);
    return f ? <Val shared={c.families.get(f) ?? 0} n={c.n} href={libraryHref({ family: [f] })}>{label(METHOD_FAMILY_LABEL, f)}</Val> : <None />;
  } },
  { key: "stages", label: "Pipeline stages", group: "Approach", sharedOf: (c) => sharedIn(c.stages), render: (p, c) => {
    const st = stagesOf(p);
    return st.length ? <Wrap>{st.map((s) => <Val key={s} shared={c.stages.get(s) ?? 0} n={c.n}>{label(PIPELINE_STAGE_LABEL, s)}</Val>)}</Wrap> : <None />;
  } },
  { key: "datasets", label: "Datasets", group: "Approach", sharedOf: (c) => sharedIn(c.datasets), render: (p, c) => p.datasets.length ? (
    <Wrap>{p.datasets.map((d, i) => {
      const k = canonDataset(c.kb, d.name);
      return <Val key={`${k}-${d.role}-${i}`} shared={c.datasets.get(k) ?? 0} n={c.n} title={label(ROLE_LABEL, d.role)}>{d.name} <span className="text-ink-3">{d.role === "unknown" ? "" : label(ROLE_LABEL, d.role).toLowerCase()}</span></Val>;
    })}</Wrap>
  ) : <None /> },
  { key: "frameworks", label: "Frameworks / models", group: "Approach", sharedOf: (c) => sharedIn(c.frameworks), render: (p, c) => p.frameworks.length ? (
    <Wrap>{p.frameworks.map((f) => <Val key={f} shared={c.frameworks.get(normName(f)) ?? 0} n={c.n}>{f}</Val>)}</Wrap>
  ) : <None /> },
  { key: "methods", label: "Named methods", group: "Approach", sharedOf: (c) => sharedIn(c.methods), render: (p, c) => p.methods.length ? (
    <Wrap>{p.methods.map((m) => <Val key={m} shared={c.methods.get(normName(m)) ?? 0} n={c.n}>{m}</Val>)}</Wrap>
  ) : <None /> },

  { key: "tldr", label: "TL;DR", group: "AI summary", render: (p) => p.summary ? <Text value={p.summary.tldr} /> : <span className="text-xs text-ink-3">No summary yet</span> },
  { key: "problem", label: "Problem", group: "AI summary", render: (p) => p.summary ? <Text value={p.summary.problem} /> : <None /> },
  { key: "contribution", label: "Contribution", group: "AI summary", render: (p) => p.summary ? <Text value={p.summary.contribution} /> : <None /> },
  { key: "methodology", label: "Methodology", group: "AI summary", render: (p) => p.summary ? <Text value={p.summary.methodology} /> : <None /> },
  { key: "results", label: "Results", group: "AI summary", render: (p) => p.summary ? <Text value={p.summary.results} /> : <None /> },
  { key: "limitations", label: "Limitations", group: "AI summary", render: (p) => p.summary ? <Text value={p.summary.limitations} /> : <None /> },

  { key: "refs", label: "Foundations cited", group: "Citations", sharedOf: (c) => sharedIn(c.refs), render: (p, c) => {
    const refs = [...new Set(p.core_refs)];
    if (!refs.length) return <None />;
    const shared = refs.filter((r) => (c.refs.get(r) ?? 0) >= 2 && c.n > 1).sort((a, b) => (c.refs.get(b) ?? 0) - (c.refs.get(a) ?? 0));
    return (
      <div className="grid gap-1">
        <span className="tnum text-xs text-ink-2">{fmtInt(refs.length)} foundation{refs.length === 1 ? "" : "s"}{shared.length ? `, ${shared.length} shared` : ""}</span>
        {shared.length ? <Wrap>{shared.slice(0, 6).map((r) => (
          <Val key={r} shared={c.refs.get(r) ?? 0} n={c.n} href={workHref(r)} title={c.kb.workByKey.get(r)?.title}>{truncate(c.kb.workByKey.get(r)?.title ?? r, 42)}</Val>
        ))}</Wrap> : null}
        {shared.length > 6 ? <span className="text-2xs text-ink-3">+{shared.length - 6} more shared</span> : null}
      </div>
    );
  } },
  { key: "between", label: "Cites among these", group: "Citations", render: (p, c) => {
    const out = [...new Set(p.cites)].filter((id) => c.idx.has(id) && id !== p.id).map((id) => c.idx.get(id) as number).sort();
    const inn = [...new Set(p.cited_by)].filter((id) => c.idx.has(id) && id !== p.id).map((id) => c.idx.get(id) as number).sort();
    if (!out.length && !inn.length) return <span className="text-xs text-ink-3">No direct citation between them</span>;
    return (
      <div className="grid gap-0.5 text-xs text-ink">
        {out.length ? <span>Cites {out.map((i) => LETTERS[i]).join(", ")}</span> : null}
        {inn.length ? <span>Cited by {inn.map((i) => LETTERS[i]).join(", ")}</span> : null}
      </div>
    );
  } },
  { key: "kbcites", label: "In-KB citations", group: "Citations", render: (p) => <span className="tnum text-xs text-ink-2">cites {fmtInt(new Set(p.cites).size)} · cited by {fmtInt(new Set(p.cited_by).size)}</span> },
  { key: "links", label: "Links", group: "Citations", render: (p) => {
    const ls = paperLinks(p);
    return ls.length ? (
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
        {ls.map((l) => <a key={l.href} href={l.href} target="_blank" rel="noopener noreferrer nofollow" className="link">{l.label}<span className="sr-only"> (opens in a new tab)</span></a>)}
      </div>
    ) : <None />;
  } },
];

function stagesOf(p: Paper): string[] {
  return [...new Set(((p.summary?.pipeline_stages ?? []) as unknown[]).filter((s): s is string => typeof s === "string"))];
}

export default function Compare() {
  const kb = useData();
  const [sp, setSp] = useSearchParams();
  const { hrefFor } = usePaperSelection();
  const ids = [...new Set(splitList(sp.get("ids")))];
  const valid = ids.filter((id) => kb.paperById.has(id));
  const missing = ids.filter((id) => !kb.paperById.has(id));
  const papers = valid.slice(0, MAX).map((id) => kb.paperById.get(id) as Paper);
  const dropped = valid.length - papers.length;

  const setIds = (next: string[]) => setSp((prev) => {
    const n = new URLSearchParams(prev);
    if (next.length) n.set("ids", next.join(",")); else n.delete("ids");
    return n;
  }, { replace: true, preventScrollReset: true });

  // cheap for <= 6 papers: recomputed on every render
  const ctx: Ctx = {
    kb, n: papers.length, hrefFor,
    variants: countShared(papers.map((p) => p.judgment.variants)),
    families: countShared(papers.map((p) => (txt(p.summary?.method_family) ? [txt(p.summary?.method_family)] : []))),
    stages: countShared(papers.map(stagesOf)),
    datasets: countShared(papers.map((p) => p.datasets.map((d) => canonDataset(kb, d.name)))),
    frameworks: countShared(papers.map((p) => p.frameworks.map(normName))),
    methods: countShared(papers.map((p) => p.methods.map(normName))),
    refs: countShared(papers.map((p) => p.core_refs)),
    idx: new Map(papers.map((p, i) => [p.id, i])),
  };

  const suggestion = kb.papers.filter((p) => p.judgment.score === 3).slice(0, 3).map((p) => p.id);

  return (
    <div className="page max-w-[1480px]">
      <title>{papers.length ? `Compare ${papers.length} papers · papermine` : "Compare papers · papermine"}</title>
      <PageHeader
        title="Compare papers"
        lede="Two to six papers side by side. Values that two or more of them share are highlighted with a dot."
        actions={papers.length ? (
          <>
            <button type="button" className="btn" onClick={() => downloadBibtex(papers, "papermine-compare")}><IconDownload size={14} /> BibTeX</button>
            <button type="button" className="btn" onClick={() => downloadCSV(papers, "papermine-compare")}><IconDownload size={14} /> CSV</button>
          </>
        ) : null}
      />

      {missing.length || dropped ? (
        <p role="note" className="mb-4 rounded-lg border border-warn-line bg-warn-soft px-3.5 py-2 text-[0.8125rem] text-ink">
          {missing.length ? <>Not in this snapshot: {missing.map((id, i) => <span key={id}>{i ? ", " : ""}<span className="id">{id}</span></span>)}. </> : null}
          {dropped ? <>Only the first {MAX} papers are compared; {dropped} more were left out.</> : null}
        </p>
      ) : null}

      <AddPaper kb={kb} exclude={new Set(papers.map((p) => p.id))} disabled={papers.length >= MAX} onAdd={(id) => setIds([...papers.map((p) => p.id), id])} />

      {papers.length < 2 ? (
        <EmptyState
          className="mt-6"
          title={papers.length ? "Add at least one more paper" : "Pick two to six papers"}
          action={
            <>
              <Link className="btn" to="/library">Choose in the Library</Link>
              {!papers.length && suggestion.length >= 2 ? <Link className="btn" to={compareHref(suggestion)}>Try three core papers</Link> : null}
            </>
          }
        >
          In the Library, tick the papers you want and press Compare, or add them here with the search box. Each paper's detail panel also has a “Compare with similar” button.
        </EmptyState>
      ) : null}

      {papers.length ? (
        <div className="mt-5">
          <TableScroll>
            <table className="w-full border-separate border-spacing-0 text-[0.8125rem]" style={{ minWidth: 112 + papers.length * 240 }}>
              <colgroup>
                <col className="w-[112px] sm:w-[150px]" />
                {papers.map((p) => <col key={p.id} />)}
              </colgroup>
              <thead>
                <tr>
                  <th scope="col" className="sticky left-0 top-0 z-20 border-b border-r border-line bg-subtle px-3 py-2 text-left align-bottom text-xs font-medium text-ink-2">
                    {fmtInt(papers.length)} papers
                  </th>
                  {papers.map((p, i) => (
                    <th key={p.id} scope="col" className="border-b border-line bg-subtle px-3 py-2.5 text-left align-top font-normal">
                      <div className="flex items-start gap-2">
                        <span className="tnum mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded bg-surface text-2xs font-semibold text-ink-2 ring-1 ring-[color:var(--line-2)]" aria-label={`Paper ${LETTERS[i]}`}>{LETTERS[i]}</span>
                        <div className="min-w-0 flex-1">
                          <Link to={hrefFor(p.id)} preventScrollReset className="text-[0.875rem] font-semibold leading-snug text-ink hover:text-accent">{p.title}</Link>
                          <p className="mt-0.5 text-xs text-ink-2">{fmtAuthors(p.authors, 2)}</p>
                          <p className="mt-0.5 text-xs text-ink-3">{kb.venueByKey.get(p.venue_key)?.label ?? p.venue} · {fmtDate(p.pub_date, String(p.year || ""))}</p>
                        </div>
                        <div className="flex shrink-0 flex-col">
                          <button type="button" className="btn btn-ghost btn-icon h-6 w-6" onClick={() => setIds(papers.filter((q) => q.id !== p.id).map((q) => q.id))} aria-label={`Remove ${p.title} from the comparison`} title="Remove">
                            <IconClose size={14} />
                          </button>
                          <Link to={paperHref(p.id)} className="btn btn-ghost btn-icon h-6 w-6" aria-label={`Open ${p.title} as a full page`} title="Full page"><IconExpand size={13} /></Link>
                        </div>
                      </div>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {ROWS.map((r, ri) => {
                  const newGroup = ri === 0 || ROWS[ri - 1].group !== r.group;
                  const nShared = r.sharedOf ? r.sharedOf(ctx) : 0;
                  return (
                    <CompareRow key={r.key} r={r} ctx={ctx} papers={papers} groupStart={newGroup} nShared={nShared} />
                  );
                })}
              </tbody>
            </table>
          </TableScroll>
          <p className="mt-2 text-xs text-ink-3">
            <span className="text-accent" aria-hidden="true">●</span> marks a value shared by two or more of the compared papers. Letters A to {LETTERS[papers.length - 1]} refer to the columns. Summary rows are AI-generated by {kb.meta.models.summarizer}.
          </p>
        </div>
      ) : null}
    </div>
  );
}

function CompareRow({ r, ctx, papers, groupStart, nShared }: { r: RowDef; ctx: Ctx; papers: Paper[]; groupStart: boolean; nShared: number }) {
  return (
    <>
      {groupStart ? (
        <tr>
          <th scope="colgroup" colSpan={papers.length + 1} className="border-b border-line bg-surface px-3 pb-1.5 pt-4 text-left text-2xs font-semibold text-ink-3">
            <span className="sticky left-3">{r.group}</span>
          </th>
        </tr>
      ) : null}
      <tr>
        <th scope="row" className="sticky left-0 z-10 border-b border-r border-line bg-surface px-3 py-2 text-left align-top text-xs font-medium text-ink-2">
          {r.label}
          {nShared ? <span className="mt-0.5 block text-2xs font-normal text-accent">{nShared} shared</span> : null}
        </th>
        {papers.map((p) => (
          <td key={p.id} className="border-b border-line px-3 py-2 align-top">{r.render(p, ctx)}</td>
        ))}
      </tr>
    </>
  );
}

function AddPaper({ kb, exclude, disabled, onAdd }: { kb: KB; exclude: Set<string>; disabled: boolean; onAdd: (id: string) => void }) {
  const [q, setQ] = useState("");
  const toks = fold(q).trim().split(" ").filter(Boolean);
  const hits = toks.length
    ? kb.papers.filter((p) => !exclude.has(p.id) && toks.every((t) => fold(`${p.title} ${p.authors.join(" ")} ${p.id} ${p.venue}`).includes(t))).slice(0, 8)
    : [];
  return (
    <div className="relative max-w-[560px]">
      <label className="flex items-center gap-2">
        <span className="shrink-0 text-xs font-medium text-ink-2">Add a paper</span>
        <input
          type="search"
          data-page-search
          value={q}
          disabled={disabled}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && hits[0]) { e.preventDefault(); onAdd(hits[0].id); setQ(""); } if (e.key === "Escape") setQ(""); }}
          placeholder={disabled ? `Up to ${MAX} papers can be compared` : "Search by title, author or id…"}
          className="h-[30px] min-w-0 flex-1 rounded-md border border-line-2 bg-surface px-2.5 text-[0.8125rem] text-ink placeholder:text-ink-3 disabled:opacity-60"
          autoComplete="off"
          aria-describedby="compare-add-hint"
        />
      </label>
      <span id="compare-add-hint" className="sr-only">Type to search; Enter adds the first match.</span>
      {toks.length ? (
        <ul className="absolute left-0 right-0 top-full z-30 mt-1 max-h-[320px] overflow-y-auto rounded-lg border border-line bg-surface p-1" style={{ boxShadow: "var(--shadow-pop)" }}>
          {hits.length ? hits.map((p) => (
            <li key={p.id}>
              <button type="button" className="flex w-full items-start gap-2 rounded px-2 py-1.5 text-left hover:bg-subtle" onClick={() => { onAdd(p.id); setQ(""); }}>
                <ScoreBadge score={p.judgment.score} variant="number" size="sm" />
                <span className="min-w-0">
                  <span className="block truncate text-[0.8125rem] text-ink">{p.title}</span>
                  <span className="block truncate text-xs text-ink-3">{p.venue} · {fmtAuthors(p.authors, 2)}</span>
                </span>
              </button>
            </li>
          )) : <li className="px-2 py-2 text-xs text-ink-3">No matching paper.</li>}
        </ul>
      ) : null}
    </div>
  );
}
