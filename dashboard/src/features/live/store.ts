// Live search: the store behind one open search on the /live page (snapshot, then the
// event log merged in seq order), the digest statuses and documents, and the actions.
// React reads it through useSyncExternalStore; nothing here renders. The /state poll
// lives in stateStore.ts, which the header indicator shares on every page.
//
// Polling (docs/live-search.md §4.1, §7; model.searchPollDelay):
// - GET /searches/:id once (plus GET /searches/:id/results?after= while the snapshot says
//   more results pages follow, at most model.MAX_RESULT_PAGES pages in all), then
//   /events?after=seq every 3 s while glm works on the search (or digests are in flight)
//   and the tab is visible, 15 s when hidden; 10 s in review/paused; once a minute when
//   finished (not at all while hidden). Every re-read loads all pages again, so rows
//   beyond the first page are never dropped.
//   While the hub saves requests (/state budget.saver) never more often than every 10 s.
// - digests in flight: GET /digests?ids= every 5 s (20 s hidden) while the page is open.
// - errors back off 2, 4, 8, 16, 32, 60 s; sign-in and Access errors wait for the user.
import { useEffect, useSyncExternalStore } from "react";
import type { ControlAction, DigestResponse, DigestStatus, Mode, ResultsPageResponse, SearchResponse, Spec } from "../../../shared/live.ts";
import { isBlocking, liveApi, toApiError, type LiveApi, type LiveApiError } from "./api.ts";
import {
  applyEvents, isSaving, MAX_DIGEST_BATCH, MAX_RESULT_PAGES, refreshFromSnapshot, requestAnswered, searchPollDelay, settleRequest, viewFromSnapshot,
  withResultPages, withStatusSeqs, type ControlRequest, type DigestEntry, type SearchView,
} from "./model.ts";
import { backoff, forgetSearch, getLiveState, isPageMounted, onPageMount, Poller, refreshState, setSearchOpen, visible } from "./stateStore.ts";

export interface ViewState {
  view: SearchView | null;
  /** an error that stops this search from loading (not found, signed out, ...) */
  error: LiveApiError | null;
  /** the last poll failed for a transient reason; figures are from `lastOkAt` */
  retrying: boolean;
  retryAt: number | null;
  /** why the last poll failed while `retrying` (server, network, ...) */
  lastError: LiveApiError | null;
  lastOkAt: number | null;
  /** a control the user sent, until the runner answers it (model.settleRequest) */
  requested: ControlRequest | null;
}

export interface DigestDoc { loading: boolean; doc: DigestResponse | null; error: LiveApiError | null }

export interface LiveSnapshot {
  views: Record<string, ViewState>;
  /** digest status per paper id; a digest is stored once and shared by every search */
  digests: Record<string, DigestEntry>;
  digestDocs: Record<string, DigestDoc>;
}

let snap: LiveSnapshot = { views: {}, digests: {}, digestDocs: {} };
const listeners = new Set<() => void>();

function emit(patch: Partial<LiveSnapshot>): void {
  snap = { ...snap, ...patch };
  listeners.forEach((l) => l());
}

function patchView(id: string, patch: Partial<ViewState>): void {
  const cur = snap.views[id] ?? { view: null, error: null, retrying: false, retryAt: null, lastError: null, lastOkAt: null, requested: null };
  emit({ views: { ...snap.views, [id]: { ...cur, ...patch } } });
}

function dropView(id: string): void {
  if (!snap.views[id]) return;
  const views = { ...snap.views };
  delete views[id];
  emit({ views });
}

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => { listeners.delete(l); };
};
const getSnap = () => snap;
/** The whole store, outside React (tests). */
export const getLiveSnapshot = (): LiveSnapshot => snap;

const PENDING: ReadonlySet<DigestStatus> = new Set<DigestStatus>(["queued", "fetching", "digesting"]);
const hasPendingDigests = () => Object.values(snap.digests).some((d) => PENDING.has(d.status));

// ---------------------------------------------------------------- one search

interface SearchPoller { poller: Poller; refs: number; failures: number }
const searchPollers = new Map<string, SearchPoller>();

function searchDelay(vs: ViewState): number | null {
  return searchPollDelay(vs.view?.search.status, {
    visible: visible(),
    pendingDigests: hasPendingDigests(),
    saver: isSaving(getLiveState().state),
  });
}

async function searchTick(id: string): Promise<number | null> {
  const entry = searchPollers.get(id);
  if (!entry) return null;
  const vs = snap.views[id];
  try {
    const api = await liveApi();
    if (!vs?.view || vs.view.stale) {
      const r = await loadSearch(api, id);
      const now = Date.now();
      let view = vs?.view ? refreshFromSnapshot(vs.view, r, now) : viewFromSnapshot(r, now);
      view = await withFoldedAnswer(api, id, view, r.last_seq ?? 0);
      patchView(id, { view, error: null, retrying: false, retryAt: null, lastError: null, lastOkAt: now, requested: settled(id, view, now) });
    } else {
      const r = await api.events(id, vs.view.lastSeq);
      const now = Date.now();
      const cur = snap.views[id]?.view ?? vs.view;
      const { view, digests } = applyEvents(cur, r.events ?? [], now);
      const lastSeq = Math.max(view.lastSeq, typeof r.last_seq === "number" ? r.last_seq : 0);
      if (Object.keys(digests).length) {
        emit({ digests: { ...snap.digests, ...digests } });
        for (const [pid, d] of Object.entries(digests)) if (d.status === "done") forgetDigestDoc(pid);
        watchPendingDigests();
      }
      patchView(id, { view: { ...view, lastSeq }, error: null, retrying: false, retryAt: null, lastError: null, lastOkAt: now, requested: settled(id, view, now) });
      entry.failures = 0;
      // a full page (the hub sends at most 500) means more are waiting
      if ((r.events?.length ?? 0) >= 500) return 0;
    }
    entry.failures = 0;
  } catch (e) {
    const err = toApiError(e);
    entry.failures += 1;
    // deleted (here, in another tab, or by the hub's 50-search limit): drop the cached view,
    // so the page says so instead of showing a search that no longer runs
    if (err.kind === "not-found") { patchView(id, { view: null, error: err, retrying: false, retryAt: null, lastError: null, requested: null }); return null; }
    if (isBlocking(err)) { patchView(id, { error: err, retrying: false, retryAt: null }); return 60_000; }
    const wait = backoff(entry.failures);
    patchView(id, { retrying: true, retryAt: Date.now() + wait, lastError: err });
    return wait;
  }
  const cur = snap.views[id];
  // the header and the recent list read /state, which polls slower: refresh it when the status moves
  if (cur?.view && vs?.view && cur.view.search.status !== vs.view.search.status) refreshState();
  if (cur?.view?.stale) return 0;
  return cur ? searchDelay(cur) : null;
}

/** The snapshot with every results page (GET /searches/:id/results), at most MAX_RESULT_PAGES pages in all. */
async function loadSearch(api: LiveApi, id: string): Promise<SearchResponse> {
  const r = await api.search(id);
  const pages: ResultsPageResponse[] = [];
  let next = r.results_next;
  while (typeof next === "string" && next && pages.length < MAX_RESULT_PAGES - 1) {
    const page = await api.results(id, next);
    pages.push(page);
    if (page.results_next === next) break; // a cursor that does not move would loop
    next = page.results_next;
  }
  return withResultPages(r, pages);
}

/**
 * A snapshot re-read folds every event up to its last_seq into the view. When a control
 * is waiting and the runner answered it before the re-read, its status event is among
 * them and would never be applied: look them up (one events page after the request), so
 * the "requested" note goes now instead of after REQUEST_TIMEOUT_MS. The hub's optimistic
 * snapshot status is no answer, and neither is a status the runner sent before it got the
 * request (model.answersRequest). Best effort.
 */
async function withFoldedAnswer(api: LiveApi, id: string, view: SearchView, lastSeq: number): Promise<SearchView> {
  const req = snap.views[id]?.requested;
  if (!req || requestAnswered(req, view) || lastSeq <= req.seq) return view;
  try {
    const r = await api.events(id, req.seq);
    return withStatusSeqs(view, r.events ?? [], req.seq, lastSeq);
  } catch {
    return view; // the request still expires after REQUEST_TIMEOUT_MS, or the next status event answers it
  }
}

/** The open request after this update: it stays until the runner answers (model.settleRequest). */
function settled(id: string, view: SearchView, now: number): ControlRequest | null {
  const runnerOnline = getLiveState().state?.runner.online ?? true;
  return settleRequest(snap.views[id]?.requested ?? null, view, { runnerOnline, now });
}

/** Follow one search (snapshot, then events) until the returned function is called. useLiveSearch wraps it. */
export function openSearch(id: string): () => void {
  let entry = searchPollers.get(id);
  if (!entry) {
    entry = { poller: new Poller(() => searchTick(id)), refs: 0, failures: 0 };
    searchPollers.set(id, entry);
  }
  entry.refs += 1;
  entry.poller.start();
  setSearchOpen(id, true);
  const e = entry;
  return () => {
    e.refs -= 1;
    if (e.refs > 0) return;
    e.poller.stop();
    searchPollers.delete(id);
    setSearchOpen(id, false);
  };
}

function kickSearch(id: string): void {
  searchPollers.get(id)?.poller.kick();
}

/** "Retry now": poll the open search and the state at once, without waiting out the back-off. */
export function refreshSearch(id: string): void {
  kickSearch(id);
  refreshState();
}

// ---------------------------------------------------------------- digests

const checkedDigests = new Set<string>();

// Watches digests in flight while the /live page is open. Their status also arrives as
// events when the hub scopes them to the search; this covers digests it does not.
const digestPoller = new Poller(async () => {
  const pending = Object.entries(snap.digests).filter(([, d]) => PENDING.has(d.status)).map(([id]) => id);
  if (!pending.length || !isPageMounted()) return null;
  try {
    await loadDigestStatus(pending);
  } catch {
    return 15_000;
  }
  return visible() ? 5_000 : 20_000;
});

async function loadDigestStatus(ids: readonly string[]): Promise<void> {
  const api = await liveApi();
  const now = Date.now();
  const next: Record<string, DigestEntry> = {};
  for (let i = 0; i < ids.length; i += MAX_DIGEST_BATCH) {
    const r = await api.digestStatus(ids.slice(i, i + MAX_DIGEST_BATCH));
    for (const it of r.items ?? []) {
      const old = snap.digests[it.paper_id];
      if (old && old.status === it.status && old.level === it.level) continue;
      next[it.paper_id] = { status: it.status, level: it.level, at: now, reason: old?.reason, seconds: old?.seconds };
      // a fresh digest makes a cached "no digest" answer stale
      if (it.status === "done") forgetDigestDoc(it.paper_id);
    }
  }
  if (Object.keys(next).length) emit({ digests: { ...snap.digests, ...next } });
}

/** Ask the hub which of these papers already have a digest (each id is asked once per tab). */
export function ensureDigestStatus(ids: readonly string[]): void {
  const fresh = ids.filter((id) => !checkedDigests.has(id));
  if (!fresh.length) return;
  fresh.forEach((id) => checkedDigests.add(id));
  void loadDigestStatus(fresh).then(watchPendingDigests, () => { fresh.forEach((id) => checkedDigests.delete(id)); });
}

/** (Re)start the digest watcher when some digest is still in flight. Never call it from the watcher's own tick. */
function watchPendingDigests(): void {
  if (!hasPendingDigests() || !isPageMounted()) return;
  if (!digestPoller.active) digestPoller.start();
  else digestPoller.kick(5_000);
}
onPageMount(watchPendingDigests);

function forgetDigestDoc(paperId: string): void {
  if (!snap.digestDocs[paperId]) return;
  const docs = { ...snap.digestDocs };
  delete docs[paperId];
  emit({ digestDocs: docs });
}

export async function loadDigestDoc(paperId: string): Promise<void> {
  const cur = snap.digestDocs[paperId];
  if (cur?.loading || cur?.doc) return;
  emit({ digestDocs: { ...snap.digestDocs, [paperId]: { loading: true, doc: null, error: null } } });
  try {
    const api = await liveApi();
    const doc = await api.digest(paperId);
    emit({ digestDocs: { ...snap.digestDocs, [paperId]: { loading: false, doc, error: null } } });
  } catch (e) {
    emit({ digestDocs: { ...snap.digestDocs, [paperId]: { loading: false, doc: null, error: toApiError(e) } } });
  }
}

// ---------------------------------------------------------------- actions

export async function createSearch(query: string, mode: Mode): Promise<string> {
  const api = await liveApi();
  const { id } = await api.createSearch({ query: query.trim(), mode });
  refreshState();
  return id;
}

export async function saveSpec(id: string, spec: Spec): Promise<void> {
  const api = await liveApi();
  await api.patchSpec(id, spec);
  // re-read the snapshot so the editor starts from what the hub stored
  markStale(id);
}

/** Review -> queued: save the edited spec first (PATCH), then start. */
export async function startSearch(id: string, spec: Spec | null): Promise<void> {
  const api = await liveApi();
  if (spec) await api.patchSpec(id, spec);
  await api.start(id);
  setRequested(id, "start");
  markStale(id);
  refreshState();
}

/**
 * Pause, resume (also retry after an error), stop or continue to the full screening.
 * The hub applies the control to its snapshot at once (resume and continue_full go to
 * "queued", continue_full switches the mode to "full") and no event carries that, so
 * the view re-reads the snapshot; the runner's status event follows. A refusal (409:
 * the search moved on meanwhile) also re-reads it, so the buttons match the hub again.
 */
export async function controlSearch(id: string, action: ControlAction): Promise<void> {
  const api = await liveApi();
  try {
    await api.control(id, action);
  } catch (e) {
    const err = toApiError(e);
    if (err.kind === "conflict" || err.kind === "not-found") markStale(id);
    throw err;
  }
  setRequested(id, action);
  markStale(id);
  refreshState();
}

export async function deleteSearch(id: string): Promise<void> {
  const api = await liveApi();
  await api.remove(id);
  forgetSearch(id);
  // Back to this search's page must not show the deleted search as still running
  dropView(id);
  refreshState();
}

/** Queue digests (at most 50 per request); `searchId` asks for the follow-up re-score in that search. */
export async function requestDigests(paperIds: readonly string[], searchId: string | null): Promise<number> {
  const ids = [...new Set(paperIds)].slice(0, MAX_DIGEST_BATCH);
  if (!ids.length) return 0;
  const api = await liveApi();
  const r = await api.requestDigests({ paper_ids: ids, ...(searchId ? { search_id: searchId } : {}) });
  const now = Date.now();
  const next = { ...snap.digests };
  for (const id of ids) if (next[id]?.status !== "done") next[id] = { status: "queued", at: now };
  emit({ digests: next });
  watchPendingDigests();
  if (searchId) kickSearch(searchId);
  return r.queued;
}

function setRequested(id: string, action: ControlAction | "start"): void {
  const view = snap.views[id]?.view;
  if (view) patchView(id, { requested: { action, at: Date.now(), from: view.search.status, seq: view.lastSeq } });
}

function markStale(id: string): void {
  const vs = snap.views[id];
  if (vs?.view) patchView(id, { view: { ...vs.view, stale: true } });
  kickSearch(id);
}

// ---------------------------------------------------------------- hooks

export function useLiveSnapshot(): LiveSnapshot {
  return useSyncExternalStore(subscribe, getSnap, getSnap);
}

/** Follow one search while mounted (snapshot, then events). */
export function useLiveSearch(id: string | null): ViewState | null {
  const s = useLiveSnapshot();
  useEffect(() => (id ? openSearch(id) : undefined), [id]);
  return id ? s.views[id] ?? null : null;
}
