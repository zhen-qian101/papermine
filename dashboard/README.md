# papermine dashboard

A static web app for reading the papermine knowledge base: which 2025-2026 papers work
on scientific claim verification, how relevant each one is, what it builds on, which
datasets and methods it uses, and what changed since your last visit.

It is a Vite + React single-page app. Everything it shows comes from the JSON snapshot in
`public/data/`; apart from the same-origin sign-in check (`/pdf/whoami`) the browser makes
no other network requests. It is hosted on Cloudflare
Workers Static Assets. A small Worker ([worker/](worker/)) runs only for `/pdf/*`: it
serves PDFs from the private R2 bucket `papermine-pdfs` to visitors with a valid
Cloudflare Access token, plus `/pdf/login` (sign in, then back to a same-origin path) and
`/pdf/whoami` (the signed-in e-mail, used for the sign-in status). See "Private PDFs" in
the [top-level README](../README.md#private-pdfs).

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
`wrangler.jsonc` (worker name, SPA fallback, R2 binding, Access team domain and AUD tag);
response headers for the static files (cache rules, CSP) are in `public/_headers`.
`npm test` runs the Worker tests (Node's test runner); `npm run types` regenerates the
Worker's binding types from `wrangler.jsonc`.

`.github/workflows/ci.yml` runs the Python tests and the dashboard lint, typecheck and
build on every push and pull request.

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
