// Private PDF copies (R2 behind Cloudflare Access): the "Open PDF" button / chip for
// a paper, and the sign-in status shown in the top bar, sidebar and mobile menu.
// Opening a PDF while signed out still works: Access asks for the sign-in first
// and then shows the PDF. The explicit "Sign in" exists so the state is visible.
import { useMemo } from "react";
import { useLocation } from "react-router";
import { useData } from "../data/index.ts";
import { cx } from "../lib/cx.ts";
import { fmtInt, privatePdfUrl } from "../lib/format.ts";
import { PDF_LOGOUT_HREF, pdfLoginHref, usePdfAccess } from "../lib/pdfAccess.ts";
import { IconFile, IconLock, IconUnlock } from "./icons.tsx";

const LOCKED_HINT = "Private copy. If you are not signed in, Cloudflare Access asks you to sign in first, then the PDF opens.";

/** Primary "Open PDF" button for the paper header. Renders nothing without a private copy. */
export function PdfButton({ pdfKey, className }: { pdfKey: string | null | undefined; className?: string }) {
  const href = privatePdfUrl(pdfKey);
  const access = usePdfAccess();
  if (!href) return null;
  const locked = access.state !== "signed-in";
  return (
    <a href={href} target="_blank" rel="noopener" className={cx("btn btn-primary", className)} title={locked ? LOCKED_HINT : "Open the private PDF copy in a new tab"}>
      <IconFile size={14} />
      <span>Open PDF</span>
      {locked ? <span className="inline-flex items-center gap-0.5 text-xs font-normal opacity-80"><IconLock size={12} />sign-in</span> : null}
      <span className="sr-only"> (private copy, opens in a new tab)</span>
    </a>
  );
}

/** Small "PDF" link for cards and table rows. */
export function PdfChip({ pdfKey, className }: { pdfKey: string | null | undefined; className?: string }) {
  const href = privatePdfUrl(pdfKey);
  if (!href) return null;
  return (
    <a href={href} target="_blank" rel="noopener" className={cx("chip", className)} title={LOCKED_HINT} onClick={(e) => e.stopPropagation()}>
      <IconFile size={12} />
      PDF
      <span className="sr-only"> (private copy, opens in a new tab)</span>
    </a>
  );
}

function useHere(): string {
  const loc = useLocation();
  return loc.pathname + loc.search + loc.hash;
}

function usePdfCount(): number {
  const kb = useData();
  return useMemo(() => kb.papers.reduce((n, p) => n + (p.pdf_key ? 1 : 0), 0), [kb]);
}

/** Top-bar control: "Sign in for PDFs" when signed out, a quiet status chip when signed in. */
export function PdfSignInButton() {
  const access = usePdfAccess();
  const here = useHere();
  const count = usePdfCount();
  if (!count || access.state === "checking" || access.state === "unavailable") return null;
  if (access.state === "signed-in") {
    return (
      <span className="chip h-8 gap-1.5 px-2.5 text-[0.8125rem]" title={`Signed in${access.email ? ` as ${access.email}` : ""}. Private PDFs are unlocked; sign out from the sidebar.`}>
        <IconUnlock size={14} className="text-ok" />
        <span className="hidden sm:inline">PDFs unlocked</span>
        <span className="sr-only sm:hidden">Signed in. Private PDFs unlocked.</span>
      </span>
    );
  }
  return (
    <a href={pdfLoginHref(here)} className="btn" title={`Sign in with Cloudflare Access to open the private PDF copies of ${fmtInt(count)} papers`}>
      <IconLock size={14} />
      <span className="hidden sm:inline">Sign in for PDFs</span>
      <span className="sr-only sm:hidden">Sign in for private PDFs</span>
    </a>
  );
}

/** Sidebar / mobile-menu panel: status, who is signed in, sign in / sign out. */
export function PdfAccountPanel({ className }: { className?: string }) {
  const access = usePdfAccess();
  const here = useHere();
  const count = usePdfCount();
  if (!count) return null;
  return (
    <div className={cx("text-xs text-ink-3", className)}>
      <p className="flex items-center gap-1.5 font-medium text-ink-2">
        {access.state === "signed-in" ? <IconUnlock size={13} className="text-ok" /> : <IconLock size={13} />}
        Private PDFs
      </p>
      {access.state === "checking" ? <p className="mt-1">Checking sign-in…</p> : null}
      {access.state === "signed-out" ? (
        <>
          <p className="mt-1">{fmtInt(count)} papers have a private copy. Sign in to open them.</p>
          <a href={pdfLoginHref(here)} className="btn btn-primary mt-2 h-7 w-full justify-center">Sign in</a>
        </>
      ) : null}
      {access.state === "signed-in" ? (
        <p className="mt-1">
          Signed in{access.email ? <> as <span className="break-all text-ink-2">{access.email}</span></> : null}.{" "}
          <a href={PDF_LOGOUT_HREF} className="link">Sign out</a>
        </p>
      ) : null}
      {access.state === "rejected" ? (
        <p className="mt-1 text-warn">
          Signed in, but the PDF server did not accept the session.{" "}
          <a href={pdfLoginHref(here)} className="link">Try again</a> · <a href={PDF_LOGOUT_HREF} className="link">Sign out</a>
        </p>
      ) : null}
      {access.state === "unavailable" ? <p className="mt-1">The PDF server is not reachable from here.</p> : null}
    </div>
  );
}
