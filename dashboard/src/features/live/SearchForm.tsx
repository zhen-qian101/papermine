// Query box of the live page: Quick search (primary, Enter), Full screening
// (secondary: hours of glm, spec review first) and a plain link to Google Scholar
// for the same words (opened in the user's browser; papermine never fetches it).
// "Search again" (/live?q=..&mode=..) fills it in: the same words, and that mode's
// button is the primary one (Enter).
import { useId, useState, type FormEvent } from "react";
import type { Mode } from "../../../shared/live.ts";
import { IconSearch } from "../../components/icons.tsx";
import { cx } from "../../lib/cx.ts";
import { fmtInt } from "../../lib/format.ts";
import { scholarHref } from "./api.ts";
import { CORPUS_PAPERS, FULL_SWEEP_TEXT, MAX_QUERY_CHARS, MODE_LABEL } from "./model.ts";

const EXAMPLES = ["tool-using LLM agents and their harness", "evaluating retrieval-augmented generation", "scientific claim verification with tables and charts"];

export function SearchForm({ onSubmit, disabledReason, initial = null }: {
  onSubmit: (query: string, mode: Mode) => Promise<void>;
  /** set when searches cannot be created right now (signed out, API missing) */
  disabledReason: string | null;
  /** fill the form in with these words; their mode becomes the primary button (Search again) */
  initial?: { query: string; mode: Mode } | null;
}) {
  const [q, setQ] = useState(initial?.query ?? "");
  const primary: Mode = initial?.mode ?? "quick";
  const [busy, setBusy] = useState<Mode | null>(null);
  const [error, setError] = useState<string | null>(null);
  const hintId = useId();
  const query = q.trim();
  const tooShort = query.length < 3;
  const tooLong = query.length > MAX_QUERY_CHARS;

  const go = async (mode: Mode) => {
    if (tooShort || tooLong || busy || disabledReason) return;
    setBusy(mode);
    setError(null);
    try {
      await onSubmit(query, mode);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The search could not be created.");
    } finally {
      setBusy(null);
    }
  };
  const submit = (e: FormEvent) => { e.preventDefault(); void go(primary); };
  const enter = (mode: Mode) => (mode === primary ? " (Enter)" : "");

  return (
    <form onSubmit={submit} className="card px-4 py-4 sm:px-5" role="search" aria-label="Live search">
      <label htmlFor="live-q" className="text-[0.9375rem] font-semibold">Describe a topic in your own words</label>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <span className="relative flex min-w-[240px] flex-1 items-center">
          <IconSearch className="pointer-events-none absolute left-3 text-ink-3" />
          <input
            id="live-q"
            type="search"
            data-page-search
            value={q}
            onChange={(e) => setQ(e.target.value)}
            maxLength={MAX_QUERY_CHARS}
            placeholder="e.g. benchmarks for LLM agents that use tools"
            aria-describedby={hintId}
            className="h-10 w-full rounded-md border border-line-2 bg-surface pl-9 pr-3 text-[0.9375rem] text-ink placeholder:text-ink-3"
            autoComplete="off"
            spellCheck={false}
            // Search again: the words are there, so Enter (or an edit) is the next step
            autoFocus={initial !== null}
          />
        </span>
        {(["quick", "full"] as const).map((mode) => (
          <button
            key={mode}
            type={mode === primary ? "submit" : "button"}
            className={cx("btn h-10 px-4", mode === primary && "btn-primary")}
            onClick={mode === primary ? undefined : () => void go(mode)}
            disabled={tooShort || tooLong || busy !== null || !!disabledReason}
          >
            {busy === mode ? "Starting…" : MODE_LABEL[mode]}
          </button>
        ))}
        <a
          href={query ? scholarHref(query) : "https://scholar.google.com/"}
          target="_blank"
          rel="noopener noreferrer"
          className="btn btn-ghost h-10"
          title="Opens Google Scholar in a new tab with the same words. papermine does not fetch its results."
        >
          Search Google Scholar ↗<span className="sr-only"> (opens Google Scholar in a new tab)</span>
        </a>
      </div>
      <div id={hintId} className="mt-3 grid gap-1.5 text-xs text-ink-2 md:grid-cols-2">
        <p><span className="font-medium text-ink">Quick search</span>{enter("quick")}: keyword matches at once, then glm drafts a topic spec and reads the ~780 likeliest papers, about 10–25 minutes. Unread papers stay unjudged; you can continue to the full screening later.</p>
        <p><span className="font-medium text-ink">Full screening</span>{enter("full")}: glm reads all {fmtInt(CORPUS_PAPERS)} papers, {FULL_SWEEP_TEXT} at 1 glm slot. You review and edit the topic spec before it starts.</p>
      </div>
      {initial ? <p className="mt-2 text-xs text-ink-2">Filled in from an earlier search ({MODE_LABEL[initial.mode]}). Check the words, then start it.</p> : null}
      {disabledReason ? <p className="mt-2 text-xs text-warn">{disabledReason}</p> : null}
      {tooLong ? <p className="mt-2 text-xs text-warn">Keep the query under {MAX_QUERY_CHARS} characters.</p> : null}
      {error ? <p role="alert" className="mt-2 rounded-md border border-line bg-danger-soft px-3 py-2 text-[0.8125rem] text-ink">{error}</p> : null}
      <p className="mt-3 flex flex-wrap items-center gap-1.5 text-xs text-ink-3">
        Try:
        {EXAMPLES.map((x) => (
          <button key={x} type="button" className={cx("chip", "hover:border-line-2 hover:text-ink")} onClick={() => setQ(x)}>{x}</button>
        ))}
      </p>
    </form>
  );
}
