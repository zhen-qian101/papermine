"""cli.py: search escaping, show matching, cmd_add output, export/serve safety."""

from __future__ import annotations

import threading
import urllib.error
import urllib.request

import pytest

from papermine import cli
from papermine.config import CFG
from papermine.pipeline import maintain
from papermine.store import db


@pytest.fixture
def base(pm_db):
    rows = [
        {"id": "W1", "title": "Zero-shot fact-checking with GPT-4", "year": 2024, "depth": 0,
         "abstract": "We study what's new in zero-shot claim verification: a survey."},
        {"id": "W2", "title": "RoBERTa: A Robustly Optimized BERT Pretraining Approach",
         "year": 2019, "depth": 0, "cited_by": 9000},
        {"id": "W3", "title": "BERT", "year": 2019, "depth": 1, "cited_by": 50000},
        {"id": "W4", "title": "Paper A", "year": 2020, "depth": 0},
    ]
    for r in rows:
        db.upsert_paper(pm_db, r)
    pm_db.commit()
    return pm_db


@pytest.mark.parametrize("query", [
    "zero-shot", "fact-checking", "GPT-4", "claim verification: survey", "what's new",
    'quote"inside', "AND", "NOT zero",
])
def test_search_handles_fts_syntax(base, capsys, query):
    rc = cli.main(["search", query])
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert "Search error" not in err


def test_search_finds_hyphenated_terms(base, capsys):
    assert cli.main(["search", "fact-checking"]) == 0
    assert "[W1]" in capsys.readouterr().out


def test_search_raw_mode(base, capsys):
    assert cli.main(["search", "--raw", "zero*"]) == 0
    assert "[W1]" in capsys.readouterr().out
    assert cli.main(["search", "--raw", "fact-checking"]) == 2   # FTS5 column-filter error
    assert "drop --raw" in capsys.readouterr().err


def test_show_prefers_exact_and_escapes_like(base, capsys):
    assert cli.main(["show", "BERT"]) == 0
    assert capsys.readouterr().out.startswith("BERT (2019)")
    assert cli.main(["show", "Paper_"]) == 2                     # '_' is not a wildcard
    capsys.readouterr()
    assert cli.main(["show", "%"]) == 2
    capsys.readouterr()
    assert cli.main(["show", "W2"]) == 0
    assert capsys.readouterr().out.startswith("RoBERTa")


def test_cmd_add_prints_theme_count(monkeypatch, capsys):
    from papermine.pipeline import build

    def fake_add(title, *, max_depth=None, log=None):
        log("working...")
        return {"id": "W1", "title": title, "slug": "t-2024", "papers": 3, "themes": 7,
                "errors": 1, "note": "/tmp/vault/papers/t-2024.md"}

    monkeypatch.setattr(build, "add_paper", fake_add)
    rc = cli.main(["add", "Some Title", "--depth", "0"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Done. Some Title" in out and "3 paper(s)" in out and "7 theme(s)" in out
    assert "1 paper(s) could not be summarized" in out


def test_cmd_add_errors(monkeypatch, capsys):
    from papermine.pipeline import build

    def not_found(title, **kw):
        raise LookupError("nope")

    monkeypatch.setattr(build, "add_paper", not_found)
    assert cli.main(["add", "x"]) == 2
    assert "Not found" in capsys.readouterr().err


def test_parser_registers_v03_commands():
    p = cli.build_parser()
    names = set(p._subparsers._group_actions[0].choices)  # noqa: SLF001
    assert {"add", "show", "search", "graph", "consolidate", "export", "config-check"} <= names


def test_export_html_is_xss_safe(base):
    db.upsert_paper(base, {"id": "W9", "title": "Evil </script><script>alert(1)</script> <!--",
                           "depth": 0})
    base.execute("UPDATE papers SET contribution = ? WHERE id = 'W9'",
                 ("&   </SCRIPT> ]]>",))
    base.commit()
    out = maintain.export_html(CFG.storage_root / "g.html")
    html = out.read_text()
    assert html.count("</script>") == 1 and "<script>alert" not in html
    assert "</SCRIPT>" not in html and "<!--" not in html
    assert "Content-Security-Policy" in html and "sha256-" in html
    assert "onclick" not in html
    # the embedded data still round-trips as JSON
    import json
    start = html.index("const DATA = ") + len("const DATA = ")
    data, _ = json.JSONDecoder().raw_decode(html, start)
    assert any(n["title"].startswith("Evil </script>") for n in data["nodes"])


def test_export_serve_only_the_file(base):
    (CFG.storage_root / "secret.txt").write_text("do not serve")
    out = maintain.export_html(CFG.storage_root / "graph.html")
    httpd = cli.make_file_server(out, "127.0.0.1", 0)
    host, port = httpd.server_address[:2]
    assert host == "127.0.0.1"
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        for path in ("/", "/graph.html"):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                assert r.status == 200 and b"papermine graph" in r.read()
        for path in ("/secret.txt", "/papermine.db", "/../secret.txt", "/pdfs/"):
            with pytest.raises(urllib.error.HTTPError) as ei:
                urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5)
            assert ei.value.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_export_parser_defaults_to_loopback():
    args = cli.build_parser().parse_args(["export", "--serve"])
    assert args.host == "127.0.0.1" and args.port == 8000
