"""C1: pipeline/judge_io.py (candidate export / curated import) and the judge/status commands."""

from __future__ import annotations

import json

import pytest

from papermine import cli
from papermine.config import CFG
from papermine.pipeline import judge_io
from papermine.store import db

TOPIC = "claim-verification"


def _rec(pid, title, venue_key="acl-2026", venue_name="ACL 2026", **kw):
    r = {"id": pid, "venue_key": venue_key, "venue_name": venue_name, "year": 2026, "track": "long",
         "tier": "main", "title": title, "abstract": f"Abstract of {title}."}
    r.update(kw)
    return r


@pytest.fixture
def kb(pm_db):
    for pid, title in (("acl:a", "A"), ("acl:b", "B"), ("acl:c", "C"), ("acl:d", "D"), ("acl:e", "E")):
        db.upsert_corpus(pm_db, _rec(pid, title))
    db.set_topic_hit(pm_db, TOPIC, "acl:a", variant_hits=["V0_core_scv"], name_hits=["SciFact"], provisional=3)
    db.set_topic_hit(pm_db, TOPIC, "acl:b", variant_hits=["V7_sci_hallucination_factuality"],
                     name_hits=[], provisional=2)
    db.set_topic_hit(pm_db, TOPIC, "acl:c", variant_hits=["V13_open_domain_transfer"], name_hits=[],
                     provisional=1)
    db.set_topic_hit(pm_db, TOPIC, "acl:ghost", variant_hits=["V0_core_scv"], name_hits=[], provisional=3)
    # glm judgments: b negative, d positive although not an FTS hit
    db.upsert_judgment(pm_db, TOPIC, "acl:b", judge=CFG.models.screen, score=0, rationale="off-topic")
    db.upsert_judgment(pm_db, TOPIC, "acl:d", judge=CFG.models.screen, score=2,
                       variants=["V6_citation_attribution"], rationale="citation checking")
    db.upsert_judgment(pm_db, TOPIC, "acl:a", judge="claude-opus-5-5", score=3)
    pm_db.commit()
    return pm_db


def _read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# --------------------------------------------------------------------------- export
def test_export_candidates(kb, tmp_path):
    out = tmp_path / "x" / "cand.jsonl"
    n = judge_io.export_candidates(TOPIC, out)
    rows = _read(out)
    assert n == len(rows) == 4                                   # a, b, c + glm-positive d (ghost skipped)
    assert [r["id"] for r in rows] == ["acl:a", "acl:b", "acl:c", "acl:d"]
    a, b, c, d = rows
    assert list(a)[:12] == ["id", "title", "venue", "venue_key", "year", "track", "tier", "abstract",
                            "variant_hits", "name_hits", "provisional", "llm"]
    assert a["venue"] == "ACL 2026" and a["name_hits"] == ["SciFact"] and a["llm"] is None
    assert a["judged"] == {"judge": "claude-opus-5-5", "pass": "abstract", "score": 3}
    assert b["llm"] == {"score": 0, "variants": [], "rationale": "off-topic"} and b["judged"] is None
    assert d["provisional"] == 0 and d["variant_hits"] == [] and d["llm"]["score"] == 2
    # deterministic: same bytes on re-export
    before = out.read_bytes()
    judge_io.export_candidates(TOPIC, out)
    assert out.read_bytes() == before


def test_export_filters(kb, tmp_path):
    out = tmp_path / "c.jsonl"
    assert judge_io.export_candidates(TOPIC, out, min_provisional=2) == 3        # a, b, d
    assert judge_io.export_candidates(TOPIC, out, min_provisional=2, include_llm_positive=False) == 2
    assert [r["id"] for r in _read(out)] == ["acl:a", "acl:b"]


def test_export_default_path(kb):
    n = judge_io.export_candidates(TOPIC)
    p = CFG.export_dir / TOPIC / "candidates.jsonl"
    assert p.exists() and n == 4 and judge_io.default_export_path(TOPIC) == p


# --------------------------------------------------------------------------- import
def _write(tmp_path, rows):
    p = tmp_path / "judgments.jsonl"
    p.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n",
                 encoding="utf-8")
    return p


def test_import_judgments(kb, tmp_path, capsys):
    p = _write(tmp_path, [
        "# curated by Claude",
        {"id": "acl:b", "score": 2, "variants": ["V7", "V6_citation_attribution"], "D": 2, "M": 2, "F": 1,
         "datasets": ["SciHal25"], "methods": [], "frameworks": [], "evidence_modality": "abstract",
         "domain": "cs", "rationale": "Scientific hallucination detection."},
        {"id": "acl:c", "score": 1, "variants": ["V13_open_domain_transfer", "V99"], "judge": "human",
         "pass": "fulltext", "judged_at": "2026-12-01T10:00:00+00:00", "rationale": "transfer"},
        "",
        "{not json",
        {"id": "acl:d", "score": 4},
        {"id": "acl:e", "score": "x"},
        {"score": 2},
        {"id": "acl:missing", "score": 3},
        {"id": "acl:e", "score": 0, "pass": "skim"},
        {"id": "acl:e", "score": 0, "datasets": "SciFact"},
    ])
    st = judge_io.import_file(TOPIC, p)
    err = capsys.readouterr().err
    assert st == {"lines": 9, "imported": 3, "skipped": 6, "warnings": 1}
    assert "not in corpus" in err and "V99" in err and ":5:" in err
    b = db.final_judgment(kb, TOPIC, "acl:b")
    assert b["judge"] == "claude-opus-5-5" and b["pass"] == "abstract" and b["score"] == 2
    assert b["variants"] == ["V7_sci_hallucination_factuality", "V6_citation_attribution"]
    assert (b["d"], b["m"], b["f"]) == (2, 2, 1) and b["datasets"] == ["SciHal25"]
    c = db.final_judgment(kb, TOPIC, "acl:c")
    assert (c["judge"], c["pass"], c["judged_at"]) == ("human", "fulltext", "2026-12-01 10:00:00")
    assert c["variants"] == ["V13_open_domain_transfer"]
    assert db.final_judgment(kb, TOPIC, "acl:e")["datasets"] == ["SciFact"]
    # idempotent re-import, return value = imported rows
    assert judge_io.import_judgments(TOPIC, p) == 3
    assert len(db.get_judgments(kb, TOPIC, "acl:b")) == 2            # glm + claude, no duplicates


def test_curated_import_overrides_glm(kb, tmp_path):
    p = _write(tmp_path, [{"id": "acl:d", "score": 0, "rationale": "not about SCV"}])
    assert judge_io.import_judgments(TOPIC, p, default_judge="claude-opus-5-5") == 1
    fj = db.final_judgment(kb, TOPIC, "acl:d")
    assert fj["judge"] == "claude-opus-5-5" and fj["score"] == 0


def test_import_unknown_topic(tmp_path):
    p = _write(tmp_path, [{"id": "x", "score": 1}])
    with pytest.raises(KeyError):
        judge_io.import_judgments("nope", p)


# --------------------------------------------------------------------------- CLI
def test_cli_judge_and_status(kb, tmp_path, capsys):
    out = tmp_path / "cands.jsonl"
    assert cli.main(["judge", "export", TOPIC, "--out", str(out)]) == 0
    assert "Wrote 4 candidate(s)" in capsys.readouterr().out
    p = _write(tmp_path, [{"id": "acl:b", "score": 2}, {"id": "acl:zzz", "score": 1}])
    assert cli.main(["judge", "import", TOPIC, str(p)]) == 0
    assert "Imported 1 judgment(s)" in capsys.readouterr().out
    assert cli.main(["judge", "import", TOPIC, str(tmp_path / "missing.jsonl")]) == 2
    capsys.readouterr()
    assert cli.main(["status", TOPIC]) == 0
    out = capsys.readouterr().out
    for stage in ("corpus", "fts hits", "glm-screened", "judged", "score>=2", "pdf", "summarized", "refs"):
        assert stage in out
    line = next(ln for ln in out.splitlines() if ln.strip().startswith("score>=2"))
    assert line.split()[1] == "3"                    # a (claude 3), b (claude 2), d (glm 2)
    assert cli.main(["status", "nope"]) == 2
    assert cli.main(["judge", "export", "nope"]) == 2


def test_cli_screen_usage_errors(pm_db, capsys):
    assert cli.main(["screen", "nope"]) == 2
    assert cli.main(["screen", TOPIC, "--id", "acl:a"]) == 2
    assert "--llm" in capsys.readouterr().err
    assert cli.main(["screen", TOPIC, "--venue", "naacl-2026", "--no-abstracts"]) == 2


def test_cli_screen_runs(kb, capsys):
    assert cli.main(["screen", TOPIC, "--no-abstracts"]) == 0
    out = capsys.readouterr().out
    assert "candidate(s)" in out and "pm judge export" in out
