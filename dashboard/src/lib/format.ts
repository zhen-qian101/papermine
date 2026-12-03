// Formatting helpers. Every string from the data is untrusted: render it as text
// (React escapes it) and pass URLs through safeUrl() before using them in href.
import type { Paper, VenueStat } from "../types.ts";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function parseIso(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  // date-only strings are calendar dates: read them as UTC so they never shift a day
  const d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(iso) ? `${iso}T00:00:00Z` : iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "2 Dec 2026" (UTC). Returns fallback for missing/invalid input. */
export function fmtDate(iso: string | null | undefined, fallback = "—"): string {
  const d = parseIso(iso);
  if (!d) return fallback;
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`;
}

/** "2 Dec 2026, 09:00 UTC" */
export function fmtDateTime(iso: string | null | undefined, fallback = "—"): string {
  const d = parseIso(iso);
  if (!d) return fallback;
  if (iso && /^\d{4}-\d{2}-\d{2}$/.test(iso)) return fmtDate(iso);
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return `${fmtDate(iso)}, ${hh}:${mm} UTC`;
}

/** "Nov 2026" */
export function fmtMonth(iso: string | null | undefined, fallback = "—"): string {
  const d = parseIso(iso);
  return d ? `${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}` : fallback;
}

/** Whole days between two instants (b - a), rounded down. */
export function daysBetween(a: string, b: string): number {
  const da = parseIso(a), db = parseIso(b);
  if (!da || !db) return NaN;
  return Math.floor((db.getTime() - da.getTime()) / 86_400_000);
}

const intFmt = new Intl.NumberFormat("en-US");
export const fmtInt = (n: number | null | undefined, fallback = "—"): string =>
  n === null || n === undefined || Number.isNaN(n) ? fallback : intFmt.format(n);

/** Compact count: 1.2k, 18k, 3.4M */
export function fmtCompact(n: number | null | undefined, fallback = "—"): string {
  if (n === null || n === undefined || Number.isNaN(n)) return fallback;
  if (Math.abs(n) < 1000) return String(n);
  if (Math.abs(n) < 10_000) return `${(n / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  if (Math.abs(n) < 1_000_000) return `${Math.round(n / 1000)}k`;
  return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
}

export function fmtPct(part: number, whole: number, digits = 0): string {
  if (!whole) return "—";
  return `${((100 * part) / whole).toFixed(digits)}%`;
}

/** plural(3, "paper") -> "3 papers"; plural(1, "query", "queries") -> "1 query" */
export function plural(n: number, one: string, many = `${one}s`): string {
  return `${fmtInt(n)} ${n === 1 ? one : many}`;
}

export function truncate(s: string | null | undefined, max: number): string {
  if (!s) return "";
  return s.length <= max ? s : `${s.slice(0, Math.max(0, max - 1)).trimEnd()}…`;
}

/** "Ada Lovelace, Alan Turing, Grace Hopper et al." */
export function fmtAuthors(authors: string[] | null | undefined, max = 3): string {
  const a = (authors ?? []).filter(Boolean);
  if (a.length === 0) return "Unknown authors";
  if (a.length <= max) return a.join(", ");
  return `${a.slice(0, max).join(", ")} et al.`;
}

/** Last name of the first author, for compact citations: "Lovelace et al." */
export function firstAuthorShort(authors: string[] | null | undefined): string {
  const a = (authors ?? []).filter(Boolean);
  if (!a.length) return "Anon.";
  const last = a[0].trim().split(/\s+/).pop() ?? a[0];
  return a.length > 1 ? `${last} et al.` : last;
}

/** "ACL 2026 Findings" / "NeurIPS 2025" */
export function fmtVenue(p: Pick<Paper, "venue" | "tier" | "track">): string {
  if (p.tier === "findings" && !/findings/i.test(p.venue)) return `${p.venue} Findings`;
  return p.venue;
}

export function venueKindLabel(v: Pick<VenueStat, "kind" | "family">): string {
  const fam = v.family === "nlp" ? "NLP" : "ML";
  return v.kind === "conference" ? `${fam} conference` : v.kind === "journal" ? `${fam} journal` : `${fam} workshop`;
}

// ---------------------------------------------------------------- links (untrusted input)

/** Only http(s) URLs survive; anything else (javascript:, data:, relative junk) -> null. */
export function safeUrl(url: string | null | undefined): string | null {
  if (!url || typeof url !== "string") return null;
  try {
    const u = new URL(url.trim());
    return u.protocol === "https:" || u.protocol === "http:" ? u.toString() : null;
  } catch {
    return null;
  }
}

export function doiUrl(doi: string | null | undefined): string | null {
  if (!doi) return null;
  const clean = doi.trim().replace(/^https?:\/\/(dx\.)?doi\.org\//i, "").replace(/^doi:/i, "");
  if (!/^10\.\d{4,9}\/\S+$/.test(clean)) return null;
  return `https://doi.org/${clean.split("/").map(encodeURIComponent).join("/")}`;
}

export function arxivUrl(id: string | null | undefined): string | null {
  if (!id) return null;
  const clean = id.trim().replace(/^arxiv:/i, "");
  if (!/^([a-z-]+(\.[A-Z]{2})?\/\d{7}|\d{4}\.\d{4,5})(v\d+)?$/i.test(clean)) return null;
  return `https://arxiv.org/abs/${clean}`;
}

export function openreviewUrl(id: string | null | undefined): string | null {
  if (!id || !/^[A-Za-z0-9_-]{4,64}$/.test(id.trim())) return null;
  return `https://openreview.net/forum?id=${encodeURIComponent(id.trim())}`;
}

/** The private copy of a paper's PDF, served by this site's Worker behind Cloudflare Access. */
export function privatePdfUrl(key: string | null | undefined): string | null {
  return key && /^[A-Za-z0-9._-]{1,200}\.pdf$/.test(key) ? `/pdf/${encodeURIComponent(key)}` : null;
}

/** Links for a paper, in display order, already sanitised. */
export function paperLinks(
  p: Pick<Paper, "url" | "pdf_url" | "pdf_key" | "doi" | "arxiv" | "openreview">,
  { privateCopy = true }: { privateCopy?: boolean } = {},
): { label: string; href: string }[] {
  const out: { label: string; href: string }[] = [];
  const add = (label: string, href: string | null) => { if (href && !out.some((l) => l.href === href)) out.push({ label, href }); };
  if (privateCopy) add("PDF (private copy)", privatePdfUrl(p.pdf_key));
  add("Paper page", safeUrl(p.url));
  add("PDF at source", safeUrl(p.pdf_url));
  add("DOI", doiUrl(p.doi));
  add("arXiv", arxivUrl(p.arxiv));
  add("OpenReview", openreviewUrl(p.openreview));
  return out;
}
