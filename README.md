# papermine — a paper "second brain"

Give it a paper title. It resolves the paper, downloads the PDF, summarizes the
**main contribution, dataset (new/existing/curated), and methodology**, then
analyzes the literature review to find the *most important* works it builds upon —
classifies them by theme, downloads and summarizes those too, and wires the whole
thing into an **incremental relation graph** you browse in **Obsidian**.

Every new paper you add links into everything already in the base, so the graph
grows into a personal research wiki.

```
title ─▶ OpenAlex resolve ─▶ PDF ─▶ Gemma summary ─▶ lit-review analysis
                                                          │
                     ┌────────────────────────────────────┘
                     ▼
        rank + theme the key related works ─▶ recurse (download + summarize)
                     ▼
        incremental Obsidian graph  (papers/*.md + themes/*.md, [[wikilinks]])
```

## Stack

| Concern | Choice | Why |
|---|---|---|
| Metadata + citation graph | **OpenAlex** (free, keyless) | `referenced_works`, topics, abstracts, OA PDF links, citation counts |
| PDFs | OpenAlex OA URL → `/mnt/sandisk` | idempotent, keyed by OpenAlex id |
| LLM (summaries/reasoning) | **Gemma `gemma4:31b`** via **Ollama Cloud**, `think:"high"` | per your setup — no Anthropic/Claude |
| Knowledge base | **Obsidian vault** (markdown + `[[wikilinks]]`) | graph view is free & incremental; no plugin needed |
| Index | SQLite (papers, edges, themes, FTS5) | makes graph merging incremental |

## Setup

```bash
cp config.example.toml config.local.toml   # then paste your Ollama key
pip install -r requirements.txt             # only pypdf
./pm config-check                           # verify Ollama + storage
```

`config.local.toml` is **gitignored** — your API key never enters version control.
Storage (PDFs + vault + index) lives under `/mnt/sandisk/papermine/`.

## Usage

```bash
# Build / extend the knowledge base from a title
./pm add "Denoising Diffusion Probabilistic Models"
./pm add "Deep Residual Learning for Image Recognition" --related 8

# Inspect
./pm show "Denoising Diffusion"     # summary + related neighbors
./pm search "attention mechanism"    # full-text over the base
./pm graph                           # text view of the relation graph

# Maintain / visualize
./pm consolidate                     # merge fragmented themes into broad clusters
./pm export                          # write a self-contained interactive graph.html
./pm export --serve                  # serve it for SSH port-forwarding (remote)
```

### Viewing the graph from a remote server

Obsidian is a local GUI — it can't run "remotely". Two ways to see the graph:

```bash
# A) self-contained HTML (no Obsidian, no internet needed)
./pm export --serve                          # on the server
ssh -L 8000:localhost:8000 <server>          # on your laptop → open http://localhost:8000/graph.html
#   or just:  scp <server>:/mnt/sandisk/papermine/graph.html .

# B) full Obsidian: sync the markdown vault down, open it locally
rsync -a <server>:/mnt/sandisk/papermine/vault/ ~/papermine-vault/
```

Each `pm add`:
1. resolves the title on OpenAlex (ranked by exact-title + citations),
2. downloads the PDF to `/mnt/sandisk/papermine/pdfs/`,
3. summarizes contribution / dataset / methods with Gemma,
4. picks the most important related works from the citations (themed),
5. downloads + briefly summarizes each of those,
6. writes/updates Obsidian notes and theme hubs, and
7. links the new paper into papers already in the base.

## Obsidian vault layout

```
/mnt/sandisk/papermine/vault/
  papers/<slug>.md     one note per paper: frontmatter + contribution/dataset/
                       methods/summary + [[links]] to related works, grouped by theme
  themes/<theme>.md    Map-of-Content hubs; each theme links its papers
```

Open the `vault/` folder as an Obsidian vault. The **graph view** renders every
`[[wikilink]]` as an edge — papers cluster around theme hubs, and each new `add`
extends the same graph.

## Configuration (`config.local.toml` or env vars)

| Setting | Env | Default |
|---|---|---|
| `[ollama].api_key` | `OLLAMA_API_KEY` | — (required) |
| `[ollama].model` | `OLLAMA_MODEL` | `gemma4:31b` |
| `[ollama].think` | `OLLAMA_THINK` | `high` |
| `[ollama].num_ctx` / `num_predict` | `OLLAMA_NUM_CTX` / `OLLAMA_NUM_PREDICT` | `32768` / `8000` |
| `[storage].root` | `PM_STORAGE_ROOT` | `/mnt/sandisk/papermine` |
| `[contact].email` | `PM_CONTACT` | — (OpenAlex polite pool) |

> **num_predict is deliberately generous:** with `think:"high"`, reasoning tokens
> share the output budget — too small and the model thinks but emits no answer.

## Notes & limitations

- **Resolution:** works for the vast majority of titles; a few papers have
  pathological OpenAlex duplicate records (e.g. BERT) where the canonical work
  isn't returned — the resolver returns "not found" rather than a wrong match.
- **Interactive alternative:** for ad-hoc searching from an LLM client, the
  [`paper-search-mcp`](https://github.com/openags/paper-search-mcp) and
  [`Scientific-Papers-MCP`](https://github.com/benedict2310/Scientific-Papers-MCP)
  MCP servers cover arXiv/OpenAlex/DBLP. papermine keeps its pipeline
  self-contained instead.

## Code layout

```
papermine/
  config.py            config + secrets (gitignored) + /mnt/sandisk paths
  llm/ollama.py        Gemma via Ollama Cloud (think=high)
  llm/prompts.py       summarization + related-work selection prompts
  sources/openalex.py  resolve, references, topics, abstracts
  sources/pdf.py       download to /mnt/sandisk, extract text
  store/db.py          SQLite index (papers, edges, themes, FTS5)
  store/vault.py       Obsidian markdown writer
  pipeline/build.py    the add-paper orchestration
  cli.py               add / show / search / graph / config-check
```
