// Fetches /data/*.json (same origin, no external requests), validates it and
// builds the KB. The result is cached for the lifetime of the tab.
import type { GraphData } from "../types.ts";
import { buildKB, type KB } from "./kb.ts";
import { checkDatasets, checkEdges, checkGraph, checkMeta, checkPapers, checkScreening, checkWorks, DataError } from "./validate.ts";

const BASE = `${import.meta.env.BASE_URL}data/`;
const HINT_MISSING = "Run `npm run fixture` for demo data, or `pm dashboard claim-verification` to export the real knowledge base, then rebuild.";

async function fetchJson(file: string): Promise<unknown> {
  let res: Response;
  try {
    res = await fetch(BASE + file, { headers: { Accept: "application/json" } });
  } catch {
    throw new DataError(file, `Could not reach ${BASE}${file}. Check your connection and reload the page.`);
  }
  if (!res.ok) throw new DataError(file, `${BASE}${file} returned HTTP ${res.status}.`, HINT_MISSING);
  const text = await res.text();
  // With SPA fallback a missing file is answered with index.html (200, text/html).
  if (/^\s*</.test(text)) throw new DataError(file, `${BASE}${file} is missing from this deployment (the server returned the app page instead of JSON).`, HINT_MISSING);
  try {
    return JSON.parse(text) as unknown;
  } catch (e) {
    throw new DataError(file, `${file} is not valid JSON (${(e as Error).message}).`, "Re-run the export; the file may have been truncated.");
  }
}

let kbPromise: Promise<KB> | null = null;

/** Load and validate every contract file except graph.json. Cached; a failure is not cached. */
export function loadKB(): Promise<KB> {
  if (!kbPromise) {
    kbPromise = (async () => {
      const [meta, papers, works, edges, datasets, screening] = await Promise.all(
        ["meta.json", "papers.json", "works.json", "edges.json", "datasets.json", "screening.json"].map(fetchJson),
      );
      const m = checkMeta(meta);
      const p = checkPapers(papers), w = checkWorks(works), e = checkEdges(edges), d = checkDatasets(datasets), s = checkScreening(screening);
      const issues = [...p.dropped, ...w.dropped, ...e.dropped, ...d.dropped, ...s.dropped];
      if (issues.length) console.warn(`papermine: skipped ${issues.length} malformed row(s):\n${issues.slice(0, 50).join("\n")}`);
      return buildKB({ meta: m, papers: p.rows, works: w.rows, edges: e.rows, datasets: d.rows, screening: s.rows, issues });
    })().catch((err) => {
      kbPromise = null;
      throw err;
    });
  }
  return kbPromise;
}

let graphPromise: Promise<GraphData> | null = null;

/** graph.json (built by scripts/layout.mjs). Loaded on demand by the citation map. */
export function loadGraph(): Promise<GraphData> {
  if (!graphPromise) {
    graphPromise = fetchJson("graph.json").then(checkGraph).catch((err) => {
      graphPromise = null;
      throw err;
    });
  }
  return graphPromise;
}
