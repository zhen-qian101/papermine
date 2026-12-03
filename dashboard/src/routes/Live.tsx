// /live: live topic search (docs/live-search.md). The user types a topic; the runner on
// the owner's computer (`pm live serve`) has glm read the corpus and score each paper
// 0-3, and this page mirrors it by polling the Worker's hub.
//   /live                 query box + recent searches
//   /live?q=<words>&mode=<quick|full>   the query box filled in (Search again on a lost search)
//   /live?id=<search>     one search: progress, keyword matches, spec, streaming results
//   /live?id=..&digest=<paper id>   the paper's 8-aspect digest in a side panel
import { useCallback, useMemo, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import type { ControlAction, Mode, RunnerState, Spec, StateResponse } from "../../shared/live.ts";
import { EmptyState, PageHeader, Section } from "../components/Layout.tsx";
import { Dialog } from "../components/Overlay.tsx";
import { IconWarning } from "../components/icons.tsx";
import { fmtInt, plural } from "../lib/format.ts";
import { usePdfAccess } from "../lib/pdfAccess.ts";
import { useParam } from "../lib/urlState.ts";
import { isBlocking, LIVE_MOCK, type LiveApiError } from "../features/live/api.ts";
import { DigestViewer } from "../features/live/DigestViewer.tsx";
import { fmtAgo, fmtElapsed } from "../features/live/eta.ts";
import { useNow } from "../features/live/hooks.ts";
import { IconBack, IconPlay, IconTrash } from "../features/live/icons.tsx";
import { KeywordSection } from "../features/live/KeywordList.tsx";
import { LiveSearchProgress } from "../features/live/LiveSearchProgress.tsx";
import {
  controlErrorText, CORPUS_PAPERS, FULL_SWEEP_TEXT, isLost, isRunning, isSaving, liveHref, MODE_LABEL, rankedRows, readState, relevantCount, searchAgainFrom,
  targetBatches, type SearchView,
} from "../features/live/model.ts";
import { AccessNotice, BudgetNotice, ConnectionNotice, RunnerNotice } from "../features/live/Notices.tsx";
import { RecentSearches } from "../features/live/RecentSearches.tsx";
import { ResultList } from "../features/live/ResultList.tsx";
import { SearchForm } from "../features/live/SearchForm.tsx";
import { SpecEditor, SpecSummary } from "../features/live/SpecView.tsx";
import { refreshState, useLiveState, useLiveStatePolling } from "../features/live/stateStore.ts";
import {
  controlSearch, createSearch, deleteSearch, ensureDigestStatus, refreshSearch, requestDigests, saveSpec, startSearch, useLiveSearch,
  useLiveSnapshot, type ViewState,
} from "../features/live/store.ts";

export default function Live() {
  const [sp] = useSearchParams();
  const id = sp.get("id");
  const location = useLocation();
  const access = usePdfAccess();
  useLiveStatePolling("page");
  const snap = useLiveState();
  const live = useLiveSnapshot();
  const here = location.pathname + location.search;
  const openVs = id ? live.views[id] : undefined;
  // one access problem is enough: the state poll and the open search see the same Worker
  const blocking: LiveApiError | null = isBlocking(snap.stateError) ? snap.stateError : isBlocking(openVs?.error ?? null) ? openVs?.error ?? null : null;

  return (
    <div className="page">
      {id ? null : <title>Live search · papermine</title>}
      {LIVE_MOCK ? (
        <p role="note" className="mb-4 rounded-md border border-dashed border-line-2 px-3 py-2 text-xs text-ink-2">
          <span className="font-semibold text-ink">Mock API (dev only).</span> This page talks to a simulated hub (VITE_LIVE_MOCK=1): papers, scores and digests are synthetic. Add <code className="font-mono">mock_offline=1</code> to the URL to see the runner offline, <code className="font-mono">mock_saver=1</code> for the request-saving notice, <code className="font-mono">mock_lost=1</code> for a search the runner lost.
        </p>
      ) : null}
      <div className="mb-5 grid gap-3 empty:hidden">
        <AccessNotice error={blocking} access={access} here={here} />
        <RunnerNotice runner={snap.state?.runner ?? null} />
        <ConnectionNotice error={snap.stateError} retryAt={snap.stateRetryAt} onRetry={refreshState} />
        <BudgetNotice budget={snap.state?.budget} />
      </div>
      {id
        ? <SearchPage id={id} runner={snap.state?.runner ?? null} digests={snap.state?.digests ?? null} saver={isSaving(snap.state)} />
        : <Home blocked={blocking} signedOut={access.state === "signed-out"} again={searchAgainFrom(sp)} />}
    </div>
  );
}

// ---------------------------------------------------------------- /live

function Home({ blocked, signedOut, again }: {
  blocked: LiveApiError | null; signedOut: boolean;
  /** the words and mode to fill the form with (/live?q=..&mode=..), or null */
  again: { query: string; mode: Mode } | null;
}) {
  const snap = useLiveState();
  const navigate = useNavigate();
  const searches = snap.state?.searches ?? [];
  const disabledReason = blocked?.kind === "signed-out" || (signedOut && !snap.state)
    ? "Sign in first (see above)."
    : blocked ? "The live-search API is not reachable (see above)." : null;
  const submit = async (query: string, mode: Mode) => {
    const newId = await createSearch(query, mode);
    navigate(liveHref(newId));
  };
  return (
    <>
      <PageHeader
        title="Live search"
        lede={`Search all ${fmtInt(CORPUS_PAPERS)} papers for any topic. glm-5.3-flash reads each paper's title and abstract and scores it 0–3; keyword ranking only decides the order it reads them in.`}
      />
      {/* keyed: another Search again fills the form anew */}
      <SearchForm key={again ? `${again.mode}:${again.query}` : ""} initial={again} onSubmit={submit} disabledReason={disabledReason} />
      <Section title="Recent searches" description="Searches run on your computer through the live-search runner and keep going when this page is closed." className="mt-8">
        <RecentSearches searches={searches} loading={!snap.stateSettled} />
      </Section>
    </>
  );
}

// ---------------------------------------------------------------- /live?id=...

function SearchPage({ id, runner, digests, saver }: { id: string; runner: RunnerState | null; digests: StateResponse["digests"] | null; saver: boolean }) {
  const vs = useLiveSearch(id);
  if (vs && !vs.view && !vs.error && vs.retrying) {
    return (
      <>
        <BackLink />
        <LoadRetryNote id={id} vs={vs} />
      </>
    );
  }
  if (!vs || (!vs.view && !vs.error)) {
    return (
      <>
        <BackLink />
        <p className="mt-6 text-sm text-ink-3" role="status">Loading the search…</p>
      </>
    );
  }
  if (!vs.view) {
    return (
      <>
        <BackLink />
        {vs.error?.kind === "not-found" ? (
          <EmptyState title="This search no longer exists" className="mt-6" action={<Link to="/live" className="btn btn-primary">Start a new search</Link>}>
            It was deleted, or the hub dropped it (it keeps the 50 most recent searches).
          </EmptyState>
        ) : (
          <p className="mt-6 text-sm text-ink-2">The search could not be loaded{vs.error ? `: ${vs.error.message}` : ""}.</p>
        )}
      </>
    );
  }
  // keyed: another search (header pill, history) starts with a fresh selection, filter and editor
  return <SearchBody key={id} id={id} vs={vs as ViewState & { view: SearchView }} runner={runner} digests={digests} saver={saver} />;
}

/** The first load of the search failed for a reason a retry can fix (hub error, network): say so, with the next try. */
function LoadRetryNote({ id, vs }: { id: string; vs: ViewState }) {
  const now = useNow(1000);
  const wait = vs.retryAt ? Math.max(0, Math.ceil((vs.retryAt - now) / 1000)) : null;
  return (
    <div role="note" className="mt-6 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-md border border-warn-line bg-warn-soft px-3 py-2 text-[0.8125rem] text-ink">
      <IconWarning className="shrink-0 text-warn" />
      <p className="min-w-0 flex-1">
        <span className="font-semibold">The search could not be loaded{vs.lastError?.message ? `: ${vs.lastError.message}` : ""}.</span>{" "}
        {wait !== null ? <>Trying again in <span className="tnum">{fmtElapsed(wait * 1000)}</span>.</> : "Trying again."}
        {" "}Only this page is affected: the search on your computer is not.
      </p>
      <button type="button" className="btn h-7" onClick={() => refreshSearch(id)}>Retry now</button>
    </div>
  );
}

function BackLink() {
  return (
    <Link to="/live" className="inline-flex items-center gap-1.5 text-[0.8125rem] text-ink-2 hover:text-ink">
      <IconBack size={14} /> All live searches
    </Link>
  );
}

function SearchBody({ id, vs, runner, digests, saver }: {
  id: string; vs: ViewState & { view: SearchView }; runner: RunnerState | null; digests: StateResponse["digests"] | null; saver: boolean;
}) {
  const snap = useLiveSnapshot();
  const navigate = useNavigate();
  const now = useNow(60_000);
  const [busy, setBusy] = useState<ControlAction | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [digestId, setDigestId] = useParam("digest");
  const { view } = vs;
  const { search } = view;
  const spec = search.spec;
  const p = search.progress;
  const rows = useMemo(() => rankedRows(view), [view]);
  // the keyword list starts open only while there is nothing better to look at
  const [keywordOpen] = useState(() => rows.length === 0);

  const onControl = async (action: ControlAction) => {
    setBusy(action);
    setActionError(null);
    try {
      await controlSearch(id, action);
    } catch (e) {
      setActionError(controlErrorText(e));
    } finally {
      setBusy(null);
    }
  };
  const onStart = async (s: Spec, edited: boolean) => startSearch(id, edited ? s : null);
  const onDelete = async () => {
    setDeleting(true);
    try {
      await deleteSearch(id);
      navigate("/live");
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "The search could not be deleted.");
      setConfirmDelete(false);
    } finally {
      setDeleting(false);
    }
  };
  const onDigest = useCallback((ids: string[]) => requestDigests(ids, id), [id]);
  const openDigest = useCallback((pid: string) => setDigestId(pid, { replace: false }), [setDigestId]);

  const label = spec?.label?.trim() || search.query;
  const showResults = rows.length > 0 || ["planning", "scoring", "paused", "stopped", "done", "failed"].includes(search.status);
  const read = p?.read_papers ?? 0;
  const total = p?.total_papers || CORPUS_PAPERS;
  const unread = Math.max(0, total - read);
  const quickDone = search.status === "done" && search.mode === "quick";
  const endText = quickDone
    ? <>End of results · glm read {fmtInt(read)} of {fmtInt(total)} papers (the best keyword candidates). <span className="font-medium text-ink">Unread papers are not judged.</span></>
    : search.status === "done"
      ? <>End of results · glm read all {fmtInt(read)} papers.</>
      : isRunning(search.status)
        ? search.mode === "quick" && p ? <>A quick search reads {plural(targetBatches("quick", p), "batch", "batches")}; {fmtInt(read)} papers read so far.</> : <>{fmtInt(read)} of {fmtInt(total)} papers read so far; unread papers have no score yet.</>
        : <>{fmtInt(unread)} papers have not been read, so they have no score yet (unread, not irrelevant).</>;

  const digestRow = digestId ? view.results[digestId] ?? null : null;
  const digestPaper = digestRow?.paper ?? (digestId ? view.keyword.find((k) => k.id === digestId) ?? null : null);

  return (
    <>
      <title>{`${label} · Live search · papermine`}</title>
      <BackLink />
      <header className="mb-5 mt-3 flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <p className="text-xs text-ink-3">{MODE_LABEL[search.mode]} · started {fmtAgo(search.created, now)}</p>
          <h1 className="page-title mt-0.5">{label}</h1>
          <p className="page-lede">
            You asked for “{search.query}”.{spec?.description ? <> {spec.description}</> : null}
          </p>
        </div>
        <button type="button" className="btn btn-ghost" onClick={() => setConfirmDelete(true)} title="Delete this search and its results (digests are kept)">
          <IconTrash size={14} /> Delete
        </button>
      </header>

      <LiveSearchProgress
        vs={vs}
        runner={runner}
        digests={digests}
        saver={saver}
        onControl={(a) => void onControl(a)}
        busy={busy}
        onReconnect={() => refreshSearch(id)}
        onDelete={() => setConfirmDelete(true)}
      />
      {actionError ? (
        <p role="alert" className="mt-3 flex items-center gap-2 rounded-md border border-line bg-danger-soft px-3 py-2 text-[0.8125rem] text-ink">
          <IconWarning className="shrink-0 text-danger" /> {actionError}
        </p>
      ) : null}

      {search.status === "review" && spec ? (
        // keyed by the search, not the spec: a saved or normalised spec must not wipe edits typed since (SpecEditor adopts it)
        <SpecEditor key={id} spec={spec} totalPapers={p?.total_papers ?? null} onSave={(s) => saveSpec(id, s)} onStart={onStart} className="mt-6" />
      ) : null}

      <KeywordSection
        papers={view.keyword}
        total={view.keywordTotal}
        read={readState(p)}
        scored={view.results}
        defaultOpen={keywordOpen}
        waiting={search.status === "queued" || search.status === "keyword"}
        className="mt-6"
      />

      {spec && search.status !== "review" ? <SpecSummary spec={spec} seconds={view.activity.specSeconds} className="mt-4" /> : null}

      {showResults ? (
        <Section
          id="results"
          title={`Scored by glm${rows.length ? `: ${plural(rows.length, "relevant paper")}` : ""}`}
          description="Papers glm scored 1–3 after reading them, best first; inside a score, in the order they were found. Tick papers to get an 8-aspect digest from the full text."
          className="mt-8"
        >
          <ResultList
            rows={rows}
            spec={spec}
            searchId={id}
            digests={snap.digests}
            onDigest={onDigest}
            onOpenDigest={openDigest}
            running={isRunning(search.status)}
            endText={endText}
            onVisibleIds={ensureDigestStatus}
          />
        </Section>
      ) : null}

      {quickDone && search.can_continue ? (
        <ContinueCard read={read} total={total} relevant={relevantCount(p)} busy={busy !== null} onContinue={() => void onControl("continue_full")} />
      ) : null}

      <DigestViewer
        paperId={digestId}
        paper={digestPaper}
        row={digestRow}
        spec={spec}
        lost={isLost(search)}
        entry={digestId ? snap.digests[digestId] : undefined}
        onClose={() => setDigestId(null)}
      />

      <Dialog open={confirmDelete} onClose={() => setConfirmDelete(false)} label="Delete this search" heading="Delete this search?" width={460}>
        <div className="px-5 py-4 text-[0.8125rem] text-ink-2">
          <p>“{label}” and its {plural(rows.length, "scored paper")} are removed from the hub, and the runner stops it if it is still running. Digests stay: they are shared by every search.</p>
          <div className="mt-4 flex justify-end gap-2">
            <button type="button" className="btn" onClick={() => setConfirmDelete(false)} data-autofocus>Cancel</button>
            <button type="button" className="btn border-[color:var(--danger)] text-danger" onClick={() => void onDelete()} disabled={deleting}>
              <IconTrash size={14} /> {deleting ? "Deleting…" : "Delete search"}
            </button>
          </div>
        </div>
      </Dialog>
    </>
  );
}

function ContinueCard({ read, total, relevant, busy, onContinue }: { read: number; total: number; relevant: number; busy: boolean; onContinue: () => void }) {
  return (
    <section className="card mt-6 flex flex-wrap items-center gap-x-6 gap-y-3 px-4 py-4 sm:px-5" aria-labelledby="continue-h">
      <div className="min-w-0 flex-1">
        <h2 id="continue-h" className="text-[0.9375rem] font-semibold">glm read {fmtInt(read)} of {fmtInt(total)} papers (the best keyword candidates). Unread papers are not judged.</h2>
        <p className="mt-0.5 max-w-[78ch] text-[0.8125rem] text-ink-2">
          The {plural(relevant, "relevant paper")} above come from that first pass. The full screening reads the remaining {fmtInt(Math.max(0, total - read))} papers in the same order (no paper is read twice), {FULL_SWEEP_TEXT} at 1 glm slot in total.
        </p>
      </div>
      <button type="button" className="btn btn-primary" onClick={onContinue} disabled={busy}>
        <IconPlay size={14} /> Continue to full screening
      </button>
    </section>
  );
}
