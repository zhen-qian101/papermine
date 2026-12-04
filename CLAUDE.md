# papermine: notes for Claude Code

papermine is a paper knowledge base: conference ingest, glm relevance screening of the
whole corpus, curated judgments, full-paper summaries, citations, a Cloudflare dashboard,
and live topic search. Start with README.md; the live-search contract is
docs/live-search.md.

## Where the data is (read it from here)

Everything generated lives under the storage root (`[storage].root` in
`config.local.toml`, or `PM_STORAGE_ROOT`; `python3 -c "from papermine.config import CFG; print(CFG.storage_root)"`
prints it without network calls), never in the repo.

- `<storage>/papermine.db` (SQLite) holds everything:
  - `corpus` (papers: title, abstract, venue, year, links; FTS5 index)
  - `live_searches` (query, mode, status, the glm topic spec as JSON)
  - `live_scores` (per search and paper: score 0–3, variants, glm's reason, digest re-score)
  - `live_plan` (batches, timing)
  - `digests` (v3 8-aspect digests from full text, shared by all searches)
  - `summaries` (full-paper summaries of curated papers)
  - judgments, works and refs for the curated topics
- `<storage>/live-exports/*.md`: readable copies of live searches. Refresh them with
  `./pm live export --all`; the list is in `index.md`. Prefer these for reading results.
- `./pm live status` lists live searches. `./pm show ID` prints a stored paper and its
  summary.
- `kb/<topic>/judgments.jsonl`: Claude's curated relevance judgments, imported into the DB
  with `./pm judge import`.

Open the DB read-only (`sqlite3 'file:<storage>/papermine.db?mode=ro'`, or Python
`sqlite3.connect('file:...?mode=ro', uri=True)`). The live runner (`pm live serve`, a
systemd user service) writes to it all the time.

## Rules

- Secrets live in `config.local.toml` (gitignored): the Ollama key and the runner token.
  Never print, log or commit them.
- The pipeline LLM is Ollama Cloud `glm-5.3-flash`, with think "max" (or "high"), never
  lower and never `true`. On truncation, raise the output budget. There are no Anthropic
  API calls in the pipeline; Claude's own relevance judgments go into `kb/` as data.
- `max_concurrency = 1`: one cloud slot, shared with every papermine process and other
  projects.
- Keyword search only orders what glm reads; it is never the relevance gate.
- PDFs and the database never go into the repo; the repo is public.
- Only one runner database may poll the deployed hub. Test runners use a scratch
  `PM_STORAGE_ROOT` and a local `wrangler dev`, never the deployed dashboard.
- A push to `main` that touches `dashboard/**` redeploys the public dashboard.

## Open design notes

- `docs/cloudflare-only-option.md`: the costs of running live search entirely on
  Cloudflare. Recorded for a future decision; not planned.

## Checks

```bash
python -m pytest -q && ruff check papermine tests
cd dashboard && npm run lint && npm run typecheck && npm test && npm run build
```
