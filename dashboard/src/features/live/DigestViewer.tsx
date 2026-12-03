// Side panel with a paper's 8-aspect digest (task, contribution, datasets,
// methodology, baselines, metrics, results, limitations), each aspect with its
// verbatim evidence quote and the result of checking that quote against the text.
// The digest JSON is open-ended (shared/live.ts): parseDigest() reads the known
// aspects and ignores the rest. All of it is glm output: rendered as text only.
import { useEffect } from "react";
import type { PaperMeta, Spec } from "../../../shared/live.ts";
import { AIProvenance } from "../../components/Chips.tsx";
import { Drawer } from "../../components/Overlay.tsx";
import { IconExternal, IconWarning } from "../../components/icons.tsx";
import { cx } from "../../lib/cx.ts";
import { fmtAuthors, safeUrl } from "../../lib/format.ts";
import { IconCheck, IconQuote } from "./icons.tsx";
import { digestRescore, noRescoreText, parseDigest, type DigestAspect, type DigestEntry, type EvidenceCheck, type ResultRow } from "./model.ts";
import { loadDigestDoc, useLiveSnapshot } from "./store.ts";
import { LiveScoreBadge, Spinner } from "./ui.tsx";

export interface DigestViewerProps {
  paperId: string | null;
  /** the paper as the search knows it (title, venue) */
  paper: PaperMeta | null;
  /** this search's result row, for the abstract score and the digest re-score */
  row: ResultRow | null;
  spec: Spec | null;
  /** the runner lost this search: its papers get no re-score */
  lost: boolean;
  entry: DigestEntry | undefined;
  onClose: () => void;
}

export function DigestViewer({ paperId, paper, row, spec, lost, entry, onClose }: DigestViewerProps) {
  const snap = useLiveSnapshot();
  const doc = paperId ? snap.digestDocs[paperId] : undefined;
  // with no known status (opened from a link) ask anyway: a digest is stored once for every search
  useEffect(() => {
    if (paperId && (!entry || entry.status === "done")) void loadDigestDoc(paperId);
  }, [paperId, entry]);

  const title = paper?.title ?? paperId ?? "";
  return (
    <Drawer open={paperId !== null} onClose={onClose} label={`Digest of ${title}`} title="8-aspect digest" width={760}>
      {paperId ? (
        <article className="px-5 py-4 sm:px-6">
          <header>
            <h2 className="text-[1.0625rem] font-semibold leading-snug">
              {safeUrl(paper?.url) ? (
                <a href={safeUrl(paper?.url) ?? undefined} target="_blank" rel="noopener noreferrer" className="hover:text-accent hover:underline">
                  {title}<IconExternal size={12} className="ml-1 inline align-[-1px] opacity-60" /><span className="sr-only"> (opens in a new tab)</span>
                </a>
              ) : title}
            </h2>
            {paper ? <p className="mt-0.5 text-xs text-ink-2">{[paper.venue, paper.year ?? null, paper.authors?.length ? fmtAuthors(paper.authors) : null].filter(Boolean).join(" · ")}</p> : null}
          </header>

          {row ? <Scores row={row} spec={spec} lost={lost} /> : null}

          {doc?.doc ? (
            <DigestBody digest={doc.doc.digest} meta={doc.doc.meta} level={entry?.level ?? null} />
          ) : doc?.loading ? (
            <p className="mt-4 flex items-center gap-2 text-[0.8125rem] text-ink-2" role="status"><Spinner size={14} /> Loading the digest…</p>
          ) : entry && entry.status !== "done" && entry.status !== "failed" ? (
            <p className="mt-4 flex items-center gap-2 text-[0.8125rem] text-ink-2" role="status"><Spinner size={14} /> The digest is not ready yet ({entry.status}).</p>
          ) : doc?.error ? (
            <p className="mt-4 rounded-md border border-line bg-danger-soft px-3 py-2 text-[0.8125rem]">Could not load the digest: {doc.error.message}</p>
          ) : entry?.status === "failed" ? (
            <p className="mt-4 text-[0.8125rem] text-ink-2">The digest failed{entry.reason ? `: ${entry.reason}` : ""}. Use “Try again” in the list.</p>
          ) : (
            <p className="mt-4 text-[0.8125rem] text-ink-2">This paper has no digest yet.</p>
          )}
        </article>
      ) : null}
    </Drawer>
  );
}

function Scores({ row, spec, lost }: { row: ResultRow; spec: Spec | null; lost: boolean }) {
  const re = digestRescore(row);
  return (
    <dl className="mt-3 grid gap-2 rounded-md border border-line px-3 py-2 text-[0.8125rem] sm:grid-cols-2">
      <div>
        <dt className="text-xs text-ink-3">glm from the {row.input === "title" ? "title only" : "title and abstract"}</dt>
        <dd className="mt-1 flex items-start gap-2"><LiveScoreBadge score={row.score} spec={spec} source={row.input === "title" ? "title" : "abstract"} withLabel /></dd>
        <dd className="mt-1 text-ink-2">{row.why}</dd>
      </div>
      <div>
        <dt className="text-xs text-ink-3">glm from the digest (re-score)</dt>
        {re.kind === "scored" ? (
          <>
            <dd className="mt-1"><LiveScoreBadge score={re.score} spec={spec} source="digest" withLabel /></dd>
            {re.why ? <dd className="mt-1 text-ink-2">{re.why}</dd> : null}
          </>
        ) : re.kind === "unscored" ? (
          <>
            <dd className="mt-1 flex items-center gap-1.5 text-ink"><IconWarning size={14} className="shrink-0 text-warn" />{re.text}.</dd>
            {re.why ? <dd className="mt-1 text-ink-2">{re.why}</dd> : null}
          </>
        ) : <dd className="mt-1 text-ink-3">{noRescoreText(lost)}</dd>}
      </div>
    </dl>
  );
}

function DigestBody({ digest, meta, level }: { digest: unknown; meta: unknown; level: "fulltext" | "abstract" | null }) {
  const d = parseDigest(digest, meta, level);
  return (
    <div className="mt-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className={cx("chip", d.level === "abstract" ? "border-warn-line text-warn" : "")}>
          {d.level === "fulltext" ? "From full text" : d.level === "abstract" ? "Abstract only: no PDF text was available" : "Source text unknown"}
        </span>
        <AIProvenance model={d.model ?? "glm-5.3-flash"} date={d.created} />
        {d.paperType ? <span className="chip">{d.paperType}</span> : null}
      </div>
      {d.coverage.length ? <p className="mt-2 text-xs text-ink-3">Coverage: {d.coverage.join("; ")}.</p> : null}
      {d.tldr ? <p className="mt-3 max-w-[80ch] text-[0.9375rem] leading-relaxed text-ink">{d.tldr}</p> : null}
      {d.areas.length ? (
        <ul className="mt-2 flex flex-wrap gap-1" aria-label="Research areas">{d.areas.map((a) => <li key={a} className="chip">{a}</li>)}</ul>
      ) : null}

      <ol className="mt-4 grid gap-4">
        {d.aspects.map((a) => <AspectBlock key={a.key} a={a} />)}
      </ol>

      {d.references.length ? (
        <section className="mt-5">
          <h3 className="text-[0.8125rem] font-semibold">Key references</h3>
          <ul className="mt-1.5 grid gap-1 text-[0.8125rem] text-ink-2">
            {d.references.map((r, i) => (
              <li key={i}><span className="text-ink">{r.title}</span>{r.year ? ` (${r.year})` : ""}{r.note ? <span className="text-ink-3"> · {r.note}</span> : null}</li>
            ))}
          </ul>
        </section>
      ) : null}
      <p className="mt-5 text-xs text-ink-3">Written by glm from the paper's text. Quotes are checked against the extracted text; a missing quote means the claim above it is unverified.</p>
    </div>
  );
}

const CHECK_TEXT: Record<EvidenceCheck, string> = {
  exact: "Quote found verbatim in the text",
  approx: "Quote found approximately (small differences)",
  missing: "Quote not found in the text: treat this aspect as unverified",
};

function ItemList({ items }: { items: string[] }) {
  // short names read best as chips; sentences as a plain list
  return items.every((it) => it.length <= 48) ? (
    <ul className="flex flex-wrap gap-1">{items.map((it, i) => <li key={i} className="chip h-auto min-h-[22px] whitespace-normal py-0.5">{it}</li>)}</ul>
  ) : (
    <ul className="grid max-w-[80ch] list-disc gap-0.5 pl-5 text-[0.8125rem] leading-relaxed text-ink-2">{items.map((it, i) => <li key={i}>{it}</li>)}</ul>
  );
}

function AspectBlock({ a }: { a: DigestAspect }) {
  const empty = !a.text && !a.items.length && !a.facts.length && !a.lists.length && !a.table?.rows.length;
  return (
    <li className="grid gap-1">
      <h3 className="text-[0.8125rem] font-semibold text-ink">{a.label}</h3>
      {empty ? <p className="text-[0.8125rem] text-ink-3">Not reported.</p> : null}
      {a.text ? <p className="max-w-[80ch] text-[0.8125rem] leading-relaxed text-ink-2">{a.text}</p> : null}
      {a.facts.length ? (
        <dl className="grid max-w-[80ch] grid-cols-[max-content_1fr] gap-x-3 gap-y-0.5 text-[0.8125rem]">
          {a.facts.map(([k, v]) => (
            <div key={k} className="contents"><dt className="text-ink-3">{k}</dt><dd className="text-ink-2">{v}</dd></div>
          ))}
        </dl>
      ) : null}
      {a.items.length ? <ItemList items={a.items} /> : null}
      {a.lists.map((l) => (
        <div key={l.title} className="grid gap-0.5">
          <h4 className="text-xs font-medium text-ink-3">{l.title}</h4>
          <ItemList items={l.items} />
        </div>
      ))}
      {a.table?.rows.length ? (
        <div className="max-w-full overflow-x-auto">
          <table className="w-full border-collapse text-left text-xs">
            <thead><tr>{a.table.head.map((h) => <th key={h} scope="col" className="border-b border-line px-2 py-1 font-medium text-ink-3">{h}</th>)}</tr></thead>
            <tbody>
              {a.table.rows.map((r, i) => (
                <tr key={i} className="align-top">{r.map((c, j) => <td key={j} className="border-b border-line px-2 py-1 text-ink-2">{c}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {a.evidence ? (
        <figure className="mt-1 max-w-[80ch] rounded-md border-l-2 border-line-2 bg-subtle px-3 py-1.5">
          <blockquote className="flex gap-2 text-xs italic leading-relaxed text-ink-2">
            <IconQuote size={12} className="mt-0.5 shrink-0 not-italic text-ink-3" />
            <span>{a.evidence}</span>
          </blockquote>
          <figcaption className="mt-1"><CheckChip check={a.check} /></figcaption>
        </figure>
      ) : !empty ? <p className="text-xs text-ink-3">No evidence quote given.</p> : null}
    </li>
  );
}

function CheckChip({ check }: { check: EvidenceCheck | null }) {
  if (!check) return <span className="text-2xs text-ink-3">Quote not checked</span>;
  return (
    <span className={cx("inline-flex items-center gap-1 text-2xs", check === "exact" ? "text-ok" : check === "approx" ? "text-ink-2" : "text-warn")}>
      {check === "missing" ? <IconWarning size={12} /> : <IconCheck size={12} />}
      <span className="font-medium">{check === "exact" ? "exact" : check === "approx" ? "approx." : "missing"}</span>
      <span className="text-ink-3">· {CHECK_TEXT[check]}</span>
    </span>
  );
}
