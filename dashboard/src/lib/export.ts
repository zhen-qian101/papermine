// BibTeX / CSV / JSON export plus browser download and clipboard helpers.
import type { Paper } from "../types.ts";
import { doiUrl, safeUrl } from "./format.ts";

// ---------------------------------------------------------------- BibTeX
const LATEX_SPECIAL: Record<string, string> = {
  "\\": "\\textbackslash{}", "{": "\\{", "}": "\\}", "%": "\\%", "&": "\\&", "$": "\\$", "#": "\\#", "_": "\\_", "~": "\\textasciitilde{}", "^": "\\textasciicircum{}",
};
const bibEscape = (s: string | null | undefined): string => String(s ?? "").replace(/[\\{}%&$#_~^]/g, (c) => LATEX_SPECIAL[c]);
const asciiFold = (s: string) => s.normalize("NFKD").replace(/[̀-ͯ]/g, "");

/** lastname + year + first significant title word, e.g. "lovelace2026verifying". */
export function citeKey(p: Pick<Paper, "authors" | "year" | "title">): string {
  const last = asciiFold((p.authors?.[0] ?? "anon").trim().split(/\s+/).pop() ?? "anon").toLowerCase().replace(/[^a-z]/g, "") || "anon";
  const stop = new Set(["the", "and", "for", "with", "from", "towards", "toward", "when", "what", "does", "are", "can", "how", "into", "your"]);
  const words = asciiFold(p.title ?? "").toLowerCase().match(/[a-z]{3,}/g) ?? [];
  const word = words.find((w) => !stop.has(w)) ?? "paper";
  return `${last}${p.year ?? ""}${word}`;
}

function bibType(p: Paper): "inproceedings" | "article" | "misc" {
  if (p.tier === "journal") return "article";
  return "inproceedings";
}

export function toBibtexEntry(p: Paper, key = citeKey(p)): string {
  const type = bibType(p);
  const fields: [string, string | number | null | undefined][] = [
    ["title", `{${bibEscape(p.title)}}`],
    ["author", (p.authors ?? []).map(bibEscape).join(" and ")],
    [type === "article" ? "journal" : "booktitle", bibEscape(p.venue.replace(/\s+\d{4}$/, "") || p.venue)],
    ["year", p.year],
    ["doi", p.doi ? bibEscape(p.doi) : null],
    ["url", safeUrl(p.url) ?? doiUrl(p.doi)],
    ["eprint", p.arxiv ? bibEscape(p.arxiv) : null],
    ["archiveprefix", p.arxiv ? "arXiv" : null],
  ];
  const body = fields
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `  ${k} = {${v}}`)
    .join(",\n");
  return `@${type}{${key},\n${body}\n}`;
}

/** BibTeX for several papers; duplicate cite keys get a/b/c suffixes. */
export function toBibtex(papers: Paper[]): string {
  const seen = new Map<string, number>();
  return papers
    .map((p) => {
      const base = citeKey(p);
      const n = seen.get(base) ?? 0;
      seen.set(base, n + 1);
      return toBibtexEntry(p, n === 0 ? base : `${base}${String.fromCharCode(97 + ((n - 1) % 26))}`);
    })
    .join("\n\n") + "\n";
}

// ---------------------------------------------------------------- CSV
export interface CsvColumn<T> { header: string; value: (row: T) => unknown }

const csvCell = (v: unknown): string => {
  let s = v === null || v === undefined ? "" : Array.isArray(v) ? v.join("; ") : String(v);
  // neutralise spreadsheet formula injection from untrusted text
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};

export function toCSV<T>(rows: T[], columns: CsvColumn<T>[]): string {
  return [columns.map((c) => csvCell(c.header)).join(","), ...rows.map((r) => columns.map((c) => csvCell(c.value(r))).join(","))].join("\r\n") + "\r\n";
}

export const PAPER_CSV_COLUMNS: CsvColumn<Paper>[] = [
  { header: "id", value: (p) => p.id },
  { header: "title", value: (p) => p.title },
  { header: "authors", value: (p) => p.authors },
  { header: "venue", value: (p) => p.venue },
  { header: "year", value: (p) => p.year },
  { header: "tier", value: (p) => p.tier },
  { header: "pub_date", value: (p) => p.pub_date },
  { header: "score", value: (p) => p.judgment.score },
  { header: "judge", value: (p) => p.judgment.judge },
  { header: "variants", value: (p) => p.judgment.variants },
  { header: "glm_score", value: (p) => p.llm_judgment?.score ?? "" },
  { header: "method_family", value: (p) => p.summary?.method_family ?? "" },
  { header: "datasets", value: (p) => p.datasets.map((d) => `${d.name} (${d.role})`) },
  { header: "methods", value: (p) => p.methods },
  { header: "frameworks", value: (p) => p.frameworks },
  { header: "tldr", value: (p) => p.summary?.tldr ?? "" },
  { header: "rationale", value: (p) => p.judgment.rationale },
  { header: "doi", value: (p) => p.doi },
  { header: "arxiv", value: (p) => p.arxiv },
  { header: "url", value: (p) => safeUrl(p.url) ?? "" },
];

export const papersToCSV = (papers: Paper[]): string => toCSV(papers, PAPER_CSV_COLUMNS);
export const toJSON = (value: unknown): string => JSON.stringify(value, null, 2) + "\n";

// ---------------------------------------------------------------- browser helpers
export function downloadFile(filename: string, content: string, mime = "text/plain;charset=utf-8"): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename.replace(/[^\w.-]+/g, "_");
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const downloadBibtex = (papers: Paper[], name = "papermine") => downloadFile(`${name}.bib`, toBibtex(papers), "application/x-bibtex;charset=utf-8");
export const downloadCSV = (papers: Paper[], name = "papermine") => downloadFile(`${name}.csv`, "﻿" + papersToCSV(papers), "text/csv;charset=utf-8");
export const downloadJSON = (value: unknown, name = "papermine") => downloadFile(`${name}.json`, toJSON(value), "application/json;charset=utf-8");

/** Copy text; resolves false if the browser refuses (no permission / insecure context). */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the legacy path */
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}
