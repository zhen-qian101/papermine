"""papermine — build a research knowledge base from recent NLP/ML venues.

Ingests venue metadata (ACL Anthology, PMLR, NeurIPS/ICLR proceedings,
OpenReview), screens papers for a topic, summarises full papers with an LLM on
Ollama Cloud, links citations via OpenAlex / Semantic Scholar, and exports a
static dashboard. The legacy ``pm add`` flow grows an Obsidian vault from a
single paper title. Standard library + ``pypdf`` only; no Anthropic API calls.
"""

__version__ = "0.3.0"
