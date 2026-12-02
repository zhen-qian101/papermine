"""Candidate export / curated-judgment import (SPEC §4).

The final relevance decision is made outside the pipeline (by Claude, per the
user's request): ``pm judge export`` writes the screening candidates as JSONL,
the curator writes one judgment per line, and ``pm judge import`` stores them
(``judge`` defaults to ``claude-opus-5-5``). Curated judgments take precedence
over the glm pre-screen in ``db.final_judgment``.

Export row::

    {"id", "title", "venue", "venue_key", "year", "track", "tier", "abstract",
     "variant_hits", "name_hits", "provisional",
     "llm": {"score", "variants", "rationale"} | null,
     "judged": {"judge", "pass", "score"} | null}

Import row (one JSON object per line; blank lines and ``#`` comments ignored)::

    {"id", "score", "variants", "d", "m", "f", "datasets", "methods",
     "frameworks", "evidence_modality", "domain", "rationale",
     "judge"?, "pass"?, "judged_at"?}
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Optional, Union

from .. import topics
from ..config import CFG
from ..store import db

DEFAULT_JUDGE = "claude-opus-5-5"
DEFAULT_PASS = "abstract"
PASSES = ("abstract", "fulltext")

Log = Optional[Callable[[str], None]]


def _stderr(msg: str) -> None:
    print(f"papermine: {msg}", file=sys.stderr)


def _key(topic: Union[str, ModuleType]) -> str:
    return topics.resolve(topic).KEY


def default_export_path(topic: Union[str, ModuleType]) -> Path:
    """``CFG.export_dir/<topic>/candidates.jsonl``."""
    return Path(CFG.export_dir) / _key(topic) / "candidates.jsonl"


# =========================================================================== export
def _auto_judgments(conn, key: str) -> dict[str, dict]:
    """Best automatic (glm) judgment per paper: 'abstract' pass, latest first."""
    best: dict[str, dict] = {}
    for j in db.get_judgments(conn, key):
        if not db.is_auto_judge(j["judge"]):
            continue
        rank = (j["pass"] == "abstract", j["judge"] == CFG.models.screen, j.get("judged_at") or "")
        cur = best.get(j["paper_id"])
        if cur is None or rank > cur[0]:
            best[j["paper_id"]] = (rank, j)
    return {pid: v[1] for pid, v in best.items()}


def _curated(conn, key: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for pid, j in db.final_scores(conn, key).items():
        if not db.is_auto_judge(j["judge"]):
            out[pid] = {"judge": j["judge"], "pass": j["pass"], "score": j["score"]}
    return out


def _atomic_write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".jsonl", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            for line in lines:
                fh.write(line + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def export_candidates(topic: Union[str, ModuleType], out_path: Union[str, Path, None] = None, *,
                      min_provisional: int = 1, include_llm_positive: bool = True) -> int:
    """Write candidates as JSONL; returns the number of rows.

    Includes every paper with provisional ≥ ``min_provisional`` and (when
    ``include_llm_positive``) every paper the glm pre-screen scored ≥ 1.
    Ordering is deterministic: provisional desc, then glm score desc, then id.
    ``out_path`` defaults to :func:`default_export_path`.
    """
    key = _key(topic)
    path = Path(out_path) if out_path else default_export_path(key)
    with db.session() as conn:
        hits = {h["paper_id"]: h for h in db.get_topic_hits(conn, key)}
        auto = _auto_judgments(conn, key)
        curated = _curated(conn, key)
        ids = {pid for pid, h in hits.items() if h["provisional"] >= min_provisional}
        if include_llm_positive:
            ids |= {pid for pid, j in auto.items() if j["score"] >= 1}
        rows = []
        for pid in ids:
            rec = db.get_corpus(conn, pid)
            if rec is None:
                continue
            h = hits.get(pid) or {}
            j = auto.get(pid)
            rows.append({
                "id": pid,
                "title": rec["title"],
                "venue": rec["venue_name"],
                "venue_key": rec["venue_key"],
                "year": rec.get("year"),
                "track": rec.get("track"),
                "tier": rec.get("tier"),
                "abstract": rec.get("abstract"),
                "variant_hits": list(h.get("variant_hits") or []),
                "name_hits": list(h.get("name_hits") or []),
                "provisional": int(h.get("provisional") or 0),
                "llm": ({"score": j["score"], "variants": j["variants"], "rationale": j["rationale"]}
                        if j else None),
                "judged": curated.get(pid),
            })
    rows.sort(key=lambda r: (-r["provisional"], -(r["llm"]["score"] if r["llm"] else -1), r["id"]))
    _atomic_write_lines(path, [json.dumps(r, ensure_ascii=False) for r in rows])
    return len(rows)


# =========================================================================== import
class _Bad(ValueError):
    pass


def _int03(v: Any, field: str, *, required: bool = False) -> Optional[int]:
    if v is None or v == "":
        if required:
            raise _Bad(f"missing {field!r}")
        return None
    if isinstance(v, bool):
        raise _Bad(f"{field!r} must be an integer 0-3, got {v!r}")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v.strip())
    if not isinstance(v, int) or not 0 <= v <= 3:
        raise _Bad(f"{field!r} must be an integer 0-3, got {v!r}")
    return v


def _str_list(v: Any, field: str) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, (list, tuple)) or not all(isinstance(x, str) for x in v):
        raise _Bad(f"{field!r} must be a list of strings")
    return list(dict.fromkeys(x.strip() for x in v if x.strip()))


def _opt_str(v: Any, field: str) -> Optional[str]:
    if v is None:
        return None
    if not isinstance(v, str):
        raise _Bad(f"{field!r} must be a string")
    return v.strip() or None


def parse_row(mod: ModuleType, row: Any, *, default_judge: str = DEFAULT_JUDGE) -> tuple[dict, list[str]]:
    """Validate one import row → (kwargs for ``db.upsert_judgment`` + ``id``,
    warnings). Raises ValueError for a malformed row."""
    if not isinstance(row, dict):
        raise _Bad("row is not a JSON object")
    pid = row.get("id")
    if not isinstance(pid, str) or not pid.strip():
        raise _Bad("missing 'id'")
    warnings: list[str] = []
    raw_variants = row.get("variants")
    if raw_variants is not None and not isinstance(raw_variants, (list, tuple, str)):
        raise _Bad("'variants' must be a list")
    variants = topics.normalize_variants(mod, raw_variants)
    raw_list = [raw_variants] if isinstance(raw_variants, str) else list(raw_variants or [])
    unknown = [v for v in raw_list if topics.variant_key(mod, v) is None]
    if unknown:
        warnings.append(f"{pid}: unknown variant(s) dropped: {unknown}")
    pass_ = row.get("pass") or DEFAULT_PASS
    if pass_ not in PASSES:
        raise _Bad(f"'pass' must be one of {PASSES}, got {pass_!r}")
    judge = row.get("judge") or default_judge
    if not isinstance(judge, str) or not judge.strip():
        raise _Bad("'judge' must be a non-empty string")
    rationale = row.get("rationale") or ""
    if not isinstance(rationale, str):
        raise _Bad("'rationale' must be a string")
    judged_at = row.get("judged_at")
    if judged_at is not None and not isinstance(judged_at, str):
        raise _Bad("'judged_at' must be an ISO timestamp string")
    return {
        "id": pid.strip(),
        "judge": judge.strip(),
        "pass_": pass_,
        "score": _int03(row.get("score"), "score", required=True),
        "variants": variants,
        "d": _int03(row.get("d", row.get("D")), "d"),
        "m": _int03(row.get("m", row.get("M")), "m"),
        "f": _int03(row.get("f", row.get("F")), "f"),
        "datasets": _str_list(row.get("datasets"), "datasets"),
        "methods": _str_list(row.get("methods"), "methods"),
        "frameworks": _str_list(row.get("frameworks"), "frameworks"),
        "evidence_modality": _opt_str(row.get("evidence_modality"), "evidence_modality"),
        "domain": _opt_str(row.get("domain"), "domain"),
        "rationale": " ".join(rationale.split()),
        "judged_at": judged_at or None,
    }, warnings


def import_file(topic: Union[str, ModuleType], path: Union[str, Path], *,
                default_judge: str = DEFAULT_JUDGE, log: Log = None) -> dict:
    """Import curated judgments; returns ``{imported, skipped, warnings, lines}``.
    Malformed rows and ids missing from the corpus are skipped with a warning.
    One transaction (all valid rows or none on an unexpected error)."""
    mod = topics.resolve(topic)
    warn = log or _stderr
    st = {"lines": 0, "imported": 0, "skipped": 0, "warnings": 0}
    text = Path(path).read_text(encoding="utf-8")
    with db.session() as conn:
        run_id = db.start_run(conn, "judge-import", {"topic": mod.KEY, "path": str(path),
                                                     "default_judge": default_judge})
        for n, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            st["lines"] += 1
            try:
                row, warnings = parse_row(mod, json.loads(line), default_judge=default_judge)
            except (ValueError, TypeError) as e:     # json.JSONDecodeError is a ValueError
                st["skipped"] += 1
                warn(f"{path}:{n}: skipped malformed row ({e})")
                continue
            if conn.execute("SELECT 1 FROM corpus WHERE id = ?", (row["id"],)).fetchone() is None:
                st["skipped"] += 1
                warn(f"{path}:{n}: skipped {row['id']!r} (not in corpus)")
                continue
            for w in warnings:
                st["warnings"] += 1
                warn(f"{path}:{n}: {w}")
            pid = row.pop("id")
            try:
                db.upsert_judgment(conn, mod.KEY, pid, **row)
            except ValueError as e:
                st["skipped"] += 1
                warn(f"{path}:{n}: skipped {pid!r} ({e})")
                continue
            st["imported"] += 1
        db.finish_run(conn, run_id, st)
    return st


def import_judgments(topic: Union[str, ModuleType], path: Union[str, Path], *,
                     default_judge: str = DEFAULT_JUDGE) -> int:
    """Import curated judgments from JSONL; returns the number imported
    (see :func:`import_file` for details and warnings)."""
    return import_file(topic, path, default_judge=default_judge)["imported"]
