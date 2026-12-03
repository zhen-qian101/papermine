# papermine dashboard

A static web app for reading the papermine knowledge base: which 2025-2026 papers work
on scientific claim verification, how relevant each one is, what it builds on, which
datasets and methods it uses, and what changed since your last visit.

It is a Vite + React single-page app. Everything it shows comes from the JSON snapshot in
`public/data/`; apart from the same-origin sign-in check (`/pdf/whoami`) and the Live
search page (`/api/live/*`) the browser makes no other network requests. It is hosted on
Cloudflare Workers Static Assets. A small Worker ([worker/](worker/)) runs only for
`/pdf/*`, `/api/*` and `/live-runner/*`. For `/pdf/*` it serves PDFs from the private R2
bucket `papermine-pdfs` to visitors with a valid Cloudflare Access token, plus
`/pdf/login` (sign in, then back to a same-origin path) and `/pdf/whoami` (the signed-in
e-mail, used for the sign-in status). See "Private PDFs" in the
[top-level README](../README.md#private-pdfs). The other two paths are the live topic
search, see [Live search](#live-search-worker--durable-object) below.

## Requirements

- Node 22 (`.nvmrc`; `nvm use` picks it up) and npm 10+.
- `npm ci` installs the exact versions in `package-lock.json` (`.npmrc` keeps new installs exact).

## Everyday commands

| Command | What it does |
|---|---|
| `npm run dev` | Dev server with hot reload at http://localhost:5173 |
| `npm run fixture` | Regenerate the demo data in `public/data/` (and its graph layout) |
| `npm run build` | Lay out the citation graph, typecheck, and build `dist/` |
| `npm run preview` | Serve the built `dist/` at http://localhost:4173 |
| `npm run lint` | oxlint (silent when clean) |
| `npm run typecheck` | `tsc -b` |
| `npm run cf:dev` | Build, then serve `dist/` with the Workers runtime (`wrangler dev`), closest to production |
| `npm run cf:dry` | Package the deploy without uploading (`wrangler deploy --dry-run`) |
| `npm run deploy` | Build, then `wrangler deploy` (needs Cloudflare credentials, see below) |

## Data

`public/data/` holds the snapshot, one file per table:

| File | Contents |
|---|---|
| `meta.json` | schema version, topic, the 15 variants and the rubric, venues, models, funnel counts, `generated_at`, `fixture` |
| `papers.json` | every paper judged relevant (score 0-3) with judgment, GLM pre-screen, summary, datasets, links |
| `works.json` | foundation works (cited by the KB papers), with in-KB citation counts |
| `edges.json` | paper → work citation edges with intent |
| `datasets.json` | dataset registry with the papers that use or introduce each one |
| `screening.json` | every keyword hit with its pre-screen and final score (Coverage page) |
| `graph.json` | citation-map layout, written by `scripts/layout.mjs` (never edit by hand) |

The TypeScript shape of every file is in `src/types.ts`; the loader (`src/data/`) checks
`meta.schema` and drops malformed rows with a console warning instead of crashing.

### Demo data

The committed snapshot may be demo data from `scripts/make-fixture.mjs`: synthetic papers,
authors and links (foundation works use real titles), deterministic for a given seed. The
app shows a "Demo data" banner whenever `meta.fixture` is true.

### Refreshing with real data

From the repository root, after the pipeline has run (`pm run claim-verification` or the
individual `pm ingest / screen / judge import / fetch / summarize / cite` steps):

```sh
pm dashboard claim-verification --out dashboard/public/data
cd dashboard
npm run build        # re-runs the graph layout on the new data
npm run preview      # check it locally
```

Commit the changed `public/data/*.json` files. A push to `main` that touches `dashboard/`
deploys automatically (see below). Note that `npm run fixture` overwrites `public/data/`.

## Deploying

**Automatic:** `.github/workflows/deploy-dashboard.yml` builds and deploys on every push to
`main` that changes `dashboard/**`, and on a manual run (Actions tab, "Deploy dashboard",
Run workflow). It needs two repository secrets:

- `CLOUDFLARE_API_TOKEN`: an API token with the *Edit Cloudflare Workers* template permissions
  (the template also grants *Workers R2 Storage: Edit*, for the `PDFS` bucket binding).
- `CLOUDFLARE_ACCOUNT_ID`: your account id (Workers & Pages overview, right-hand column).

Without the token the workflow still builds and then skips the deploy with a notice.

**Manual:** `npx wrangler login` once, then `npm run deploy`. The site appears at
`https://papermine-dashboard.<your-subdomain>.workers.dev`. Settings are in
`wrangler.jsonc` (worker name, SPA fallback, R2 binding, the `LIVE_HUB` Durable Object
and its migration, Access team domain and AUD tag);
response headers for the static files (cache rules, CSP) are in `public/_headers`.
`npm test` runs the Worker tests (Node's test runner); `npm run types` regenerates the
Worker's binding types from `wrangler.jsonc`.

`.github/workflows/ci.yml` runs the Python tests and the dashboard lint, typecheck and
build on every push and pull request.

## Live search (Worker + Durable Object)

The Live search page (`/live`) talks to the local runner (`pm live serve`) through one
SQLite-backed Durable Object, `LiveHub` (a single instance, `idFromName("hub")`). The
runner only makes outbound requests (it polls): no tunnel, no open port. The design and
the API contract are in [docs/live-search.md](../docs/live-search.md); the shared JSON
types are in [shared/live.ts](shared/live.ts).

```
browser (/live)  ──▶ /api/live/*     Cloudflare Access JWT    ─┐
                                                               ├─▶ Worker ──RPC──▶ LiveHub (SQLite)
pm live serve    ──▶ /live-runner/*  Bearer RUNNER_TOKEN      ─┘
```

### Routes

| Method + path | Caller | What it does |
|---|---|---|
| `GET /api/live/state` | browser | runner status, the 50 newest searches, digest queue counts, today's request `budget` |
| `POST /api/live/searches` | browser | `{query (3..500 chars), mode: "quick" \| "full"}` → `201 {id}`; 409 when all 50 kept searches are unfinished |
| `GET /api/live/searches/:id` | browser | snapshot, the first page of results (score ≥ 1, best first, ≤ 5,000), keyword matches, `last_seq`, `results_total`, `results_next` |
| `GET /api/live/searches/:id/results?after=<results_next>` | browser | the next page of results (`limit` 1..5,000 optional) |
| `GET /api/live/searches/:id/events?after=<seq>` | browser | the search's events after `seq`, ≤ 500 per call |
| `PATCH /api/live/searches/:id/spec` | browser | edit the topic spec (only while the search is in `review`; 409 on a lost search) |
| `POST /api/live/searches/:id/start` | browser | `review` → `queued` (optionally with the final spec; 409 on a lost search) |
| `POST /api/live/searches/:id/control` | browser | `pause`, `resume` (from paused, stopped or failed), `stop`, `continue_full`; `resume` and `continue_full` answer 409 on a lost search |
| `DELETE /api/live/searches/:id` | browser | delete it (the runner also stops it) |
| `POST /api/live/digests` | browser | queue 1..50 papers for an 8-aspect digest |
| `GET /api/live/digests?ids=a,b` / `GET /api/live/digests/:paper_id` | browser | digest status / the digest |
| `POST /live-runner/poll` | runner | `{runner_id, version, busy, after_cmd, hub_id?}` → commands after `after_cmd` (≤ 100), the next `poll_ms`, `max_cmd_id` (highest id ever issued), `hub_id` (this hub's storage id) and `open_ids` (unfinished searches the runner should already have, ≤ 200) |
| `POST /live-runner/events` | runner | `{runner_id, events}`, ≤ 200 events per call (status, results, progress, ...); events at or below the runner's last stored `rseq` are skipped as `duplicates`; `ignored_ids` lists the searches the hub does not have |
| `PUT /live-runner/digests/:paper_id` | runner | store a finished digest |
| any other `/api/*` | | JSON 404 |

Every answer is JSON with `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`;
errors are `{"error": "..."}`. Paper ids contain `:` and `/`
(`colm:2026/0073cc...`): percent-encode them in paths.

The page sends `X-Live-Visible: 1` (visible tab) or `0` (hidden) on `/api/live` calls;
the header's `/state` polls on other pages always send `0`, also while a search runs.
Only visible reads and any POST/PATCH/DELETE keep the runner polling fast; a call without
the header counts as visible. Runner-side guarantees:

- The hub makes a random `hub_id` once per storage and sends it with every poll answer.
  When it changes, or a runner's cursor is above `max_cmd_id` (command ids never restart
  within a hub), the hub's storage was reset: the runner stops the unfinished searches it
  had from this hub (not those of another hub sharing its database), starts its cursor
  again from 0 and gets every command of the reset hub.
- `after_cmd` acknowledges commands only when the poll carries this hub's `hub_id`. A
  command any runner has acknowledged is never delivered again, so a runner with a fresh
  local database does not replay old searches or digests.
- Instead, every poll answer lists in `open_ids` the unfinished searches the runner
  should already have (their `search.create` is at or below its `after_cmd`; only for a
  poll with this hub's `hub_id`). A runner with no record of one (its database was lost
  or replaced) sends a status event with `lost: true`. The hub then marks the search
  `failed` and `lost`, keeps its results, and answers 409 ("The runner no longer has this
  search; start a new search.") to resume, continue, start and spec edits. The page
  offers **Search again** and **Delete** instead of Retry. Two runner databases on one
  hub would report each other's searches lost, so point test runners at `wrangler dev`.
- A runner that says `busy` (glm work running or queued) polls every 5 s instead of
  15 s when nobody watches, so a control reaches it sooner. Not in saver mode.
- Each event carries the runner's outbox sequence number (`rseq`), so a chunk resent after
  a lost answer is stored once. The runner stops its copy of a search the hub answers in
  `ignored_ids` (deleted there).
- Status events carry the runner's own `started` / `finished`, so an outbox backlog
  delivered at once does not change a search's times.

Details: [docs/live-search.md §4.2 and §6](../docs/live-search.md).

### Auth model

- **`/api/live/*`** (browser): the same Cloudflare Access JWT check as `/pdf/*`, failing
  closed: 503 when Access is not configured, 403 without a valid token. POST, PATCH and
  DELETE also need `Content-Type: application/json` and a same-origin `Origin` header (or
  `Sec-Fetch-Site: same-origin`), else 403, so another site cannot make your browser
  change searches. Bodies are limited to 64 KB.
- **`/live-runner/*`** (runner): `Authorization: Bearer <RUNNER_TOKEN>`, compared in
  constant time. 503 while the secret is not set, 401 when the token is missing or wrong.
  These paths are not under Access (the runner has no browser session). Bodies must be
  `application/json` (else 415) and at most 1 MB.
- **Local dev only:** when `LIVE_DEV_EMAIL` is set (in `.dev.vars`, never in
  `wrangler.jsonc`) *and* the request is addressed to `localhost` or `127.0.0.1`,
  `/api/live/*` accepts it without Access. Any other hostname, including the deployed
  site, still needs Access; the runner routes always need the token.

The hub validates every input (ids, enums, lengths, event types). It keeps at most 50
searches: past that the oldest finished one (done, stopped, failed) is dropped with its
results and events, and the runner gets a `search.delete` command; queued, running,
paused and in-review searches are never dropped, nor are searches the runner lost (they
keep their results until you delete them). With none to drop, a new search gets a 409.
It also keeps the newest 5,000 events per search (the snapshot and the results are kept
in full; the browser reads results in pages of at most 5,000, see
[docs/live-search.md §4.1](../docs/live-search.md)).

### Local development

1. Create `dashboard/.dev.vars` (gitignored, as is `.dev.vars.*`):

   ```
   RUNNER_TOKEN=<the [live] runner_token value from config.local.toml>
   LIVE_DEV_EMAIL=dev@localhost
   ```

   `pm live token --dev-vars` can write this file for you.
2. `npm run cf:dev`: builds the SPA and runs `wrangler dev` with a local Durable Object
   at http://localhost:8787 (open http://localhost:8787/live). The hub's SQLite state is
   kept in `.wrangler/state/`; delete that folder to start empty. A runner that was
   already pointed at it then sees a new `hub_id`, logs `hub state looks reset (its
   hub_id changed): resetting the command cursor`, stops the searches it had from this
   hub and starts again from command 1; searches from another hub in the same runner
   database are not touched.
3. Point the runner at it: `pm live serve --hub http://127.0.0.1:8787`.

Without the hub or the runner, `VITE_LIVE_MOCK=1 npm run dev` runs the Live page against
a simulated hub (dev only; synthetic papers and scores). Add `mock_offline=1` to the URL
to see the runner offline, `mock_saver=1` for the request-saving notice, or
`mock_lost=1` for a search the runner lost.

A quick check with curl, with the token from `.dev.vars` in `$RUNNER_TOKEN`:

```sh
curl -s -X POST http://127.0.0.1:8787/api/live/searches -H 'Content-Type: application/json' \
  -H 'Origin: http://127.0.0.1:8787' -d '{"query":"claim verification over tables","mode":"quick"}'
curl -s -X POST http://127.0.0.1:8787/live-runner/poll -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $RUNNER_TOKEN" -d '{"runner_id":"dev","version":"0","busy":false,"after_cmd":0}'
```

`npm test` covers the routes, the auth rules and the hub logic without workerd (the hub
runs on `node:sqlite` in the tests).

### Deploying live search (once, by the account owner)

The automatic deploy neither sets secrets nor changes Access, so do these first:

1. **Runner token.** Store the same value as `[live] runner_token` in
   `config.local.toml` (`pm live token` makes a new one) as a Worker secret:

   ```sh
   cd dashboard
   npx wrangler secret put RUNNER_TOKEN
   ```

   Until it is set, `/live-runner/*` answers 503 and the runner cannot connect.
2. **Access paths.** Zero Trust → Access → Applications → *papermine PDFs* → add two
   destinations on the dashboard hostname: `/api/live` and `/api/live/*` (same "papermine
   owner" policy). Do not add `/live-runner`: the runner signs in with its token. Without
   these paths no Access token reaches the Worker and every live request gets 403.
3. **Deploy:** `npm run deploy`, or push to `main`. The first deploy applies the Durable
   Object migration `v1`, which creates the `LiveHub` SQLite class; the *Edit Cloudflare
   Workers* API token the workflow uses covers it. The hub also updates its own tables
   when it starts (a list of one-time migrations in `worker/live/core.ts`, counted in its
   meta row `schema`): after a deploy, the first request adds any new column in place
   and keeps every search and result.
4. **Check:** sign in, open `/live`, start `pm live serve`; the runner shows as online
   within one poll.

To rotate the token: `pm live token`, `npx wrangler secret put RUNNER_TOKEN` with the new
value, then restart `pm live serve`.

### Free-plan budget

SQLite-backed Durable Objects are available on the Workers Free plan (the older
key-value backed ones are not). The free daily limits (Cloudflare docs, December 2026;
they reset at 00:00 UTC, and past them calls fail until the reset):

| Resource | Free limit | Live search use |
|---|---|---|
| Worker requests | 100,000/day | one per API call (static files are not counted) |
| Durable Object requests | 100,000/day | one per API call |
| DO duration | 13,000 GB-s/day | billed only while a call runs (128 MB = 0.128 GB-s per busy second): the hub keeps no timers or sockets, so it hibernates between calls |
| DO rows read | 5,000,000/day | indexed lookups; opening a search reads all of its result rows once |
| DO rows written | 100,000/day | see below |
| DO SQL storage | 5 GB in total | ≤ 50 searches, ≤ 5,000 events each; a full screening is about 10 MB |

- **Requests.** The runner polls every 15 s when idle and nobody is watching (240/hour,
  about 5.8k/day), every 5 s while it works on a search (720/hour, about 17.3k for a
  whole day of work), and every 1.5 s while a *visible* `/live` page asked something in
  the last 2 minutes, or commands are waiting (about 2.4k/hour). A runner working all
  day with nobody watching makes about 25k requests, events included. The page polls a
  running search every 3 s while visible (a batch takes 15-90 s) and says whether the
  tab is visible on every call, so a Live tab left open in the background no longer
  keeps the runner fast (that used to be about 58k runner requests a day); the header on
  other pages never does. Watching a running search costs about 4k requests an hour, so
  the 60k guard below is reached after roughly 15 hours of watching in one day.
- **Budget guard.** The hub counts every request it handles per UTC day (in memory,
  saved every 100 requests or 60 s, reset at 00:00 UTC) and reports it in
  `GET /api/live/state` as `budget: {day, requests, soft_limit, saver}`. Past 60,000 it
  saves requests for the rest of the day: the runner polls every 15 s even while you watch
  or it works (a click reaches it at its next poll, within 15 s), and the page
  shows "Saving Cloudflare requests: updates slow down for the rest of the day (UTC)" and
  polls a running search every 10 s.
- **Rows written.** One per command, two per logged event (row and index), one per
  result, one search snapshot and one runner event mark per runner call, liveness
  timestamps at most every 20-30 s, the request counter about once a minute (about
  1.5k/day), the `hub_id` once per storage and the `schema` row once per migration. A
  full screening of the 57,899-paper corpus (about 1,000 batches) is roughly 12-15k rows.

## Layout of the code

```
src/
  app/         shell, navigation, command palette (Ctrl/⌘+K), shortcuts, theme
  components/  shared UI: ScoreBadge, chips, PaperCard, Drawer/Dialog, Table, Heatmap, MiniBar
  data/        loading, validation, derived lookups (useData), search index
  features/    feature modules (paper detail, ...)
  lib/         formatting, labels, colors, export (BibTeX/CSV/JSON), pins, URL state
  routes/      one file per page, lazy-loaded (see src/router.tsx)
scripts/
  make-fixture.mjs  demo data
  layout.mjs        citation-map layout (Louvain communities + ForceAtlas2, seeded)
shared/
  live.ts           live-search JSON types shared by the SPA and the Worker
worker/
  index.ts          entry point: fetch handler + the LiveHub Durable Object class
  router.ts         /pdf/*, /api/*, /live-runner/* routing
  access.ts, pdf.ts, session.ts   private PDFs behind Cloudflare Access
  live/             live search: api.ts (routes), auth.ts, core.ts (hub logic),
                    hub.ts (Durable Object), sql.ts, validate.ts, *.test.ts
```

Conventions:

- Data strings are untrusted: render them as text, never as HTML; pass links through
  `safeUrl()` (http/https only) or `<ExternalLink>`.
- Page state lives in the URL (`src/lib/urlState.ts`): `?sel=<paper id>` opens the paper
  drawer on any page, `/library?q=&score=&variant=...` holds the filters, so every view can
  be linked.
- Per-viewer preferences (theme, pinned papers, last visit) use `localStorage` through
  `src/lib/storage.ts`, which tolerates it being unavailable.
- Colors come from CSS tokens in `src/index.css` (light and dark). Charts take the
  categorical and score palettes from `src/lib/colors.ts`; variant colors are fixed per
  variant, never by rank.

## Keyboard

`Ctrl/⌘+K` search, `/` focus the page filter, `g` then a letter to jump to a page
(`g l` Library, `g r` Relevance, ...), `?` lists all shortcuts, `Esc` closes overlays.
