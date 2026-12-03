// Sign-in helpers for the dashboard. Both routes sit under /pdf/*, so Cloudflare
// Access intercepts them exactly like a PDF: an unauthenticated browser is sent
// to the Access login and comes back here; the Worker still re-checks the JWT.
//   /pdf/login?return=<path>  -> 302 back to a same-origin path (default "/")
//   /pdf/whoami               -> {"email": ...} (the dashboard's sign-in status)
// A signed-out fetch of /pdf/whoami never reaches the Worker: Access answers it
// with a redirect to its login page, which the dashboard reads as "signed out".

export const LOGIN_PATH = "/pdf/login";
export const WHOAMI_PATH = "/pdf/whoami";

/**
 * `ret` as a path on this site, or "/" if it is missing or points anywhere else
 * (absolute or protocol-relative URLs, backslash tricks, control characters).
 */
export function safeReturnPath(ret: string | null, origin: string): string {
  const unsafeChar = (c: string) => c === "\\" || c.charCodeAt(0) < 0x20 || c.charCodeAt(0) === 0x7f;
  if (!ret || ret.length > 2000 || !ret.startsWith("/") || ret.startsWith("//") || [...ret].some(unsafeChar)) {
    return "/";
  }
  try {
    const u = new URL(ret, origin);
    if (u.origin !== origin) return "/";
    // signing in again from the login route itself would loop
    if (u.pathname === LOGIN_PATH) return "/";
    return u.pathname + u.search + u.hash;
  } catch {
    return "/";
  }
}

const NO_STORE = { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" };

export function loginRedirect(url: URL): Response {
  return new Response(null, {
    status: 302,
    headers: { Location: safeReturnPath(url.searchParams.get("return"), url.origin), ...NO_STORE },
  });
}

export function whoami(email: string | null): Response {
  return new Response(JSON.stringify({ email }) + "\n", {
    status: 200,
    headers: { "Content-Type": "application/json; charset=utf-8", "X-Robots-Tag": "noindex", ...NO_STORE },
  });
}
