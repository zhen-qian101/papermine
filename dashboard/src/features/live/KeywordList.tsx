// Instant keyword matches (BM25 over title + abstract, the raw query). They come
// first because they are instant, and they are labelled for what they are: the BM25
// rank only orders glm's reading queue. A match glm scored 1-3 shows that score; the
// others say only what this browser knows (model.keywordRowNote): unread papers are
// never called irrelevant.
import { useState } from "react";
import type { PaperMeta } from "../../../shared/live.ts";
import { ScoreMeter } from "../../components/ScoreBadge.tsx";
import { IconExternal } from "../../components/icons.tsx";
import { cx } from "../../lib/cx.ts";
import { fmtAuthors, fmtInt, safeUrl } from "../../lib/format.ts";
import { keywordRowNote, type ReadState, type ResultRow } from "./model.ts";

const FIRST = 10;

export function KeywordSection({ papers, total, read, scored, defaultOpen, waiting, className }: {
  papers: readonly PaperMeta[];
  /** all BM25 matches (the list holds the best ones) */
  total: number | null;
  /** how much of the corpus glm has read (model.readState) */
  read: ReadState;
  /** papers glm scored 1-3 in this search, by id */
  scored: Readonly<Record<string, ResultRow>>;
  defaultOpen: boolean;
  /** the keyword step has not answered yet */
  waiting: boolean;
  className?: string;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const [all, setAll] = useState(false);
  const shown = all ? papers : papers.slice(0, FIRST);
  return (
    <section className={cx("rounded-lg border border-dashed border-line-2", className)} aria-labelledby="kw-h">
      <h2 id="kw-h" className="text-[0.9375rem] font-semibold">
        <button
          type="button"
          className="flex w-full flex-wrap items-baseline gap-x-3 gap-y-1 rounded-lg px-4 py-3 text-left"
          aria-expanded={open}
          aria-controls="kw-list"
          onClick={() => setOpen((o) => !o)}
        >
          <span>Keyword matches <span className="font-normal text-ink-2">{read === "none" ? "— not yet read by glm" : "(BM25 rank)"}</span></span>
          <span className="tnum text-xs font-normal text-ink-3">
            {waiting ? "searching…" : total !== null ? `${fmtInt(papers.length)} best of ${fmtInt(total)} matches` : `${fmtInt(papers.length)} matches`}
          </span>
          <span className="ml-auto text-xs font-normal text-accent">{open ? "Hide" : "Show"}</span>
        </button>
      </h2>
      {open ? (
        <div id="kw-list" className="border-t border-dashed border-line-2 px-4 pb-3 pt-2">
          <p className="mb-2 max-w-[80ch] text-xs text-ink-2">
            {read === "none"
              ? "Papers whose title or abstract contains your words (BM25 ranking). They have no score: glm decides relevance when it reads them, and a paper missing here can still be relevant."
              : "Papers whose title or abstract contains your words (BM25 ranking); the rank only orders glm's reading queue. A score shows that glm read the paper and found it relevant; a paper missing here can still be relevant."}
          </p>
          {papers.length === 0 ? (
            <p className="py-2 text-[0.8125rem] text-ink-3">{waiting ? "Searching titles and abstracts…" : "No paper contains these words. glm still reads the corpus by meaning."}</p>
          ) : (
            <ol className="grid gap-2">
              {shown.map((p) => <KeywordRow key={p.id} p={p} row={scored[p.id] ?? null} read={read} />)}
            </ol>
          )}
          {papers.length > FIRST ? (
            <button type="button" className="btn btn-ghost mt-2 h-7 px-2 text-xs" onClick={() => setAll((a) => !a)}>
              {all ? `Show the first ${FIRST}` : `Show all ${fmtInt(papers.length)}`}
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

function KeywordRow({ p, row, read }: { p: PaperMeta; row: ResultRow | null; read: ReadState }) {
  const [abs, setAbs] = useState(false);
  const url = safeUrl(p.url);
  const note = keywordRowNote(read, row);
  return (
    <li className="grid grid-cols-[22px_minmax(0,1fr)] gap-x-2">
      {/* glm's score where it found the paper relevant; else the dashed "not judged" glyph (score 0 only once glm read every paper) */}
      <span className="pt-1" title={note}><ScoreMeter score={row ? row.score : read === "all" ? 0 : null} size="sm" /><span className="sr-only">{note}. </span></span>
      <div className="min-w-0">
        <p className="text-[0.8125rem] leading-snug text-ink">
          {url ? (
            <a href={url} target="_blank" rel="noopener noreferrer" className="hover:text-accent hover:underline">
              {p.title}<IconExternal size={11} className="ml-1 inline align-[-1px] opacity-60" /><span className="sr-only"> (opens in a new tab)</span>
            </a>
          ) : p.title}
        </p>
        <p className="text-xs text-ink-3">
          {[p.venue, p.year ?? null, p.authors?.length ? fmtAuthors(p.authors, 2) : null].filter(Boolean).join(" · ")}
          {p.title_only ? " · title only" : null}
          {p.abstract ? <> · <button type="button" className="link" aria-expanded={abs} onClick={() => setAbs((a) => !a)}>{abs ? "hide abstract" : "abstract"}</button></> : null}
        </p>
        {abs && p.abstract ? <p className="mt-1 max-w-[90ch] whitespace-pre-line text-xs leading-relaxed text-ink-2">{p.abstract}</p> : null}
      </div>
    </li>
  );
}
