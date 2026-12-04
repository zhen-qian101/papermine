# papermine

papermine builds a topic knowledge base from recent NLP and ML conference papers.
It downloads each venue's paper metadata, has an LLM read **every** paper to decide
whether it is relevant to a topic, records a final relevance decision, summarises
the relevant papers from their full PDFs, maps what they cite, and publishes the
result as a static dashboard on Cloudflare.

The topic shipped with the repo is **scientific claim verification**, together with
14 variants (evidence retrieval, biomedical and climate claims, tables and charts,
numerical claims, citation verification, scientific hallucination, and others; see
[papermine/topics/claim_verification.py](papermine/topics/claim_verification.py)).

```
 venue metadata ──▶ corpus (SQLite) ──▶ glm triage of every paper ──▶ curated final judgment
 (ACL Anthology,     ~58k papers,        title + abstract, score 0-3,   (score, variants, datasets,
  PMLR, OpenReview,  25 venue editions   variants, one-line reason      methods, frameworks)
  NeurIPS/ICLR/COLM                                                           │
  proceedings)                                                                ▼
                          dashboard JSON ◀── citations + core works ◀── full-paper summaries
                          (Cloudflare)       (OpenAlex, S2 fallback)    (glm reads the PDF)
```

All LLM calls go to **glm-5.3-flash on Ollama Cloud** at thinking effort `max`.

## Quick start

```bash
cp config.example.toml config.local.toml   # paste your Ollama Cloud key; set [storage].root
pip install -r requirements.txt            # pypdf (Docling is optional, see [pdf].backend)
./pm config-check                          # prints the effective config, checks key + storage

./pm ingest --default                      # download metadata for the default venues
./pm triage claim-verification             # glm reads every paper (hours; resumable)
./pm judge export claim-verification       # candidates for the final decision
./pm judge import claim-verification kb/claim-verification/judgments.jsonl
./pm fetch claim-verification              # PDFs of papers with final score >= 2
./pm summarize claim-verification          # glm full-paper summaries
./pm cite claim-verification               # references and core works
./pm dashboard claim-verification --out dashboard/public/data
./pm status claim-verification             # funnel: corpus -> triage -> ... -> refs
```

`./pm run claim-verification` chains these steps (ingest, triage, keyword cross-check,
fetch, summarize, cite, dashboard). Every step is resumable: re-running a command skips
work that is already stored.

## How each stage works

### 1. Ingesting conference papers

`pm ingest` downloads paper metadata (title, authors, abstract, PDF link) for each
registered venue edition and stores it in the `corpus` table. No LLM is involved.

| Source | Venues | Code |
|---|---|---|
| ACL Anthology XML on GitHub | ACL, EMNLP, NAACL, EACL, AACL, COLING, CoNLL, LREC, TACL, FEVER, SDP | [sources/venues/acl_anthology.py](papermine/sources/venues/acl_anthology.py) |
| PMLR BibTeX | ICML | [sources/venues/pmlr.py](papermine/sources/venues/pmlr.py) |
| Proceedings sites and conference JSON | NeurIPS, ICLR, COLM | [sources/venues/proceedings.py](papermine/sources/venues/proceedings.py), [virtual_dump.py](papermine/sources/venues/virtual_dump.py) |
| OpenReview anonymous search | abstracts for title-only venues | [sources/venues/openreview_public.py](papermine/sources/venues/openreview_public.py) |

`./pm venues` lists every registered edition with its paper and abstract counts. Venue
editions that do not exist (NAACL 2026, SDP 2026) are registered but marked as such.

### 2. Screening for relevance (glm reads every paper)

`pm triage TOPIC` ([pipeline/triage.py](papermine/pipeline/triage.py),
[llm/triage.py](papermine/llm/triage.py)) sends the whole corpus to glm-5.3-flash. There is
no keyword pre-filter.

- Papers with an abstract go 60 per call (title plus a 700-character abstract excerpt).
  Papers from venues that publish only titles go 120 per call, judged on recall.
- The prompt gives the topic description, the 15 variants and a 0-3 scale. glm judges by
  meaning, not vocabulary, and returns a score, the matching variants and a short reason
  for each paper it considers relevant.
- Papers flagged from their title alone get their abstract fetched and are triaged again
  with it.
- Every result is stored in the `triage` table, so an interrupted run resumes where it
  stopped. Flagged papers also get a glm judgment row that feeds the next stage.

Measured throughput is about 4 papers per second at one cloud slot, so the full corpus
takes about 4 hours.

`pm screen TOPIC` still runs a keyword (SQLite FTS5) search with topic-specific
vocabulary. It is a recall cross-check only: `pm triage TOPIC --audit` lists keyword hits
that glm scored 0, for a second look.

### 3. Final relevance decision

glm's triage is a first opinion. The final decision is a curated judgment made by Claude
in a review session, stored in [kb/](kb/) as JSONL and loaded with `pm judge import`.
Every paper glm flagged, and every keyword hit glm scored 0, is judged in batches: a
blind judge sees only the title and abstract, then a skeptical reviewer compares that
verdict with glm's and the keyword evidence and revises it where needed. Borderline
cases (score 2-3 without high confidence, and any paper where glm and the judgment fall
on different sides of the relevance line) go to a panel of three independent judges, and
the median vote is kept.
Each judgment records a 0-3 score, the variants, dataset / methodology / framework
sub-scores, the datasets, methods and frameworks named in the paper, the evidence
modality, the domain, and a rationale. When a paper has several judgments, a curated one
outranks glm, and a full-text judgment outranks an abstract one
([store/db.py](papermine/store/db.py) `final_judgment`).

### 4. Full-paper summaries

`pm fetch` downloads PDFs for papers with final score >= 2 from the venue (or its
camera-ready proceedings, or arXiv); if those fail it looks the title up on OpenAlex and
Semantic Scholar for an open-access copy. OpenReview-only papers cannot be downloaded
anonymously. `pm pdfs push` ([pipeline/r2.py](papermine/pipeline/r2.py)) copies new or
changed PDFs to a private Cloudflare R2 bucket (see [Private PDFs](#private-pdfs)).
`pm summarize`
([pipeline/summarize.py](papermine/pipeline/summarize.py),
[llm/prompts_v2.py](papermine/llm/prompts_v2.py)) extracts the PDF text (pypdf, or IBM
Docling when installed), keeps up to 110k characters of body plus 25k characters of the
references section, and asks glm for a structured summary: TL;DR, problem,
contribution, methodology, results, limitations, datasets (new, existing or curated),
methods, frameworks, and up to 15 key references with their role. If a reply is cut off,
papermine retries once with a larger output budget at the same thinking level.

### 5. Citations and core works

`pm cite` ([pipeline/cite.py](papermine/pipeline/cite.py)) resolves each relevant paper on
OpenAlex (DOI batches first, then exact-title match, with Semantic Scholar as a fallback),
stores its references, and marks **core works**: works cited by at least 3 relevant
papers, or by 2 when a summary names them as a key reference.

The key references named in each summary are matched to fetched works by title. A paper
links a given work at most once; when several of its key references match the same
work, the closest title wins. Each run replaces the processed papers' earlier key links,
so its counts are totals for those papers, not new links: `key references: L of N named
in P summaries are linked to a work` (stats `key_ref_links` and `key_refs_named`). A run
made while `pm summarize` is still writing counts only the summaries written so far.

### 6. Dashboard

`pm dashboard` ([pipeline/export_dashboard.py](papermine/pipeline/export_dashboard.py))
writes the JSON snapshot that the dashboard in [dashboard/](dashboard/) reads. The
dashboard is a Vite + React single-page app hosted on Cloudflare Workers Static Assets.
[.github/workflows/deploy-dashboard.yml](.github/workflows/deploy-dashboard.yml) deploys
it on every push to `main` that changes `dashboard/`. See
[dashboard/README.md](dashboard/README.md) for development and deploy details.

## Live search

The dashboard's **Live search** page (`/live`) screens the corpus for any topic typed in
plain words. glm writes a topic spec from the query, then reads the papers in batches
and scores each one 0-3 with a reason; results stream into the page. Keyword (BM25)
matches appear at once but only order the reading queue: a paper glm has not read is
shown as unread, never as irrelevant. Design and API:
[docs/live-search.md](docs/live-search.md).

| Mode | What glm reads | Time |
|---|---|---|
| **Quick search** (default) | the spec is accepted automatically; glm reads the first `[live].quick_batches` batches (~780 papers, likeliest first) | ~10–25 min |
| **Full screening** | you review and edit the spec first; glm reads every paper (titles only where there is no abstract) | ~2–2.5 h (narrow topic) to ~5.5–7 h (broad), estimated from measured batch times |

Scores are recall first: glm gives 3 or 2 only when a paper meets the spec's guard, and 1
to adjacent work (the same task on other content or in another domain, another task on
the same object of study, or a general method tested on the topic's datasets), so that
it still shows. This rule dates from 2026-12-04 and the times above were measured before
it, so expect more score-1 results and somewhat longer runs. The rules and one measured
evaluation are in [docs/live-search.md](docs/live-search.md) §3.

A finished quick search can **continue to the full screening** without reading any paper
twice. Ticked papers can get an 8-aspect **digest** from their PDF (`pm digest` locally).

The work runs on your machine, not on Cloudflare: `./pm live serve` connects the local
corpus and glm (one request at a time, as everywhere in papermine) to the dashboard's
hub. It only makes outbound requests (it polls; no open port, no tunnel), keeps its state
in the local database, and resumes unfinished searches after a restart. `./pm live search
"<query>"` runs a search in the terminal without the hub; `./pm live status` lists them.

Results, digests and specs are kept in the local database. `./pm live export --all` writes
a readable Markdown copy of every search (spec, each paper scored >= 1 with glm's reason,
digests, curated summary TL;DRs; abstracts for scores 2–3) to `<storage>/live-exports/`,
with an `index.md`; `./pm live export ID --stdout` prints one.

```bash
./pm live serve                    # [live] hub_url + runner_token from config.local.toml
./pm live serve --once             # one poll/handle/flush cycle, no glm (smoke test)
./pm live serve --dry-llm          # fake glm, for testing the page (scores are meaningless)
```

Ctrl-C or SIGTERM lets the glm call in flight finish (up to 180 s from the signal), sends
the remaining events and exits. A hub request already in flight makes no further attempt,
and each request after the signal gets one attempt of at most 10 s, so a hung hub holds
up the stop for about 40 s at most. A second signal exits within about 2.5 s, even when a
hub request hangs (the interrupted batch is read again next time; unsent events stay in
the local database).

One runner database can serve several hubs, for example the deployed dashboard and a local
`wrangler dev`. Each search remembers the hub it came from. When a hub's storage is reset
(a wiped `wrangler dev` state), the runner notices it (the hub's `hub_id` changes), stops
only that hub's unfinished searches and then receives every command of the reset hub.

The other way round, when the runner's database is lost or replaced, the runner reports
the hub's unfinished searches it has no record of as lost, about one poll after it starts.
Such a search shows as failed with "The runner lost this search" and keeps its results
until you delete it: the hub never drops it to make room for a new search. It cannot be
resumed; **Search again** fills in a new search with the same words and mode. Digests
still work there, but its papers get no re-score from the digest. If the runner that has
the search reports it again (its old database is back, or it restarts with the search
paused or in review), the search is no longer lost and can run again.

Only one runner database should poll a hub. A second one (another machine, or a test run
with a scratch storage root) would report the first one's unfinished searches lost. Point
test runners at a local `wrangler dev`, never at the deployed dashboard.

Controls (pause, stop, resume) reach the runner in a few seconds while the Live page is
open, within about 5 s while the runner works on a search, and up to 15 s when it is idle.
A batch glm is already reading finishes first.

**One-time setup** (by the Cloudflare account owner):

1. Set `[live] hub_url` in `config.local.toml` to the dashboard's origin, e.g.
   `https://papermine-dashboard.<subdomain>.workers.dev`.
2. Make a runner token and give the Worker the same value, in one step and without the
   token appearing on screen:

   ```bash
   ./pm live token --show | (cd dashboard && npx wrangler secret put RUNNER_TOKEN)
   ```

   `pm live token` writes `[live] runner_token` to `config.local.toml`; on its own it prints
   only the last 4 characters, and `--show` sends the full value down the pipe.
   For local development, `./pm live token --dev-vars` also writes `dashboard/.dev.vars`.
3. In Cloudflare Zero Trust, add `/api/live` and `/api/live/*` to the dashboard's Access
   application (same policy as `/pdf`). Do **not** add `/live-runner/*`: the runner signs
   in with its token.
4. Merge to `main` (or `cd dashboard && npm run deploy`). See
   [dashboard/README.md](dashboard/README.md#live-search-worker--durable-object).

**Keeping the runner running** as a systemd user service,
`~/.config/systemd/user/papermine-live.service`:

```ini
[Unit]
Description=papermine live search runner
Wants=network-online.target
After=network-online.target
# RequiresMountsFor=/mnt/data     # if the storage root is on a separate disk

[Service]
WorkingDirectory=/path/to/papermine
ExecStart=/usr/bin/python3 /path/to/papermine/pm live serve
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=60
# the runner waits up to 180 s for the glm call in flight, then sends the last events
# (one attempt of at most 10 s per request), before it exits
TimeoutStopSec=240

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload && systemctl --user enable --now papermine-live
journalctl --user -u papermine-live -f     # its log
loginctl enable-linger "$USER"             # keep it running when you are logged out
```

Use the Python that runs `./pm` for you. A rejected token stops the runner with a clear
message (fix it and the service restarts it); network outages do not: events wait in
the local database until the hub is reachable again.

## Where data lives

Everything papermine downloads or generates lives under the storage root
(`[storage].root`, for example `/mnt/sandisk/papermine`), never in the repository:

```
<storage root>/
  papermine.db     SQLite: corpus, triage, judgments, summaries, digests, works, refs,
                   live searches (live_searches, live_scores, live_plan) (+ FTS5)
  pdfs/            downloaded PDFs, one per paper
  cache/           HTTP response cache (venue dumps, OpenAlex, OpenReview)
  exports/         judge export files
  logs/            long-run logs
  live-exports/    Markdown copies of live searches (`pm live export`)
  r2-manifest.json PDFs already copied to the private R2 bucket (key, sha256, size)
  vault/           Obsidian vault of the `pm add` tool (below)
```

The repository holds code, the topic definitions, curated judgments (`kb/`) and the
dashboard snapshot (`dashboard/public/data/`). PDFs are never committed or public.

### Private PDFs

The PDFs live locally and in a private R2 bucket, `papermine-pdfs`: no public r2.dev URL
and no custom domain. The dashboard Worker
([dashboard/worker/](dashboard/worker/)) serves `/pdf/<key>` from the bucket only when the
request carries a valid Cloudflare Access token for the PDF application. The Worker checks
the token's signature, issuer, audience and expiry itself, so preview URLs and a removed or
misconfigured Access app fail closed.

In the dashboard, **Sign in for PDFs** (top bar, and the "Private PDFs" panel at the
bottom of the sidebar) goes through `/pdf/login`, which Access protects, and comes back to
the same page. The panel shows who is signed in (from `/pdf/whoami`) and has a sign-out
link (`/cdn-cgi/access/logout`). Papers with a copy in the bucket get an **Open PDF**
button on their page and a PDF chip on cards and in the Library's PDF column. Opening a
PDF while signed out goes through the same Access sign-in. Other visitors cannot get past
that page and can still use the links to the source.

Setup (once):

1. `npx wrangler r2 bucket create papermine-pdfs` (in `dashboard/`), then `./pm pdfs push`.
   It uploads with the local wrangler login and records each upload in
   `r2-manifest.json`; re-running uploads only new or changed files.
2. In Cloudflare Zero Trust, add a self-hosted Access application for
   `papermine-dashboard.<subdomain>.workers.dev/pdf` with an Allow policy for your
   e-mail address.
3. Put the team domain (`https://<team>.cloudflareaccess.com`) and the application's AUD
   tag into `vars` in [dashboard/wrangler.jsonc](dashboard/wrangler.jsonc) and deploy.
   Until both are set, `/pdf/*` answers 503.
4. Re-export the dashboard (`./pm dashboard claim-verification`) so papers get their `pdf_key`.

## Configuration

`config.local.toml` is gitignored. Every key can also be set with the environment
variable named in [config.example.toml](config.example.toml).

| Setting | Default | Notes |
|---|---|---|
| `[ollama].api_key` | (required) | Ollama Cloud key |
| `[ollama].max_concurrency` | `1` | cloud requests in flight across all papermine processes |
| `[models].summarize` / `screen` | `glm-5.3-flash` | |
| `[models].think` | `max` | `max`, `xhigh`, `high`, `medium` or `low`; never lowered on retry |
| `[models].num_predict` / `num_ctx` | `32000` / `131072` | thinking and answer share `num_predict` |
| `[storage].root` | `$XDG_DATA_HOME/papermine` | |
| `[openalex].api_key` | (empty) | optional; raises the daily OpenAlex budget |
| `[pdf].backend` | `auto` | `docling` if installed, else `pypdf` |
| `[live].hub_url` / `runner_token` | (empty) | live search hub origin and its secret token (`pm live token`) |
| `[live].think` | `max` | `max` or `high` only |

## Adding a topic

A topic is a Python module in [papermine/topics/](papermine/topics/) that defines `KEY`,
`LABEL`, `DESCRIPTION`, `RUBRIC`, `VARIANT_META` (the variants with inclusion criteria)
and, for the keyword cross-check, its vocabulary. Register it in
[papermine/topics/\_\_init\_\_.py](papermine/topics/__init__.py); every command takes the
topic key.

## Single-paper mode (`pm add`)

The original papermine command is still available: `./pm add "<paper title>"` resolves
one paper on OpenAlex, summarises it, follows its most important related work, and
writes an Obsidian vault (`vault/`) with a relation graph (`pm export` writes a
self-contained `graph.html`). It uses the `[ollama].model` setting.

## Development

```bash
python3 -m pytest -q          # offline test suite (network calls are blocked)
cd dashboard && npm ci && npm run dev
```

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the Python tests and the
dashboard lint, typecheck and build on every push and pull request.
