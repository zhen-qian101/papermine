# Live topic search: design and API contract

Status: v1 contract (2026-12-03; runner protocol updated 2026-12-04: `hub_id`,
`ignored_ids`, runner times, re-scores without a score, `open_ids` and lost searches,
5 s polls while the runner works; recall-first scoring rules 2026-12-04, §3). Every
component (Python runner, Worker + Durable Object, dashboard UI) is built against this
file. Change it first, then the code.

## 1. What the user gets

A **Live search** page in the dashboard (`/live`). The user types a topic in plain
words and picks one of two modes:

| Mode | What happens | Typical time (glm-5.3-flash, think=max, 1 slot) |
|---|---|---|
| **Quick search** (default, Enter) | 1. Instant keyword matches (BM25 over title + abstract), shown as *"keyword matches, not yet read by glm"*. 2. glm rewrites the query into a topic spec (variants, guard, 0–3 rubric, search phrases) — auto-accepted. 3. The corpus is re-ordered with the spec's phrases; glm reads the first `quick_batches` batches (~720–780 papers: 60 abstracts per batch, or 120 titles in a title batch; best candidates first) and scores each 0–3 with a reason. Results stream in and re-sort by glm score. | keyword list ~2–5 s; spec ~30 s; first glm scores ~1–1.5 min; quick pass ~10–25 min (measured: 8.5 min narrow and 15.5 min broad on 2026-12-03; about 20 min of glm time on 2026-12-04 for a dense topic with the recall-first prompt, whose head batches take 60–200 s with 15–26 relevant papers each) |
| **Full screening** | Same spec step, but the spec is shown for **review/editing** first (it costs hours). Then glm reads **every** paper's title + abstract (titles only where no abstract exists), in the same order. | ~2–7 h for 57,899 papers. Measured 2026-12-03 on a narrow topic with the earlier prompt: about 1.6 h of glm time (median 4.9 s per batch, because glm writes out only the relevant papers). The recall-first prompt (2026-12-04) also writes out adjacent work at score 1: re-scored tail batches went from 3–8 s to 9–13 s (far tail unchanged), so a narrow topic is estimated at ~2–2.5 h and a broad one (~8,000 papers at >= 1) at ~5.5–7 h. Estimates, not full runs. |

- Scores are recall first (§3, since 2026-12-04): 3 and 2 need the spec's guard; 1 is
  adjacent or peripheral work, which may fail the guard; 0 is never shown. The times
  above were measured before these rules. The rules give many more 1s, so runs may now
  take longer (§3, "Expected cost").
- A finished quick search offers **Continue to full screening**: it resumes the same
  plan, so no paper is read twice.
- Papers glm has not read are never shown as irrelevant: they are "unread".
- **Digest (8 aspects)**, on demand: the user ticks papers (any mode) and clicks
  *Digest selected*. The runner fetches the PDF, extracts the text and glm writes a
  topic-neutral digest (task, contribution/novelty, datasets, methodology, baselines,
  metrics, results, limitations), each aspect with a verbatim evidence quote that is
  checked against the text (§3). glm takes 80–150 s per paper at think=max (measured
  2026-12-03 on papers of 35k–138k characters, median ~88 s), plus the PDF download; the
  page says 1–2.5 min. Up to ~3.5 min when the first reply is truncated or needs a JSON
  repair; ~25 s for an abstract-only digest. A digest is stored once and reused by
  every search. After a digest is made inside a search, glm re-scores that paper from
  the digest (shown as a second score, `Result.digest_score` / `digest_why`, §6).
- A **Search Google Scholar ↗** link opens Google Scholar with the same query in the
  user's browser. Google Scholar has no API and blocks automated queries, so its
  results are never fetched by papermine.

Rule kept from the user: relevance is decided by glm reading the paper. Keyword
ranking (BM25/RRF) only orders the reading queue. In quick mode the unread tail is
labelled as unread, and the UI always offers the full screening.

## 2. Components

```
browser (dashboard SPA, /live)  ──HTTPS──▶  Worker /api/live/*   (Cloudflare Access JWT)
                                              │
                                              ▼
                                     Durable Object "LiveHub" (SQLite, one instance)
                                              ▲
local machine: `pm live serve`  ──HTTPS──▶  Worker /live-runner/* (Bearer RUNNER_TOKEN)
   ├─ corpus + FTS5 (papermine.db on /mnt/sandisk)
   ├─ glm via papermine.llm.ollama (shared 1-slot file lock)
   └─ PDFs, text extraction, digests
```

- The runner makes **outbound** requests only (polling). No inbound port, no tunnel.
- The runner is the only caller of glm, so the existing cross-process slot lock
  (`max_concurrency = 1`) keeps holding across all papermine processes.
- The DO is the mailbox + the durable store the browser reads. The local SQLite DB is
  the runner's source of truth (resume after restarts).

## 3. Python side (`papermine/live/`)

| Module | Responsibility |
|---|---|
| `config` (in `papermine/config.py`, `[live]`) | `hub_url`, `runner_token`, `think` (`"max"`, only high/max allowed), `batch_size`=60, `title_batch_size`=120, `abstract_chars`=700, `head_fraction`, `random_every`=10, `quick_batches`=12, `poll_ms_min/max` |
| `spec.py` | `draft_spec(query) -> dict` (one glm call; prompt derived from the validated prototype `round2/proto2/step1_spec_v2.py`, with the recall-first rules below: the guard is the necessary condition for a 2 or 3, the last 2–4 variants are adjacent problems, rubric 1 names the topic's adjacent kinds of work, near misses share neither the topic's object of study nor its task), `normalize_spec(spec) -> dict` (validates user edits; fills a missing rubric level from `DEFAULT_RUBRIC`), `spec_hash(spec)` |
| `order.py` | `keyword_search(conn, query, limit=100) -> list[PaperMeta]` (instant, BM25, raw query); `build_order(conn, spec, seed) -> (abstract_ids, title_ids)` (per-variant FTS5 queries from the spec's search phrases, fused with RRF k=60; unmatched papers appended in seeded random order; nothing dropped) |
| `plan.py` | `make_plan(abstract_ids, title_ids, cfg, seed) -> list[Batch]` — deterministic. Mixed batches: `head_fraction` of each batch from the head of the ordered queue, the rest random from the remaining pool; every `random_every`-th batch fully random (coverage estimate); title-only batches interleaved in proportion. Each batch: `{no, kind: "mixed"\|"head"\|"random"\|"title", wave, paper_ids}`. Stored in the local DB at plan time. |
| `score.py` | `build_prompt(spec, items, titles_only)`, `parse(spec, items, raw)`, `score_batch(spec, items, titles_only, on_split=None)`, `score_digests(spec, items)`. Prompt derived from the prototype `score2.py` (validated recall), plus the recall rule (`RECALL_RULE`, below): the spec block prints `GUARD (necessary for scores 2 and 3): …`, then the rubric, `RECALL_RULE` and "Scores 2 and 3 stay strict: they need the guard." (without a guard: "Scores 2 and 3 stay strict."), then the near misses. The digest re-score prompt uses the same block. A title-only batch gives a score ≥ 1 "whenever the title plausibly fits the topic, a variant or adjacent work". Validation: index in range, an echoed short title prefix must match the indexed paper (else re-map by title, else drop + log), score int 0..3, variant ids accepted as `"V3"`, `"v3"`, `3`, `"3"`. A reply that is not a JSON array of paper objects raises `OllamaJSONError`: the batch fails and is retried (`[]`, "no paper qualifies", is valid). A truncated reply splits the batch in half (think unchanged); a truncated group of 5 or fewer papers is read one paper at a time, and only a single paper that still truncates fails the batch. Parts already scored are kept in memory and reused when the batch is retried, so a retry pays only for what failed. `on_split` is told of a split just before the glm call for its parts, and only for a truncation seen by this try. `score_digests` re-scores up to 8 papers from their digests in one call and returns only the papers glm scored (0..3); the engine gives the papers glm left out one more call, all of them together, then sends them with `score: null` (§6). |
| `store.py` | Local tables (created on demand, own DDL, never edits `store/db.py`): `live_searches` (column `hub`: the hub URL a hub search came from, §4.2; added to an older database with `ALTER TABLE … ADD COLUMN` when the engine opens it, existing rows NULL; NULL for local searches), `live_plan`, `live_scores` (`digest_score` NULL with a `digest_why` when glm gave no usable score from the digest), `live_outbox`, `live_kv` (command cursor and `hub_id` per hub URL, runner id, pending digest uploads), `live_digest_jobs`. |
| `engine.py` | Runs searches as resumable state machines and the digest queue (with the re-score from the digest); emits events (§6) through an `EventSink`; checks control flags between batches; priority scheduler (§5); reports hub searches it has no record of as lost (`LOST_TEXT`, `report_lost`, §4.2). |
| `runner.py` | `pm live serve`: transport to the hub (poll with `busy`, events, digests; `open_ids`, §4.2), threads (§5). `--dry-llm` replaces every glm call with a deterministic fake (tests/e2e only; never the default). |
| CLI `papermine/commands/live.py` | `pm live serve [--hub URL] [--once] [--dry-llm]`, `pm live search "<query>" [--full] [--quick-batches N] [--resume ID] [--dry-llm]` (local run, prints progress, no hub), `pm live digest <id>...`, `pm live status`, `pm live export [ID... or --all] [--out DIR] [--min-score N] [--abstracts strong, all or none] [--stdout]` (Markdown copies to `<storage>/live-exports/`, `papermine/live/export.py`), `pm live token [--show] [--dev-vars]` (writes a new random runner token into config.local.toml, never prints it in full). |

**Scoring rules (recall first, 2026-12-04).** A paper scored 0 is never shown, so the
spec and the scoring prompt favour recall:
- 3 (central) and 2 (substantial) stay strict: both need the guard. The guard names the
  object of study a paper must involve.
- 1 is adjacent or peripheral work. It may fail the guard or fit no variant. Adjacent
  means the same task or object as researchers name it, not a loose analogy:
  - (a) the topic's own task on other content, or in another domain, setting, modality
    or language (when the query narrows a task with a qualifier, the same task without
    it is adjacent, never a near miss);
  - (b) another task on the topic's object of study (detecting, measuring, extracting,
    generating, correcting or auditing it);
  - (c) a general method or study whose experiments use the topic's own datasets or
    benchmarks.

  Peripheral: the topic is a minor part of the paper.
- 0: the paper shares only vocabulary, a method family or a general capability with the
  topic, or is a near miss. Near misses still win: listing a kind of paper there keeps
  it at 0.

`DEFAULT_RUBRIC` (used only when a spec lacks a level) now reads, for 1: "adjacent or
peripheral: the topic's own task on other content or in another setting, another task on
the topic's object of study, a general method evaluated on the topic's own datasets, or
the topic as a minor part of the paper"; for 0: "shares only vocabulary, a method family
or a general capability with the topic, or is a near miss". The Spec fields (§6), the
reply format and its checks, and the hash of a stored spec are unchanged.

Old specs: a spec stored before this change keeps its own rubric text ("1 = satisfies the
guard", "0 = fails the guard"), but every batch scored from now on gets the new prompt,
so one prompt holds both rules. A resumed or continued old search therefore mixes the
two, and its later batches give more 1s. In the evaluation below, the old claim spec with
the new prompt put 145 of 173 (84 %) curated-2 papers at ≥ 1, and every paper it scored
≥ 2 (107) was curated ≥ 1.

Why: in the claim-verification full screening of 2026-12-03, 74 papers that the curated
set scores 2 or 3 got 0. For 64 of them the spec itself sent them to 0: its guard or
its near misses excluded adjacent work (for example error detection in clinical text,
or claim verification outside science).

Measured, one evaluation on one topic (scientific claim verification, 2026-12-04):
691 papers with curated labels from `kb/claim-verification/judgments.jsonl`, in 12
abstract batches, glm-5.3-flash at think=max. "Before" is the same papers' scores from
the full screening of 2026-12-03 (old spec, old prompt).

| Papers (curated score) | Before | New spec + new prompt |
|---|---|---|
| curated 3 (38) at ≥ 1 | 36 (95 %) | 38 (100 %) |
| curated 2 (173) at ≥ 1 | 101 (58 %) | 148 (86 %) |
| curated 2 (173) at ≥ 2 | 74 (43 %) | 66 (38 %) |
| curated 1 (120) at ≥ 1 | 6 (5 %) | 58 (48 %) |
| curated 0 (120) at ≥ 1 / ≥ 2 | 0 / 0 | 5 / 1 |
| never curated (240) at ≥ 1 / ≥ 2 | 0 / 0 | 2 / 0 |
| papers at ≥ 2 that are curated ≥ 1 | 111 of 111 | 103 of 104 |

- 54 of the 74 missed papers now score ≥ 1. 5 curated-2 papers dropped from ≥ 1 to 0,
  and score 3 was given less often (36 → 28).
- Caveats: the rules were written after studying this topic's misses, and those misses
  are part of the 173 curated-2 papers (no held-out set). The "before" scores come from
  the full run's batches, which held far fewer relevant papers than these. Title-only
  batches were not evaluated.

Expected cost (estimates, not measured on a full run): for the claim topic, about 1,200
papers at ≥ 1 instead of the full run's 240; the count at ≥ 2 stays about the same
(estimated 135; the full run had 145). On the broad topic "tool using multi-agent loop
and harness design", one random batch flagged 9 papers instead of 5, with no more at
≥ 2. That batch took 47 s with the new prompt against 23 s before, so expect slower
batches and longer full screenings than the times in §1.

JSON replies (`ollama._extract_json`, used by `chat_json(expected=list)` in scoring and
re-scoring): the whole reply is tried first, then each fenced block, then the plain text.
When the reply is not one JSON value, the first array found is the answer, with one
exception: when that first array holds bare values only (indices in prose, "Papers [1]
and [3] fit."), the first later array that holds objects wins. An empty array after the
bare values does not win, so "Relevant papers: [2], [5]. []" gives `[2]`, which
`check_reply` rejects: the batch fails and is asked again. A fenced block is read before
the plain text, so a fenced `[]` is still the answer when bare indices come before it.

Digests (`papermine/llm/digest.py`, `papermine/pipeline/digest.py`): topic-neutral
v3 digest, table `digests` in `store/db.py`, CLI `pm digest <ids>`; uses
`prompts_v2.prepare_text_ex` (fixed appendix/LREC detection, coverage metadata) and the
existing `pipeline/fetch.py` PDF download (`fetch(ids=[...])`).

Evidence quotes are checked without glm (`check_evidence`); the check only validates the
digest and never decides relevance. Quote and text are normalised the same way (NFKC,
ligatures, curly quotes and dashes, line-break hyphenation, whitespace, case).
- `exact`: the quote occurs in the text and starts and ends on word and number
  boundaries. A figure, en or em dash, a minus sign, or any dash with a space before it
  is a word boundary; a line-break hyphen (`verifi- cation`) or a compound
  (`state-of-the-art`) is not. A `.` or `,` with a space before it after a bare integer
  is a number the PDF split (`0 .724`, `72 .45`, `12 ,420`) and is kept whole; after a
  table cell (`.367 .353`) or a word ending in a digit it is a cell boundary.
- `approx`: equal when spaces and punctuation are ignored (quotes of 20 characters or
  more); or at least 90 % of the quote's words (4 words at least) align in order in one
  run of the text, with small gaps; or the `...`-separated parts are found in order. A
  number is never one of the
  tolerated changes: every number in the quote must align, and a number written without
  spaces (`72.45`, `1,234`) must align whole. So a quote that cuts or changes a number
  ("an accuracy of 72" for 72.45, "1 claims" for 1,234, "Llama 3" for Llama 3.1) is
  `missing`, also in long quotes. In the spaceless comparison every number of the text
  must be split where the quote's is, so a dropped point ("312" for 31.2, "7245" for
  72.45) is `missing`. A quote number may not align past a number of the text it cuts
  ("over the 1" for "over the 1,858 items in Figure 1" is `missing`).
- Numbers by value: when a quote with a digit is `missing`, it is checked once more with
  the numbers of quote and text written by value. A hit there is `approx`, never
  `exact`. This accepts a thousands separator dropped or added (`1234` / `1,234`), a
  leading zero added or dropped (`0.5` / `.5`), and trailing zeros after the decimal
  point dropped or added (`0.50` / `0.5`, `4.00` / `4.0`). An integer and a decimal stay
  different (`4` is a cut of `4.0`, as `72` is of `72.45`), and trailing zeros of an
  integer count (`12,340` is not `1,234`). Dotted versions (`3.1.3`), comma lists
  (`1,2,3`) and numbers inside words (`GPT4`, `7B`) are not rewritten. A number after a
  label word (`Section 3.10`, `PyTorch 1.10`) or shaped like an id (`2401.12340`,
  `10.1080/`) keeps its trailing zeros. A number that starts with `0.` or `.`, or is
  followed by `%`, `±` or another number (a table row), is still a value. This second check
  tolerates as many changed words as the first. A space before `%` is ignored, so
  `12 %` and `12%` are `exact`.
- `missing`: none of these; `empty`: no quote. The digest's `pass_rate` is
  (exact + approx) / quotes given. Stored digests keep the states they were saved with;
  the digest version stays `v3`.

Known limits: a range `2-3` counts as two numbers. A changed number (not a cut) can
still pass as `approx` when an equal number appears a few words away. A dropped leading
point (`5` for `.5`) can still pass. Leaving out a number of the text (a table cell, a
citation number) is tolerated, except when the next quote number starts with the same
digits as the one left out (`0.81` after a dropped `0.811`): that quote is `missing`.

## 4. Worker + Durable Object (`dashboard/worker/`)

- `wrangler.jsonc`: `run_worker_first` gains `"/api/*"` and `"/live-runner/*"`;
  binding `LIVE_HUB` → class `LiveHub`; migration `{"tag":"v1","new_sqlite_classes":["LiveHub"]}`
  (SQLite-backed DOs run on the Workers Free plan). Secret `RUNNER_TOKEN` (set with
  `wrangler secret put`, never in the repo).
- One DO instance: `env.LIVE_HUB.idFromName("hub")`.
- The hub's own tables change through a list of migrations in `core.ts`. Each runs once,
  in order, when the object starts; the meta row `schema` counts how many have run.
  Migration 1 adds `searches.create_cmd` (the `cmd_id` of the search's `search.create`,
  for `open_ids`, §4.2). Existing storage migrates in place on the first request after a
  deploy and keeps all its rows; its searches get no `create_cmd`.
- **Browser routes** `/api/live/*`: same Access JWT check as `/pdf/*`
  (`verifyAccess`, fail closed). Mutating requests (POST/PATCH/DELETE) also require
  `Content-Type: application/json` and a same-origin `Origin` (or
  `Sec-Fetch-Site: same-origin`), else 403. **Deploy note:** the Access application must
  also cover `/api/live` and `/api/live/*` (the user adds these paths in Zero Trust).
- **Runner routes** `/live-runner/*`: `Authorization: Bearer <RUNNER_TOKEN>`,
  constant-time compare; 503 when the secret is unset, 401 on mismatch. Not under Access.
- **Local dev only:** if `LIVE_DEV_EMAIL` is set (only in `dashboard/.dev.vars`, which is
  gitignored) AND the request hostname is `localhost`/`127.0.0.1`, `/api/live/*` accepts
  the request as that email without Access. Never set it in `wrangler.jsonc`.

### 4.1 Browser API (JSON; all bodies UTF-8 JSON)

| Method + path | Body | Response |
|---|---|---|
| `GET /api/live/state` | – | `{runner: {online, last_seen, version, busy, slot: "max_concurrency=1"}, searches: SearchSummary[] (newest first, ≤50), digests: {queued, running}, budget: {day: "YYYY-MM-DD", requests, soft_limit, saver}}` (`budget`: §7) |
| `POST /api/live/searches` | `{query: string(3..500), mode: "quick"\|"full"}` | `201 {id}`; `409` when the hub already holds 50 searches and none of them can be dropped: none is finished, or only lost ones are (§6) |
| `GET /api/live/searches/:id` | – | `{search: Search, results: Result[], keyword: PaperMeta[], keyword_total, last_seq, results_total, results_next}`: `results` is the first page (below) |
| `GET /api/live/searches/:id/results?after=<results_next>&limit=<1..5000>` | – | `{results: Result[], results_total, results_next}`: the next page |
| `GET /api/live/searches/:id/events?after=<seq>` | – | `{events: Event[], last_seq}` (≤500 per call) |
| `PATCH /api/live/searches/:id/spec` | `{spec}` | `{ok}` (only in status `review`; clears the snapshot's `error`, below); `409` on a lost search (below) |
| `POST /api/live/searches/:id/start` | `{spec?}` | `{ok}` (review → queued); `409` on a lost search |
| `POST /api/live/searches/:id/control` | `{action: "pause"\|"resume"\|"stop"\|"continue_full"}` | `{ok}`, or `409` when the action does not fit the status, or for `resume` / `continue_full` on a lost search (below) |
| `DELETE /api/live/searches/:id` | – | `{ok}` (also stops it) |
| `POST /api/live/digests` | `{paper_ids: string[] (1..50), search_id?: string}` | `{queued: n}` (`404` for an unknown `search_id`; a lost search's id is dropped, below) |
| `GET /api/live/digests?ids=a,b` | – | `{items: {paper_id, status, level?, updated}[]}` |
| `GET /api/live/digests/:paper_id` | – | `{paper_id, digest: Digest, meta}` or 404 |

**Results pages.** Results come best first (score descending, then paper id). A page holds
at most 5,000 results and stops at about 10M characters of result JSON (always at least one
result): a Durable Object's RPC answer is limited to 32 MiB, and one non-Latin-1 character
makes the whole JSON string two bytes per character. `results_total` counts every stored
result (score ≥ 1). `results_next` is `null` when this page ends the list; otherwise pass it
as `after` to `GET …/results` for the next page (it is the last result's `<score>:<paper_id>`,
a keyset: a paper re-scored between two pages also arrives as a `batch_done` event, and no
other paper is skipped). Merge pages by paper id, and apply events after the first page's
`last_seq`. A client that ignores `results_next` sees only the first page (the best
results); for most searches (up to about 5,000 results) that is all of them. The page
follows `results_next` with no `limit` (so 5,000 per page), at most 20 pages in all
(100,000 results), merges them by paper id (a later page wins) and loads every page again
on each snapshot re-read (opening the search, after a control or a spec save, a status
event of done, stopped, failed or review, a finished search that runs again).

**Spec edits.** A PATCH clears the snapshot's `error` (an earlier "invalid spec: …" was
about the spec it replaces; the runner reports again if the new one cannot be used
either), and so does a `spec` event that arrives while the search is in `review`. The
runner sends a `spec` event for every usable edit (`search.spec`), also for an edit back
to the spec it already has (it writes nothing then). So an unusable edit followed by an
edit back leaves no stale error. A Start with an unchanged spec sends only the `queued`
status, which also clears the error.

**Controls.** The hub answers at once with an optimistic snapshot and queues a
`search.control` command; the runner confirms with a `status` event at its next poll.

| action | allowed when the status is | optimistic snapshot |
|---|---|---|
| `pause` | queued, keyword, drafting, planning, scoring | `paused` |
| `resume` | paused, stopped, failed (the page's Resume / Retry); never a lost search | `queued`, `error` and `finished` cleared; the runner continues at the first unfinished batch |
| `stop` | anything not finished | `stopped`, `finished` set, `can_continue` false |
| `continue_full` | `can_continue` (a finished quick search with unread batches); never a lost search | mode `full`, `queued`, `finished` cleared |

After a control (and after Start) the page re-reads the snapshot, so it shows the
optimistic state, and shows a "requested" note until the runner answers. The hub's
optimistic status is never the answer; the runner's `status` event after the request is:
- `pause`: only `paused`, `done`, `stopped` or `failed`;
- `stop`: only `stopped`, `done` or `failed`;
- `resume`, `continue_full`, Start: any status.

A status the runner sent before it got a pause or stop (queued → planning → scoring,
perhaps just before the click) is no answer. When the re-read snapshot already holds
events after the request (its `last_seq` is past the page's `last_seq` when the request
was sent), the page reads them once (`GET …/events?after=<that seq>`) to find the answer.
An unanswered request is dropped after 2 min while the runner is online, never while it
is offline. The note says how soon the runner gets it (§4.2 `poll_ms`): "The runner gets
it in a few seconds while this page is open, within about 5 s while it is working on a
search, and up to 15 s when it is idle." In saver mode (§7) it says instead: "The hub is
saving requests today, so the runner gets it within 15 s." For pause and stop it adds
that a batch already being read for this search finishes first (usually under a minute,
about 3 min for a batch with many relevant papers; a runner only waiting for glm stops
waiting at once); for resume, continue and start, that a batch or digest already being
read finishes first. A Resume (or Continue/Start) is never answered by a `paused` or
`stopped` event: such an event is the runner's late answer to an earlier Pause or Stop.

**Lost searches** (§4.2, "Searches this runner has no record of"). A search the runner
reported lost has `lost: true` in its snapshot and in its `GET /state` summary (the key
is absent otherwise). Its status is `failed` and its `error` is the runner's text; its
results and events are kept. `resume`, `continue_full`, Start and spec edits answer
`409` "The runner no longer has this search; start a new search." and queue nothing.
Pause and stop give their usual `409` (the search is failed). DELETE works. The page
shows "The runner lost this search", the error, what is kept ("60 relevant papers from
40 batches are kept.", or "No batches were read, so there are no results."), and two
actions: **Search again** and **Delete**. It offers no Retry, Resume or Continue. Search
again links to `/live?q=<words>&mode=<quick|full>`: the search form is filled in with
the same words (trimmed, at most 500 characters; an unknown mode means quick), that
mode's button is the primary (Enter) one, and nothing is created until the user starts
it. The recent list shows "The runner lost this search" instead of the error.
Retention never drops a lost search (§6): it keeps its results until the user deletes
it. A digest asked for in a lost search (`POST /digests` with its `search_id`) is
queued without the search (`digest.request` with no `search_id`, in the command and in
its payload): the digest is still made and shared by every search, but no re-score
follows. The digest panel's re-score cell then says "No re-score. The runner lost this
search, so it does not re-score papers here." instead of "Not re-scored yet".

Browser requests carry `X-Live-Visible: 1` from a visible tab and `X-Live-Visible: 0`
from a hidden one (`document.visibilityState`), with one exception: the header's
`GET /state` polls on other pages (no `/live` page open) always send `X-Live-Visible: 0`,
also while a search runs. Nothing the header shows needs a fast runner: the runner sends
its events as they happen, whatever its poll cadence, and commands come only from the
`/live` page or from mutations. A request marks the hub "hot" (§4.2) when it comes from a
visible tab or changes something (POST/PATCH/DELETE count whatever the header says). A
request without the header counts as visible (pages from before the header). The "last
browser activity" timestamp is written to storage at most every 30 s.
Responses: `Cache-Control: no-store`.

### 4.2 Runner API (Bearer)

| Method + path | Body | Response |
|---|---|---|
| `POST /live-runner/poll` | `{runner_id, version, busy, after_cmd: int, hub_id?: string}` | `{commands: Command[], poll_ms, max_cmd_id, hub_id, open_ids: string[]}` |
| `POST /live-runner/events` | `{runner_id?, events: [{rseq?, search_id?, type, data}]}` (≤200) | `{ok, last_seq, ignored_ids: string[], ignored?, skipped?, duplicates?}` |
| `PUT /live-runner/digests/:paper_id` | `{digest, meta}` | `{ok}` |

`Command = {cmd_id (increasing int), kind, search_id?, payload}` with kinds:
`search.create {query, mode}`, `search.start {spec}`, `search.spec {spec}`,
`search.control {action}`, `search.delete {}`, `digest.request {paper_ids, search_id?}`.
The runner passes the highest `cmd_id` it has fully handled as `after_cmd`
(at-least-once delivery; the runner handles commands idempotently and persists its cursor,
`live_kv` key `after_cmd@<hub origin>`).

`hub_id`: a random id (`crypto.randomUUID()`) the hub makes once and keeps in its storage
(meta row `hub_id`). Every poll answer carries it, unchanged across Durable Object
restarts and evictions; it changes only when the storage is wiped. The runner stores the
last one it saw for this hub URL (`live_kv` key `hub_id@<hub origin>`) and sends it back
in every poll; it omits the field while it has none (`null` is a 400). In a request,
`hub_id` must be 1..64 characters of `[A-Za-z0-9-]`, else 400. The runner ignores an
answer's `hub_id` that does not fit this rule (it never stores or sends it).

Acknowledgement: `after_cmd` acknowledges every command up to it, for good, but only when
the poll carries this hub's own `hub_id` and `after_cmd` ≤ `max_cmd_id`. The hub keeps the
highest acknowledged id in its storage and never delivers a command at or below it again,
to any runner. So a runner with a fresh local database (cursor 0), or one whose `hub_url`
origin changed, gets only commands no runner has handled yet; it does not re-create old
searches, re-run old controls or re-digest old requests. (Acknowledged commands are still
kept a while for diagnosis.) A poll without `hub_id`, or with another hub's, is answered
as usual (commands above `max(after_cmd, acknowledged id)`, `max_cmd_id`, `hub_id`) but
acknowledges and prunes nothing. A runner that never sends `hub_id` (one from before
`hub_id`) therefore never acknowledges, and the hub prunes nothing for it.

The other side of this rule: a runner whose database was lost (or a new one) is never
sent the `search.create` of a search a runner already acknowledged. It learns of the
hub's unfinished searches through `open_ids` instead and reports them lost ("Searches
this runner has no record of", below).

**Cursor after an empty answer.** When an answer's `commands` list is empty and its
`max_cmd_id` is an integer above the runner's cursor, the runner stores `max_cmd_id` as
its cursor. This is safe: the hub delivers every command above `max(after_cmd,
acknowledged id)`, so an empty answer means every command up to `max_cmd_id` was
handled, here or by an earlier runner database. It acknowledges nothing new. The runner
skips this for a reset answer (below), for an answer whose `commands` is missing or holds
anything (malformed entries included), and when `max_cmd_id` is not an integer. Without
this rule a fresh database would keep cursor 0 until a new command arrives, and
`open_ids` would stay `[]` for it.

`max_cmd_id`: the highest `cmd_id` the hub has ever issued (0 if none). Command ids never
restart within a hub: pruning acknowledged commands keeps the newest id as a floor in the
hub's storage.

**Hub reset.** The runner concludes that the hub's storage was reset (a new Durable
Object, a wiped `wrangler dev` state) when the answer's `hub_id` differs from the one it
stored for this hub URL, or when its cursor is above `max_cmd_id`. Then it:
1. discards the commands in that answer (none is applied);
2. logs one warning: `hub state looks reset (its hub_id changed): resetting the command
   cursor`, or `hub state looks reset (cursor N > max_cmd_id M): resetting the command
   cursor`;
3. stops every unfinished search (keyword, drafting, queued, planning, scoring, review,
   paused) that came from this hub URL: status `stopped`, error "the hub's storage was
   reset; it no longer has this search", local results kept. Log:
   `stopped N search(es) of the old hub: <ids>`;
4. writes cursor 0 and the answer's `hub_id` in one local transaction (an answer without
   `hub_id`, from an older hub, clears the stored one);
5. polls again at once (after `poll_ms_min`).

The reset poll carried the old `hub_id` (or a cursor above every id), so the reset hub
acknowledged nothing: the next poll (cursor 0, new `hub_id`) gets commands 1..N, each
once. `pm live serve --once` only resets; the commands come with the next run. With no
`hub_id` stored for this hub URL (the first answer, or a database from before `hub_id`),
the runner just stores the answer's `hub_id`: no reset, and the commands in that answer
are handled as usual. A hub that sends no `max_cmd_id` is trusted as before.

**Searches the hub does not have.** The events answer's `ignored_ids` lists the distinct
search ids (first seen first, at most 200) of events the hub dropped because it has no
such search (deleted there, dropped by retention, or from before a hub reset); `[]` when
there are none. Events skipped as duplicates and events without a `search_id` are never
listed. The `ignored` count stays. The runner stops those of its unfinished searches that
came from this hub URL (error "the hub no longer has this search (deleted there)"; log
`stopped N search(es) the hub no longer has: <ids>`), so they use no more glm.

**Searches this runner has no record of.** Every poll answer carries `open_ids`: the ids
of the hub's searches that are not done, stopped or failed and whose `search.create`
`cmd_id` (`create_cmd`, §4) is at or below the request's `after_cmd`. Oldest first, at
most 200. It is `[]` unless the poll carries this hub's own `hub_id`. Searches made
before the hub kept `create_cmd` are never listed. The runner should have every listed
search.

For each id in `open_ids` with no `live_searches` row (of any hub, or local), the runner
sends one `status` event `{status: "failed", error: LOST_TEXT, lost: true}` (no
`started` or `finished`; the hub stamps `finished`). It sends the same event when a
`search.control` (any action), `search.start` or `search.spec` names a search it does
not have. A `search.delete` of an unknown search stays a silent no-op. `LOST_TEXT`
(`papermine.live.engine.LOST_TEXT`; the hub's fallback `LOST_ERROR` is the same text):

> The runner on your computer has no record of this search (its database was reset or
> replaced). Results so far are kept; start a new search to read the rest.

- Only `pm live serve` sends it; a local `pm live search` never does.
- At most once per search id per process. After a restart it can be sent once more if
  the hub still lists the search as unfinished.
- Not while the runner's outbox still holds events of that search (for example the
  final status of a search it pruned, not yet delivered). It is retried on a later poll
  or command.
- `open_ids` is read only from an answer handled as usual: never from one discarded as a
  hub reset, and not after a command of that answer failed (the next poll repeats it).
  The runner takes at most 200 ids and only strings of `[A-Za-z0-9_-]{1,64}`. An answer
  without `open_ids` (an older hub) counts as `[]`.
- Log lines: `the hub shows N unfinished search(es) this runner has no record of (its
  database was reset or replaced?); marked lost: <ids>` and `<id>: <command> for a search
  this runner has no record of; reported it lost to the hub`.

On its first poll, a runner with a fresh database handles the commands no runner has
acknowledged, stores the hub's `hub_id` and moves its cursor to `max_cmd_id`. `open_ids`
is `[]` in that answer, because the poll carried no `hub_id`. The second poll reports the
lost searches, about one poll (≤ 15 s) after `pm live serve` starts. `pm live serve
--once` needs two runs. A replaced database that already has this hub's `hub_id` can
report some of them on its first poll.

The hub checks `data.lost` on a status event: a boolean when present; anything else,
`null` included, is a 400 for the whole call. `lost: true` marks the search lost:
snapshot `lost: true` (persisted), status `failed` whatever `data.status` says, `error`
= `data.error` or `LOST_ERROR`, `finished` set as for any failed status. Results and the
event log are kept. Resume, Continue, Start and spec edits then answer `409` (§4.1). A
later status event for that search without `lost`, whatever its status, removes the
mark and the error that came with it (`LOST_ERROR` or the lost event's own `error`),
then is applied as usual: the event's own `error` is kept, and a `failed` one without
an error gets its `message` or "The search failed.". The 409s follow the mark, so a
paused search can be resumed again and one in review started. Only a runner that has
the search sends such an event: its old database came back, or the runner restarted
(on start it sends one `status` event for each of its searches in `review` or
`paused`). The page drops the mark and the lost error the same way as soon as the event
arrives, then re-reads the snapshot.

Known limit, **one runner database per hub**: two runner databases polling one hub (two
machines, or a test run with a scratch storage root pointed at the deployed hub) report
each other's unfinished searches lost within about one poll. The hub then refuses Resume
and Start on them, and only a status event from the runner that has the search clears
the mark (for its review and paused searches, at its next start). Point test runners at
a local `wrangler dev`.

**One runner database, several hubs.** A runner database may serve several hubs (the
deployed one and a local `wrangler dev`). Each search created through a hub records it
(`live_searches.hub`: the hub URL as `[live].hub_url` / `--hub` gives it, without a
trailing slash; the same string as in the `live_kv` keys). A reset or `ignored_ids` stops
only unfinished searches of the current hub. Searches of another hub, local
`pm live search` searches and searches made before the column existed (`hub` NULL) are
never stopped this way. Known limits: the host is not lowercased (`https://X.dev` and
`https://x.dev` count as two hubs); the outbox is per database, so after a switch of
`hub_url` the previous hub's undelivered events go to the new hub, which ignores them
(nothing is stopped, but the old hub never gets them); and the runner keeps 50 hub
searches across all hubs, not 50 per hub.

Events are idempotent per runner: `rseq` is the runner's outbox sequence number
(`live_outbox.seq`, AUTOINCREMENT: strictly increasing, never reused) and `runner_id` the
runner's stable id (`live_kv`, one per local database). The hub keeps, per `runner_id`,
the highest `rseq` it stored (persisted; the 20 most recently active runners are kept),
skips events at or below it (counted as `duplicates`) and advances it. A chunk resent
after a lost answer is therefore stored once, and an older `rseq` is never accepted after
a newer one. A rejected call (400/413) stores nothing and leaves the mark alone; the
runner then halves the chunk and drops the bad event, which only leaves a gap in `rseq`
(later events still have higher numbers). Events without `rseq`, or calls without
`runner_id`, are stored without the check (older runners).

`poll_ms`: 1500 while hot (the answer carries commands, or a visible browser request or
any browser mutation in the last 120 s, §4.1). Otherwise 5000 (`POLL_BUSY_MS`) when the
poll says `busy: true`, else 15000. Past the soft daily request limit (§7, saver mode) a
watching browser no longer makes it hot and `busy` is ignored (15000); commands still
make it 1500. The runner learns of a new command only at its next poll. So a control
reaches it in a few seconds while a visible `/live` page keeps the hub hot, within about
5 s while it works on a search, and up to 15 s when it is idle or in saver mode. The hub
sees an open page at once, but the runner learns of it only at its next poll, so the
first control after the page opens can take that long. The runner clamps to
`[poll_ms_min, poll_ms_max]` (1000–30000 ms by default). The runner is **online** when
it polled in the last 45 s.

`busy` (poll request): true while a glm unit runs (also while it waits for the shared glm
slot) or glm work is queued: a search in `drafting`, an open digest job or a ready
re-score, or a pending batch of a `scoring` search. The runner checks its local database
at each poll, so `busy` also holds on the first poll after a restart and between two
units. It is false when no such work is queued (for example when the only searches are
in `review`, `paused`, `done`, `stopped` or `failed`), while the runner is stopping, and
always with `--once`. A search
only in `keyword`, `queued` or `planning` does not count by itself: those steps follow a
user action, so the hub is hot anyway.

## 5. Runner threads and scheduling

- **Transport thread:** polls (with `busy`, §4.2), hands commands to the engine, reports
  the hub's searches it has no record of as lost (`open_ids`, §4.2), flushes the event
  outbox (`live_outbox`, so events survive network errors and restarts), uploads digests (the
  upload is queued in the same local transaction that marks the digest done; a digest
  the hub refuses is reported as `digest_status` `failed`). A local database error
  (e.g. "database is locked" past the 30 s busy timeout) is retried with a backoff,
  like a hub outage; it never stops the runner.
- **Fast worker:** keyword searches (no glm), answered within a poll cycle.
- **glm worker (exactly one):** picks the next glm task by priority:
  1. spec drafts; 2. digests (+ the follow-up re-score); 3. quick-search batches;
  4. full-screening batches. FIFO within a level. Between any two glm calls it re-checks
  controls (pause/stop/delete) and new higher-priority work.
- Retries: `papermine.llm.ollama` already retries 429/5xx; the engine emits
  `batch_retry` (`attempt` = the number of the try now starting: 2 for the first retry;
  a split of a truncated reply counts as one more try, §6) and `batch_failed`; a failed
  batch stays pending and is retried after the other pending batches. 5 consecutive
  batch failures set a scoring search's status to `failed` with the error
  "5 consecutive batch failures; last: <reason>" (3 failed spec drafts:
  "spec draft failed 3x: <reason>"); a batch that succeeds resets the count. The
  dashboard's **Retry** button (control `resume`, which the hub accepts for `failed`
  and `stopped`, but not for a lost search, §4.2) continues it at the first unfinished
  batch with a fresh count, so nothing already read is read again. A batch or draft that fails after the user paused
  or stopped the search keeps the user's status.
- Restart: on start the runner reloads unfinished searches from `live_searches` +
  `live_plan` and continues at the first unfinished batch. A plan or digest whose last
  write failed is queued again by the next fast/glm round, without a restart;
  `pm live search --resume ID` does the same for a local search whose process died.
- Stop: the first SIGINT/SIGTERM starts no new glm unit and lets the unit in flight
  finish for up to `grace_s` (180 s), counted from the signal; past that the unit is
  abandoned and run again after the next start. A hub request in flight makes no
  further attempt, and its backoff or `Retry-After` wait ends within about 0.25 s.
  Every hub request that starts after the signal (event chunks, digest uploads, the
  final flush) gets one attempt of at most 10 s (`STOP_TIMEOUT_S`). So the stop waits
  for the attempt in flight (at most the client timeout, 30 s), then at most 10 s per
  later request. A hung hub fails on the first of them, and the final outbox flush is
  then skipped (the events stay in the outbox). A hub that answers slowly but within
  10 s still gets the rest of the outbox, one attempt per chunk. With a glm unit still
  running, a request that starts just before the grace ends can run up to 10 s past it.
  A second signal sends nothing more and exits within about 2.5 s even if a hub request
  hangs (the outbox, cursor and searches are in the local DB).
- Hub reset or a search the hub no longer has (`ignored_ids` in an events answer, e.g.
  deleted there), §4.2: the runner stops its local copy if it came from this hub
  (status `stopped`, the reason as the error, local results kept), so it uses no more
  glm. Searches of another hub, local ones and those with no recorded hub are left
  alone.
- The other way round, a search the hub shows as unfinished but this runner has no
  record of (`open_ids`, or a control, start or spec edit naming it), §4.2: the runner
  reports it lost once, and the hub marks it failed and lost.

## 6. Data shapes (shared by Python and TypeScript)

```ts
type Mode = "quick" | "full";
type Status = "queued" | "keyword" | "drafting" | "review" | "planning" | "scoring"
  | "paused" | "stopped" | "done" | "failed";

interface PaperMeta { id: string; title: string; authors: string[] /* ≤6 */; venue: string;
  year: number | null; url: string | null; abstract: string | null /* ≤1200 chars */;
  title_only: boolean; }

interface Spec { label: string; rewritten_query: string; description: string;
  core_definition: string; guard: string; interpretation_notes: string[];
  variants: { id: string /* "V0".. */; label: string; inclusion: string; exclusion: string }[];
  rubric: { "3": string; "2": string; "1": string; "0": string };
  near_misses: string[]; keywords: string[] /* search phrases, ordering only */; }

interface Progress { total_batches: number; done_batches: number; failed_batches: number;
  total_papers: number; read_papers: number; quick_batches: number | null;
  relevant: { "1": number; "2": number; "3": number }; eta_s: number | null;
  rate_batches_per_min: number | null; random_read: number; random_relevant: number; }

interface Search { id: string; query: string; mode: Mode; status: Status; spec: Spec | null;
  progress: Progress | null; error: string | null; can_continue: boolean;
  created: string; updated: string;
  started: string | null  /* the first planning/scoring status (below) */;
  finished: string | null /* done/stopped/failed; null while it can still run */;
  lost?: boolean /* true only on a search the runner has no record of (§4.2); else absent */; }

type SearchSummary /* GET /state */ = Pick<Search, "id" | "query" | "mode" | "status"
  | "progress" | "can_continue" | "created" | "updated" | "error" | "lost">
  & { label: string | null };

interface Result { paper: PaperMeta; score: 1 | 2 | 3; variants: string[]; why: string;
  batch_no: number; input: "abstract" | "title";
  digest_score?: 0 | 1 | 2 | 3 | null /* null: no usable score (below) */;
  digest_why?: string; }

interface Event { seq: number; search_id: string | null; type: string; data: unknown; ts: string; }
```

Event types (`data`):

| type | data |
|---|---|
| `status` | `{status, message?, error?, started?, finished?, lost?}` (`started` / `finished`: the search's own times, below; `lost`: boolean, `true` from a runner with no record of the search, §4.2) |
| `keyword_results` | `{papers: PaperMeta[], total_matches}` |
| `spec` | `{spec, seconds}` |
| `plan` | `{total_batches, total_papers, quick_batches, title_batches, random_batches, head_fraction, seed}` |
| `batch_started` | `{batch_no, kind, wave, n}` |
| `batch_done` | `{batch_no, kind, n, seconds, results: Result[] /* score ≥ 1 only */, zeros: n0}` |
| `batch_retry` | `{batch_no, attempt, wait_s, reason}` (`attempt`: the try now starting, below) |
| `batch_failed` | `{batch_no, reason}` |
| `progress` | `Progress` |
| `digest_status` | `{paper_id, status: "queued"\|"fetching"\|"digesting"\|"done"\|"failed", level?, reason?, seconds?}` |
| `rescored` | `{paper_id, score: 0..3 \| null, why}` (search-scoped; from the digest; null below) |
| `waiting_slot` | `{seconds}` (the shared glm slot is busy with another papermine process) |

The DO keeps, per search, the latest `Search` snapshot (updated from `status`, `spec`,
`plan`, `progress` events), a `results` table (upsert per paper; score ≥1 only), the
keyword list, and the event log. Digests: one row per paper (`status`, `digest` JSON,
`meta`).

Retention: the DO keeps at most 50 searches. A new search past that drops the **oldest
finished** one (done, stopped or failed; by `created`) with its rows and sends the runner
`search.delete {reason: "retention"}`, like the runner's own pruning. A queued, running,
paused or in-review search is never dropped, and neither is a lost one (failed, but the
page promises it keeps its results until the user deletes it, §4.1). When no search can
be dropped, `POST /searches` answers `409` ("…None can make room: …or the runner lost
them. Stop or delete a search you no longer need, then try again.") and changes nothing.

`batch_retry.attempt` is the number of the try now starting: failed tries of the batch
so far + 1 (2 = the first retry), plus one for each split of a truncated reply in this
try. A retry that reuses a split kept from an earlier try announces no split again.

Re-score without a usable score: `rescored.score` is null when glm gave no usable score
from the digest. The engine first gives the papers glm left out one more call, all of them
together; only papers still unscored are sent with null. `why` then reads
"glm gave no usable score from the digest (2 tries)", plus "; the second try failed:
<error>" when that call failed. The hub accepts `score` null or an integer 0..3 (missing
or anything else is a 400) and stores `digest_score: null` with `digest_why` = `why`
("glm gave no usable score from the digest" when `why` is empty); a later numeric
re-score replaces it. The page shows "glm gave no usable score from the digest" and the
reason where it would say "Not re-scored yet". When the first re-score call itself fails,
no `rescored` event is sent (the runner logs it and closes the job), so the page keeps
"Not re-scored yet" for those papers.

Times (`Search.started` / `finished`). The runner sends the search's own times in its
`status` events (`data.started`, `data.finished`: ISO 8601 UTC on the runner's clock)
whenever the search has them; `finished` only with `done`, `stopped` or `failed`. The hub
uses such a time when it is an ISO 8601 date-time with seconds and a zone (`Z` or
`±HH:MM`), parses, and is at most 5 minutes ahead of the hub's clock; it stores it as
`toISOString()`. Otherwise (and for older runners) it uses the time it received the event.
A bad value is ignored, not refused. So an outbox backlog that arrives at once after an
outage does not squeeze the durations.

`started` is when the screening began: the runner sets it once, at the search's first
`planning` status (or `scoring`, when the plan was already stored). A usable
`data.started` on any status replaces the hub's own stamp; without one the hub stamps the
first `planning` or `scoring` status it receives. The keyword step, the spec draft and the
wait in `review` (a full screening may wait hours for the user) are not counted, so
`finished − started` ("Screening time" on the page of a done search: "from the first
batch to the end, pauses included") is the screening itself. It still includes pauses
and, after **Continue to full screening**, the quick pass plus the time until the user
continued. `finished` is set by `done`, `stopped` or `failed` (a usable `data.finished`
replaces the optimistic time of a Stop) and cleared when the search runs again (`resume`,
`continue_full`).

## 7. Free-plan budget (Workers Free + SQLite DO)

- Runner polls: cold 15 s = 240/hour (5,760/day); busy 5 s while it works on a search
  and nobody watches = 720/hour (17,280 for a whole day of work); hot 1.5 s = 2,400/hour,
  only while a visible `/live` page asked something in the last 2 min, or commands are
  waiting. The runner's event calls follow its batches (a few per 15–90 s batch). So a
  runner working all day with nobody watching makes about 25k requests, under
  `SOFT_DAILY`. A visible `/live` page on a running search costs about 4k/hour (the
  runner hot, `/state` every 10 s, events every 3 s), so saver mode starts after roughly
  15 hours of watching in one day.
- A hidden tab keeps polling slowly but sends `X-Live-Visible: 0`, and so does the
  header's `/state` poll on other pages (every 30 s, 120 s hidden, and only while a
  search is running, paused or in review). So neither a forgotten background tab (that
  was ~58k runner requests/day) nor a visible tab on another page keeps the runner hot.
  The cost: a control reaches the runner in a few seconds while the `/live` page is open,
  within about 5 s while the runner works on a search, and up to 15 s when it is idle
  (§4.2 `poll_ms`). The `/live` page polls `/state` every 10 s (60 s hidden) and a
  running search's events every 3 s while visible (15 s hidden; a batch takes 15–90 s);
  10 s in review/paused (30 s hidden); 60 s when finished (not at all hidden).
- Daily budget guard: the hub counts every request it handles (browser + runner) per UTC
  day, in memory, persisted every 100 requests or 60 s, whichever comes first (an eviction
  loses at most that tail), reloaded when the object starts and reset at 00:00 UTC.
  Requests the Worker refuses before the hub (Access or token failures) are not counted.
  Past `SOFT_DAILY` = 60,000 the hub is in **saver** mode for the rest of the day: the
  runner polls cold even while a browser watches or it works on a search (a poll that
  delivers commands still answers hot, but a new command waits for the runner's next
  poll, up to 15 s), `GET /state` reports `budget.saver = true`, and the page shows one
  calm notice ("Saving Cloudflare requests: updates slow down for the rest of the day
  (UTC)") and polls a running search's events every 10 s at most.
- DO rows written: ~1 event + ~5 result rows per batch → a full sweep ≈ 6k rows; one
  runner mark per events call; the request counter about once a minute (≈ 1.5k/day);
  the `hub_id` meta row once per storage lifetime; the `schema` meta row once per
  migration.

## 8. Not in v1

SSE/WebSocket push (polling instead), knowledge-graph facets, corpus-wide citation map
(needs an OpenAlex key), bulk digest precompute, cross-search score caching.
