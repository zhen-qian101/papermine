// Input validation for the live-search API (docs/live-search.md §4, §6).
//
// Every value that reaches the hub comes from a browser or the runner, so it is
// checked here before it touches storage: types, lengths, enums and id charsets.
// A failed check throws HttpError, which the hub turns into a JSON error response.
import type { ControlAction, DigestStatus, LiveEventType, Mode, Status } from "../../shared/live.ts";

export class HttpError extends Error {
  readonly status: number;
  readonly headers: Record<string, string>;
  constructor(status: number, message: string, headers: Record<string, string> = {}) {
    super(message);
    this.status = status;
    this.headers = headers;
  }
}

export const MODES: readonly Mode[] = ["quick", "full"];
export const STATUSES: readonly Status[] = [
  "queued", "keyword", "drafting", "review", "planning", "scoring", "paused", "stopped", "done", "failed",
];
export const ACTIONS: readonly ControlAction[] = ["pause", "resume", "stop", "continue_full"];
export const DIGEST_STATUSES: readonly DigestStatus[] = ["queued", "fetching", "digesting", "done", "failed"];
export const EVENT_TYPES: readonly LiveEventType[] = [
  "status", "keyword_results", "spec", "plan", "batch_started", "batch_done", "batch_retry",
  "batch_failed", "progress", "digest_status", "rescored", "waiting_slot",
];

/** Server-made search ids (16 url-safe chars), with room for other url-safe ids. */
const SEARCH_ID = /^[A-Za-z0-9_-]{8,64}$/;
/** Corpus ids: "acl:2025.acl-long.1", "openreview:zzlztyx1yj", "colm:2026/0073cc...". */
const PAPER_ID = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$/;
/** The hub's storage id as a runner echoes it (the hub makes a crypto.randomUUID()). */
const HUB_ID = /^[A-Za-z0-9-]{1,64}$/;
/** Control characters other than tab / newline / carriage return. */
function hasControl(s: string): boolean {
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if ((c < 0x20 && c !== 0x09 && c !== 0x0a && c !== 0x0d) || c === 0x7f) return true;
  }
  return false;
}

export const QUERY_MIN = 3;
export const QUERY_MAX = 500;
export const DIGEST_IDS_MAX = 50;
export const SPEC_MAX_BYTES = 32 * 1024;

export function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

export function bad(message: string): HttpError {
  return new HttpError(400, message);
}

/** The request body as a JSON object ("" or null counts as {}). */
export function parseJsonObject(body: string | null): Record<string, unknown> {
  if (body === null || body.trim() === "") return {};
  let v: unknown;
  try {
    v = JSON.parse(body);
  } catch {
    throw bad("Body is not valid JSON.");
  }
  if (!isObject(v)) throw bad("Body must be a JSON object.");
  return v;
}

export function oneOf<T extends string>(v: unknown, allowed: readonly T[], what: string): T {
  if (typeof v !== "string" || !(allowed as readonly string[]).includes(v)) {
    throw bad(`${what} must be one of: ${allowed.join(", ")}.`);
  }
  return v as T;
}

export function text(v: unknown, what: string, max: number, min = 0): string {
  if (typeof v !== "string") throw bad(`${what} must be a string.`);
  if (v.length < min || v.length > max) throw bad(`${what} must be ${min}..${max} characters.`);
  return v;
}

/** `v` when it is a string (cut to `max`), else `fallback`. For display-only fields. */
export function optText(v: unknown, max: number, fallback: string | null = null): string | null {
  return typeof v === "string" ? v.slice(0, max) : fallback;
}

export function int(v: unknown, what: string, min = 0, max = Number.MAX_SAFE_INTEGER): number {
  if (typeof v !== "number" || !Number.isInteger(v) || v < min || v > max) {
    throw bad(`${what} must be an integer in ${min}..${max}.`);
  }
  return v;
}

export function isSearchId(v: unknown): v is string {
  return typeof v === "string" && SEARCH_ID.test(v);
}

export function isPaperId(v: unknown): v is string {
  // "/" only between non-empty parts: "/digests/acl:1/" must not name "acl:1/"
  return typeof v === "string" && PAPER_ID.test(v) && !v.endsWith("/") && !v.includes("//");
}

export function paperId(v: unknown, what = "paper_id"): string {
  if (!isPaperId(v)) throw bad(`${what} is not a valid paper id.`);
  return v;
}

/** An optional hub id (null when absent): 1..64 characters of A-Z, a-z, 0-9 and "-". */
export function optHubId(v: unknown, what = "hub_id"): string | null {
  if (v === undefined) return null;
  if (typeof v !== "string" || !HUB_ID.test(v)) throw bad(`${what} must be 1..64 characters of A-Z, a-z, 0-9 and -.`);
  return v;
}

/** The topic as typed: trimmed, 3..500 characters, no control characters. */
export function query(v: unknown): string {
  if (typeof v !== "string") throw bad("query must be a string.");
  const q = v.trim();
  if (q.length < QUERY_MIN || q.length > QUERY_MAX) {
    throw bad(`query must be ${QUERY_MIN}..${QUERY_MAX} characters.`);
  }
  if (hasControl(q)) throw bad("query contains control characters.");
  return q;
}

/** 1..max distinct paper ids, in the order given. */
export function paperIds(v: unknown, max = DIGEST_IDS_MAX): string[] {
  if (!Array.isArray(v) || v.length < 1 || v.length > max) {
    throw bad(`paper_ids must be a list of 1..${max} ids.`);
  }
  const ids = v.map((x, i) => paperId(x, `paper_ids[${i}]`));
  return [...new Set(ids)];
}

/** ?after=<seq>: a non-negative integer, 0 when missing. */
export function cursor(v: string | null, what: string): number {
  if (v === null || v === "") return 0;
  if (!/^\d{1,15}$/.test(v)) throw bad(`${what} must be a non-negative integer.`);
  return Number(v);
}

function stringList(v: unknown, what: string, maxItems: number, maxLen: number): void {
  if (v === undefined) return;
  if (!Array.isArray(v) || v.length > maxItems || v.some((s) => typeof s !== "string" || s.length > maxLen)) {
    throw bad(`${what} must be a list of at most ${maxItems} strings.`);
  }
}

/**
 * A topic spec as edited by the user. Only the structure is checked here; the
 * runner's normalize_spec() validates the content before using it.
 */
export function spec(v: unknown): Record<string, unknown> {
  if (!isObject(v)) throw bad("spec must be an object.");
  if (new TextEncoder().encode(JSON.stringify(v)).length > SPEC_MAX_BYTES) {
    throw bad(`spec must be at most ${SPEC_MAX_BYTES / 1024} KB.`);
  }
  text(v.label, "spec.label", 300, 1);
  for (const k of ["rewritten_query", "description", "core_definition", "guard"]) {
    if (v[k] !== undefined) text(v[k], `spec.${k}`, 4000);
  }
  for (const k of ["interpretation_notes", "near_misses", "keywords"]) {
    stringList(v[k], `spec.${k}`, 100, 1000);
  }
  if (!Array.isArray(v.variants) || v.variants.length < 1 || v.variants.length > 40) {
    throw bad("spec.variants must be a list of 1..40 variants.");
  }
  v.variants.forEach((variant: unknown, i: number) => {
    if (!isObject(variant)) throw bad(`spec.variants[${i}] must be an object.`);
    text(variant.id, `spec.variants[${i}].id`, 20, 1);
    for (const k of ["label", "inclusion", "exclusion"]) {
      if (variant[k] !== undefined) text(variant[k], `spec.variants[${i}].${k}`, 4000);
    }
  });
  if (v.rubric !== undefined) {
    if (!isObject(v.rubric) || Object.values(v.rubric).some((s) => typeof s !== "string" || s.length > 4000)) {
      throw bad("spec.rubric must map scores to strings.");
    }
  }
  return v;
}
