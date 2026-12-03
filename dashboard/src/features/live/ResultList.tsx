// glm-scored results of one live search, streaming in while glm reads.
//
// No-jank rules (UX_SPEC §6), adapted to variable-height rows (each row can expand its
// abstract, so the fixed-row virtual list of the sketch does not fit):
// - Rank = glm's score, then arrival. A new paper joins the END of its score group,
//   so most arrivals (score 1 is the commonest) land below what is being read.
// - Arrivals merge in coalesced steps (every 1.5 s) and only while the reader is not
//   in the list: no pointer over it, no focus inside. Otherwise they wait behind a
//   "N new papers · Show" button, so rows never move under the pointer.
// - The list is paged (100 rows, then "Show more"), so a 6,000-row full screening
//   costs no more to render than a quick search.
// Every string comes from the corpus or from glm: rendered as text, URLs sanitised.
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router";
import type { Spec } from "../../../shared/live.ts";
import { ScoreMeter } from "../../components/ScoreBadge.tsx";
import { IconExternal, IconWarning } from "../../components/icons.tsx";
import { useData } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { fmtAuthors, fmtInt, plural, safeUrl } from "../../lib/format.ts";
import { paperHref } from "../../lib/urlState.ts";
import { IconArrowUp, IconDigest } from "./icons.tsx";
import { DIGEST_SECONDS, digestRescore, MAX_DIGEST_BATCH, type DigestEntry, type ResultRow } from "./model.ts";
import { LiveScoreBadge, LiveVariantChips, Spinner } from "./ui.tsx";

const PAGE = 100;
const MERGE_MS = 1500;
const FRESH_MS = 6000;

type ScoreFilter = "all" | "2" | "3";

export interface ResultListProps {
  /** every result so far, already ranked (score desc, then arrival) */
  rows: readonly ResultRow[];
  spec: Spec | null;
  searchId: string;
  digests: Record<string, DigestEntry>;
  /** queue digests for these papers; resolves to how many the hub queued */
  onDigest: (paperIds: string[]) => Promise<number>;
  onOpenDigest: (paperId: string) => void;
  /** glm is still reading for this search: show placeholder rows */
  running: boolean;
  /** last line of the list (what was and was not read) */
  endText: ReactNode;
  /** ids on the current page, so the parent can ask the hub for their digest status */
  onVisibleIds?: (ids: string[]) => void;
}

export function ResultList({ rows, spec, searchId, digests, onDigest, onOpenDigest, running, endText, onVisibleIds }: ResultListProps) {
  const latest = useMemo(() => rows.reduce((m, r) => Math.max(m, r.arrival), -1), [rows]);
  // everything up to the watermark is on screen; what is there at mount shows at once
  const [watermark, setWatermark] = useState(latest);
  const [fresh, setFresh] = useState<{ from: number; to: number } | null>(null);
  const [pointerIn, setPointerIn] = useState(false);
  const [focusIn, setFocusIn] = useState(false);
  const [filter, setFilter] = useState<ScoreFilter>("all");
  const [limit, setLimit] = useState(PAGE);
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const [note, setNote] = useState<{ tone: "ok" | "warn"; text: string } | null>(null);
  const [sending, setSending] = useState(false);
  const reading = pointerIn || focusIn;

  const shown = useMemo(() => rows.filter((r) => r.arrival <= watermark), [rows, watermark]);
  const pending = rows.length - shown.length;
  const pendingCore = useMemo(() => rows.filter((r) => r.arrival > watermark && r.score === 3).length, [rows, watermark]);
  const counts = useMemo(() => ({ all: shown.length, "2": shown.filter((r) => r.score >= 2).length, "3": shown.filter((r) => r.score === 3).length }), [shown]);
  const filtered = useMemo(() => (filter === "all" ? shown : shown.filter((r) => r.score >= Number(filter))), [shown, filter]);
  const page = filtered.slice(0, limit);

  const merge = () => {
    if (latest <= watermark) return;
    setFresh({ from: watermark + 1, to: latest });
    setWatermark(latest);
  };

  // coalesced auto-merge while the reader is elsewhere
  useEffect(() => {
    if (reading || latest <= watermark) return;
    const t = window.setTimeout(() => {
      setFresh({ from: watermark + 1, to: latest });
      setWatermark(latest);
    }, MERGE_MS);
    return () => window.clearTimeout(t);
  }, [reading, latest, watermark]);

  // the "new" dot means "arrived in the last few seconds"
  useEffect(() => {
    if (!fresh) return;
    const t = window.setTimeout(() => setFresh(null), FRESH_MS);
    return () => window.clearTimeout(t);
  }, [fresh]);

  const pageKey = page.map((r) => r.paper.id).join(",");
  useEffect(() => {
    if (onVisibleIds && pageKey) onVisibleIds(pageKey.split(","));
  }, [pageKey, onVisibleIds]);

  const toggleSel = (id: string) => {
    if (!selected.has(id) && selected.size >= MAX_DIGEST_BATCH) {
      setNote({ tone: "warn", text: `Up to ${MAX_DIGEST_BATCH} papers per digest request.` });
      return;
    }
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelected(next);
    setNote(null);
  };
  const selectableOnPage = page.filter((r) => !isBusyOrDone(digests[r.paper.id])).map((r) => r.paper.id);
  const selectPage = () => {
    setNote(null);
    setSelected((cur) => {
      const next = new Set(cur);
      for (const id of selectableOnPage) { if (next.size >= MAX_DIGEST_BATCH) break; next.add(id); }
      return next;
    });
  };
  const send = async (ids: string[]) => {
    if (!ids.length) return;
    setSending(true);
    setNote(null);
    try {
      const n = await onDigest(ids);
      setSelected((cur) => { const next = new Set(cur); ids.forEach((id) => next.delete(id)); return next; });
      setNote({ tone: "ok", text: `${plural(n || ids.length, "paper")} queued for a digest. glm digests one at a time, about ${DIGEST_SECONDS} each plus the PDF download; a running search pauses between batches meanwhile.` });
    } catch (e) {
      setNote({ tone: "warn", text: `Could not queue the digests: ${e instanceof Error ? e.message : "request failed"}.` });
    } finally {
      setSending(false);
    }
  };

  return (
    <div
      onPointerEnter={() => setPointerIn(true)}
      onPointerLeave={() => setPointerIn(false)}
      onFocus={() => setFocusIn(true)}
      onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setFocusIn(false); }}
    >
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <div role="radiogroup" aria-label="Filter by glm score" className="flex h-8 items-center rounded-md border border-line bg-canvas p-0.5 text-xs">
          {(["all", "2", "3"] as const).map((f) => (
            <button
              key={f}
              type="button"
              role="radio"
              aria-checked={filter === f}
              onClick={() => { setFilter(f); setLimit(PAGE); }}
              className={cx("flex h-6 items-center gap-1.5 rounded px-2", filter === f ? "bg-surface font-medium text-ink shadow-[0_0_0_1px_var(--line)]" : "text-ink-2 hover:text-ink")}
            >
              {f === "all" ? "All" : f === "2" ? "2 and 3" : "Core (3)"} <span className="tnum text-ink-3">{fmtInt(counts[f])}</span>
            </button>
          ))}
        </div>
        <span className="ml-auto flex flex-wrap items-center gap-2">
          {selected.size ? <button type="button" className="btn btn-ghost h-8" onClick={() => setSelected(new Set())}>Clear selection</button> : null}
          <button type="button" className="btn h-8" onClick={selectPage} disabled={!selectableOnPage.length || selected.size >= MAX_DIGEST_BATCH}>Select page</button>
          <button
            type="button"
            className="btn btn-primary h-8"
            disabled={!selected.size || sending}
            onClick={() => void send([...selected])}
            title={`glm writes an 8-aspect digest of each paper from its PDF (about ${DIGEST_SECONDS} each)`}
          >
            <IconDigest size={14} /> Digest selected ({fmtInt(selected.size)})
          </button>
        </span>
      </div>
      {note ? (
        <p role="status" className={cx("mb-2 rounded-md border px-3 py-2 text-[0.8125rem]", note.tone === "ok" ? "border-line bg-subtle text-ink-2" : "border-warn-line bg-warn-soft text-ink")}>
          {note.text}
        </p>
      ) : null}

      <div className="relative">
        {pending > 0 && reading ? (
          <div className="pointer-events-none sticky top-[calc(var(--topbar-h)+8px)] z-10 flex h-0 justify-center">
            <button type="button" onClick={merge} className="btn btn-primary pm-pop-in pointer-events-auto mt-2 h-7 rounded-full px-3 text-xs" style={{ boxShadow: "var(--shadow-pop)" }}>
              <IconArrowUp size={14} />
              <span className="tnum">{plural(pending, "new paper")}</span>
              {pendingCore ? <span className="tnum opacity-90">· {fmtInt(pendingCore)} core</span> : null}
              <span className="font-semibold">Show</span>
            </button>
          </div>
        ) : null}

        <ul className="overflow-hidden rounded-lg border border-line bg-surface" aria-label="Papers glm scored relevant, ranked by score">
          {page.map((r) => (
            <ResultItem
              key={r.paper.id}
              r={r}
              spec={spec}
              searchId={searchId}
              selected={selected.has(r.paper.id)}
              onSelect={() => toggleSel(r.paper.id)}
              expanded={expanded.has(r.paper.id)}
              onExpand={() => setExpanded((cur) => { const n = new Set(cur); if (n.has(r.paper.id)) n.delete(r.paper.id); else n.add(r.paper.id); return n; })}
              fresh={fresh !== null && r.arrival >= fresh.from && r.arrival <= fresh.to}
              digest={digests[r.paper.id]}
              onDigest={() => void send([r.paper.id])}
              onOpenDigest={() => onOpenDigest(r.paper.id)}
              sending={sending}
            />
          ))}
          {filtered.length > limit ? (
            <li className="flex items-center justify-center gap-3 border-b border-line px-3 py-3 text-[0.8125rem]">
              <span className="text-ink-2">Showing {fmtInt(limit)} of {fmtInt(filtered.length)}</span>
              <button type="button" className="btn" onClick={() => setLimit((l) => l + PAGE)}>Show {fmtInt(Math.min(PAGE, filtered.length - limit))} more</button>
            </li>
          ) : null}
          {running && filtered.length <= limit ? (
            <>
              <SkeletonRow caption={shown.length ? "More papers arrive as glm finishes batches · new papers join the end of their score group" : "Waiting for glm's first batch · results usually appear within about a minute"} />
              <SkeletonRow />
            </>
          ) : null}
          <li aria-live="off" className="px-3 py-3 text-center text-xs text-ink-2">{endText}</li>
        </ul>
      </div>
      <p className="mt-2 text-xs text-ink-3">glm's reasons are AI-generated and can be wrong; the score is from the title and abstract unless a digest score is shown.</p>
    </div>
  );
}

const isBusyOrDone = (d: DigestEntry | undefined) => !!d && d.status !== "failed";

// ---------------------------------------------------------------- one row

function ResultItem({ r, spec, searchId, selected, onSelect, expanded, onExpand, fresh, digest, onDigest, onOpenDigest, sending }: {
  r: ResultRow; spec: Spec | null; searchId: string; selected: boolean; onSelect: () => void; expanded: boolean; onExpand: () => void;
  fresh: boolean; digest: DigestEntry | undefined; onDigest: () => void; onOpenDigest: () => void; sending: boolean;
}) {
  const kb = useData();
  const p = r.paper;
  const url = safeUrl(p.url);
  const absId = `abs-${searchId}-${p.id}`;
  const inKb = kb.paperById.has(p.id);
  const meta = [p.venue, p.year ?? null, p.authors?.length ? fmtAuthors(p.authors) : null].filter(Boolean).join(" · ");
  const re = digestRescore(r);
  return (
    <li className={cx("grid grid-cols-[20px_minmax(0,1fr)] gap-x-3 border-b border-line px-3 py-3 sm:grid-cols-[20px_64px_minmax(0,1fr)]", fresh && "pm-row-new", selected && "bg-accent-soft/60")}>
      <span className="pt-0.5">
        <input
          type="checkbox"
          className="h-4 w-4 accent-[var(--accent)]"
          checked={selected}
          onChange={onSelect}
          disabled={isBusyOrDone(digest) && !selected}
          aria-label={`Select “${p.title}” for a digest`}
          title={isBusyOrDone(digest) ? "This paper already has a digest (or one is on its way)" : "Select for a digest"}
        />
      </span>
      <span className="col-start-2 row-start-1 flex flex-wrap items-start gap-x-2 gap-y-1 pt-0.5 sm:col-start-auto sm:row-start-auto sm:flex-col">
        <LiveScoreBadge score={r.score} spec={spec} source={r.input === "title" ? "title" : "abstract"} />
        {re.kind === "scored" ? (
          <span className="inline-flex items-center gap-1 rounded border border-line px-1 py-0.5" title="Second score: glm re-read the paper from its digest">
            <span className="text-2xs text-ink-3">digest</span>
            <LiveScoreBadge score={re.score} spec={spec} source="digest" />
          </span>
        ) : re.kind === "unscored" ? (
          <span className="inline-flex items-center gap-1 rounded border border-warn-line px-1 py-0.5 text-2xs text-warn" title={`No second score: ${re.text}`}>
            digest: no score
          </span>
        ) : null}
      </span>
      <div className="col-start-2 min-w-0 sm:col-start-auto">
        <h3 className="text-[0.875rem] font-medium leading-snug text-ink">
          {fresh ? <><span aria-hidden="true" className="mr-1.5 inline-block h-1.5 w-1.5 rounded-full bg-accent align-middle" /><span className="sr-only">New: </span></> : null}
          {url ? (
            <a href={url} target="_blank" rel="noopener noreferrer" className="hover:text-accent hover:underline">
              {p.title}<IconExternal size={12} className="ml-1 inline align-[-1px] opacity-60" /><span className="sr-only"> (opens in a new tab)</span>
            </a>
          ) : p.title}
        </h3>
        <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-ink-2">
          <span className="min-w-0">{meta || "No venue or authors in the corpus"}</span>
          {p.title_only || r.input === "title" ? <span className="chip h-[18px] border-warn-line text-2xs text-warn" title="The corpus has no abstract for this paper: glm judged it from the title alone">title only</span> : null}
        </p>
        <p className="mt-1.5 text-[0.8125rem] leading-relaxed text-ink-2">
          <span className="font-medium text-ink-3">glm: </span>{r.why}
        </p>
        {re.kind === "scored" && re.why ? (
          <p className="mt-1 text-[0.8125rem] leading-relaxed text-ink-2">
            <span className="font-medium text-ink-3">After the digest ({re.score}): </span>{re.why}
          </p>
        ) : re.kind === "unscored" ? (
          <p className="mt-1 text-[0.8125rem] leading-relaxed text-ink-2">
            <span className="font-medium text-ink-3">After the digest: </span>{re.text}.{re.why ? <> {re.why}</> : null}
          </p>
        ) : null}
        {r.variants?.length ? <LiveVariantChips ids={r.variants} spec={spec} className="mt-1.5" /> : null}
        <div className="mt-2 flex flex-wrap items-center gap-2">
          {p.abstract ? (
            <button type="button" className="btn btn-ghost h-7 px-2 text-xs" aria-expanded={expanded} aria-controls={absId} onClick={onExpand}>
              {expanded ? "Hide abstract" : "Abstract"}
            </button>
          ) : null}
          <DigestControl entry={digest} onDigest={onDigest} onOpen={onOpenDigest} sending={sending} />
          {inKb ? <Link to={paperHref(p.id)} className="chip" title="This paper is also in this dashboard's knowledge base">In this dashboard</Link> : null}
        </div>
        {expanded && p.abstract ? (
          <p id={absId} className="mt-2 max-w-[90ch] whitespace-pre-line rounded-md bg-subtle px-3 py-2 text-[0.8125rem] leading-relaxed text-ink-2">{p.abstract}</p>
        ) : null}
      </div>
    </li>
  );
}

const DIGEST_WORD: Record<string, string> = { queued: "Digest queued", fetching: "Fetching the PDF", digesting: "glm is digesting" };

/** Per-paper digest state: a button, a working chip, the ready chip, or the failure. */
export function DigestControl({ entry, onDigest, onOpen, sending }: { entry: DigestEntry | undefined; onDigest: () => void; onOpen: () => void; sending: boolean }) {
  if (!entry) {
    return (
      <button type="button" className="btn h-7 px-2 text-xs" onClick={onDigest} disabled={sending} title={`glm writes an 8-aspect digest from the PDF (about ${DIGEST_SECONDS})`}>
        <IconDigest size={14} /> Digest
      </button>
    );
  }
  if (entry.status === "done") {
    return (
      <button type="button" className="btn h-7 px-2 text-xs" onClick={onOpen}>
        <IconDigest size={14} className="text-ok" /> Read digest
        {entry.level ? <span className="text-ink-3">· {entry.level === "fulltext" ? "full text" : "abstract only"}</span> : null}
      </button>
    );
  }
  if (entry.status === "failed") {
    return (
      <span className="inline-flex items-center gap-2">
        <span className="chip border-[color:var(--danger)] text-danger" title={entry.reason || "The digest failed"}>
          <IconWarning size={12} /> Digest failed{entry.reason ? `: ${entry.reason.slice(0, 60)}` : ""}
        </span>
        <button type="button" className="btn btn-ghost h-7 px-2 text-xs" onClick={onDigest} disabled={sending}>Try again</button>
      </span>
    );
  }
  return (
    <span className="chip" role="status">
      <Spinner size={12} /> {DIGEST_WORD[entry.status] ?? entry.status}
    </span>
  );
}

function SkeletonRow({ caption }: { caption?: string }) {
  return (
    <li aria-hidden="true" className="grid grid-cols-[20px_minmax(0,1fr)] gap-x-3 border-b border-line px-3 py-3 sm:grid-cols-[20px_64px_minmax(0,1fr)]">
      <span />
      <span className="hidden pt-0.5 sm:block"><ScoreMeter score={null} /></span>
      <span className="min-w-0">
        {caption ? <span className="block truncate text-xs text-ink-2">{caption}</span> : <span className="pm-skeleton block h-3 w-[62%]" />}
        <span className="pm-skeleton mt-2 block h-2.5 w-[38%]" />
        <span className="pm-skeleton mt-2 block h-2.5 w-[74%]" />
      </span>
    </li>
  );
}
