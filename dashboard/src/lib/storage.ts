// localStorage helpers. Storage can be missing or throw (private mode, blocked site
// data, sandboxed previews), so every access is wrapped and the app works without it.
// Only per-viewer conveniences live here: theme, pins, last visit.
import { useCallback, useSyncExternalStore } from "react";

const PREFIX = "pm:";

export function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(PREFIX + key);
  } catch {
    return null;
  }
}

export function writeStorage(key: string, value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(PREFIX + key);
    else window.localStorage.setItem(PREFIX + key, value);
  } catch {
    /* storage unavailable: the setting just won't persist */
  }
}

export function readJSON<T>(key: string, fallback: T): T {
  const raw = readStorage(key);
  if (raw === null) return fallback;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

export function writeJSON(key: string, value: unknown): void {
  try {
    writeStorage(key, JSON.stringify(value));
  } catch {
    /* unserialisable: ignore */
  }
}

/** Tiny external store backed by localStorage, usable with useSyncExternalStore. */
export function createStoredValue<T>(key: string, fallback: T, isValid: (v: unknown) => v is T) {
  let value: T = (() => {
    const v = readJSON<unknown>(key, fallback);
    return isValid(v) ? v : fallback;
  })();
  const listeners = new Set<() => void>();
  const emit = () => listeners.forEach((l) => l());
  if (typeof window !== "undefined") {
    window.addEventListener("storage", (e) => {
      if (e.key !== PREFIX + key) return;
      const v = readJSON<unknown>(key, fallback);
      value = isValid(v) ? v : fallback;
      emit();
    });
  }
  return {
    get: () => value,
    set(next: T) {
      value = next;
      writeJSON(key, next);
      emit();
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}

// ---------------------------------------------------------------- pins (starred papers)
const isStringArray = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === "string");
const pinStore = createStoredValue<string[]>("pins", [], isStringArray);

export interface Pins {
  pins: string[];
  isPinned: (id: string) => boolean;
  toggle: (id: string) => void;
  set: (ids: string[]) => void;
  clear: () => void;
}

/** Starred paper ids, persisted per browser. */
export function usePins(): Pins {
  const pins = useSyncExternalStore(pinStore.subscribe, pinStore.get, pinStore.get);
  const isPinned = useCallback((id: string) => pins.includes(id), [pins]);
  const toggle = useCallback((id: string) => {
    const cur = pinStore.get();
    pinStore.set(cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]);
  }, []);
  const set = useCallback((ids: string[]) => pinStore.set([...new Set(ids)]), []);
  const clear = useCallback(() => pinStore.set([]), []);
  return { pins, isPinned, toggle, set, clear };
}

// ---------------------------------------------------------------- last visit
// On each page load we remember the PREVIOUS visit time (for "new since last visit")
// and record the current time for next time. Stored as ISO strings.
const VISIT_KEY = "lastVisit";
const isIsoOrNull = (v: unknown): v is string | null => v === null || (typeof v === "string" && !Number.isNaN(Date.parse(v)));
const previousVisitStore = createStoredValue<string | null>("previousVisit", null, isIsoOrNull);

let visitInitialised = false;
/** Call once at startup. Moves the stored last visit into "previous visit" and stamps now. */
export function initVisitTracking(now: Date = new Date()): void {
  if (visitInitialised) return;
  visitInitialised = true;
  const last = readJSON<unknown>(VISIT_KEY, null);
  if (isIsoOrNull(last) && last !== null) previousVisitStore.set(last);
  writeJSON(VISIT_KEY, now.toISOString());
}

/** ISO timestamp of the visit before this one, or null on a first visit / no storage. */
export function usePreviousVisit(): { previousVisit: string | null; markAllSeen: () => void } {
  const previousVisit = useSyncExternalStore(previousVisitStore.subscribe, previousVisitStore.get, previousVisitStore.get);
  const markAllSeen = useCallback(() => previousVisitStore.set(new Date().toISOString()), []);
  return { previousVisit, markAllSeen };
}

/** True when an ISO date/time is after the previous visit (false on a first visit). */
export function isNewSince(iso: string | null | undefined, previousVisit: string | null): boolean {
  if (!iso || !previousVisit) return false;
  const t = Date.parse(iso);
  return !Number.isNaN(t) && t > Date.parse(previousVisit);
}
