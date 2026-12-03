// Browser client for the live-search hub (docs/live-search.md §4.1). The Worker checks
// the Cloudflare Access JWT on every /api/live request (fail closed), and mutating
// requests must be same-origin JSON. Errors are sorted into the few cases the page
// explains differently: signed out, Access not covering /api/live (403), not
// configured (503), API not deployed, not found, and plain network trouble.
// No import.meta here (api.ts holds the dev-mock switch), so node --test can load it.
import type {
  ControlAction, CreateSearchRequest, CreateSearchResponse, DigestRequest, DigestResponse, DigestStatusItem, EventsResponse,
  ResultsPageResponse, SearchResponse, Spec, StateResponse,
} from "../../../shared/live.ts";

export type ApiErrorKind =
  /** Access answered with its login redirect: the browser has no session */
  | "signed-out"
  /** 401/403 from the Worker: no valid Access JWT reached it (often: Access does not cover /api/live) */
  | "forbidden"
  /** 503: Access or the hub is not configured on the server */
  | "unavailable"
  /** no live API on this site (404, or the SPA's index.html came back) */
  | "not-deployed"
  | "not-found"
  /** 409/422: the request does not fit the search's state (e.g. spec edit outside review) */
  | "conflict"
  | "bad-request"
  | "server"
  | "network";

export class LiveApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number;
  constructor(kind: ApiErrorKind, status: number, message: string) {
    super(message);
    this.name = "LiveApiError";
    this.kind = kind;
    this.status = status;
  }
}

/** Errors no retry will fix until the user (or an admin) acts: polling slows right down. */
export const isBlocking = (e: LiveApiError | null): boolean =>
  !!e && (e.kind === "signed-out" || e.kind === "forbidden" || e.kind === "unavailable" || e.kind === "not-deployed");

export function toApiError(e: unknown): LiveApiError {
  if (e instanceof LiveApiError) return e;
  return new LiveApiError("network", 0, e instanceof Error ? e.message : "The request failed.");
}

export interface LiveApi {
  /** `passive`: a background read (the header on other pages) that must not keep the runner polling fast */
  state(opts?: { passive?: boolean }): Promise<StateResponse>;
  createSearch(req: CreateSearchRequest): Promise<CreateSearchResponse>;
  /** The snapshot with the first page of results (`results_next` non-null: more pages follow). */
  search(id: string): Promise<SearchResponse>;
  /** The next page of results after `after` (the previous page's `results_next`); `limit` 1..5000 (the hub's default: 5000). */
  results(id: string, after: string, limit?: number): Promise<ResultsPageResponse>;
  events(id: string, after: number): Promise<EventsResponse>;
  patchSpec(id: string, spec: Spec): Promise<{ ok: boolean }>;
  start(id: string, spec?: Spec): Promise<{ ok: boolean }>;
  control(id: string, action: ControlAction): Promise<{ ok: boolean }>;
  remove(id: string): Promise<{ ok: boolean }>;
  requestDigests(req: DigestRequest): Promise<{ queued: number }>;
  digestStatus(ids: readonly string[]): Promise<{ items: DigestStatusItem[] }>;
  digest(paperId: string): Promise<DigestResponse | null>;
}

// ---------------------------------------------------------------- HTTP

const BASE = "/api/live";
const enc = encodeURIComponent;

/**
 * Sent on every /api/live request: "1" while the tab is visible, "0" when hidden. The
 * hub keeps the runner polling fast only for a visible tab (or a change the user
 * makes), so a forgotten background tab does not cost requests all day (§4.1, §7).
 */
export const VISIBLE_HEADER = "X-Live-Visible";

const pageVisible = (): boolean => typeof document === "undefined" || document.visibilityState === "visible";

/** Request headers for one hub call. */
export function liveHeaders(mutating: boolean, visible: boolean): Record<string, string> {
  const h: Record<string, string> = { Accept: "application/json", [VISIBLE_HEADER]: visible ? "1" : "0" };
  if (mutating) h["Content-Type"] = "application/json";
  return h;
}

async function errorMessage(r: Response): Promise<string> {
  try {
    const text = (await r.text()).slice(0, 400);
    try {
      const j = JSON.parse(text) as { error?: unknown; message?: unknown };
      const m = typeof j.error === "string" ? j.error : typeof j.message === "string" ? j.message : "";
      if (m) return m;
    } catch { /* plain text body */ }
    return text.trim() || `HTTP ${r.status}`;
  } catch {
    return `HTTP ${r.status}`;
  }
}

/** `passive` GETs say X-Live-Visible: 0 even from a visible tab: nobody is waiting on the runner for them. */
async function call<T>(method: "GET" | "POST" | "PATCH" | "DELETE", path: string, body?: unknown, passive = false): Promise<T> {
  const mutating = method !== "GET";
  let r: Response;
  try {
    r = await fetch(BASE + path, {
      method,
      // Signed out, Access answers with a redirect to its login page: "manual" turns it
      // into an opaque response here instead of a cross-origin fetch.
      redirect: "manual",
      credentials: "same-origin",
      cache: "no-store",
      headers: liveHeaders(mutating, !passive && pageVisible()),
      body: mutating ? JSON.stringify(body ?? {}) : undefined,
    });
  } catch (e) {
    throw new LiveApiError("network", 0, e instanceof Error ? e.message : "Network error");
  }
  return readJson<T>(r);
}

/** The JSON body of a hub response, or the LiveApiError that explains why there is none. */
export async function readJson<T>(r: Response): Promise<T> {
  if (r.type === "opaqueredirect" || (r.status >= 300 && r.status < 400)) throw new LiveApiError("signed-out", r.status, "Not signed in.");
  if (r.status === 401 || r.status === 403) throw new LiveApiError("forbidden", r.status, await errorMessage(r));
  if (r.status === 503) throw new LiveApiError("unavailable", 503, await errorMessage(r));
  if (r.status === 404) {
    // a missing search is JSON from the Worker; the SPA fallback (no live API) is HTML
    const json = (r.headers.get("Content-Type") ?? "").includes("application/json");
    throw new LiveApiError(json ? "not-found" : "not-deployed", 404, await errorMessage(r));
  }
  if (r.status === 409 || r.status === 422) throw new LiveApiError("conflict", r.status, await errorMessage(r));
  if (r.status >= 400 && r.status < 500) throw new LiveApiError("bad-request", r.status, await errorMessage(r));
  if (!r.ok) throw new LiveApiError("server", r.status, await errorMessage(r));
  if (!(r.headers.get("Content-Type") ?? "").includes("application/json")) {
    // 200 text/html = the static site answered: /api/live is not routed to the Worker
    throw new LiveApiError("not-deployed", r.status, "The live-search API did not answer with JSON.");
  }
  try {
    return (await r.json()) as T;
  } catch {
    throw new LiveApiError("server", r.status, "The live-search API sent malformed JSON.");
  }
}

export const httpApi: LiveApi = {
  state: (opts) => call("GET", "/state", undefined, opts?.passive === true),
  createSearch: (req) => call("POST", "/searches", req),
  search: (id) => call("GET", `/searches/${enc(id)}`),
  results: (id, after, limit) => call("GET", `/searches/${enc(id)}/results?after=${enc(after)}${limit ? `&limit=${Math.max(1, Math.floor(limit))}` : ""}`),
  events: (id, after) => call("GET", `/searches/${enc(id)}/events?after=${Math.max(0, Math.floor(after))}`),
  patchSpec: (id, spec) => call("PATCH", `/searches/${enc(id)}/spec`, { spec }),
  start: (id, spec) => call("POST", `/searches/${enc(id)}/start`, spec ? { spec } : {}),
  control: (id, action) => call("POST", `/searches/${enc(id)}/control`, { action }),
  remove: (id) => call("DELETE", `/searches/${enc(id)}`),
  requestDigests: (req) => call("POST", "/digests", req),
  digestStatus: (ids) => call("GET", `/digests?ids=${ids.map(enc).join(",")}`),
  digest: async (paperId) => {
    try {
      return await call<DigestResponse>("GET", `/digests/${enc(paperId)}`);
    } catch (e) {
      if (e instanceof LiveApiError && e.kind === "not-found") return null;
      throw e;
    }
  },
};

/** Google Scholar for the same words, opened in the user's browser (it has no API and blocks bots). */
export const scholarHref = (query: string): string => `https://scholar.google.com/scholar?q=${encodeURIComponent(query.trim())}`;
