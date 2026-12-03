// Request routing for the dashboard Worker (the entry point is index.ts, which
// also exports the LiveHub Durable Object; this module stays importable from Node
// tests, which cannot load "cloudflare:workers").
//
// Static assets (the SPA) are served by Workers Static Assets without invoking
// this code; only the paths in assets.run_worker_first (wrangler.jsonc) reach it:
//   /pdf, /pdf/*     PDFs from the private R2 bucket to visitors with a valid
//                    Cloudflare Access JWT, plus the sign-in helpers /pdf/login and
//                    /pdf/whoami (session.ts)
//   /api/*           /api/live/* is the live-search browser API (live/api.ts);
//                    anything else under /api is a JSON 404
//   /live-runner/*   the live-search runner API (live/api.ts)
import type { JWTVerifyGetKey } from "jose";
import { verifyAccess } from "./access.ts";
import { handleApi, isUnder, RUNNER_PREFIX } from "./live/api.ts";
import type { LiveEnv } from "./live/auth.ts";
import { pdfKeyFromPath, servePdf, text } from "./pdf.ts";
import { LOGIN_PATH, WHOAMI_PATH, loginRedirect, whoami } from "./session.ts";

// `Env` (ASSETS, PDFS, LIVE_HUB, ACCESS_TEAM_DOMAIN, ACCESS_AUD) is generated from
// wrangler.jsonc by `npm run types` into worker/worker-configuration.d.ts.
/** `keys` overrides the team's remote Access keys (tests only). */
export async function handle(request: Request, env: Env, keys?: JWTVerifyGetKey): Promise<Response> {
  const url = new URL(request.url);
  if (isUnder(url.pathname, "/api") || isUnder(url.pathname, RUNNER_PREFIX)) {
    return handleApi(request, env as LiveEnv, url, keys);
  }
  if (!isUnder(url.pathname, "/pdf")) {
    return env.ASSETS.fetch(request);
  }
  if (request.method !== "GET" && request.method !== "HEAD") {
    return text(405, "Method not allowed.", { Allow: "GET, HEAD" });
  }
  const auth = await verifyAccess(request, { teamDomain: env.ACCESS_TEAM_DOMAIN, aud: env.ACCESS_AUD }, keys);
  if (!auth.ok) return text(auth.status, auth.reason);
  if (url.pathname === LOGIN_PATH) return loginRedirect(url);
  if (url.pathname === WHOAMI_PATH) return whoami(auth.email);
  const key = pdfKeyFromPath(url.pathname);
  if (!key) return text(404, "No such PDF.");
  return servePdf(request, env.PDFS, key);
}
