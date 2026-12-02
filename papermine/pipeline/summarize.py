"""Full-paper v2 summaries (SPEC §6) via ``CFG.models.summarize`` (glm-5.3-flash).

``summarize(topic, min_score=2)`` selects papers like ``pipeline/fetch.py``
(final score ≥ ``min_score``; or a venue; or explicit ids), extracts text from
the downloaded PDF (``pdf_path``; docling/pypdf) and stores a structured summary
with :func:`papermine.store.db.set_summary_v2`. Papers without a usable PDF get
an abstract-level summary. A paper is skipped when it already has a summary at
the same or a better level (``fulltext`` > ``abstract``) unless ``force``.
Each paper is committed on its own, so an interrupted run resumes where it
stopped. No DB transaction is held across an LLM call.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Iterable, Optional

from .. import net
from ..config import CFG
from ..llm import prompts_v2
from ..llm.ollama import OllamaError
from ..store import db
from .fetch import LogFn, _log, pdf_dest, select_papers

LEVEL_RANK = {"abstract": 1, "fulltext": 2}
MIN_TEXT_CHARS = 2_000          # less than this from a PDF = extraction failure
MAX_CONSECUTIVE_FAILURES = 3    # LLM service problems: stop instead of burning the queue


def _pdf_file(rec: dict) -> Optional[Path]:
    for p in (rec.get("pdf_path"), pdf_dest(rec["id"])):
        if p and net.file_is_valid(Path(p), expect_pdf=True):
            return Path(p)
    return None


def _fmt_eta(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def summarize(topic: Optional[str] = None, *, venue_key: Optional[str] = None,
              min_score: int = 2, limit: Optional[int] = None, force: bool = False,
              ids: Optional[Iterable[str]] = None, log: Optional[LogFn] = None) -> dict:
    """Summarize the selected papers (see :func:`papermine.pipeline.fetch.select_papers`).

    Returns stats ``{selected, skipped, fulltext, abstract, failed, no_source,
    seconds}``. Raises :class:`OllamaError` when no API key is configured or
    the LLM keeps failing (``MAX_CONSECUTIVE_FAILURES`` in a row).
    """
    say = _log(log)
    ids = list(ids or [])
    conn = db.connect()
    stats = {"selected": 0, "skipped": 0, "fulltext": 0, "abstract": 0, "failed": 0,
             "no_source": 0}
    run_id = db.start_run(conn, "summarize", {"topic": topic, "venue": venue_key,
                                              "min_score": min_score, "limit": limit,
                                              "force": force, "ids": ids})
    conn.commit()
    t_start = time.monotonic()
    try:
        recs = select_papers(conn, topic, venue_key=venue_key, min_score=min_score, ids=ids,
                             limit=limit, log=say)
        stats["selected"] = len(recs)
        say(f"summarize: {len(recs)} paper(s) selected (model {CFG.models.summarize}, "
            f"think={prompts_v2.model_think()})")
        todo: list[tuple[dict, str, Optional[Path]]] = []
        for rec in recs:
            pdf = _pdf_file(rec)
            target = "fulltext" if pdf else ("abstract" if (rec.get("abstract") or "").strip()
                                             else None)
            if target is None:
                stats["no_source"] += 1
                say(f"  - {rec['id']}: no PDF and no abstract — skipped")
                continue
            have = db.get_summary_v2(conn, rec["id"])
            if have and not force and LEVEL_RANK.get(have["level"], 0) >= LEVEL_RANK[target]:
                stats["skipped"] += 1
                continue
            todo.append((rec, target, pdf))
        if todo and not CFG.ollama.api_key:
            raise OllamaError("No Ollama API key configured. Set [ollama].api_key in "
                              "config.local.toml or the OLLAMA_API_KEY env var.")
        done_secs: list[float] = []
        fails_in_row = 0
        for n, (rec, target, pdf) in enumerate(todo, 1):
            pid = rec["id"]
            t0 = time.monotonic()
            text: Optional[str] = None
            if target == "fulltext":
                text = prompts_v2.extract_text(pdf)
                if text and len(text.strip()) >= MIN_TEXT_CHARS:
                    db.set_corpus_fields(conn, pid, text_chars=len(text))
                    conn.commit()
                else:
                    text = None
                    have = db.get_summary_v2(conn, pid)
                    if not (rec.get("abstract") or "").strip():
                        stats["no_source"] += 1
                        say(f"  - {pid}: PDF text extraction failed and no abstract — skipped")
                        continue
                    if have and not force:
                        stats["skipped"] += 1
                        continue
            t_extract = time.monotonic() - t0
            try:
                data, meta = prompts_v2.summarize_full_ex(
                    title=rec["title"], abstract=rec.get("abstract"), text=text, topic=topic)
            except OllamaError as e:
                stats["failed"] += 1
                fails_in_row += 1
                say(f"  [{n}/{len(todo)}] {pid}: FAILED ({type(e).__name__}: {str(e)[:160]})")
                if fails_in_row >= MAX_CONSECUTIVE_FAILURES:
                    raise OllamaError(f"{fails_in_row} summaries failed in a row; stopping "
                                      "(the run is resumable)") from e
                continue
            fails_in_row = 0
            db.set_summary_v2(conn, pid, model=meta.get("model") or CFG.models.summarize,
                              level=meta["level"], source_chars=meta.get("source_chars"),
                              data=data)
            conn.commit()
            stats[meta["level"]] += 1
            dt = time.monotonic() - t0
            done_secs.append(dt)
            eta = (sum(done_secs) / len(done_secs)) * (len(todo) - n)
            extra = " repaired" if meta.get("repaired") else ""
            say(f"  [{n}/{len(todo)}] {pid}: {meta['level']} ({meta.get('source_chars') or 0} chars) "
                f"in {dt:.1f}s (extract {t_extract:.1f}s, llm {meta.get('seconds', 0)}s){extra}"
                f" — ETA {_fmt_eta(eta)}")
        stats["seconds"] = round(time.monotonic() - t_start, 1)
        say(f"summarize: {stats['fulltext']} fulltext + {stats['abstract']} abstract summaries, "
            f"{stats['skipped']} already done, {stats['failed']} failed, "
            f"{stats['no_source']} without text ({stats['seconds']}s)")
        return stats
    finally:
        stats.setdefault("seconds", round(time.monotonic() - t_start, 1))
        db.finish_run(conn, run_id, stats)
        conn.commit()
        conn.close()
