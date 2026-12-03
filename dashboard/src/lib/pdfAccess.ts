// Sign-in status for the private PDFs (Cloudflare Access in front of /pdf/*).
// One shared check of /pdf/whoami, re-run when the tab regains focus (so signing in
// or out in another tab shows up here). Signed out, Access answers the fetch with a
// redirect to its login page; `redirect: "manual"` turns that into an
// "opaqueredirect" response instead of a cross-origin request.
import { useEffect, useSyncExternalStore } from "react";

export type PdfAccess =
  | { state: "checking" }
  | { state: "signed-in"; email: string | null }
  | { state: "signed-out" }
  /** signed in to Access, but the PDF server rejected the session (403) */
  | { state: "rejected" }
  /** the PDF server is not reachable or not configured (local dev, 503, offline) */
  | { state: "unavailable" };

export const PDF_LOGOUT_HREF = "/cdn-cgi/access/logout";

/** Sign in through Access, then come back to `returnTo` (a path on this site). */
export function pdfLoginHref(returnTo: string): string {
  return `/pdf/login?return=${encodeURIComponent(returnTo.startsWith("/") ? returnTo : "/")}`;
}

let current: PdfAccess = { state: "checking" };
let inflight: Promise<void> | null = null;
let lastCheck = 0;
const listeners = new Set<() => void>();

function set(next: PdfAccess) {
  current = next;
  listeners.forEach((l) => l());
}

async function check(): Promise<void> {
  try {
    const r = await fetch("/pdf/whoami", { redirect: "manual", credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } });
    if (r.type === "opaqueredirect" || r.status === 401) return set({ state: "signed-out" });
    if (r.status === 403) return set({ state: "rejected" });
    if (!r.ok || !(r.headers.get("Content-Type") ?? "").includes("application/json")) return set({ state: "unavailable" });
    const body = (await r.json()) as { email?: unknown };
    set({ state: "signed-in", email: typeof body.email === "string" ? body.email : null });
  } catch {
    set({ state: "unavailable" });
  }
}

export function refreshPdfAccess(force = false): Promise<void> {
  if (inflight) return inflight;
  if (!force && Date.now() - lastCheck < 15_000) return Promise.resolve();
  lastCheck = Date.now();
  inflight = check().finally(() => { inflight = null; });
  return inflight;
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => { listeners.delete(l); };
}

/** Current sign-in status; the first caller starts the check. */
export function usePdfAccess(): PdfAccess {
  useEffect(() => {
    void refreshPdfAccess();
    const onFocus = () => { if (document.visibilityState === "visible") void refreshPdfAccess(); };
    document.addEventListener("visibilitychange", onFocus);
    window.addEventListener("focus", onFocus);
    return () => {
      document.removeEventListener("visibilitychange", onFocus);
      window.removeEventListener("focus", onFocus);
    };
  }, []);
  return useSyncExternalStore(subscribe, () => current, () => current);
}
