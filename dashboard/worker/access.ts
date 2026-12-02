// Cloudflare Access check for the Worker's private routes.
//
// Access sits in front of /pdf/* on the production hostname, but the Worker must
// not trust that alone: preview URLs are other hostnames, and a misconfigured or
// removed Access app would otherwise expose the bucket. So every request is
// re-checked here (fail closed): the Cf-Access-Jwt-Assertion header must be an
// RS256 JWT signed by the team's Access keys, issued by the team domain, for this
// application's AUD tag, and not expired.
// https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/
import { createRemoteJWKSet, jwtVerify, type JWTVerifyGetKey } from "jose";

export interface AccessConfig {
  teamDomain: string; // https://<team>.cloudflareaccess.com
  aud: string; // Access application AUD tag
}

export type AccessResult =
  | { ok: true; email: string | null }
  | { ok: false; status: 403 | 503; reason: string };

const TEAM_DOMAIN = /^https:\/\/[a-z0-9][a-z0-9-]*\.cloudflareaccess\.com$/;

/** "https://team.cloudflareaccess.com" (trailing slash dropped), or null when not a team domain. */
export function normalizeTeamDomain(value: string | undefined): string | null {
  const v = (value ?? "").trim().replace(/\/+$/, "").toLowerCase();
  return TEAM_DOMAIN.test(v) ? v : null;
}

// One key set per team domain per isolate: jose caches the keys and refetches on
// an unknown kid (key rotation), never from a URL taken from the token itself.
const keySets = new Map<string, JWTVerifyGetKey>();
function remoteKeys(teamDomain: string): JWTVerifyGetKey {
  let ks = keySets.get(teamDomain);
  if (!ks) {
    ks = createRemoteJWKSet(new URL(`${teamDomain}/cdn-cgi/access/certs`));
    keySets.set(teamDomain, ks);
  }
  return ks;
}

export async function verifyAccess(
  request: Request,
  config: AccessConfig,
  keys?: JWTVerifyGetKey,
): Promise<AccessResult> {
  const teamDomain = normalizeTeamDomain(config.teamDomain);
  const aud = (config.aud ?? "").trim();
  if (!teamDomain || !aud) {
    return { ok: false, status: 503, reason: "Cloudflare Access is not configured for this route." };
  }
  const token = request.headers.get("cf-access-jwt-assertion");
  if (!token) {
    return { ok: false, status: 403, reason: "Sign in through Cloudflare Access to open PDFs." };
  }
  try {
    const { payload } = await jwtVerify(token, keys ?? remoteKeys(teamDomain), {
      issuer: teamDomain,
      audience: aud,
      algorithms: ["RS256"],
    });
    return { ok: true, email: typeof payload.email === "string" ? payload.email : null };
  } catch {
    return { ok: false, status: 403, reason: "Your Cloudflare Access session is not valid here." };
  }
}
