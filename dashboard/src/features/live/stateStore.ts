// Live search: the shared GET /api/live/state poll (runner status + recent searches)
// that the header indicator on every page and the /live page both read, plus the
// polling loop both stores use. Small on purpose: it ships in the app's entry chunk.
// The per-search store (store.ts) loads with the /live page.
//
// Polling budget (docs/live-search.md §7; every request from a visible tab keeps the
// hub "hot", so the runner polls every 1.5 s while someone watches; requests from a
// hidden tab say so with X-Live-Visible: 0 and do not):
// - /state every 10 s while the /live page is open (60 s when the tab is hidden);
//   elsewhere only while a search is active (30 s visible, 120 s hidden), else never.
//   Those header-only polls are always passive (X-Live-Visible: 0), also while a search
//   runs: the runner sends events as they happen whatever its poll cadence, so a tab
//   left on another page does not keep it polling every 1.5 s (summary.passiveStatePoll).
// - errors back off 2, 4, 8, 16, 32, 60 s; sign-in and Access errors wait for the user.
import { useEffect, useSyncExternalStore } from "react";
import type { StateResponse, Status } from "../../../shared/live.ts";
import { readStorage, writeStorage } from "../../lib/storage.ts";
import { isBlocking, liveApi, toApiError, type LiveApiError } from "./api.ts";
import { isFinished, isRunning, passiveStatePoll, summaryLabel } from "./summary.ts";

// ---------------------------------------------------------------- polling loop

export const visible = (): boolean => typeof document === "undefined" || document.visibilityState === "visible";
export const backoff = (failures: number): number => Math.min(60_000, 2_000 * 2 ** Math.max(0, failures - 1));

/** setTimeout loop: one tick in flight at a time; `kick` runs it now (or right after the current tick). */
export class Poller {
  private timer: ReturnType<typeof setTimeout> | null = null;
  private busy = false;
  private again = false;
  active = false;
  private readonly tick: () => Promise<number | null>;
  /** `tick` returns the delay before the next run, or null to wait for a kick */
  constructor(tick: () => Promise<number | null>) { this.tick = tick; }
  start(): void {
    if (this.active) return;
    this.active = true;
    pollers.add(this);
    wireVisibility();
    this.kick();
  }
  stop(): void {
    this.active = false;
    pollers.delete(this);
    this.clear();
  }
  kick(delay = 0): void {
    if (!this.active) return;
    if (this.busy) { this.again = true; return; }
    this.clear();
    this.timer = setTimeout(() => void this.run(), delay);
  }
  private clear(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }
  private async run(): Promise<void> {
    this.timer = null;
    this.busy = true;
    let next: number | null;
    try {
      next = await this.tick();
    } catch {
      next = 10_000;
    } finally {
      this.busy = false;
    }
    if (!this.active) return;
    if (this.again) { this.again = false; next = 0; }
    if (next !== null) this.timer = setTimeout(() => void this.run(), next);
  }
}

const pollers = new Set<Poller>();
let wired = false;
function wireVisibility(): void {
  if (wired || typeof document === "undefined") return;
  wired = true;
  // coming back to the tab (or the network) answers at once instead of waiting out a long hidden interval
  document.addEventListener("visibilitychange", () => { if (visible()) pollers.forEach((p) => p.kick()); });
  window.addEventListener("online", () => pollers.forEach((p) => p.kick()));
}

// ---------------------------------------------------------------- state snapshot

export interface LiveState {
  state: StateResponse | null;
  stateError: LiveApiError | null;
  stateRetryAt: number | null;
  /** at least one answer (or error) came back */
  stateSettled: boolean;
  /** a search this tab saw running finished while its page was not open */
  finishedNotice: { id: string; status: Status; label: string } | null;
}

let snap: LiveState = { state: null, stateError: null, stateRetryAt: null, stateSettled: false, finishedNotice: null };
const listeners = new Set<() => void>();
function emit(patch: Partial<LiveState>): void {
  snap = { ...snap, ...patch };
  listeners.forEach((l) => l());
}
const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => { listeners.delete(l); };
};
const getSnap = () => snap;

const HINT_KEY = "live-active";
let pageMounts = 0;
let headerMounts = 0;
let failures = 0;
/** ids seen working (or waiting for review) in this tab */
const watched = new Set<string>();
/** searches whose page is open: their end is seen there, so no header notice */
const openIds = new Set<string>();
const pageMountHooks = new Set<() => void>();

const hasActive = (s: StateResponse | null) => !!s?.searches.some((x) => isRunning(x.status) || x.status === "review" || x.status === "paused");

function noteState(s: StateResponse): void {
  let notice = snap.finishedNotice;
  for (const x of s.searches) {
    if (isRunning(x.status) || x.status === "review" || x.status === "paused") watched.add(x.id);
    else if (watched.has(x.id) && isFinished(x.status)) {
      watched.delete(x.id);
      if (!openIds.has(x.id)) notice = { id: x.id, status: x.status, label: summaryLabel(x) };
    }
  }
  // lets the header of a fresh page load decide whether to ask at all
  writeStorage(HINT_KEY, hasActive(s) ? "1" : null);
  if (notice !== snap.finishedNotice) emit({ finishedNotice: notice });
}

function nextDelay(): number | null {
  const v = visible();
  if (pageMounts > 0) return v ? 10_000 : 60_000;
  if (headerMounts > 0 && hasActive(snap.state)) return v ? 30_000 : 120_000;
  return null;
}

const statePoller = new Poller(async () => {
  try {
    const api = await liveApi();
    const s = await api.state({ passive: passiveStatePoll(pageMounts > 0) });
    failures = 0;
    noteState(s);
    emit({ state: s, stateError: null, stateRetryAt: null, stateSettled: true });
  } catch (e) {
    const err = toApiError(e);
    failures += 1;
    if (isBlocking(err)) {
      // nothing to retry until the user signs in or the Access app changes; a tab focus re-checks
      emit({ stateError: err, stateRetryAt: null, stateSettled: true });
      return pageMounts > 0 ? 60_000 : null;
    }
    const wait = backoff(failures);
    emit({ stateError: err, stateRetryAt: Date.now() + wait, stateSettled: true });
    return pageMounts > 0 || hasActive(snap.state) ? wait : null;
  }
  return nextDelay();
});

function syncPoller(): void {
  if (pageMounts > 0 || headerMounts > 0) statePoller.start();
  else statePoller.stop();
}

// ---------------------------------------------------------------- API for the page and the search store

export const refreshState = (): void => statePoller.kick();
export const isPageMounted = (): boolean => pageMounts > 0;
export const getLiveState = (): LiveState => snap;

/** Run `fn` whenever the /live page mounts (the search store restarts its digest watcher). */
export function onPageMount(fn: () => void): void { pageMountHooks.add(fn); }

/** The search's page opened (true) or closed (false). */
export function setSearchOpen(id: string, open: boolean): void {
  if (open) {
    openIds.add(id);
    if (snap.finishedNotice?.id === id) emit({ finishedNotice: null });
  } else openIds.delete(id);
}

/** Drop a deleted search from the list at once (the next poll confirms it). */
export function forgetSearch(id: string): void {
  watched.delete(id);
  if (snap.state) emit({ state: { ...snap.state, searches: snap.state.searches.filter((s) => s.id !== id) } });
  if (snap.finishedNotice?.id === id) emit({ finishedNotice: null });
}

export function dismissFinishedNotice(): void {
  emit({ finishedNotice: null });
}

export function useLiveState(): LiveState {
  return useSyncExternalStore(subscribe, getSnap, getSnap);
}

/**
 * Keep /state fresh while the component is mounted. "page" polls every 10 s;
 * "header" polls only while a search is active (on a fresh page load it asks once
 * when the last visit left one running, and otherwise sends nothing).
 */
export function useLiveStatePolling(kind: "page" | "header"): void {
  useEffect(() => {
    if (kind === "page") pageMounts += 1;
    else headerMounts += 1;
    if (kind === "header" && pageMounts === 0 && !snap.state && readStorage(HINT_KEY) !== "1") {
      return () => { headerMounts -= 1; };
    }
    syncPoller();
    statePoller.kick();
    if (kind === "page") pageMountHooks.forEach((fn) => fn());
    return () => {
      if (kind === "page") pageMounts -= 1;
      else headerMounts -= 1;
      syncPoller();
    };
  }, [kind]);
}
