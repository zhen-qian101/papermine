// Paper detail: the body of the drawer (?sel=<id>, mode="drawer") and of the
// full page /paper/:id (mode="page"). Order follows how people triage a paper:
// what it is (TL;DR), why it is here (judgment), what it does (structured AI
// summary), what it builds on (references), where it sits (citations, mini graph,
// similar papers), and where the data came from (provenance).
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { AIProvenance, ExternalLink, IconCopy, PdfButton, PinButton, ScoreBadge, VenueChip } from "../../components/index.ts";
import { useData } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { copyText, toBibtexEntry } from "../../lib/export.ts";
import { fmtAuthors, fmtDate, fmtInt, paperLinks } from "../../lib/format.ts";
import { variantCode } from "../../lib/labels.ts";
import { compareHref, paperHref, usePaperSelection, workHref } from "../../lib/urlState.ts";
import type { Paper } from "../../types.ts";
import { BlockTitle, DatasetsBlock, MethodsBlock, PaperList, Prose, ReferencesBlock, SimilarList } from "./blocks.tsx";
import { JudgmentCard } from "./JudgmentCard.tsx";
import { MiniGraph } from "./MiniGraph.tsx";
import { neighborhood, similarPapers, txt } from "./related.ts";

export interface PaperDetailProps {
  paper: Paper;
  mode: "drawer" | "page";
}

export default function PaperDetail(props: PaperDetailProps) {
  // keyed so per-paper UI state (expanded lists, copy feedback) resets on navigation
  return <Detail key={props.paper.id} {...props} />;
}

function scrollParent(el: HTMLElement | null): HTMLElement | null {
  for (let n = el?.parentElement ?? null; n; n = n.parentElement) {
    const oy = getComputedStyle(n).overflowY;
    if (oy === "auto" || oy === "scroll") return n;
  }
  return null;
}

const SECTIONS = [
  { id: "summary", label: "Summary" },
  { id: "relevance", label: "Relevance" },
  { id: "content", label: "Datasets & methods" },
  { id: "references", label: "References" },
  { id: "citations", label: "Citations" },
  { id: "similar", label: "Similar" },
] as const;

function Detail({ paper: p, mode }: PaperDetailProps) {
  const kb = useData();
  const rootRef = useRef<HTMLElement>(null);
  const prefix = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const { hrefFor } = usePaperSelection();
  const linkFor = mode === "drawer" ? hrefFor : paperHref;
  const similar = useMemo(() => similarPapers(kb, p, 6), [kb, p]);
  const hood = useMemo(() => neighborhood(kb, p, 24), [kb, p]);
  const s = p.summary;
  // the private copy gets its own button; these are the public sources
  const links = paperLinks(p, { privateCopy: false });
  const H = mode === "page" ? "h1" : "h2";

  // a new paper opened inside the drawer starts at the top
  useEffect(() => {
    if (mode !== "drawer") return;
    const sp = scrollParent(rootRef.current);
    if (sp) sp.scrollTop = 0;
  }, [mode]);

  const jump = (id: string) => {
    document.getElementById(`${prefix}-${id}`)?.scrollIntoView({ block: "start", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  };

  return (
    <article
      ref={rootRef}
      className={cx(mode === "drawer" ? "px-5 pb-12 pt-5 sm:px-6" : "pb-6")}
      style={{ ["--pm-jump" as string]: mode === "drawer" ? "52px" : "104px" }}
      aria-labelledby={`${prefix}-title`}
    >
      {/* ---------------------------------------------------------------- header */}
      <header>
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
          <ScoreBadge score={p.judgment.score} judge={p.judgment.judge} />
          <span aria-hidden="true" className="h-3 w-px bg-line" />
          <VenueChip venueKey={p.venue_key} label={p.venue} tier={p.tier} />
          <span className="tnum text-xs text-ink-3">{fmtDate(p.pub_date, p.year ? String(p.year) : "Date unknown")}</span>
          {p.track && p.track.toLowerCase() !== (p.tier ?? "").toLowerCase() ? <span className="text-xs text-ink-3">· {p.track}</span> : null}
        </div>
        <H id={`${prefix}-title`} className={cx("mt-3 font-semibold leading-snug tracking-[-0.01em]", mode === "page" ? "text-[1.625rem]" : "text-xl")}>{p.title}</H>
        <p className="mt-1.5 text-[0.8125rem] text-ink-2">{fmtAuthors(p.authors, mode === "page" ? 12 : 8)}</p>
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[0.8125rem]">
          {links.length ? links.map((l) => <ExternalLink key={l.href} href={l.href}>{l.label}</ExternalLink>) : <span className="text-xs text-ink-3">No outbound links in the data.</span>}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <PdfButton pdfKey={p.pdf_key} />
          <CopyBibtex p={p} />
          {similar.length ? (
            <Link className="btn" to={compareHref([p.id, ...similar.slice(0, 2).map((h) => h.paper.id)])} title="Compare side by side with the two most similar papers">Compare with similar</Link>
          ) : null}
          {mode === "page" ? <PinButton id={p.id} withLabel className="btn border-line-2" /> : null}
        </div>
      </header>

      <nav aria-label="Sections of this paper" className={cx("sticky z-[5] -mx-1 mt-5 flex gap-1 overflow-x-auto border-b border-line bg-surface px-1 py-1.5", mode === "drawer" ? "top-0" : "top-[var(--topbar-h)]")}>
        {SECTIONS.map((sec) => (
          <button key={sec.id} type="button" className="shrink-0 rounded px-2 py-1 text-xs text-ink-2 hover:bg-subtle hover:text-ink" onClick={() => jump(sec.id)}>{sec.label}</button>
        ))}
      </nav>

      {/* ---------------------------------------------------------------- summary */}
      <Block id={`${prefix}-summary`} title="Summary" aside={s ? <AIProvenance model={s.model} date={s.created_at} detail={s.level === "fulltext" ? "from full text" : "from abstract only"} /> : null}>
        {s ? (
          <>
            {txt(s.tldr) ? (
              <p className="max-w-[72ch] rounded-lg bg-subtle px-3.5 py-2.5 text-[0.9375rem] leading-relaxed text-ink">
                <span className="mr-1.5 text-2xs font-semibold text-ink-3">TL;DR</span>{txt(s.tldr)}
              </p>
            ) : null}
            <div className="mt-4">
              <Prose title="Contribution" text={s.contribution} />
              <Prose title="Problem" text={s.problem} />
              <Prose title="Methodology" text={s.methodology} />
              <Prose title="Results" text={s.results} />
              <Prose title="Limitations" text={s.limitations} />
            </div>
            {p.abstract ? (
              <details className="mt-4 group">
                <summary className="cursor-pointer text-xs font-medium text-ink-2 hover:text-ink">Original abstract</summary>
                <p className="mt-1.5 max-w-[72ch] text-[0.8125rem] leading-relaxed text-ink-2">{p.abstract}</p>
              </details>
            ) : null}
          </>
        ) : (
          <>
            <p className="mb-3 rounded-lg border border-dashed border-line-2 px-3.5 py-2.5 text-[0.8125rem] text-ink-2">
              No AI summary yet. Full-paper summaries are written for papers scored 2 or 3 once a PDF can be fetched{p.judgment.score < 2 ? "; this paper is scored below 2" : ""}.
            </p>
            {p.abstract ? (
              <div>
                <h4 className="text-xs font-semibold text-ink-2">Abstract</h4>
                <p className="mt-1 max-w-[72ch] text-[0.875rem] leading-relaxed text-ink">{p.abstract}</p>
              </div>
            ) : <p className="text-[0.8125rem] text-ink-3">The venue did not provide an abstract.</p>}
          </>
        )}
      </Block>

      {/* ---------------------------------------------------------------- judgment */}
      <Block id={`${prefix}-relevance`} title="Why it is in the knowledge base">
        <JudgmentCard p={p} />
      </Block>

      {/* ---------------------------------------------------------------- datasets and methods */}
      <Block id={`${prefix}-content`} title="Datasets, methods and tools" aside={s ? <span className="text-2xs text-ink-3">Extracted by {s.model}{p.datasets.some((d) => d.role === "unknown") ? " and from the relevance judgment" : ""}</span> : null}>
        <DatasetsBlock kb={kb} p={p} />
        <div className="mt-4"><MethodsBlock p={p} /></div>
      </Block>

      {/* ---------------------------------------------------------------- references */}
      <Block id={`${prefix}-references`} title="What it builds on">
        <ReferencesBlock kb={kb} p={p} linkFor={linkFor} />
      </Block>

      {/* ---------------------------------------------------------------- citations */}
      <Block id={`${prefix}-citations`} title="Citations inside the knowledge base" aside={<span className="text-2xs text-ink-3">{fmtInt(p.cites.length)} cited · {fmtInt(p.cited_by.length)} citing</span>}>
        <MiniGraph
          centerLabel={p.authors.length ? `${(p.authors[0] ?? "").trim().split(/\s+/).pop() ?? ""} ${p.year || ""}`.trim() : "This paper"}
          centerScore={p.judgment.score}
          nodes={hood.nodes}
          hidden={hood.hidden}
          paperHref={linkFor}
          workHref={workHref}
        />
        <div className="mt-5 grid gap-6 md:grid-cols-2">
          <div>
            <h4 className="mb-2 text-xs font-semibold text-ink-2">Cites ({fmtInt(new Set(p.cites).size)})</h4>
            <PaperList kb={kb} ids={p.cites} linkFor={linkFor} empty="Cites no other paper in the knowledge base." noun="papers" />
          </div>
          <div>
            <h4 className="mb-2 text-xs font-semibold text-ink-2">Cited by ({fmtInt(new Set(p.cited_by).size)})</h4>
            <PaperList kb={kb} ids={p.cited_by} linkFor={linkFor} empty="Not cited by other papers in the knowledge base yet." noun="papers" />
          </div>
        </div>
      </Block>

      {/* ---------------------------------------------------------------- similar */}
      <Block id={`${prefix}-similar`} title="Similar papers" aside={<span className="text-2xs text-ink-3">Overlap of datasets, foundations, variants and method family</span>}>
        <SimilarList kb={kb} hits={similar} linkFor={linkFor} />
      </Block>

      {/* ---------------------------------------------------------------- provenance */}
      <footer className="mt-8 border-t border-line pt-4 text-xs text-ink-3">
        <h3 className="mb-2 text-xs font-semibold text-ink-2">Provenance</h3>
        <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[9rem_1fr]">
          <dt>Paper id</dt><dd className="id break-all">{p.id}</dd>
          <dt>Added</dt><dd className="tnum text-ink-2">{fmtDate(p.added_at)}</dd>
          <dt>Final judgment</dt><dd className="text-ink-2">{p.judgment.judge}, {p.judgment.pass === "fulltext" ? "full text" : "abstract"}{p.judgment.judged_at ? `, ${fmtDate(p.judgment.judged_at)}` : ""}</dd>
          {p.llm_judgment ? <><dt>Pre-screen</dt><dd className="text-ink-2">{p.llm_judgment.judge}{p.llm_judgment.judged_at ? `, ${fmtDate(p.llm_judgment.judged_at)}` : ""}</dd></> : null}
          <dt>Summary</dt><dd className="text-ink-2">{s ? `${s.model}, ${s.level === "fulltext" ? "full text" : "abstract only"}, ${fmtDate(s.created_at)}` : "none"}</dd>
          <dt>Keyword screen</dt>
          <dd className="text-ink-2">
            provisional score {p.screen.provisional}
            {p.screen.variant_hits.length ? `; variant hits ${p.screen.variant_hits.map(variantCode).join(", ")}` : ""}
            {p.screen.name_hits.length ? `; names ${p.screen.name_hits.join(", ")}` : ""}
          </dd>
          <dt>References resolved</dt><dd className="tnum text-ink-2">{p.ref_count === null ? "not resolved" : fmtInt(p.ref_count)}</dd>
        </dl>
        <p className="mt-3">AI-written text can be wrong. Check claims against the paper itself. The private PDF copy opens only for the owner after signing in through Cloudflare Access; otherwise use the links to the source.</p>
      </footer>
    </article>
  );
}

function Block({ id, title, aside, children }: { id: string; title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section id={id} className="mt-7 scroll-mt-[var(--pm-jump)]" aria-label={title}>
      <BlockTitle aside={aside}>{title}</BlockTitle>
      {children}
    </section>
  );
}

function CopyBibtex({ p }: { p: Paper }) {
  const [state, setState] = useState<"idle" | "ok" | "fail">("idle");
  useEffect(() => {
    if (state === "idle") return;
    const t = window.setTimeout(() => setState("idle"), 2000);
    return () => window.clearTimeout(t);
  }, [state]);
  return (
    <button type="button" className="btn" onClick={async () => setState((await copyText(toBibtexEntry(p))) ? "ok" : "fail")} aria-live="polite">
      <IconCopy size={14} />
      {state === "ok" ? "Copied" : state === "fail" ? "Copy failed" : "Copy BibTeX"}
    </button>
  );
}
