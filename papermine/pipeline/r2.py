"""Private PDF storage on Cloudflare R2.

The dashboard never re-hosts PDFs publicly. Downloaded PDFs are copied to a
*private* R2 bucket (``papermine-pdfs``: no r2.dev URL, no custom domain) and the
dashboard's Worker serves ``/pdf/<key>`` from it only to visitors that Cloudflare
Access let through (it re-checks the Access JWT itself; see dashboard/worker/).

:func:`push_pdfs` uploads every complete PDF in ``CFG.pdf_dir`` that is new or
changed, with ``wrangler r2 object put --remote`` — the wrangler pinned in
``dashboard/`` and its existing login, so no extra R2 keys are needed. What was
uploaded is recorded in ``<storage_root>/r2-manifest.json`` (key -> sha256, bytes,
uploaded_at), written after every file so an interrupted run resumes. The
dashboard export reads the manifest to mark papers whose PDF can be opened
(``pdf_key``).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from .. import net
from ..config import CFG
from ..sources.pdf import safe_id

DEFAULT_BUCKET = "papermine-pdfs"
DASHBOARD_DIR = Path(__file__).resolve().parents[2] / "dashboard"
UPLOAD_TIMEOUT = 600  # seconds per file

LogFn = Callable[[str], None]
Runner = Callable[..., subprocess.CompletedProcess]


def manifest_path() -> Path:
    return CFG.storage_root / "r2-manifest.json"


def pdf_key(paper_id: str) -> str:
    """Object key of a paper's PDF: its filesystem-safe id + ``.pdf`` (same name as on disk)."""
    return f"{safe_id(paper_id)}.pdf"


def load_manifest(path: Optional[Path] = None) -> dict[str, dict]:
    p = path or manifest_path()
    try:
        data = json.loads(p.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise RuntimeError(f"unreadable R2 manifest {p}: {e}") from e
    return data if isinstance(data, dict) else {}


def uploaded_keys(path: Optional[Path] = None) -> set[str]:
    return set(load_manifest(path))


def _save_manifest(man: dict[str, dict], path: Path) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(dict(sorted(man.items())), indent=1) + "\n")
    os.replace(tmp, path)


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _wrangler() -> Path:
    exe = DASHBOARD_DIR / "node_modules" / ".bin" / "wrangler"
    if not exe.exists():
        raise RuntimeError(f"wrangler not found at {exe}; run `npm ci` in {DASHBOARD_DIR}")
    return exe


def push_pdfs(bucket: str = DEFAULT_BUCKET, *, dry_run: bool = False,
              limit: Optional[int] = None, runner: Runner = subprocess.run,
              log: Optional[LogFn] = None) -> dict:
    """Upload new/changed PDFs to ``bucket``. Returns ``{uploaded, unchanged, invalid,
    failed, bytes}``; ``dry_run`` only counts what would be uploaded."""
    say = log or (lambda m: print(m, flush=True))
    path = manifest_path()
    man = load_manifest(path)
    stats = {"uploaded": 0, "unchanged": 0, "invalid": 0, "failed": 0, "bytes": 0}
    files = sorted(CFG.pdf_dir.glob("*.pdf")) if CFG.pdf_dir.is_dir() else []
    todo: list[tuple[Path, str, str]] = []
    for f in files:
        if not net.file_is_valid(f, expect_pdf=True):
            stats["invalid"] += 1
            continue
        sha = _sha256(f)
        if man.get(f.name, {}).get("sha256") == sha:
            stats["unchanged"] += 1
            continue
        todo.append((f, f.name, sha))
    if limit is not None:
        todo = todo[:max(0, limit)]
    say(f"r2: {len(todo)} PDF(s) to upload to {bucket}, {stats['unchanged']} already there, "
        f"{stats['invalid']} incomplete file(s) skipped")
    if dry_run or not todo:
        if dry_run:
            stats["would_upload"] = len(todo)
        return stats
    exe = _wrangler()
    for n, (f, key, sha) in enumerate(todo, 1):
        size = f.stat().st_size
        cmd = [str(exe), "r2", "object", "put", f"{bucket}/{key}", "--file", str(f),
               "--content-type", "application/pdf", "--remote"]
        t0 = time.monotonic()
        try:
            r = runner(cmd, cwd=DASHBOARD_DIR, capture_output=True, text=True,
                       timeout=UPLOAD_TIMEOUT)
            ok = r.returncode == 0
            err = "" if ok else (r.stderr or r.stdout or "").strip().splitlines()[-1:]
        except (OSError, subprocess.TimeoutExpired) as e:
            ok, err = False, [f"{type(e).__name__}: {e}"]
        if not ok:
            stats["failed"] += 1
            say(f"  [{n}/{len(todo)}] {key}: FAILED {' '.join(err)[:200]}")
            continue
        man[key] = {"sha256": sha, "bytes": size,
                    "uploaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        _save_manifest(man, path)
        stats["uploaded"] += 1
        stats["bytes"] += size
        say(f"  [{n}/{len(todo)}] {key}: {size / 1e6:.1f} MB in {time.monotonic() - t0:.1f}s")
    say(f"r2: uploaded {stats['uploaded']}, failed {stats['failed']}, "
        f"unchanged {stats['unchanged']}")
    return stats
