"""On-demand topic-neutral 8-aspect digests ("digest v3") of single papers.

:func:`digest_paper` makes (or returns the stored) digest of one corpus paper:

1. a stored digest of the current :data:`~papermine.llm.digest.VERSION` is
   returned as is (``cached``) unless ``force``; an abstract-level one is redone
   when a PDF is (or becomes) available;
2. the PDF comes from ``pdf_path`` / ``CFG.pdf_dir``, else is downloaded with the
   ``pipeline/fetch.py`` machinery (:func:`papermine.pipeline.fetch.fetch_one`;
   network only when ``fetch_pdf``);
3. text via :func:`papermine.llm.prompts_v2.extract_text`; less than
   :data:`MIN_TEXT_CHARS` counts as an extraction failure;
4. glm writes the digest (:func:`papermine.llm.digest.digest_full_ex`): full
   text when there is usable text, else an abstract-level digest whose evidence
   quotes are checked against the abstract;
5. the result is stored in the ``digests`` table (:func:`papermine.store.db.set_digest`).

The caller's connection is committed before every network or glm call, so no
DB transaction is ever held across them. :func:`digest_text_for_scoring`
renders a digest as compact plain text for the live search's digest re-score.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Iterable, Optional

from .. import net
from ..config import CFG
from ..llm import digest as dg
from ..llm import prompts_v2
from ..llm.ollama import OllamaError
from ..store import db
from . import fetch as fetch_mod
from .fetch import LogFn

MIN_TEXT_CHARS = 2_000          # less than this from a PDF = extraction failure
MAX_CONSECUTIVE_FAILURES = 3    # LLM service problems: stop a batch run instead of burning it


def _quiet(msg: str) -> None:   # library default: the live runner has its own events
    pass


def _local_pdf(rec: dict) -> Optional[Path]:
    """A valid PDF already on disk for ``rec`` (stored ``pdf_path`` or the default
    destination), else None."""
    for p in (rec.get("pdf_path"), fetch_mod.pdf_dest(rec["id"])):
        if p and net.file_is_valid(Path(p), expect_pdf=True):
            return Path(p)
    return None


def _get_pdf(conn, rec: dict, *, fetch_pdf: bool, say: LogFn) -> tuple[Optional[Path], str]:
    """``(pdf path or None, reason when None)``. Records a newly found or
    downloaded ``pdf_path`` (committed). The download runs with no open
    transaction."""
    pid = rec["id"]
    pdf = _local_pdf(rec)
    if pdf is not None:
        if rec.get("pdf_path") != str(pdf):
            db.set_corpus_fields(conn, pid, pdf_path=str(pdf))
            conn.commit()
        return pdf, ""
    if not fetch_pdf:
        return None, "no local PDF (fetching disabled)"
    conn.commit()                                   # nothing held across the download
    t0 = time.monotonic()
    try:
        path = fetch_mod.fetch_one(rec)
    except Exception as e:  # noqa: BLE001 - a failed download falls back to the abstract
        say(f"  ! {pid}: PDF download failed ({type(e).__name__}: {str(e)[:120]})")
        return None, "PDF download failed"
    if not path:
        say(f"  - {pid}: no PDF found ({time.monotonic() - t0:.1f}s)")
        return None, "no PDF could be downloaded"
    db.set_corpus_fields(conn, pid, pdf_path=str(path))
    conn.commit()
    say(f"  - {pid}: PDF downloaded ({time.monotonic() - t0:.1f}s)")
    return Path(path), ""


def _extract(conn, pid: str, pdf: Path, say: LogFn) -> tuple[Optional[str], str]:
    """``(text or None, reason when None)``; records ``text_chars`` (committed)."""
    try:
        text = prompts_v2.extract_text(pdf)
    except Exception as e:  # noqa: BLE001 - a broken PDF falls back to the abstract
        say(f"  ! {pid}: text extraction failed ({type(e).__name__}: {str(e)[:120]})")
        return None, "PDF text extraction failed"
    n = len((text or "").strip())
    if n < MIN_TEXT_CHARS:
        return None, f"PDF text too short ({n} chars)"
    db.set_corpus_fields(conn, pid, text_chars=len(text))
    conn.commit()
    return text, ""


def _result(pid: str, row: dict, *, cached: bool, calls: int = 0, repaired: bool = False,
            problems: Optional[list] = None, total_seconds: Optional[float] = None) -> dict:
    """The public result shape from a stored ``digests`` row (+ call info)."""
    checks = row.get("checks") or {}
    meta = {"model": row.get("model"), "think": row.get("think"), "seconds": row.get("seconds"),
            "source_chars": row.get("source_chars"), "coverage": row.get("coverage") or {},
            "calls": calls, "repaired": repaired,
            # extras: what the live hub / UI read beside the digest
            "level": row.get("level"), "version": row.get("version"),
            "created_at": row.get("created_at"),
            "evidence_checks": checks.get("per_aspect") or {},
            "pass_rate": checks.get("pass_rate")}
    if problems is not None:
        meta["problems"] = problems
    if total_seconds is not None:
        meta["total_seconds"] = total_seconds
    stored = row.get("data") or {}
    # contract key order (the DB stores JSON with sorted keys)
    data = {k: stored[k] for k in dg.DIGEST_KEYS if k in stored}
    data.update((k, v) for k, v in stored.items() if k not in data)
    # "digest" is the same object as "data": the name the live hub contract
    # (DigestResponse.digest) and the live engine use.
    return {"paper_id": pid, "level": row.get("level"), "data": data, "digest": data,
            "meta": meta, "checks": checks, "cached": cached}


def digest_paper(conn, paper_id: str, *, fetch_pdf: bool = True, force: bool = False,
                 log: Optional[LogFn] = None) -> dict:
    """Digest one corpus paper (or return its stored digest).

    Returns ``{paper_id, level: "fulltext"|"abstract", data, meta: {model, think,
    seconds, source_chars, coverage, calls, repaired, ...}, checks: {per_aspect,
    pass_rate, counts}, cached}`` (``digest`` is an alias of ``data``).
    ``meta.seconds`` is the glm time, ``meta.total_seconds`` includes the
    download and the extraction; ``calls``/``repaired`` describe this call
    (0/False when cached). For an abstract-level digest ``coverage`` says why
    (``fallback_reason``).

    Raises ``LookupError`` for an unknown id, :class:`~papermine.llm.digest.DigestError`
    when there is neither usable text nor an abstract, and
    :class:`~papermine.llm.ollama.OllamaError` (no API key, service errors,
    truncation). ``log`` gets progress lines (silent by default).
    """
    say = log or _quiet
    t0 = time.monotonic()
    rec = db.get_corpus(conn, paper_id)
    if rec is None:
        raise LookupError(f"unknown corpus id: {paper_id}")
    have = db.get_digest(conn, paper_id)
    usable = have is not None and have.get("version") == dg.VERSION and isinstance(
        have.get("data"), dict) and have.get("level") in ("fulltext", "abstract")
    if usable and not force and (have["level"] == "fulltext" or not CFG.ollama.api_key or
                                 (_local_pdf(rec) is None and not fetch_pdf)):
        return _result(paper_id, have, cached=True)
    if not CFG.ollama.api_key:                      # fail before any download
        raise OllamaError("No Ollama API key configured. Set [ollama].api_key in "
                          "config.local.toml or the OLLAMA_API_KEY env var.")
    pdf, reason = _get_pdf(conn, rec, fetch_pdf=fetch_pdf, say=say)
    text: Optional[str] = None
    if pdf is not None:
        text, reason = _extract(conn, paper_id, pdf, say)
    if text is None and usable and not force:
        # no better source than the stored abstract-level digest had
        return _result(paper_id, have, cached=True)
    if text is None and not (rec.get("abstract") or "").strip():
        raise dg.DigestError(f"nothing to digest: {reason or 'no text'} and no abstract")
    conn.commit()                                   # never hold a transaction across glm
    data, meta, checks = dg.digest_full_ex(title=rec.get("title") or "",
                                           abstract=rec.get("abstract"), text=text)
    coverage = dict(meta.get("coverage") or {})
    if meta["level"] == "abstract" and reason:
        coverage["fallback_reason"] = reason
    db.set_digest(conn, paper_id, version=meta.get("version", dg.VERSION), model=meta["model"],
                  think=meta["think"], level=meta["level"], source_chars=meta.get("source_chars"),
                  coverage=coverage, checks=checks, data=data, seconds=meta.get("seconds"))
    conn.commit()
    row = db.get_digest(conn, paper_id) or {}
    return _result(paper_id, row, cached=False, calls=meta.get("calls", 1),
                   repaired=bool(meta.get("repaired")), problems=meta.get("problems") or [],
                   total_seconds=round(time.monotonic() - t0, 1))


def _fmt_rate(checks: dict) -> str:
    c = checks.get("counts") or {}
    given = sum(c.get(k, 0) for k in ("exact", "approx", "missing"))
    if not given:
        return "quotes: none given"
    ok = c.get("exact", 0) + c.get("approx", 0)
    return (f"quotes {ok}/{given} verified ({c.get('exact', 0)} exact, {c.get('approx', 0)} "
            f"approx, {c.get('missing', 0)} missing, {c.get('empty', 0)} empty)")


def describe(res: dict) -> str:
    """One progress line for a :func:`digest_paper` result (no secrets)."""
    m = res.get("meta") or {}
    secs = m.get("total_seconds") if not res.get("cached") else None
    secs = m.get("seconds") if secs is None else secs
    head = "cached " if res.get("cached") else ""
    extra = " repaired" if m.get("repaired") else ""
    why = (m.get("coverage") or {}).get("fallback_reason")
    why = f"; {why}" if why and res.get("level") == "abstract" else ""
    return (f"{head}{res.get('level')} ({m.get('source_chars') or 0:,} chars{why}) "
            f"{float(secs or 0):.1f}s, {_fmt_rate(res.get('checks') or {})}{extra}")


def digest_ids(ids: Iterable[str], *, fetch_pdf: bool = True, force: bool = False,
               log: Optional[LogFn] = None) -> dict:
    """Digest explicit corpus ids one after another (``pm digest``), one line of
    progress per paper. Returns stats ``{selected, done, cached, fulltext,
    abstract, failed, seconds}``. Stops early (raises :class:`OllamaError`) after
    :data:`MAX_CONSECUTIVE_FAILURES` glm failures in a row."""
    say = log or (lambda msg: print(msg, flush=True))
    pids = list(dict.fromkeys(i.strip() for i in ids if i and i.strip()))
    stats = {"selected": len(pids), "done": 0, "cached": 0, "fulltext": 0, "abstract": 0,
             "failed": 0}
    conn = db.connect()
    run_id = db.start_run(conn, "digest", {"ids": pids, "fetch_pdf": fetch_pdf, "force": force})
    conn.commit()
    t_start = time.monotonic()
    try:
        say(f"digest: {len(pids)} paper(s) (model {CFG.models.summarize}, "
            f"think={prompts_v2.model_think()})")
        fails_in_row = 0
        for n, pid in enumerate(pids, 1):
            tag = f"  [{n}/{len(pids)}] {pid}"
            try:
                # one line per paper: download details stay out (the reason for an
                # abstract-level fallback is on the line itself)
                res = digest_paper(conn, pid, fetch_pdf=fetch_pdf, force=force)
            except LookupError as e:
                stats["failed"] += 1
                say(f"{tag}: skipped ({e})")
                continue
            except dg.DigestError as e:          # nothing to digest / unusable after repair
                conn.rollback()
                stats["failed"] += 1
                say(f"{tag}: FAILED ({str(e)[:200]})")
                continue
            except OllamaError as e:
                conn.rollback()
                stats["failed"] += 1
                fails_in_row += 1
                say(f"{tag}: FAILED ({type(e).__name__}: {str(e)[:160]})")
                if fails_in_row >= MAX_CONSECUTIVE_FAILURES or "API key" in str(e):
                    raise OllamaError(f"{fails_in_row} digest(s) failed in a row; stopping: "
                                      f"{str(e)[:200]}") from e
                continue
            fails_in_row = 0
            stats["cached" if res["cached"] else "done"] += 1
            if res.get("level") in ("fulltext", "abstract"):
                stats[res["level"]] += 1
            say(f"{tag}: {describe(res)}")
        stats["seconds"] = round(time.monotonic() - t_start, 1)
        say(f"digest: {stats['done']} made, {stats['cached']} already stored, "
            f"{stats['failed']} failed ({stats['seconds']}s)")
        return stats
    finally:
        stats.setdefault("seconds", round(time.monotonic() - t_start, 1))
        db.finish_run(conn, run_id, stats)
        conn.commit()
        conn.close()


# ----------------------------------------------------------------- text for re-scoring
_LABELS = (("task", "Task"), ("contribution", "Contribution"), ("datasets", "Datasets"),
           ("methodology", "Methodology"), ("baselines", "Baselines"), ("metrics", "Metrics"),
           ("results", "Results"), ("limitations", "Limitations"))


def _s(v: Any) -> str:
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return " ".join(v.split())
    if isinstance(v, dict):
        return "; ".join(t for t in (_s(x) for k, x in v.items() if k != "evidence") if t)
    if isinstance(v, (list, tuple)):
        return "; ".join(t for t in (_s(x) for x in v) if t)
    return " ".join(str(v).split())


def _join(*parts: str, sep: str = "; ") -> str:
    """Join non-empty parts; after a full sentence a space replaces ``sep``."""
    out = ""
    for p in parts:
        if not p:
            continue
        if out:
            out += " " if sep == "; " and out[-1] in ".!?" else sep
        out += p
    return out


def _paren(name: str, *extra: str) -> str:
    x = ", ".join(e for e in extra if e)
    return f"{name} ({x})" if name and x else name or x


def _items_of(a: dict, key: str = "items") -> list:
    v = a.get(key)
    return v if isinstance(v, list) else []


def _aspect_line(key: str, a: Any) -> str:
    """One plain-text line for an aspect (evidence quotes left out)."""
    if not isinstance(a, dict):
        return _s(a)
    if key == "task":
        return _join(_s(a.get("summary")),
                     *(f"{k}: {_s(a.get(k))}" for k in ("input", "output", "setting", "domain")
                       if _s(a.get(k))))
    if key == "contribution":
        items = [_s(i.get("statement")) if isinstance(i, dict) else _s(i)
                 for i in _items_of(a)]
        return _join(_s(a.get("novelty")), *items)
    if key == "datasets":
        return _join(*(_paren(_s(i.get("name")), _s(i.get("role")), _s(i.get("usage")),
                              _s(i.get("size")), _s(i.get("domain")))
                       if isinstance(i, dict) else _s(i) for i in _items_of(a)))
    if key == "methodology":
        models = [_paren(_s(i.get("name")), _s(i.get("role"))) if isinstance(i, dict) else _s(i)
                  for i in _items_of(a, "models")]
        return _join(_s(a.get("overview")), _s(a.get("steps")),
                     ("models: " + ", ".join(m for m in models if m)) if any(models) else "")
    if key == "baselines":
        return _join(*(_paren(_s(i.get("name")), _s(i.get("kind")))
                       if isinstance(i, dict) else _s(i) for i in _items_of(a)))
    if key == "metrics":
        return _join(*(_join(_s(i.get("name")), _s(i.get("definition")), sep=": ")
                       if isinstance(i, dict) else _s(i) for i in _items_of(a)),
                     _s(a.get("protocol")))
    if key == "results":
        rows = []
        for i in _items_of(a):
            if not isinstance(i, dict):
                rows.append(_s(i))
                continue
            vs = _join(_s(i.get("best_baseline")), _s(i.get("baseline_value")), sep=" ")
            row = _join(_s(i.get("setting")), _s(i.get("metric")), _s(i.get("value")), sep=" ")
            out = _s(i.get("outcome"))
            rows.append(row + (f" vs {vs}" if vs else "") + (f" [{out}]" if out and out != "na"
                                                            else ""))
        return _join(_s(a.get("summary")), *rows)
    if key == "limitations":
        return _join(_s(a.get("author_stated")),
                     ("evident: " + _s(a.get("evident"))) if _s(a.get("evident")) else "")
    return _s(a)


def _clip_line(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    if n <= 1:
        return s[:max(0, n)]
    cut = s[: n - 1]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > n * 0.6 else cut).rstrip(" ;,") + "…"


def _fit(lines: list[str], max_chars: int) -> list[str]:
    """Clip lines so that they fit ``max_chars`` together (newlines included):
    short lines keep their full text, the room they leave goes to the longer
    ones (water filling)."""
    room = max_chars - (len(lines) - 1)
    if sum(len(x) for x in lines) <= room:
        return lines
    budget = {i: 0 for i in range(len(lines))}
    todo = sorted(range(len(lines)), key=lambda i: len(lines[i]))
    left = max(0, room)
    while todo:
        share = left // len(todo)
        i = todo[0]
        if len(lines[i]) <= share:
            budget[i] = len(lines[i])
            left -= len(lines[i])
            todo.pop(0)
            continue
        for j in todo:
            budget[j] = share
        break
    return [_clip_line(x, budget[i]) for i, x in enumerate(lines)]


def _unwrap_digest(obj: Any) -> Any:
    """A :func:`digest_paper` result / hub payload → the digest data itself."""
    if isinstance(obj, dict) and not any(k in obj for k in dg.ASPECTS):
        for k in ("data", "digest"):
            if isinstance(obj.get(k), dict):
                return obj[k]
    return obj


def aspect_lines(data: Any) -> list[tuple[str, str]]:
    """``(label, plain text)`` for each non-empty aspect of a digest, in contract
    order, unshortened and without evidence quotes (``pm live export``)."""
    data = _unwrap_digest(data)
    if not isinstance(data, dict):
        return []
    out = []
    for key, label in _LABELS:
        body = _aspect_line(key, data.get(key))
        if body:
            out.append((label, body))
    return out


def digest_text_for_scoring(data: Any, *, max_chars: int = 2500) -> str:
    """Compact plain text of a digest (tldr, paper type, research areas and the
    8 aspects, without evidence quotes or references), at most ``max_chars``
    characters. Used by the live search to re-score a paper from its digest.

    Accepts the digest data, or a :func:`digest_paper` result (``data`` /
    ``digest`` key). Over-long aspects are shortened, short ones kept whole.
    """
    data = _unwrap_digest(data)
    if max_chars <= 0 or data is None:
        return ""
    if isinstance(data, str):
        return _clip_line(" ".join(data.split()), max_chars)
    if not isinstance(data, dict):
        raise TypeError(f"digest must be a dict, not {type(data).__name__}")
    lines = []
    areas = [_s(x) for x in data.get("research_areas") or [] if _s(x)]
    head = _join(_s(data.get("tldr")),
                 ("type: " + _s(data.get("paper_type"))) if _s(data.get("paper_type")) else "",
                 ("areas: " + ", ".join(areas)) if areas else "")
    if head:
        lines.append(f"Summary: {head}")
    for key, label in _LABELS:
        body = _aspect_line(key, data.get(key))
        if body:
            lines.append(f"{label}: {body}")
    out = "\n".join(x for x in _fit(lines, max_chars) if x)
    return out if len(out) <= max_chars else _clip_line(out, max_chars)
