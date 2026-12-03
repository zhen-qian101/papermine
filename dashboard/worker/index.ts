// papermine dashboard Worker. Static assets (the SPA) are served by Workers
// Static Assets without invoking this code; only /pdf and /pdf/* reach it
// (assets.run_worker_first in wrangler.jsonc). Those routes serve PDFs from the
// private R2 bucket to visitors with a valid Cloudflare Access JWT, plus the
// sign-in helpers /pdf/login and /pdf/whoami (session.ts).
import type { JWTVerifyGetKey } from "jose";
import { verifyAccess } from "./access.ts";
import { pdfKeyFromPath, servePdf, text } from "./pdf.ts";
import { LOGIN_PATH, WHOAMI_PATH, loginRedirect, whoami } from "./session.ts";

// `Env` (ASSETS, PDFS, ACCESS_TEAM_DOMAIN, ACCESS_AUD) is generated from
// wrangler.jsonc by `npm run types` into worker/worker-configuration.d.ts.
/** `keys` overrides the team's remote Access keys (tests only). */
export async function handle(request: Request, env: Env, keys?: JWTVerifyGetKey): Promise<Response> {
  const url = new URL(request.url);
  if (url.pathname !== "/pdf" && !url.pathname.startsWith("/pdf/")) {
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

export default {
  fetch: (request, env) => handle(request, env),
} satisfies ExportedHandler<Env>;
