"""v0.3 sub-commands, registered onto the ``pm`` argparse sub-parsers.

``corpus``: pm venues | ingest | screen | judge export/import | status
``kb``:     pm fetch | summarize | cite | dashboard | run
``live``:   pm live search | status | serve | token | digest

Each module exposes ``register(sub)`` where ``sub`` is the object returned by
``ArgumentParser.add_subparsers()``; sub-parsers set ``func=<handler(args) -> int>``.
"""

from __future__ import annotations


def register(sub) -> None:
    """Register all v0.3 command groups on ``sub``."""
    from . import corpus, kb, live

    corpus.register(sub)
    kb.register(sub)
    live.register(sub)
