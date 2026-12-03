// Query box of the live page: Quick search (primary, Enter), Full screening
// (secondary: hours of glm, spec review first) and a plain link to Google Scholar
// for the same words (opened in the user's browser; papermine never fetches it).
import { useId, useState, type FormEvent } from "react";
import type { Mode } from "../../../shared/live.ts";
import { IconSearch } from "../../components/icons.tsx";
import { cx } from "../../lib/cx.ts";
import { fmtInt } from "../../lib/format.ts";
import { scholarHref } from "./api.ts";
import { CORPUS_PAPERS, FULL_SWEEP_TEXT } from "./model.ts";

const EXAMPLES = ["tool-using LLM agents and their harness", "evaluating retrieval-augmented generation", "scientific claim verification with tables and charts"];

export function SearchForm({ onSubmit, disabledReason }: {
  onSubmit: (query: string, mode: Mode) => Promise<void>;
  /** set when searches cannot be created right now (signed out, API missing) */
  disabledReason: string | null;
}) {
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState<Mode | null>(null);
  const [error, setError] = useState<string | null>(null);
  const hintId = useId();
  const query = q.trim();
  const tooShort = query.length < 3;
  const tooLong = query.length > 500;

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
  const submit = (e: FormEvent) => { e.preventDefault(); void go("quick"); };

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
            maxLength={500}
            placeholder="e.g. benchmarks for LLM agents that use tools"
            aria-describedby={hintId}
            className="h-10 w-full rounded-md border border-line-2 bg-surface pl-9 pr-3 text-[0.9375rem] text-ink placeholder:text-ink-3"
            autoComplete="off"
            spellCheck={false}
          />
        </span>
        <button type="submit" className="btn btn-primary h-10 px-4" disabled={tooShort || tooLong || busy !== null || !!disabledReason}>
          {busy === "quick" ? "Starting…" : "Quick search"}
        </button>
        <button type="button" className="btn h-10 px-4" onClick={() => void go("full")} disabled={tooShort || tooLong || busy !== null || !!disabledReason}>
          {busy === "full" ? "Starting…" : "Full screening"}
        </button>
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
        <p><span className="font-medium text-ink">Quick search</span> (Enter): keyword matches at once, then glm drafts a topic spec and reads the ~780 likeliest papers, about 8–15 minutes. Unread papers stay unjudged; you can continue to the full screening later.</p>
        <p><span className="font-medium text-ink">Full screening</span>: glm reads all {fmtInt(CORPUS_PAPERS)} papers, {FULL_SWEEP_TEXT} at 1 glm slot. You review and edit the topic spec before it starts.</p>
      </div>
      {disabledReason ? <p className="mt-2 text-xs text-warn">{disabledReason}</p> : null}
      {tooLong ? <p className="mt-2 text-xs text-warn">Keep the query under 500 characters.</p> : null}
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
