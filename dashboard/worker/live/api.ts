// Worker side of the live-search API (docs/live-search.md §4): authenticate,
// apply the transport rules (methods, body size, JSON), then hand the call to the
// one LiveHub Durable Object over RPC. The hub validates the content.
//
//  /api/live/*    browser  (auth.ts: Access JWT, same-origin JSON for mutations)
//  /live-runner/* runner   (auth.ts: Bearer RUNNER_TOKEN)
//  other /api/*   404 JSON
// Every response is JSON with Cache-Control: no-store and X-Content-Type-Options: nosniff.
import type { JWTVerifyGetKey } from "jose";
import { browserIdentity, mediaType, mutationProblem, runnerAuth, type LiveEnv } from "./auth.ts";
import type { HubRequest, HubResponse } from "./core.ts";

export const BROWSER_PREFIX = "/api/live";
export const RUNNER_PREFIX = "/live-runner";
/** Browser bodies are small (a query, a spec, <= 50 ids); runner event batches carry results. */
export const BROWSER_BODY_MAX = 64 * 1024;
export const RUNNER_BODY_MAX = 1024 * 1024;
/** Sent by the SPA on every /api/live call (src/features/live/client.ts). */
export const VISIBLE_HEADER = "X-Live-Visible";

const BROWSER_METHODS = ["GET", "POST", "PATCH", "DELETE"];
const RUNNER_METHODS = ["POST", "PUT"];

/** True for `prefix` itself and anything below it ("/api/live" and "/api/live/x", not "/api/lively"). */
export function isUnder(pathname: string, prefix: string): boolean {
  return pathname === prefix || pathname.startsWith(prefix + "/");
}

/** A JSON response; `body` that is already a string is sent as is. */
export function json(status: number, body: unknown, extra: Record<string, string> = {}): Response {
  return new Response((typeof body === "string" ? body : JSON.stringify(body)) + "\n", {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      "X-Robots-Tag": "noindex",
      ...extra,
    },
  });
}

export function jsonError(status: number, message: string, extra: Record<string, string> = {}): Response {
  return json(status, { error: message }, extra);
}

/** Everything under /api/* and /live-runner/*. `keys` overrides the Access keys (tests). */
export async function handleApi(request: Request, env: LiveEnv, url: URL, keys?: JWTVerifyGetKey): Promise<Response> {
  if (isUnder(url.pathname, BROWSER_PREFIX)) return browserApi(request, env, url, keys);
  if (isUnder(url.pathname, RUNNER_PREFIX)) return runnerApi(request, env, url);
  return jsonError(404, "No such API route.");
}

async function browserApi(request: Request, env: LiveEnv, url: URL, keys?: JWTVerifyGetKey): Promise<Response> {
  const who = await browserIdentity(request, env, url, keys);
  if (!who.ok) return jsonError(who.status, who.reason);
  const method = request.method;
  if (!BROWSER_METHODS.includes(method)) {
    return jsonError(405, "Method not allowed.", { Allow: BROWSER_METHODS.join(", ") });
  }
  let body: string | null = null;
  if (method !== "GET") {
    const problem = mutationProblem(request, url);
    if (problem) return jsonError(403, problem);
    if (method !== "DELETE") {
      const read = await readBody(request, BROWSER_BODY_MAX);
      if (!read.ok) return jsonError(read.status, read.reason);
      body = read.text;
    }
  }
  return forward(env, "browser", {
    method,
    path: url.pathname.slice(BROWSER_PREFIX.length) || "/",
    search: url.search,
    body,
    // "1" visible tab / "0" hidden: only a visible tab keeps the runner polling fast
    visible: request.headers.get(VISIBLE_HEADER),
  });
}

async function runnerApi(request: Request, env: LiveEnv, url: URL): Promise<Response> {
  const auth = await runnerAuth(request, env);
  if (!auth.ok) {
    const extra: Record<string, string> = auth.status === 401 ? { "WWW-Authenticate": 'Bearer realm="live-runner"' } : {};
    return jsonError(auth.status, auth.reason, extra);
  }
  const method = request.method;
  if (!RUNNER_METHODS.includes(method)) {
    return jsonError(405, "Method not allowed.", { Allow: RUNNER_METHODS.join(", ") });
  }
  if (mediaType(request) !== "application/json") {
    return jsonError(415, "Send the request with Content-Type: application/json.");
  }
  const read = await readBody(request, RUNNER_BODY_MAX);
  if (!read.ok) return jsonError(read.status, read.reason);
  return forward(env, "runner", {
    method,
    path: url.pathname.slice(RUNNER_PREFIX.length) || "/",
    search: url.search,
    body: read.text,
  });
}

async function forward(env: LiveEnv, kind: "browser" | "runner", req: HubRequest): Promise<Response> {
  let res: HubResponse;
  try {
    const stub = env.LIVE_HUB.get(env.LIVE_HUB.idFromName("hub"));
    res = kind === "browser" ? await stub.browser(req) : await stub.runner(req);
  } catch (e) {
    console.error("live hub unreachable", e);
    return jsonError(503, "The live hub is unavailable right now; try again shortly.");
  }
  return json(res.status, res.json, res.headers ?? {});
}

export type BodyRead = { ok: true; text: string } | { ok: false; status: 400 | 413; reason: string };

/** The request body as UTF-8 text, refusing more than `max` bytes (declared or actual). */
export async function readBody(request: Request, max: number): Promise<BodyRead> {
  const tooLarge: BodyRead = { ok: false, status: 413, reason: `Request body is larger than ${max} bytes.` };
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (Number.isFinite(declared) && declared > max) return tooLarge;
  if (!request.body) return { ok: true, text: "" };
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > max) {
      await reader.cancel();
      return tooLarge;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const c of chunks) {
    bytes.set(c, at);
    at += c.byteLength;
  }
  try {
    return { ok: true, text: new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes) };
  } catch {
    return { ok: false, status: 400, reason: "Request body is not valid UTF-8." };
  }
}
