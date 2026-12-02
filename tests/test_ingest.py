"""C1: pipeline/ingest.py and the `pm venues` / `pm ingest` commands (venue sources monkeypatched)."""

from __future__ import annotations

import pytest

from papermine import cli, net
from papermine.pipeline import ingest
from papermine.sources import venues
from papermine.store import db


def _acl(i, **kw):
    r = {"id": f"acl:2026.acl-long.{i}", "venue_key": "acl-2026", "venue_name": "ACL 2026", "year": 2026,
         "track": "long", "tier": "main", "title": f"Paper {i}", "authors": ["A B", "C D"],
         "abstract": f"Abstract {i}.", "pdf_url": f"https://aclanthology.org/2026.acl-long.{i}.pdf",
         "landing_url": None, "doi": f"10.18653/v1/2026.acl-long.{i}", "arxiv_id": None,
         "openreview_id": None, "pub_date": "2026-07", "ext": {"crc32": f"{i:08x}"}}
    r.update(kw)
    return r


def _iclr(i, **kw):
    r = {"id": f"openreview:f{i}", "venue_key": "iclr-2026", "venue_name": "ICLR 2026", "year": 2026,
         "track": "main", "tier": "main", "title": f"ICLR paper {i}", "authors": ["E F"], "abstract": None,
         "openreview_id": f"f{i}", "pub_date": "2026-04", "ext": {"decision": "poster"}}
    r.update(kw)
    return r


@pytest.fixture
def source(monkeypatch):
    data = {"acl-2026": [_acl(i) for i in range(5)], "iclr-2026": [_iclr(i) for i in range(3)]}
    calls = []

    def iter_records(key, *, force=False):
        calls.append((key, force))
        if isinstance(data.get(key), Exception):
            raise data[key]
        yield from data.get(key, [])

    monkeypatch.setattr(venues, "iter_records", iter_records)
    return data, calls


def test_ingest_and_idempotence(pm_db, source):
    data, calls = source
    st = ingest.ingest(["acl-2026", "iclr-2026", "acl-2026"])
    assert list(st) == ["acl-2026", "iclr-2026"] and calls == [("acl-2026", False), ("iclr-2026", False)]
    assert st["acl-2026"]["new"] == 5 and st["acl-2026"]["with_abstract"] == 5
    assert st["iclr-2026"]["new"] == 3 and st["iclr-2026"]["with_abstract"] == 0
    assert db.corpus_counts(pm_db) == {"acl-2026": {"papers": 5, "with_abstract": 5},
                                       "iclr-2026": {"papers": 3, "with_abstract": 0}}
    rec = db.get_corpus(pm_db, "acl:2026.acl-long.1")
    assert rec["authors"] == ["A B", "C D"] and rec["ext"] == {"crc32": "00000001"}
    # second run: everything unchanged, nothing rewritten
    st2 = ingest.ingest(["acl-2026", "iclr-2026"], force=True)
    assert st2["acl-2026"]["unchanged"] == 5 and st2["iclr-2026"]["unchanged"] == 3
    assert st2["acl-2026"]["new"] == st2["acl-2026"]["updated"] == 0
    assert calls[-1] == ("iclr-2026", True)
    assert pm_db.execute("SELECT COUNT(*) FROM corpus").fetchone()[0] == 8


def test_reingest_updates_changes_and_keeps_enriched_abstracts(pm_db, source):
    data, _ = source
    ingest.ingest(["acl-2026", "iclr-2026"])
    db.upsert_corpus(pm_db, {"id": "openreview:f0", "abstract": "Filled by pm screen.",
                             "ext": {"abstract_source": "openreview_search"}})
    pm_db.commit()
    data["acl-2026"][2] = _acl(2, title="Paper 2 (camera-ready)")
    data["iclr-2026"][1] = _iclr(1, ext={"decision": "oral"})
    st = ingest.ingest(["acl-2026", "iclr-2026"])
    assert st["acl-2026"]["updated"] == 1 and st["iclr-2026"]["updated"] == 1
    assert st["iclr-2026"]["unchanged"] == 2               # f0's missing abstract is not a change
    assert db.get_corpus(pm_db, "acl:2026.acl-long.2")["title"] == "Paper 2 (camera-ready)"
    assert db.fts_corpus_ids(pm_db, "camera") == ["acl:2026.acl-long.2"]
    f0 = db.get_corpus(pm_db, "openreview:f0")
    assert f0["abstract"] == "Filled by pm screen." and f0["ext"]["abstract_source"] == "openreview_search"
    assert db.get_corpus(pm_db, "openreview:f1")["ext"]["decision"] == "oral"


def test_failed_venue_is_reported_and_others_continue(pm_db, source):
    data, _ = source
    data["acl-2026"] = net.NetError("aclanthology.org unreachable")
    st = ingest.ingest(["acl-2026", "iclr-2026"])
    assert "NetError" in st["acl-2026"]["error"] and st["iclr-2026"]["new"] == 3
    assert db.corpus_counts(pm_db) == {"iclr-2026": {"papers": 3, "with_abstract": 0}}
    run = pm_db.execute("SELECT * FROM runs WHERE cmd = 'ingest'").fetchone()
    assert run["finished_at"] and "NetError" in run["stats"]


def test_records_without_id_or_title_and_duplicates_are_skipped(pm_db, source):
    data, _ = source
    data["acl-2026"] = [_acl(1), _acl(1), _acl(2, title=""), {"title": "no id"}]
    st = ingest.ingest(["acl-2026"])
    assert st["acl-2026"]["records"] == 1


def test_unknown_key_raises_before_running(source):
    _, calls = source
    with pytest.raises(KeyError, match="naacl-2026"):
        ingest.ingest(["acl-2026", "naacl-2026"])
    assert calls == []


# --------------------------------------------------------------------------- CLI
def test_cli_ingest(source, capsys):
    assert cli.main(["ingest"]) == 2
    assert "--default" in capsys.readouterr().err
    assert cli.main(["ingest", "naacl-2026"]) == 2
    assert "does not exist" in capsys.readouterr().err
    assert cli.main(["ingest", "acl-2026", "iclr-2026"]) == 0
    out = capsys.readouterr().out
    assert "acl-2026: 5 records" in out and "8 record(s), 8 new" in out


def test_cli_ingest_default_and_failure(source, capsys):
    data, calls = source
    data["iclr-2026"] = net.NetError("down")
    assert cli.main(["ingest", "--default"]) == 1
    assert [k for k, _ in calls] == venues.default_keys()
    assert "iclr-2026" in capsys.readouterr().err


def test_cli_venues(pm_db, source, capsys):
    ingest.ingest(["acl-2026"])
    assert cli.main(["venues"]) == 0
    out = capsys.readouterr().out
    keys = [ln.split()[0] for ln in out.splitlines() if ln and not ln.startswith(("key", "("))]
    assert "acl-2026" in keys and "cl-2026" not in keys          # optional venue hidden
    line = next(ln for ln in out.splitlines() if ln.startswith("acl-2026 "))
    assert line.split()[-2:] == ["5", "5"]
    assert cli.main(["venues", "--all"]) == 0
    out = capsys.readouterr().out
    keys = [ln.split()[0] for ln in out.splitlines() if ln and not ln.startswith(("key", "("))]
    assert "cl-2026" in keys and "naacl-2026" in out and "Not available" in out
