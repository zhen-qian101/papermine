// Who may call the live-search API (docs/live-search.md §4).
//
//  /api/live/*    the browser: a valid Cloudflare Access JWT (verifyAccess, fail
//                 closed), and for POST/PATCH/DELETE also a JSON body type and a
//                 same-origin request (a cross-site form or fetch cannot pass).
//                 Local dev only: LIVE_DEV_EMAIL (set in the gitignored .dev.vars,
//                 never in wrangler.jsonc) stands in for Access, and only when the
//                 request is addressed to localhost or 127.0.0.1.
//  /live-runner/* the local runner (`pm live serve`): Authorization: Bearer
//                 <RUNNER_TOKEN>, compared in constant time; not under Access.
import type { JWTVerifyGetKey } from "jose";
import { verifyAccess, type AccessResult } from "../access.ts";

/**
 * The Worker env plus values that are not in wrangler.jsonc: the RUNNER_TOKEN
 * secret (`wrangler secret put`) and the dev-only LIVE_DEV_EMAIL. `wrangler types`
 * only sees them when a .dev.vars file exists, so they are declared here; as an
 * intersection this stays valid whichever way the types were generated.
 */
export type LiveEnv = Env & { RUNNER_TOKEN?: string; LIVE_DEV_EMAIL?: string };

const LOCAL_HOSTNAMES = new Set(["localhost", "127.0.0.1"]);

/** LIVE_DEV_EMAIL when it applies: a non-empty string and a localhost / 127.0.0.1 request. */
export function devEmail(env: LiveEnv, url: URL): string | null {
  const email = env.LIVE_DEV_EMAIL;
  if (typeof email !== "string" || email.trim() === "") return null;
  return LOCAL_HOSTNAMES.has(url.hostname) ? email.trim() : null;
}

export async function browserIdentity(
  request: Request,
  env: LiveEnv,
  url: URL,
  keys?: JWTVerifyGetKey,
): Promise<AccessResult> {
  const dev = devEmail(env, url);
  if (dev) return { ok: true, email: dev };
  const auth = await verifyAccess(request, { teamDomain: env.ACCESS_TEAM_DOMAIN, aud: env.ACCESS_AUD }, keys);
  if (!auth.ok && auth.status === 403) {
    return { ok: false, status: 403, reason: "Sign in through Cloudflare Access to use live search." };
  }
  return auth;
}

/** The media type of a Content-Type header, lower-cased, without parameters. */
export function mediaType(request: Request): string {
  return (request.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
}

/**
 * Why a mutating browser request is refused, or null when it may proceed.
 * application/json cannot be sent cross-site without a CORS preflight (which this
 * Worker never answers), and Origin / Sec-Fetch-Site are set by the browser.
 */
export function mutationProblem(request: Request, url: URL): string | null {
  if (mediaType(request) !== "application/json") return "Send the request with Content-Type: application/json.";
  const origin = request.headers.get("origin");
  if (origin !== null) return origin === url.origin ? null : "Cross-origin requests are refused.";
  if (request.headers.get("sec-fetch-site") === "same-origin") return null;
  return "Only same-origin requests may change live searches.";
}

export type RunnerAuth = { ok: true } | { ok: false; status: 401 | 503; reason: string };

export async function runnerAuth(request: Request, env: LiveEnv): Promise<RunnerAuth> {
  const secret = typeof env.RUNNER_TOKEN === "string" ? env.RUNNER_TOKEN.trim() : "";
  if (!secret) return { ok: false, status: 503, reason: "RUNNER_TOKEN is not set for this Worker." };
  const m = /^Bearer +(\S+) *$/i.exec(request.headers.get("authorization") ?? "");
  if (!m || !(await sameSecret(m[1], secret))) {
    return { ok: false, status: 401, reason: "Missing or wrong runner token." };
  }
  return { ok: true };
}

/**
 * Constant-time string comparison. Both sides are hashed to 32 bytes first, so
 * neither the secret's length nor the position of the first difference shows in
 * the timing.
 */
export async function sameSecret(a: string, b: string): Promise<boolean> {
  const enc = new TextEncoder();
  const [x, y] = await Promise.all(
    [a, b].map(async (s) => new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(s)))),
  );
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}
