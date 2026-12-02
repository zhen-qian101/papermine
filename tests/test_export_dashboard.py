"""pipeline/export_dashboard.py + pipeline/contract.py: a synthetic DB built with
the db helpers is exported and every file is validated field by field against
the SPEC §5 contract; plus the specific export rules (selection, ordering,
judgment precedence, dataset normalisation, core works, in-KB edges, no local
paths, determinism) and ``pm dashboard [--check]``."""

from __future__ import annotations

import json
import sys
import types

import pytest

from papermine import cli
from papermine.pipeline import contract, export_dashboard
from papermine.store import db

TOPIC = "claim-verification"
CLAUDE, GLM = "claude-opus-5-5", "glm-5.3-flash"


@pytest.fixture
def topic_mod(monkeypatch):
    mod = types.SimpleNamespace(
        KEY=TOPIC, LABEL="Scientific claim verification",
        DESCRIPTION="Verifying claims against scientific evidence.",
        RUBRIC="Score 0-3 ...",
        VARIANT_META=[
            {"key": "V0_core_scv", "label": "Core SCV", "ring": 1, "definition": "d0",
             "inclusion": "i0"},
            {"key": "V4_multimodal_table_chart", "label": "Tables & charts", "ring": "2",
             "definition": "d4", "inclusion": "i4"},
            {"key": "V13_open_domain_transfer", "label": "Open domain", "ring": 3,
             "definition": "d13", "inclusion": "i13"},
        ],
        DATASETS=["FEVER", "SciFact", "SciFact-Open", "HealthVer", "QuanTemp", "QuanTemp++"],
        METHODS=["MultiVerS", "VeriSci"],
        CORE_DATASETS={"SciFact", "SciFact-Open", "HealthVer"},
        CORE_METHODS={"MultiVerS"},
    )
    pkg = types.ModuleType("papermine.topics")
    pkg.get_topic = lambda key: mod if key == TOPIC else (_ for _ in ()).throw(KeyError(key))
    monkeypatch.setitem(sys.modules, "papermine.topics", pkg)
    return mod


def summary(*, datasets=(), key_refs=(), frameworks=(), family="retrieval_augmented"):
    return {"tldr": "One line.", "problem": "P.", "contribution": "C.", "methodology": "M.",
            "method_family": family, "pipeline_stages": ["evidence_retrieval"],
            "frameworks": list(frameworks), "datasets": list(datasets), "results": "R.",
            "limitations": "L.", "key_references": list(key_refs)}


def ds(name, role, domain=None, modality=None):
    return {"name": name, "role": role, "domain": domain, "modality": modality, "notes": None}


def paper(conn, pid, venue_key, venue_name, title, *, year=2026, pub="2026-07", tier="main",
          **kw):
    db.upsert_corpus(conn, {"id": pid, "venue_key": venue_key, "venue_name": venue_name,
                            "year": year, "title": title, "pub_date": pub, "tier": tier,
                            "authors": ["A. Author", "B. Author"], "abstract": f"Abstract {pid}.",
                            **kw})


@pytest.fixture
def kbdb(pm_env, pm_db, topic_mod):
    c = pm_db
    pdf_local = str(pm_env.cfg.pdf_dir / "acl_1.pdf")
    paper(c, "acl:1", "acl-2026", "ACL 2026", "SciVerify: claims over tables", pub="2026-07",
          doi="10.18653/v1/2026.acl-long.1", landing_url="https://aclanthology.org/2026.acl-long.1/",
          pdf_url="https://aclanthology.org/2026.acl-long.1.pdf", pdf_path=pdf_local,
          arxiv_id="2601.00001", ext={"crc32": "deadbeef"}, track="Long Papers")
    paper(c, "acl:2", "acl-2026", "ACL 2026", "Open-domain evidence", pub="2026-07",
          tier="findings")
    paper(c, "acl:5", "acl-2026", "ACL 2026", "Health claims", pub="2026-05", tier="weird-tier")
    paper(c, "pmlr:x", "icml-2026", "ICML 2026", "Numeric claims at scale", pub="2026-07",
          pdf_url="file:///etc/passwd", openreview_id="abcXYZ")
    paper(c, "nips:y", "neurips-2025", "NeurIPS 2025", "Generic fact checking", year=2025,
          pub="2025-12")
    paper(c, "or:z", "iclr-2026", "ICLR 2026", "Unrelated: fever in mice", pub="2026-04")
    paper(c, "acl:3", "acl-2026", "ACL 2026", "Maybe relevant", pub="2026-07")
    paper(c, "acl:4", "acl-2026", "ACL 2026", "Zero-hit paper", pub="2026-07")
    paper(c, "cust:1", "custom-2026", "Custom Workshop 2026", "Custom venue paper", year=None,
          pub=None)
    # screening (FTS) hits
    for pid, prov, vh, nh in (("acl:1", 3, ["V0_core_scv"], ["SciFact"]),
                              ("acl:2", 2, ["V13_open_domain_transfer"], []),
                              ("acl:3", 2, ["V4_multimodal_table_chart"], []),
                              ("acl:4", 0, [], []),
                              ("or:z", 1, ["V13_open_domain_transfer"], ["FEVER"])):
        db.set_topic_hit(c, TOPIC, pid, variant_hits=vh, name_hits=nh, provisional=prov)
    # judgments: glm pre-screen + curated (Claude) finals
    J = db.upsert_judgment
    J(c, TOPIC, "acl:1", judge=GLM, score=2, variants=["V0_core_scv"],
      judged_at="2026-11-01T10:00:00Z", rationale="glm says 2")
    J(c, TOPIC, "acl:1", judge=CLAUDE, score=3, variants=["V0_core_scv", "V4_multimodal_table_chart"],
      d=3, m=3, f=2, datasets=["SciFact", "scifact open"], methods=["multivers"],
      frameworks=["GPT-4o"], evidence_modality="table", domain="biomed",
      rationale="Core SCV over tables.", judged_at="2026-11-20T09:00:00Z")
    J(c, TOPIC, "acl:2", judge=CLAUDE, score=2, variants=["V13_open_domain_transfer"],
      datasets=["SciFact", "HealthVer"], methods=["VeriSci"], judged_at="2026-11-20T09:01:00Z")
    J(c, TOPIC, "acl:5", judge=CLAUDE, score=2, variants=["V0_core_scv", "V99_bogus"],
      judged_at="2026-11-20T09:02:00Z")
    J(c, TOPIC, "pmlr:x", judge=GLM, score=2, variants=["V0_core_scv"],
      judged_at="2026-11-02T00:00:00Z", rationale="numeric")
    J(c, TOPIC, "nips:y", judge=CLAUDE, score=1, variants=["V13_open_domain_transfer"],
      judged_at="2026-11-20T09:03:00Z")
    J(c, TOPIC, "or:z", judge=CLAUDE, score=0, rationale="fever the symptom",
      judged_at="2026-11-20T09:04:00Z")
    J(c, TOPIC, "cust:1", judge=CLAUDE, score=1, judged_at="2026-11-20T09:05:00Z")
    # summaries
    db.set_summary_v2(c, "acl:1", model=GLM, level="fulltext", source_chars=90_000, data=summary(
        datasets=[ds("SciFact", "existing", "biomedical", "text"),
                  ds("SciFact Open", "curated", "biomedical", "text"),
                  ds("TabClaims", "new", "scientific", "table")],
        frameworks=["GPT-4o", "MultiVerS"],
        key_refs=[{"title": "MultiVerS: weak supervision", "year": 2022, "why": "baseline",
                   "intent": "compares_against", "stance": "contrasts"},
                  {"title": "Open-domain evidence", "year": 2026, "why": "sibling",
                   "intent": "background", "stance": "neutral"},
                  {"title": "Unmatched", "year": None, "why": "", "intent": "background",
                   "stance": "neutral"}]))
    db.set_summary_v2(c, "acl:2", model=GLM, level="abstract", source_chars=900, data=summary(
        datasets=[ds("SciFact-Open", "existing")], family="unknown family!"))
    # identities + references
    for pid, wid in (("acl:1", "WA1"), ("acl:2", "WA2"), ("acl:5", "WA5"), ("pmlr:x", "WPX"),
                     ("nips:y", "WNY")):
        db.set_paper_work(c, pid, openalex_id=wid, ref_count=40, resolved_via="doi")
        db.upsert_work(c, {"key": wid, "title": db.get_corpus(c, pid)["title"], "paper_id": pid})
    for key, title, year in (("W1", "FEVER", 2018), ("W2", "SciFact", 2020),
                             ("W3", "MultiVerS: weak supervision", 2022), ("W4", "Rare", 2021)):
        db.upsert_work(c, {"key": key, "title": title, "year": year, "cited_by": 1000,
                           "doi": f"10.1/{key.lower()}"})
    refs = {"acl:1": ["W1", "W2", "W3", "WA2", "W4"], "acl:2": ["W1", "W2", "W3", "WA1"],
            "acl:5": ["W1", "WA1"], "pmlr:x": ["W1", "W2", "WA1"], "nips:y": ["W1", "W4", "WA1"],
            "or:z": ["W1", "W4"]}
    for src, dsts in refs.items():
        for d in dsts:
            db.add_ref(c, src, d, source="openalex")
    db.add_ref(c, "acl:1", "W3", source="llm", is_key=True, intent="compares_against",
               stance="contrasts", note="key_ref:multivers weak supervision")
    db.add_ref(c, "acl:1", "WA2", source="llm", is_key=True, intent="background",
               stance="neutral", note="key_ref:open domain evidence")
    c.commit()
    return c


def export(tmp_path, name="out"):
    out = tmp_path / name
    res = export_dashboard.export(TOPIC, out)
    files = {n: json.loads((out / n).read_text(encoding="utf-8")) for n in contract.FILES}
    return out, res, files


def test_export_is_contract_valid(kbdb, tmp_path):
    out, res, files = export(tmp_path)
    assert res["errors"] == []
    assert contract.validate_dashboard_dir(out) == []
    assert sorted(p.name for p in out.iterdir()) == sorted(contract.FILES)
    for n in contract.FILES:                                    # compact UTF-8 JSON
        text = (out / n).read_text(encoding="utf-8")
        compact = json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
        assert text == compact + "\n"


def test_papers_selection_order_and_judgments(kbdb, tmp_path):
    _, _, f = export(tmp_path)
    papers = f["papers.json"]
    # score desc, pub_date desc, id; score 0 excluded
    assert [p["id"] for p in papers] == ["acl:1", "acl:2", "pmlr:x", "acl:5", "nips:y", "cust:1"]
    p1 = papers[0]
    assert p1["judgment"]["judge"] == CLAUDE and p1["judgment"]["score"] == 3
    assert p1["judgment"]["judged_at"] == "2026-11-20T09:00:00Z"
    assert p1["judgment"]["d"] == 3 and p1["judgment"]["evidence_modality"] == "table"
    assert p1["llm_judgment"]["judge"] == GLM and p1["llm_judgment"]["score"] == 2
    assert p1["added_at"] == "2026-11-01"                      # first judged (glm)
    assert p1["screen"] == {"provisional": 3, "variant_hits": ["V0_core_scv"],
                            "name_hits": ["SciFact"]}
    assert p1["url"] == "https://aclanthology.org/2026.acl-long.1/"
    assert p1["doi"] == "10.18653/v1/2026.acl-long.1" and p1["arxiv"] == "2601.00001"
    assert p1["track"] == "Long Papers" and p1["ref_count"] == 40
    px = next(p for p in papers if p["id"] == "pmlr:x")
    assert px["judgment"]["judge"] == GLM and px["llm_judgment"]["judge"] == GLM
    assert px["pdf_url"] is None                                # non-http URL dropped
    assert px["url"] == "https://openreview.net/forum?id=abcXYZ"
    p5 = next(p for p in papers if p["id"] == "acl:5")
    assert p5["tier"] == "other" and p5["judgment"]["variants"] == ["V0_core_scv"]
    cust = next(p for p in papers if p["id"] == "cust:1")
    assert cust["year"] == 2026 and cust["pub_date"] is None and cust["summary"] is None


def test_no_local_paths_or_ext(kbdb, tmp_path, pm_env):
    out, _, files = export(tmp_path)
    blob = "".join((out / n).read_text(encoding="utf-8") for n in contract.FILES)
    assert str(pm_env.root) not in blob and "pdf_path" not in blob
    assert "deadbeef" not in blob and "file://" not in blob


def test_summary_and_key_reference_links(kbdb, tmp_path):
    _, _, f = export(tmp_path)
    p1 = f["papers.json"][0]
    s = p1["summary"]
    assert s["model"] == GLM and s["level"] == "fulltext"
    assert s["created_at"].endswith("Z") and "T" in s["created_at"]
    kr = {k["title"]: k for k in s["key_references"]}
    assert kr["MultiVerS: weak supervision"]["work_key"] == "W3"
    assert kr["MultiVerS: weak supervision"]["paper_id"] is None
    assert kr["Open-domain evidence"]["paper_id"] == "acl:2"      # a KB paper
    assert kr["Open-domain evidence"]["work_key"] is None          # WA2 is not a core work
    assert kr["Unmatched"]["work_key"] is None and kr["Unmatched"]["paper_id"] is None
    p2 = f["papers.json"][1]
    assert p2["summary"]["method_family"] == "other"               # coerced on export


def test_dataset_method_normalisation(kbdb, tmp_path):
    _, _, f = export(tmp_path)
    by = {p["id"]: p for p in f["papers.json"]}
    assert by["acl:1"]["datasets"] == [{"name": "SciFact", "role": "existing"},
                                       {"name": "SciFact-Open", "role": "curated"},
                                       {"name": "TabClaims", "role": "new"}]
    assert by["acl:1"]["methods"] == ["MultiVerS"]                 # 'multivers' + framework
    assert by["acl:1"]["frameworks"] == ["GPT-4o", "MultiVerS"]
    assert by["acl:2"]["datasets"] == [{"name": "SciFact-Open", "role": "existing"},
                                       {"name": "SciFact", "role": "unknown"},
                                       {"name": "HealthVer", "role": "unknown"}]
    dsets = {d["name"]: d for d in f["datasets.json"]}
    assert set(dsets) == {"SciFact", "SciFact-Open", "TabClaims", "HealthVer"}
    so = dsets["SciFact-Open"]                                      # != SciFact
    assert so["aliases"] == ["SciFact Open", "scifact open"]
    assert so["curated_in"] == ["acl:1"] and so["existing_in"] == ["acl:2"]
    assert so["core"] is True and so["domain"] == "biomedical" and so["modality"] == "text"
    assert dsets["SciFact"]["existing_in"] == ["acl:1"] and dsets["SciFact"]["unknown_in"] == ["acl:2"]
    assert dsets["TabClaims"]["new_in"] == ["acl:1"] and dsets["TabClaims"]["core"] is False
    assert dsets["TabClaims"]["first_year"] == 2026
    assert [d["name"] for d in f["datasets.json"]][:2] == ["SciFact", "SciFact-Open"]


def test_name_key_rules():
    k = export_dashboard.name_key
    assert k("SciFact Open") == k("SciFact-Open") == k("scifact_open") != k("SciFact")
    assert k("QuanTemp++") != k("QuanTemp")
    assert k("the SciFact dataset") == k("SciFact") == k("SCIFACT benchmark")
    assert k("Dataset") == "dataset"


def test_core_works_edges_and_citations(kbdb, tmp_path):
    _, _, f = export(tmp_path)
    works = f["works.json"]
    # score>=2 set: acl:1, acl:2, acl:5, pmlr:x. W1: 4, WA1 (=acl:1): 3, W2: 3,
    # W3: 2 + key flag -> core; W4 (2 citers but one is score 1/0) and WA2 (1) are not
    assert [(w["key"], w["kb_in_degree"]) for w in works] == [
        ("W1", 4), ("W2", 3), ("WA1", 3), ("W3", 2)]
    wa1 = next(w for w in works if w["key"] == "WA1")
    assert wa1["in_kb"] == "acl:1" and wa1["citing"] == ["acl:2", "acl:5", "pmlr:x"]
    assert wa1["title"] == "SciVerify: claims over tables"
    w3 = works[-1]
    assert w3["key_mentions"] == 1 and w3["citing"] == ["acl:1", "acl:2"]
    assert w3["url"] == "https://doi.org/10.1/w3" and w3["cited_by_global"] == 1000
    edges = f["edges.json"]
    pairs = [(e["s"], e["t"]) for e in edges]
    assert pairs == sorted(pairs)
    assert ("acl:2", "acl:1") in pairs and ("acl:2", "WA1") not in pairs   # in-KB -> paper id
    assert ("acl:1", "acl:2") in pairs
    assert ("nips:y", "acl:1") in pairs and ("nips:y", "W1") in pairs     # score-1 citer
    assert not any(e["t"] == "W4" for e in edges)                          # not core
    assert not any(e["s"] == "or:z" for e in edges)                        # score 0
    key_edge = next(e for e in edges if (e["s"], e["t"]) == ("acl:1", "W3"))
    assert key_edge["key"] is True and key_edge["intent"] == "compares_against"
    by = {p["id"]: p for p in f["papers.json"]}
    assert by["acl:1"]["cites"] == ["acl:2"]
    assert by["acl:1"]["cited_by"] == ["acl:2", "acl:5", "nips:y", "pmlr:x"]
    assert by["acl:1"]["core_refs"] == ["W1", "W2", "W3"]
    assert by["acl:2"]["core_refs"] == ["W1", "W2", "W3", "WA1"]


def test_screening_and_meta(kbdb, tmp_path, pm_env):
    _, _, f = export(tmp_path)
    rows = {r["id"]: r for r in f["screening.json"]}
    assert set(rows) == {"acl:1", "acl:2", "acl:3", "acl:5", "pmlr:x", "nips:y", "or:z", "cust:1"}
    assert rows["or:z"]["score"] == 0 and rows["or:z"]["rationale"] == "fever the symptom"
    assert rows["acl:3"]["score"] is None and rows["acl:3"]["judge"] is None
    assert rows["acl:1"]["llm_score"] == 2 and rows["acl:1"]["score"] == 3
    assert f["screening.json"][0]["id"] == "acl:1"
    meta = f["meta.json"]
    assert meta["schema"] == 1 and "fixture" not in meta
    assert meta["generated_at"].endswith("Z")
    assert meta["topic"]["key"] == TOPIC and meta["topic"]["variants"][1]["ring"] == 2
    assert meta["models"] == {"summarizer": pm_env.cfg.models.summarize,
                              "screener": pm_env.cfg.models.screen, "judge": CLAUDE}
    c = meta["counts"]
    assert c == {"corpus": 9, "venues": 5, "candidates": 8, "llm_screened": 2, "judged": 7,
                 "score3": 1, "score2": 3, "score1": 2, "summarized": 2, "core_works": 4,
                 "edges": len(f["edges.json"])}
    stages = {s["stage"]: s["count"] for s in meta["funnel"]}
    assert stages["Corpus"] == 9 and stages["Relevant (score >= 2)"] == 4
    assert stages["PDF available"] == 1 and stages["Summarized"] == 2
    assert stages["References resolved"] == 4
    v = {x["key"]: x for x in meta["venues"]}
    assert v["acl-2026"] == {"key": "acl-2026", "label": "ACL 2026", "year": 2026,
                             "family": "nlp", "kind": "conference", "papers": 5,
                             "with_abstract": 5, "candidates": 4, "relevant": 3,
                             "tangential": 0}
    assert v["icml-2026"]["family"] == "ml" and v["icml-2026"]["relevant"] == 1
    assert v["custom-2026"]["label"] == "Custom Workshop 2026" and v["custom-2026"]["year"] == 2026
    assert v["custom-2026"]["tangential"] == 1


def test_export_is_deterministic(kbdb, tmp_path):
    a, _, _ = export(tmp_path, "a")
    b, _, _ = export(tmp_path, "b")
    for n in contract.FILES:
        assert (a / n).read_bytes() == (b / n).read_bytes(), n


def test_empty_topic_exports_valid_files(pm_db, topic_mod, tmp_path):
    out, res, files = export(tmp_path)
    assert res["errors"] == [] and files["papers.json"] == []
    assert files["meta.json"]["counts"]["corpus"] == 0


# ----------------------------------------------------------------- validator
def _mutate(out, name, fn):
    data = json.loads((out / name).read_text(encoding="utf-8"))
    fn(data)
    (out / name).write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("name, fn, needle", [
    ("papers.json", lambda d: d[0].update(tier="poster"), "tier"),
    ("papers.json", lambda d: d[0].pop("added_at"), "added_at: missing"),
    ("papers.json", lambda d: d[0].update(pdf_path="/mnt/sandisk/papermine/pdfs/x.pdf"),
     "unknown key"),
    ("papers.json", lambda d: d[0].update(abstract="/mnt/sandisk/papermine/pdfs/x.pdf"),
     "local file path"),
    ("papers.json", lambda d: d[0]["judgment"].update(score="3"), "judgment.score"),
    ("papers.json", lambda d: d[0]["summary"].update(method_family="magic"), "method_family"),
    ("papers.json", lambda d: d.reverse(), "not sorted"),
    ("papers.json", lambda d: d[0].update(cites=["nope:1"]), "unknown paper ids"),
    ("papers.json", lambda d: d[0]["judgment"].update(variants=["V99"]), "unknown"),
    ("works.json", lambda d: d.reverse(), "kb_in_degree desc"),
    ("works.json", lambda d: d[0].update(year="2018"), "works[0].year"),
    ("edges.json", lambda d: d[0].update(t="W-missing"), "not a KB paper or works key"),
    ("edges.json", lambda d: d[0].update(kind="related"), "kind"),
    ("datasets.json", lambda d: d.reverse(), "total usage desc"),
    ("screening.json", lambda d: d.pop(0), "missing KB paper"),
    ("meta.json", lambda d: d.update(schema=2), "schema"),
    ("meta.json", lambda d: d["counts"].update(edges=-1), "meta.counts.edges"),
    ("meta.json", lambda d: d["venues"][0].update(family="bio"), "family"),
])
def test_validator_catches_violations(kbdb, tmp_path, name, fn, needle):
    out, _, _ = export(tmp_path)
    _mutate(out, name, fn)
    errors = contract.validate_dashboard_dir(out)
    assert errors and any(needle in e for e in errors), errors


def test_validator_missing_and_broken_files(tmp_path):
    assert contract.validate_dashboard_dir(tmp_path / "nope")[0].endswith("not a directory")
    d = tmp_path / "d"
    d.mkdir()
    (d / "meta.json").write_text("{broken", encoding="utf-8")
    errs = contract.validate_dashboard_dir(d)
    assert any("meta.json: unreadable JSON" in e for e in errs)
    assert any("papers.json: missing" in e for e in errs)


def test_validator_checks_graph_when_present(kbdb, tmp_path):
    out, _, _ = export(tmp_path)
    (out / "graph.json").write_text(json.dumps({"nodes": [{"id": "acl:1", "kind": "paper"}],
                                                "edges": []}), encoding="utf-8")
    assert any("graph.nodes[0].label: missing" in e for e in contract.validate_dashboard_dir(out))


# ----------------------------------------------------------------- CLI
def test_cli_dashboard_export_and_check(kbdb, tmp_path, capsys):
    out = tmp_path / "cli"
    assert cli.main(["dashboard", TOPIC, "--out", str(out)]) == 0
    assert "papers" in capsys.readouterr().out
    assert cli.main(["dashboard", "--check", str(out)]) == 0
    assert "valid" in capsys.readouterr().out
    _mutate(out, "edges.json", lambda d: d.append({"s": "x", "t": "y"}))
    assert cli.main(["dashboard", "--check", str(out)]) == 1
    assert "contract error" in capsys.readouterr().err
    assert cli.main(["dashboard"]) == 2
    assert cli.main(["dashboard", TOPIC, "--check", str(out)]) == 2


def test_cli_run_orchestrates_steps(kbdb, tmp_path, monkeypatch, capsys):
    from papermine.commands import kb
    from papermine.pipeline import cite as cite_mod, fetch as fetch_mod, summarize as summ_mod

    steps = []
    monkeypatch.setattr(kb, "_sub_cli", lambda argv: steps.append(argv) or 0)
    monkeypatch.setattr(fetch_mod, "fetch", lambda t, **kw: steps.append(("fetch", t, kw)) or {})
    monkeypatch.setattr(summ_mod, "summarize",
                        lambda t, **kw: steps.append(("summarize", t, kw)) or {})
    monkeypatch.setattr(cite_mod, "cite", lambda t, **kw: steps.append(("cite", t, kw)) or {})
    out = tmp_path / "run-out"
    assert cli.main(["run", TOPIC, "--llm-screen", "--limit", "5", "--out", str(out)]) == 0
    assert steps[0] == ["ingest", "--default"] and steps[1] == ["triage", TOPIC]
    assert steps[2] == ["screen", TOPIC, "--llm"]
    assert [s[0] for s in steps[3:]] == ["fetch", "summarize", "cite"]
    assert steps[3][2] == {"min_score": 2, "limit": 5}
    assert contract.validate_dashboard_dir(out) == []
    assert "pm judge import" in capsys.readouterr().out


def test_pdf_key_only_for_pdfs_in_the_private_bucket(kbdb, tmp_path, pm_env):
    # `pm pdfs push` records uploads in <storage>/r2-manifest.json
    from papermine.pipeline import r2
    r2.manifest_path().parent.mkdir(parents=True, exist_ok=True)
    r2.manifest_path().write_text(json.dumps(
        {"acl_1.pdf": {"sha256": "0" * 64, "bytes": 10, "uploaded_at": "2026-12-03T00:00:00Z"}}))
    _, _, files = export(tmp_path)
    by_id = {p["id"]: p for p in files["papers.json"]}
    assert by_id["acl:1"]["pdf_key"] == "acl_1.pdf"
    assert by_id["pmlr:x"]["pdf_key"] is None and by_id["acl:2"]["pdf_key"] is None
