// /about: how the data is produced (pipeline), models, relevance rubric, coverage,
// caveats and provenance. Numbers come from meta.json; the prose describes the
// papermine pipeline (pm ingest -> triage -> screen -> judge -> fetch -> summarize -> cite -> dashboard).
import { Link } from "react-router";
import { ExternalLink, PageHeader, ScoreBadge, Section } from "../components/index.ts";
import { useData } from "../data/index.ts";
import { libraryHref } from "../lib/urlState.ts";
import { fmtDateTime, fmtInt, venueKindLabel } from "../lib/format.ts";
import { SCORE_DESCRIPTION } from "../lib/labels.ts";
import type { Meta, Score } from "../types.ts";

const STEPS: { title: string; body: string; who: string; cmd: string }[] = [
  {
    title: "Collect the venues",
    body: "Titles, authors, abstracts and links for every paper of each venue edition are ingested into a local SQLite corpus. ACL-family venues (ACL, EMNLP, NAACL, EACL, COLING, LREC, TACL and their workshops) come from the ACL Anthology XML; ICML from PMLR; NeurIPS and ICLR from their proceedings sites; COLM and others from the conferences' public paper dumps, with OpenReview filling in abstracts that a dump leaves out.",
    who: "ACL Anthology XML, PMLR, proceedings sites, conference dumps, OpenReview",
    cmd: "pm ingest",
  },
  {
    title: "Semantic triage of every paper",
    body: "glm-5.3-flash reads every paper in the corpus, 60 per request as title plus abstract, at its deepest thinking setting. There is no keyword filter in front of it: it judges by meaning and returns a 0-3 score, the matching variants and a one-line reason for each paper it considers relevant. Venues that publish only titles are read 120 titles per request; the papers flagged there get their abstract fetched and are read again.",
    who: "glm-5.3-flash via Ollama Cloud, thinking: max",
    cmd: "pm triage",
  },
  {
    title: "Keyword cross-check",
    body: "A full-text keyword search (SQLite FTS5) with one vocabulary per topic variant, plus the names of known datasets and methods, runs alongside as a recall check. It decides nothing: keyword hits that glm rejected still go to the final judgment, so a paper one channel misses can be caught by the other.",
    who: "SQLite FTS5, porter stemming",
    cmd: "pm screen, pm triage --audit",
  },
  {
    title: "Final relevance judgment",
    body: "Claude judges every candidate (each paper glm flagged, plus the keyword hits glm rejected) against a written rubric and scores three dimensions from 0 to 3: D (does it introduce or use a claim verification dataset), M (is its method claim, evidence, verdict over scientific evidence) and F (is it an end-to-end verification system). The final score follows from those and from whether the evidence is scientific. A first judge sees only the title and abstract; a second, skeptical reviewer also sees glm's opinion and the keyword hits and corrects clear errors. Borderline papers (relevant but not judged with high confidence, or where glm and the judgment disagree about relevance) are re-decided by a panel of three independent judges, and the median vote is kept. The judgments are committed to the repository and imported, so every score is reviewable.",
    who: "claude-opus-5-5, rubric below",
    cmd: "pm judge export / pm judge import",
  },
  {
    title: "Full-paper summaries",
    body: "For papers scored 2 or 3, the PDF is downloaded from the venue, arXiv or another open-access copy, kept in a private Cloudflare R2 bucket that only the owner can open after signing in through Cloudflare Access (never public), converted to text, and summarised by glm-5.3-flash into a fixed structure: TL;DR, problem, contribution, methodology, method family, pipeline stages, datasets with their role (new, existing or curated), frameworks, results, limitations and key references with intent and stance. When no PDF is available the summary is written from the abstract and marked as such.",
    who: "glm-5.3-flash, up to 110k characters of body text",
    cmd: "pm fetch, pm summarize",
  },
  {
    title: "Citations and foundations",
    body: "Each relevant paper is matched to OpenAlex by DOI or title, with Semantic Scholar as a fallback, and its reference list is stored. Works cited by at least three relevant papers (or two, when a summary flagged them as a key reference) become foundations. Citations between papers in the knowledge base become the edges of the citation map.",
    who: "OpenAlex, Semantic Scholar",
    cmd: "pm cite",
  },
  {
    title: "Export and publish",
    body: "The database is exported to plain JSON files. At build time a script computes the citation-map layout (Louvain communities, ForceAtlas2 positions) so the map looks the same on every visit. On every push to main, GitHub Actions builds this static site and deploys it to Cloudflare Workers; there is no server and no database behind it.",
    who: "GitHub Actions, Cloudflare Workers static assets",
    cmd: "pm dashboard, npm run build",
  },
];

export default function About() {
  const kb = useData();
  const m = kb.meta;
  return (
    <div className="page">
      <PageHeader
        title="How this dashboard is made"
        lede={`papermine gathers 2025-2026 papers from major NLP and ML venues, finds the ones about ${m.topic.label.toLowerCase()}, and summarises them. This page explains each step, which models are involved, and what to keep in mind when reading the results.`}
      />

      <Section id="funnel" title="From every paper to the relevant few" description={`Counts from the snapshot of ${fmtDateTime(m.generated_at)}.`}>
        <Funnel meta={m} />
      </Section>

      <Section id="pipeline" title="The pipeline, step by step">
        <ol className="grid gap-x-10 gap-y-7 md:grid-cols-2">
          {STEPS.map((s, i) => (
            <li key={s.title} className="grid grid-cols-[28px_1fr] gap-x-3">
              <span aria-hidden="true" className="tnum flex h-7 w-7 items-center justify-center rounded-full border border-line-2 text-xs font-semibold text-ink-2">{i + 1}</span>
              <div>
                <h3 className="text-[0.9375rem] font-semibold leading-7">{s.title}</h3>
                <p className="mt-1 max-w-[68ch] text-[0.8125rem] leading-relaxed text-ink-2">{s.body}</p>
                <p className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-3">
                  <span>{s.who}</span>
                  <code className="font-mono text-[0.6875rem] text-ink-2">{s.cmd}</code>
                </p>
              </div>
            </li>
          ))}
        </ol>
      </Section>

      <Section id="live" title="Live search">
        <p className="max-w-[72ch] text-[0.8125rem] leading-relaxed text-ink-2">
          The <Link className="link" to="/live">Live search</Link> page searches the whole corpus for any topic, not only the one this dashboard covers. glm-5.3-flash drafts a topic spec from your words, then reads each paper's title and abstract and scores it 0-3; keyword ranking only decides the order it reads them in, so the likeliest papers arrive first and nothing is dropped. A quick search reads the best few hundred candidates in minutes; a full screening reads every paper, which takes hours at one glm request at a time. glm runs on the owner's computer (<code className="font-mono text-[0.6875rem]">pm live serve</code>), so live search needs the same sign-in as the private PDFs, and on request it writes an 8-aspect digest of a paper from its full text.
        </p>
      </Section>

      <Section id="models" title="Models">
        <dl className="grid max-w-3xl gap-px overflow-hidden rounded-lg border border-line bg-line text-[0.8125rem] sm:grid-cols-3">
          <ModelCell role="Final relevance" model={m.models.judge} note="Curated judgments, committed to the repository" />
          <ModelCell role="Pre-screen" model={m.models.screener} note="Titles and abstracts, advisory only" />
          <ModelCell role="Summaries" model={m.models.summarizer} note="Full text when a PDF is available" />
        </dl>
      </Section>

      <Section id="scores" title="What the scores mean" description="Every paper on this site scored at least 1. Papers scored 0 appear only in the screening audit on the Coverage page.">
        <ul className="grid max-w-4xl gap-2">
          {([3, 2, 1, 0] as Score[]).map((s) => (
            <li key={s} className="grid grid-cols-[132px_1fr] items-baseline gap-3 border-b border-line pb-2 last:border-0">
              <ScoreBadge score={s} size="lg" />
              <span className="text-[0.8125rem] text-ink-2">{SCORE_DESCRIPTION[s]}</span>
            </li>
          ))}
        </ul>
        {m.topic.rubric ? (
          <details className="mt-4 max-w-4xl rounded-lg border border-line">
            <summary className="cursor-pointer px-4 py-2.5 text-[0.8125rem] font-medium">Read the full rubric given to the judge</summary>
            <pre className="overflow-x-auto whitespace-pre-wrap border-t border-line bg-subtle px-4 py-3 font-sans text-[0.8125rem] leading-relaxed text-ink-2">{m.topic.rubric}</pre>
          </details>
        ) : null}
        <p className="mt-3 text-[0.8125rem] text-ink-2">
          The {fmtInt(m.topic.variants.length)} topic variants and their inclusion criteria are listed on the <Link className="link" to="/relevance">Relevance</Link> page.
        </p>
      </Section>

      <Section id="venues" title="Venues covered" description="A paper can only be found if its venue edition was ingested. Per-venue counts are on the Coverage page.">
        <VenueList meta={m} />
      </Section>

      <Section id="caveats" title="Caveats">
        <ul className="grid max-w-[72ch] list-disc gap-2 pl-5 text-[0.8125rem] leading-relaxed text-ink-2 marker:text-ink-3">
          <li><span className="text-ink">Summaries are machine-written.</span> They can misread a paper, miss a dataset or invent a detail. Each one is labelled with its model and date; check the paper before citing anything from it.</li>
          <li><span className="text-ink">Relevance is a judgment, not a fact.</span> Scores follow a written rubric and a reviewer's reading of the abstract (and sometimes the full text). Where the pre-screen disagreed with the final score, both are shown.</li>
          <li><span className="text-ink">Recall is bounded by the vocabulary and the venues.</span> A relevant paper that uses none of the search terms, or appeared at a venue that was not ingested, is missing. Venues without abstracts are searched by title until abstracts are fetched.</li>
          <li><span className="text-ink">Citation data lags.</span> OpenAlex and Semantic Scholar index recent papers late and sometimes miss references, so citation counts for 2026 papers are undercounts.</li>
          <li><span className="text-ink">Dataset names are normalised.</span> Spelling variants are merged with an alias list, but distinct datasets with similar names (SciFact and SciFact-Open) are kept apart, and an unusual name may still be split.</li>
        </ul>
      </Section>

      <Section id="provenance" title="Sources, licences and privacy">
        <ul className="grid max-w-[72ch] list-disc gap-2 pl-5 text-[0.8125rem] leading-relaxed text-ink-2 marker:text-ink-3">
          <li>PDFs are not public here. Papers with a private copy show an <span className="font-medium text-ink">Open PDF</span> button (and a PDF chip in lists); it opens only after signing in through Cloudflare Access with <span className="font-medium text-ink">Sign in for PDFs</span> at the top of the page. Every paper also links to its public page at the venue, its DOI, arXiv or OpenReview entry.</li>
          <li>Titles, authors and abstracts come from the venues' public proceedings and remain under their original licences. Summaries and judgments are generated descriptions of those papers.</li>
          <li>This site makes no requests to other servers and sets no cookies of its own; signing in for the PDFs sets Cloudflare Access's session cookie. Your theme, pinned papers and last-visit time are kept in your browser's local storage and never leave it.</li>
        </ul>
        <h3 className="mb-2 mt-6 text-sm font-semibold">Download the data</h3>
        <p className="mb-2 max-w-[72ch] text-[0.8125rem] text-ink-2">The whole site is built from these files. They follow a versioned schema (currently {m.schema}).</p>
        <ul className="flex flex-wrap gap-2">
          {["meta.json", "papers.json", "works.json", "edges.json", "datasets.json", "screening.json", "graph.json"].map((f) => (
            <li key={f}><a className="chip font-mono" href={`${import.meta.env.BASE_URL}data/${f}`} download>{f}</a></li>
          ))}
        </ul>
        <p className="mt-6 text-[0.8125rem] text-ink-2">
          Source code: <ExternalLink href="https://github.com/zhen-qian101/papermine">github.com/zhen-qian101/papermine</ExternalLink>
        </p>
      </Section>
    </div>
  );
}

function ModelCell({ role, model, note }: { role: string; model: string; note: string }) {
  return (
    <div className="bg-surface px-4 py-3">
      <dt className="text-xs text-ink-3">{role}</dt>
      <dd className="mt-0.5 font-mono text-[0.8125rem] font-medium text-ink">{model}</dd>
      <dd className="mt-1 text-xs text-ink-2">{note}</dd>
    </div>
  );
}

function Funnel({ meta }: { meta: Meta }) {
  const stages = meta.funnel.length
    ? meta.funnel
    : [
        { stage: "Corpus", count: meta.counts.corpus },
        { stage: "Candidates", count: meta.counts.candidates },
        { stage: "Pre-screened", count: meta.counts.llm_screened },
        { stage: "Judged", count: meta.counts.judged },
        { stage: "Relevant (score 2-3)", count: meta.counts.score3 + meta.counts.score2 },
        { stage: "Summarized", count: meta.counts.summarized },
      ];
  const max = Math.max(1, ...stages.map((s) => s.count));
  // log scale: the funnel spans four orders of magnitude
  const w = (n: number) => (n <= 0 ? 0 : Math.max(1.5, (Math.log10(n + 1) / Math.log10(max + 1)) * 100));
  return (
    <div className="max-w-4xl">
      <ol className="grid gap-1.5">
        {stages.map((s, i) => (
          <li key={`${s.stage}-${i}`} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 sm:grid-cols-[220px_minmax(0,1fr)_72px]">
            <div className="min-w-0">
              <p className="truncate text-[0.8125rem] font-medium text-ink">{s.stage}</p>
              {s.note ? <p className="truncate text-xs text-ink-3" title={s.note}>{s.note}</p> : null}
            </div>
            <div className="order-3 col-span-2 h-5 rounded-sm bg-subtle sm:order-none sm:col-span-1" aria-hidden="true">
              <div className="h-full rounded-sm" style={{ width: `${w(s.count)}%`, background: `var(--seq-${Math.min(6, 2 + Math.round((i / Math.max(1, stages.length - 1)) * 4))})` }} />
            </div>
            <p className="tnum text-right text-[0.9375rem] font-semibold text-ink">{fmtInt(s.count)}</p>
          </li>
        ))}
      </ol>
      <p className="mt-2 text-2xs text-ink-3">Bar length uses a logarithmic scale.</p>
    </div>
  );
}

function VenueList({ meta }: { meta: Meta }) {
  const fams: ("nlp" | "ml")[] = ["nlp", "ml"];
  return (
    <div className="grid max-w-4xl gap-4 sm:grid-cols-2">
      {fams.map((f) => {
        const vs = meta.venues.filter((v) => v.family === f).sort((a, b) => b.year - a.year || a.label.localeCompare(b.label));
        if (!vs.length) return null;
        return (
          <div key={f}>
            <h3 className="mb-2 text-xs font-medium text-ink-3">{f === "nlp" ? "Natural language processing" : "Machine learning"}</h3>
            <ul className="flex flex-wrap gap-1.5">
              {vs.map((v) => (
                <li key={v.key}>
                  <Link to={libraryHref({ venue: [v.key] })} className="chip" title={`${venueKindLabel(v)}, ${fmtInt(v.papers)} papers ingested`}>
                    <span className="font-medium text-ink">{v.label}</span>
                    {v.kind !== "conference" ? <span className="text-ink-3">{v.kind}</span> : null}
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        );
      })}
    </div>
  );
}
