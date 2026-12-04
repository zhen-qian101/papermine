# Option: run live search entirely on Cloudflare (not decided)

Recorded 2026-12-04 for a future decision. Today, live search runs on the owner's machine:
`pm live serve` reads the local corpus, calls glm, makes digests from PDFs and keeps
everything in the local database. The dashboard page and the hub (a Durable Object) run on
Cloudflare and keep a copy of the latest 50 searches for the page. This note lists what
moving the work itself to Cloudflare would take. Cloudflare limits were checked on
2026-12-04. Check them again before deciding.

## What would move

| Part | Today | On Cloudflare |
|---|---|---|
| Corpus (57,899 papers) | `papermine.db` with FTS5 (197 MB file; 69 MB of title, abstract and author text) | D1 with FTS5. 69 MB fits the 500 MB per-database limit of the free plan (10 GB on Workers Paid) |
| Search loop (spec, reading order, 60-paper batches, retries) | Python engine in the runner | A Workflow (one step per glm call) or the hub's alarms, calling Ollama Cloud with the API key as a Worker secret |
| Results and specs | local `live_searches` / `live_scores` | D1 or the hub's own SQLite storage, with no 50-search limit |
| Digests (full text) | PDF download, pypdf text extraction, appendix and reference trimming, evidence-quote checks | PDFs in R2 (313 there now), text from Workers AI Markdown conversion (not pypdf), the same quote checks ported to TypeScript |
| glm slot (one call at a time) | a file lock shared by every papermine process on the machine | the hub owns the slot, and local jobs (summarize, triage) ask it before calling glm |

## Costs and limits

- **Plan.** On Workers Free a request gets 10 ms of CPU. Building a 60-abstract prompt and
  parsing glm's JSON is close to that, and PDF work is far over it. Workflows on Free allow
  1,024 steps per workflow and 3,000 steps a day. One full screening is about 865 batches,
  so 865+ steps, and step billing starts no earlier than 2026-08-10. Workers Paid starts
  at $5 a month and gives 30 s to 5 min of CPU per request and 10,000 steps per workflow.
  Treat Paid as needed.
- **Waiting for glm is cheap.** Waiting on a fetch is not CPU time, so 5–200 s glm calls fit.
  A Durable Object that stays in memory while waiting does count toward its duration
  allowance (Free: 13,000 GB-s a day; Paid: 400,000 GB-s a month included). A Workflow step
  avoids that.
- **Durable Object alarms** have a 15-minute wall-time limit per run. One glm call has been
  seen to take 17 min (an Ollama Cloud stall on 2026-12-04), so calls need their own timeout.
- **Digest quality.** Workers AI Markdown conversion is free for most formats (image
  conversion can use paid models). Its text differs from pypdf's, which changes the
  appendix and reference trimming and the evidence-quote checks. These would need
  re-measuring.
- **One glm slot.** The owner's Ollama plan is shared with other projects and papermine
  uses one slot. A cloud runner cannot see the local lock, so without the hub owning the
  slot, cloud searches and local jobs would call glm at the same time.
- **Engineering.** The live engine (spec, ordering, batching, scoring, retries, digest and
  quote checks: about 4,700 lines of Python in `papermine/live/` plus the digest code, with about 170 test functions) would be rewritten
  in TypeScript. Ingest, triage, citations, summaries and the dashboard export stay in
  Python, so there would be two codebases for the same rules (the recall-first prompt, for
  example).
- **Reading results with Claude Code** would go through `wrangler d1 execute`, or a command
  that pulls finished searches into the local database (and `pm live export`).

## Cheaper options considered first

1. **Always-on runner.** Keep the design and run `loginctl enable-linger` (or use any
   always-on machine), so searches continue after logout. The machine must stay on.
2. **Cloud archive.** The hub copies each finished search and its digests to D1 or R2, so
   nothing ages out at 50 searches. This is a small change.
3. **Full move**, in phases if chosen:
   1. Workers Paid, the corpus in D1, and the glm slot owned by the hub.
   2. Quick searches as a Workflow.
   3. Full screenings.
   4. Digests last.

Sources: Workers limits and pricing
(https://developers.cloudflare.com/workers/platform/limits/,
https://developers.cloudflare.com/workers/platform/pricing/), Durable Objects limits
(https://developers.cloudflare.com/durable-objects/platform/limits/), Workflows limits
(https://developers.cloudflare.com/workflows/reference/limits/), D1 limits
(https://developers.cloudflare.com/d1/platform/limits/), Workers AI Markdown conversion
(https://developers.cloudflare.com/workers-ai/features/markdown-conversion/).
