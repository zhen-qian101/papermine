"""Runtime configuration.

Loads ``config.local.toml`` (gitignored) with fallback to ``config.example.toml``,
and lets environment variables override any value. Secrets never live in code or
in version control.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_toml() -> dict:
    for name in ("config.local.toml", "config.example.toml"):
        p = ROOT / name
        if p.exists():
            with open(p, "rb") as f:
                return tomllib.load(f)
    return {}


_RAW = _load_toml()


def _get(section: str, key: str, env: str, default=None):
    if os.environ.get(env):
        return os.environ[env]
    return _RAW.get(section, {}).get(key, default)


@dataclass(frozen=True)
class OllamaCfg:
    api_key: str
    host: str
    model: str
    think: object       # "high"/"medium"/"low" or False
    num_ctx: int
    num_predict: int
    max_concurrency: int  # max simultaneous in-flight requests across all pm processes


@dataclass(frozen=True)
class Cfg:
    ollama: OllamaCfg
    storage_root: Path
    pdf_dir: Path
    vault_dir: Path
    db_path: Path
    contact_email: str
    pdf_backend: str            # "auto" | "docling" | "pypdf"
    max_depth: int              # recursion depth for `pm add`
    fan_out: list[int]          # related works to expand per depth level
    max_papers: int             # global cap per `pm add` run

    @property
    def user_agent(self) -> str:
        return f"papermine/0.2 (mailto:{self.contact_email})"

    def fanout_at(self, depth: int) -> int:
        if not self.fan_out:
            return 0
        return self.fan_out[min(depth, len(self.fan_out) - 1)]


def _bool_or_str(v):
    if isinstance(v, str) and v.lower() in ("false", "off", "no", ""):
        return False
    return v


def load() -> Cfg:
    think = _bool_or_str(_get("ollama", "think", "OLLAMA_THINK", "high"))
    ollama = OllamaCfg(
        api_key=_get("ollama", "api_key", "OLLAMA_API_KEY", "") or "",
        host=_get("ollama", "host", "OLLAMA_HOST", "https://ollama.com"),
        model=_get("ollama", "model", "OLLAMA_MODEL", "gemma4:31b"),
        think=think,
        num_ctx=int(_get("ollama", "num_ctx", "OLLAMA_NUM_CTX", 32768)),
        num_predict=int(_get("ollama", "num_predict", "OLLAMA_NUM_PREDICT", 8000)),
        max_concurrency=int(_get("ollama", "max_concurrency", "OLLAMA_MAX_CONCURRENCY", 1)),
    )
    root = Path(_get("storage", "root", "PM_STORAGE_ROOT", "/mnt/sandisk/papermine"))
    fan_raw = _RAW.get("recursion", {}).get("fan_out", [6, 4, 3, 2])
    if isinstance(fan_raw, str):
        fan_raw = [int(x) for x in fan_raw.replace(",", " ").split()]
    cfg = Cfg(
        ollama=ollama,
        storage_root=root,
        pdf_dir=root / "pdfs",
        vault_dir=root / "vault",
        db_path=root / "papermine.db",
        contact_email=_get("contact", "email", "PM_CONTACT", "anonymous@example.com"),
        pdf_backend=_get("pdf", "backend", "PM_PDF_BACKEND", "auto"),
        max_depth=int(_get("recursion", "max_depth", "PM_MAX_DEPTH", 1)),
        fan_out=[int(x) for x in fan_raw],
        max_papers=int(_get("recursion", "max_papers", "PM_MAX_PAPERS", 40)),
    )
    return cfg


CFG = load()


def ensure_dirs() -> None:
    CFG.pdf_dir.mkdir(parents=True, exist_ok=True)
    CFG.vault_dir.mkdir(parents=True, exist_ok=True)
