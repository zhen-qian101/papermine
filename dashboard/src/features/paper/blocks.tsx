// Building blocks of the paper detail view (summary prose, datasets, methods,
// references, citation lists, similar papers). All data strings render as text.
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { DatasetRoleChip, ScoreBadge } from "../../components/index.ts";
import type { KB } from "../../data/index.ts";
import { normName } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { fmtInt, truncate } from "../../lib/format.ts";
import { humanize, INTENT_LABEL, label, METHOD_FAMILY_LABEL, PIPELINE_STAGE_LABEL, STANCE_LABEL, variantCode } from "../../lib/labels.ts";
import { datasetHref, libraryHref, workHref } from "../../lib/urlState.ts";
import type { DatasetRole, Paper } from "../../types.ts";
import { canonDataset } from "../library/facets.ts";
import { foundationsCited, keyReferences, txt, type SimilarHit } from "./related.ts";

export function BlockTitle({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1">
      <h3 className="text-[0.9375rem] font-semibold">{children}</h3>
      {aside}
    </div>
  );
}

/** Labelled paragraph(s); renders nothing for empty text. */
export function Prose({ title, text, className }: { title: string; text: unknown; className?: string }) {
  const t = txt(text);
  if (!t) return null;
  return (
    <div className={cx("mt-4 first:mt-0", className)}>
      <h4 className="text-xs font-semibold text-ink-2">{title}</h4>
      {t.split(/\n{2,}/).map((para, i) => <p key={i} className="mt-1 max-w-[72ch] text-[0.875rem] leading-relaxed text-ink">{para}</p>)}
    </div>
  );
}

// ---------------------------------------------------------------- datasets
interface DatasetRow { name: string; canon: string; role: DatasetRole; domain: string | null; modality: string | null; notes: string | null }

export function datasetRows(kb: KB, p: Paper): DatasetRow[] {
  const details = new Map<string, { domain: string | null; modality: string | null; notes: string | null; role: DatasetRole; name: string }>();
  for (const d of p.summary?.datasets ?? []) {
    details.set(normName(canonDataset(kb, d.name)), { domain: txt(d.domain) || null, modality: txt(d.modality) || null, notes: txt(d.notes) || null, role: d.role, name: d.name });
  }
  const rows: DatasetRow[] = [];
  const seen = new Set<string>();
  for (const d of p.datasets) {
    const canon = canonDataset(kb, d.name);
    const key = `${normName(canon)}:${d.role}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const det = details.get(normName(canon));
    const entry = kb.datasetByName.get(canon);
    rows.push({ name: d.name, canon, role: d.role, domain: det?.domain ?? entry?.domain ?? null, modality: det?.modality ?? entry?.modality ?? null, notes: det?.notes ?? null });
  }
  for (const [n, det] of details) {
    if ([...seen].some((s) => s.startsWith(`${n}:`))) continue;
    seen.add(`${n}:${det.role}`);
    rows.push({ name: det.name, canon: canonDataset(kb, det.name), role: det.role, domain: det.domain, modality: det.modality, notes: det.notes });
  }
  const rank: Record<string, number> = { new: 0, curated: 1, existing: 2, unknown: 3 };
  return rows.sort((a, b) => (rank[a.role] ?? 4) - (rank[b.role] ?? 4) || a.name.localeCompare(b.name));
}

export function DatasetsBlock({ kb, p }: { kb: KB; p: Paper }) {
  const rows = datasetRows(kb, p);
  if (!rows.length) return <p className="text-[0.8125rem] text-ink-3">No datasets recorded for this paper.</p>;
  return (
    <ul className="grid gap-2">
      {rows.map((d) => (
        <li key={`${d.canon}:${d.role}`} className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <DatasetRoleChip role={d.role} name={d.name} href={kb.datasetByName.has(d.canon) ? datasetHref(d.canon) : libraryHref({ dataset: [d.canon] })} />
          {d.domain || d.modality ? <span className="text-xs text-ink-3">{[d.domain, d.modality].filter(Boolean).map((s) => humanize(s)).join(" · ")}</span> : null}
          {d.notes ? <span className="basis-full pl-1 text-xs leading-relaxed text-ink-2">{d.notes}</span> : null}
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------- methods / frameworks
export function MethodsBlock({ p }: { p: Paper }) {
  const fam = txt(p.summary?.method_family);
  const stages = (p.summary?.pipeline_stages ?? []).filter((s): s is NonNullable<typeof s> => typeof s === "string");
  const rows: { title: string; body: ReactNode }[] = [];
  if (fam) rows.push({ title: "Method family", body: <Link className="chip" to={libraryHref({ family: [fam] })}>{label(METHOD_FAMILY_LABEL, fam)}</Link> });
  if (stages.length) rows.push({ title: "Pipeline stages", body: stages.map((s) => <Link key={s} className="chip" to={libraryHref({ stage: [s] })}>{label(PIPELINE_STAGE_LABEL, s)}</Link>) });
  if (p.methods.length) rows.push({ title: "Named methods", body: p.methods.map((m) => <span key={m} className="chip"><span className="chip-text">{m}</span></span>) });
  if (p.frameworks.length) rows.push({ title: "Frameworks and models", body: p.frameworks.map((f) => <Link key={f} className="chip" to={libraryHref({ framework: [f] })} title={`Papers using ${f}`}><span className="chip-text">{f}</span></Link>) });
  if (!rows.length) return null;
  return (
    <dl className="grid gap-2.5">
      {rows.map((r) => (
        <div key={r.title} className="grid gap-1 sm:grid-cols-[9.5rem_1fr] sm:gap-3">
          <dt className="pt-0.5 text-xs font-medium text-ink-2">{r.title}</dt>
          <dd className="flex min-w-0 flex-wrap gap-1.5">{r.body}</dd>
        </div>
      ))}
    </dl>
  );
}

// ---------------------------------------------------------------- intent / stance chips
const STANCE_GLYPH: Record<string, string> = { supports: "+", contrasts: "↔", neutral: "·" };

export function IntentStance({ intent, stance }: { intent: string | null; stance: string | null }) {
  if (!intent && !stance) return null;
  return (
    <span className="inline-flex flex-wrap gap-1">
      {intent ? <span className="chip h-5 text-2xs" title="Why the paper cites it (citation intent)">{label(INTENT_LABEL, intent)}</span> : null}
      {stance ? (
        <span className={cx("chip h-5 text-2xs", stance === "contrasts" && "border-warn-line text-warn")} title="Stance towards the cited work">
          <span aria-hidden="true">{STANCE_GLYPH[stance] ?? ""}</span>
          {label(STANCE_LABEL, stance)}
        </span>
      ) : null}
    </span>
  );
}

function ShowMore({ total, shown, onToggle, expanded, noun }: { total: number; shown: number; onToggle: () => void; expanded: boolean; noun: string }) {
  if (total <= shown && !expanded) return null;
  return (
    <button type="button" className="mt-2 text-xs font-medium text-accent hover:underline" onClick={onToggle} aria-expanded={expanded}>
      {expanded ? "Show fewer" : `Show all ${fmtInt(total)} ${noun}`}
    </button>
  );
}

// ---------------------------------------------------------------- references
export function ReferencesBlock({ kb, p, linkFor }: { kb: KB; p: Paper; linkFor: (id: string) => string }) {
  const { rows, fromSummary } = keyReferences(kb, p);
  const foundations = foundationsCited(kb, p);
  const [allF, setAllF] = useState(false);
  const fShown = allF ? foundations : foundations.slice(0, 6);
  return (
    <div className="grid gap-6">
      <div>
        <h4 className="mb-2 text-xs font-semibold text-ink-2">
          Key references{fromSummary ? " named in the summary" : " (flagged in the citation data)"}
        </h4>
        {rows.length ? (
          <ol className="grid gap-3">
            {rows.map((r, i) => (
              <li key={`${r.title}-${i}`} className="grid gap-1">
                <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                  <RefTitle kb={kb} r={r} linkFor={linkFor} />
                  {r.year ? <span className="tnum text-xs text-ink-3">{r.year}</span> : null}
                  <IntentStance intent={r.intent} stance={r.stance} />
                </div>
                {r.why ? <p className="max-w-[72ch] text-xs leading-relaxed text-ink-2">{r.why}</p> : null}
              </li>
            ))}
          </ol>
        ) : (
          <p className="text-[0.8125rem] text-ink-3">No key references recorded{p.summary ? "" : " (no full-paper summary yet)"}.</p>
        )}
      </div>
      <div>
        <h4 className="mb-2 text-xs font-semibold text-ink-2">Foundations it cites <span className="font-normal text-ink-3">({fmtInt(foundations.length)}{p.ref_count ? ` of ${fmtInt(p.ref_count)} references` : ""})</span></h4>
        {foundations.length ? (
          <>
            <ul className="grid gap-1.5">
              {fShown.map(({ work: w, intent, stance, key }) => (
                <li key={w.key} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-[0.8125rem]">
                  <Link to={w.in_kb && kb.paperById.has(w.in_kb) ? linkFor(w.in_kb) : workHref(w.key)} preventScrollReset className="link min-w-0">{w.title}</Link>
                  <span className="tnum text-xs text-ink-3">{[w.year, w.venue].filter(Boolean).join(" · ")}</span>
                  <span className="tnum text-xs text-ink-3" title="How many KB papers cite this work">cited by {fmtInt(w.kb_in_degree)} KB papers</span>
                  {key ? <span className="chip h-5 text-2xs" title="Flagged as a key reference">Key</span> : null}
                  <IntentStance intent={intent} stance={stance} />
                </li>
              ))}
            </ul>
            <ShowMore total={foundations.length} shown={6} expanded={allF} onToggle={() => setAllF((x) => !x)} noun="foundations" />
          </>
        ) : (
          <p className="text-[0.8125rem] text-ink-3">None of the shared foundation works are among its resolved references.</p>
        )}
      </div>
    </div>
  );
}

function RefTitle({ kb, r, linkFor }: { kb: KB; r: ReturnType<typeof keyReferences>["rows"][number]; linkFor: (id: string) => string }) {
  const title = r.title || "Untitled reference";
  if (r.target?.kind === "paper") {
    const q = kb.paperById.get(r.target.id);
    return (
      <span className="inline-flex flex-wrap items-baseline gap-1.5">
        <Link to={linkFor(r.target.id)} preventScrollReset className="link text-[0.8125rem] font-medium">{title}</Link>
        {q ? <span className="chip h-5 text-2xs" title="This reference is itself in the knowledge base">In KB · <ScoreBadge score={q.judgment.score} variant="number" size="sm" /></span> : null}
      </span>
    );
  }
  if (r.target?.kind === "work") {
    return <Link to={workHref(r.target.key)} className="link text-[0.8125rem] font-medium" title="Open in Foundations">{title}</Link>;
  }
  return <span className="text-[0.8125rem] font-medium text-ink">{title}</span>;
}

// ---------------------------------------------------------------- KB paper lists
export function PaperList({ kb, ids, linkFor, empty, noun }: { kb: KB; ids: string[]; linkFor: (id: string) => string; empty: string; noun: string }) {
  const [all, setAll] = useState(false);
  const papers = [...new Set(ids)].map((id) => kb.paperById.get(id)).filter((q): q is Paper => Boolean(q))
    .sort((a, b) => b.judgment.score - a.judgment.score || (b.pub_date ?? "").localeCompare(a.pub_date ?? ""));
  if (!papers.length) return <p className="text-[0.8125rem] text-ink-3">{empty}</p>;
  const shown = all ? papers : papers.slice(0, 6);
  return (
    <>
      <ul className="grid gap-2">
        {shown.map((q) => (
          <li key={q.id} className="grid grid-cols-[auto_1fr] items-baseline gap-x-2">
            <ScoreBadge score={q.judgment.score} variant="number" size="sm" judge={q.judgment.judge} />
            <div className="min-w-0">
              <Link to={linkFor(q.id)} preventScrollReset className="link text-[0.8125rem]">{q.title}</Link>
              <p className="truncate text-xs text-ink-3">{q.venue}{q.judgment.variants.length ? ` · ${q.judgment.variants.map(variantCode).join(", ")}` : ""}</p>
            </div>
          </li>
        ))}
      </ul>
      <ShowMore total={papers.length} shown={6} expanded={all} onToggle={() => setAll((x) => !x)} noun={noun} />
    </>
  );
}

// ---------------------------------------------------------------- similar papers
export function SimilarList({ kb, hits, linkFor }: { kb: KB; hits: SimilarHit[]; linkFor: (id: string) => string }) {
  if (!hits.length) return <p className="text-[0.8125rem] text-ink-3">No other paper shares enough datasets, foundations or variants with this one.</p>;
  return (
    <ul className="grid gap-3">
      {hits.map((h) => {
        const parts: string[] = [];
        if (h.shared.datasets.length) parts.push(`${h.shared.datasets.length} dataset${h.shared.datasets.length > 1 ? "s" : ""}`);
        if (h.shared.refs.length) parts.push(`${h.shared.refs.length} foundation${h.shared.refs.length > 1 ? "s" : ""}`);
        if (h.shared.variants.length) parts.push(`${h.shared.variants.length} variant${h.shared.variants.length > 1 ? "s" : ""}`);
        if (h.shared.family) parts.push("method family");
        const tip = [
          h.shared.datasets.length ? `Datasets: ${h.shared.datasets.join(", ")}` : "",
          h.shared.refs.length ? `Foundations: ${h.shared.refs.map((k) => truncate(kb.workByKey.get(k)?.title ?? k, 60)).join("; ")}` : "",
          h.shared.variants.length ? `Variants: ${h.shared.variants.map((v) => kb.variantByKey.get(v)?.label ?? v).join(", ")}` : "",
        ].filter(Boolean).join("\n");
        const pct = Math.round(h.score * 100);
        return (
          <li key={h.paper.id} className="grid grid-cols-[auto_1fr] items-baseline gap-x-2">
            <ScoreBadge score={h.paper.judgment.score} variant="number" size="sm" judge={h.paper.judgment.judge} />
            <div className="min-w-0">
              <Link to={linkFor(h.paper.id)} preventScrollReset className="link text-[0.8125rem]">{h.paper.title}</Link>
              <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-xs text-ink-3" title={tip}>
                <span className="inline-flex items-center gap-1.5">
                  <span className="relative inline-block h-1.5 w-10 overflow-hidden rounded-sm bg-subtle" aria-hidden="true">
                    <span className="absolute inset-y-0 left-0 rounded-sm bg-accent" style={{ width: `${Math.max(4, pct)}%` }} />
                  </span>
                  <span className="tnum">{pct}% overlap</span>
                </span>
                <span>shares {parts.join(", ")}</span>
              </p>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
