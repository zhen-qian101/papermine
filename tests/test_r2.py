"""pm pdfs push: upload new/changed PDFs to the private R2 bucket via wrangler."""

import json
import subprocess

import pytest

from papermine.config import CFG
from papermine.pipeline import r2

PDF = b"%PDF-1.7\n" + b"x" * 64 + b"\n%%EOF\n"


@pytest.fixture
def pdfs(pm_env):
    CFG.pdf_dir.mkdir(parents=True, exist_ok=True)
    (CFG.pdf_dir / "acl_2026.acl-long.1.pdf").write_bytes(PDF)
    (CFG.pdf_dir / "openreview_abc.pdf").write_bytes(PDF + b"2")
    (CFG.pdf_dir / "broken.pdf").write_bytes(b"<html>not a pdf</html>")
    return CFG.pdf_dir


class FakeWrangler:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        key = cmd[cmd.index("put") + 1].split("/", 1)[1]
        rc = 1 if key in self.fail else 0
        return subprocess.CompletedProcess(cmd, rc, stdout="", stderr="boom\nauth error" if rc else "")


def test_push_uploads_new_files_once_and_records_them(pdfs, monkeypatch):
    monkeypatch.setattr(r2, "_wrangler", lambda: "/fake/wrangler")
    w = FakeWrangler()
    stats = r2.push_pdfs(runner=w, log=lambda m: None)
    assert stats["uploaded"] == 2 and stats["invalid"] == 1 and stats["failed"] == 0
    cmd, kw = w.calls[0]
    assert cmd[:5] == ["/fake/wrangler", "r2", "object", "put", "papermine-pdfs/acl_2026.acl-long.1.pdf"]
    assert "--remote" in cmd and cmd[cmd.index("--content-type") + 1] == "application/pdf"
    assert kw["cwd"] == r2.DASHBOARD_DIR
    man = json.loads(r2.manifest_path().read_text())
    assert set(man) == {"acl_2026.acl-long.1.pdf", "openreview_abc.pdf"}
    assert man["openreview_abc.pdf"]["bytes"] == len(PDF) + 1
    assert r2.uploaded_keys() == set(man)

    # second run: nothing changed -> nothing uploaded
    w2 = FakeWrangler()
    assert r2.push_pdfs(runner=w2, log=lambda m: None)["unchanged"] == 2 and not w2.calls

    # a changed file is uploaded again
    (pdfs / "openreview_abc.pdf").write_bytes(PDF + b"3")
    w3 = FakeWrangler()
    assert r2.push_pdfs(runner=w3, log=lambda m: None)["uploaded"] == 1
    assert len(w3.calls) == 1


def test_failed_upload_is_not_recorded_and_dry_run_uploads_nothing(pdfs, monkeypatch):
    monkeypatch.setattr(r2, "_wrangler", lambda: "/fake/wrangler")
    dry = FakeWrangler()
    stats = r2.push_pdfs(dry_run=True, runner=dry, log=lambda m: None)
    assert stats["would_upload"] == 2 and not dry.calls
    w = FakeWrangler(fail={"openreview_abc.pdf"})
    stats = r2.push_pdfs(runner=w, log=lambda m: None)
    assert stats["uploaded"] == 1 and stats["failed"] == 1
    assert r2.uploaded_keys() == {"acl_2026.acl-long.1.pdf"}


def test_pdf_key_matches_the_file_name_on_disk():
    assert r2.pdf_key("acl:2026.acl-long.1") == "acl_2026.acl-long.1.pdf"
    assert r2.pdf_key("colm:2026/4a5a") == "colm_2026_4a5a.pdf"
