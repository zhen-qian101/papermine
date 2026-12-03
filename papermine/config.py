"""Runtime configuration.

Loads ``config.local.toml`` (gitignored) with fallback to ``config.example.toml``
(or exactly the file named by ``PM_CONFIG``), and lets environment variables
override values. Secrets never live in code or in version control.

Environment overrides (an env var that is *set*, even to ``""``, wins over TOML):

    OLLAMA_API_KEY  PM_OLLAMA_HOST  OLLAMA_MODEL  OLLAMA_THINK  OLLAMA_NUM_CTX
    OLLAMA_NUM_PREDICT  OLLAMA_MAX_CONCURRENCY
    PM_MODEL_SUMMARIZE  PM_MODEL_SCREEN
    PM_STORAGE_ROOT  PM_CONTACT  OPENALEX_API_KEY  S2_API_KEY  PM_PDF_BACKEND
    PM_MAX_DEPTH  PM_FAN_OUT  PM_MAX_PAPERS  PM_CONFIG (path of the TOML to load)
    PM_LIVE_HUB  PM_LIVE_TOKEN  PM_LIVE_THINK  PM_LIVE_BATCH_SIZE
    PM_LIVE_TITLE_BATCH_SIZE  PM_LIVE_ABSTRACT_CHARS  PM_LIVE_HEAD_FRACTION
    PM_LIVE_RANDOM_EVERY  PM_LIVE_QUICK_BATCHES  PM_LIVE_POLL_MS_MIN  PM_LIVE_POLL_MS_MAX

``[live]`` configures live topic search (``papermine/live``, docs/live-search.md).
``runner_token`` is a secret: keep it in config.local.toml or PM_LIVE_TOKEN only.

``OLLAMA_HOST`` is deliberately NOT read: it is the ollama CLI/daemon's own
variable (often a LAN box over plain http) and must never receive the cloud key.

``CFG`` is a single module-level object. :func:`reload` re-reads files and env
and updates that same object *in place*, so every ``from papermine.config
import CFG`` sees the new values (tests rely on this). Do not cache CFG fields
in module-level constants.
"""

from __future__ import annotations

import dataclasses
import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from . import __version__

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_KEY = "PUT-YOUR-OLLAMA-KEY-HERE"
_THINK_LEVELS = ("max", "xhigh", "high", "medium", "low")
_TRUE = ("true", "1", "yes", "on")
_FALSE = ("false", "0", "no", "off", "")


def _config_file() -> Optional[Path]:
    """The TOML file to load: ``$PM_CONFIG`` if set, else local, else example."""
    if "PM_CONFIG" in os.environ:
        p = os.environ["PM_CONFIG"].strip()
        return Path(p).expanduser() if p and Path(p).expanduser().is_file() else None
    for name in ("config.local.toml", "config.example.toml"):
        p = ROOT / name
        if p.is_file():
            return p
    return None


def _load_toml(path: Optional[Path]) -> dict:
    if path is None:
        return {}
    with open(path, "rb") as f:
        return tomllib.load(f)


def _getter(raw: dict):
    def get(section: str, key: str, env: Optional[str], default: Any = None) -> Any:
        if env and env in os.environ:
            return os.environ[env]
        return raw.get(section, {}).get(key, default)
    return get


def _int(v: Any, default: int) -> int:
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    return int(v)


def parse_think(v: Any) -> bool | str:
    """Normalise a think setting: bool, or one of 'max' | 'xhigh' | 'high' |
    'medium' | 'low'.

    Accepts true/false/1/0/yes/no/on/off (any case), TOML booleans and the
    levels. Anything else raises ValueError (Ollama would reject it).
    ``max`` is accepted by glm-5.3-flash on Ollama Cloud (measured 2026-12-02:
    deeper reasoning than ``high``). Prefer a named level over ``true`` — glm
    can run away with boolean thinking and return an empty answer.
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return bool(v)
    s = str(v).strip().lower()
    if s in _THINK_LEVELS:
        return s
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    raise ValueError(
        f"Invalid think setting {v!r}: use true/false or max/xhigh/high/medium/low "
        "([ollama].think / OLLAMA_THINK or [models].think / PM_MODEL_THINK)."
    )


_LIVE_THINK = ("high", "max")


def parse_live_think(v: Any) -> str:
    """Think level for live search: only ``"high"`` or ``"max"`` (user requirement).

    Booleans and lower levels raise ValueError: live scoring must never run with
    less thinking, and boolean thinking can run away on glm.
    """
    s = v.strip().lower() if isinstance(v, str) else None
    if s in _LIVE_THINK:
        return s
    raise ValueError(f"Invalid [live].think {v!r}: use \"max\" or \"high\" "
                     "([live].think / PM_LIVE_THINK).")


def _float(v: Any, default: float) -> float:
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    return float(v)


def _fan_out(v: Any) -> list[int]:
    if v is None:
        return [6, 4, 3, 2]
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return [int(v)]
    if isinstance(v, str):
        return [int(x) for x in v.replace(",", " ").split()]
    return [int(x) for x in v]


def _default_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "papermine"


@dataclass(frozen=True)
class OllamaCfg:
    api_key: str
    host: str
    model: str            # legacy default (pm add lineage / theme calls)
    think: bool | str     # True/False or "max"/"xhigh"/"high"/"medium"/"low"
    num_ctx: int
    num_predict: int
    max_concurrency: int  # max simultaneous in-flight requests across all pm processes


@dataclass(frozen=True)
class ModelsCfg:
    summarize: str        # full-paper + legacy summaries
    screen: str           # batch relevance pre-screen
    # Generation settings for the summarize/screen models (glm-5.3-flash).
    # The user requires thinking effort "high" or "max" here; default "max".
    think: bool | str = "max"
    num_predict: int = 32000
    num_ctx: int = 131072


@dataclass(frozen=True)
class LiveCfg:
    """Live topic search (docs/live-search.md §3)."""
    hub_url: str = ""             # Worker origin the runner polls, e.g. https://x.workers.dev
    # secret bearer for /live-runner/*; repr=False keeps it out of logs and tracebacks
    runner_token: str = dataclasses.field(default="", repr=False)
    think: str = "max"            # glm thinking for drafts and scoring: "max" | "high" only
    batch_size: int = 60          # papers per abstract batch
    title_batch_size: int = 120   # papers per title-only batch
    abstract_chars: int = 700     # abstract excerpt per paper in the scoring prompt
    head_fraction: float = 0.5    # share of each batch taken from the head of the read order
    random_every: int = 10        # every N-th abstract batch is fully random (0 = never)
    quick_batches: int = 12       # batches a quick search reads before it stops
    poll_ms_min: int = 1000       # runner poll interval clamp
    poll_ms_max: int = 30000

    def __post_init__(self) -> None:
        # Fail at load time with the key name, not hours later inside a search.
        parse_live_think(self.think)
        checks = (("batch_size", self.batch_size >= 1),
                  ("title_batch_size", self.title_batch_size >= 1),
                  ("abstract_chars", self.abstract_chars >= 50),
                  ("head_fraction", 0.0 <= self.head_fraction <= 1.0),
                  ("random_every", self.random_every >= 0),
                  ("quick_batches", self.quick_batches >= 1),
                  ("poll_ms_min", self.poll_ms_min >= 100),
                  ("poll_ms_max", self.poll_ms_max >= self.poll_ms_min))
        bad = [name for name, ok in checks if not ok]
        if bad:
            raise ValueError(f"Invalid [live] setting(s): {', '.join(bad)} "
                             "(see config.example.toml).")


@dataclass(frozen=True)
class Cfg:
    ollama: OllamaCfg
    models: ModelsCfg
    storage_root: Path
    pdf_dir: Path
    vault_dir: Path
    db_path: Path
    cache_dir: Path
    export_dir: Path
    contact_email: str          # may be "" (OpenAlex mailto only when set)
    openalex_api_key: str       # may be ""
    s2_api_key: str             # may be ""
    pdf_backend: str            # "auto" | "docling" | "pypdf"
    max_depth: int              # recursion depth for `pm add`
    fan_out: list[int]          # related works to expand per depth level
    max_papers: int             # global cap per `pm add` run
    config_file: Optional[Path] = None   # the TOML actually loaded (None = defaults only)
    live: LiveCfg = dataclasses.field(default_factory=LiveCfg)

    @property
    def user_agent(self) -> str:
        major_minor = ".".join(__version__.split(".")[:2])
        return f"papermine/{major_minor} (+https://github.com/zhen-qian101/papermine)"

    def fanout_at(self, depth: int) -> int:
        if not self.fan_out:
            return 0
        return self.fan_out[min(depth, len(self.fan_out) - 1)]


def load() -> Cfg:
    """Build a fresh Cfg from the TOML file + environment."""
    path = _config_file()
    raw = _load_toml(path)
    get = _getter(raw)

    api_key = str(get("ollama", "api_key", "OLLAMA_API_KEY", "") or "").strip()
    if api_key == PLACEHOLDER_KEY:
        if path is not None and path == ROOT / "config.example.toml" \
                and "PM_CONFIG" not in os.environ:
            print("papermine: config.local.toml not found — using config.example.toml; "
                  "its placeholder Ollama key is treated as missing.", file=sys.stderr)
        api_key = ""
    ollama = OllamaCfg(
        api_key=api_key,
        host=str(get("ollama", "host", "PM_OLLAMA_HOST", "https://ollama.com")
                 or "https://ollama.com").strip(),
        model=str(get("ollama", "model", "OLLAMA_MODEL", "gemma4:31b") or "gemma4:31b"),
        think=parse_think(get("ollama", "think", "OLLAMA_THINK", "high")),
        num_ctx=_int(get("ollama", "num_ctx", "OLLAMA_NUM_CTX", None), 65536),
        num_predict=_int(get("ollama", "num_predict", "OLLAMA_NUM_PREDICT", None), 16000),
        max_concurrency=_int(get("ollama", "max_concurrency", "OLLAMA_MAX_CONCURRENCY", None), 1),
    )
    models = ModelsCfg(
        summarize=str(get("models", "summarize", "PM_MODEL_SUMMARIZE", "") or "glm-5.3-flash"),
        screen=str(get("models", "screen", "PM_MODEL_SCREEN", "") or "glm-5.3-flash"),
        think=parse_think(get("models", "think", "PM_MODEL_THINK", "max") or "max"),
        num_predict=_int(get("models", "num_predict", "PM_MODEL_NUM_PREDICT", None), 32000),
        num_ctx=_int(get("models", "num_ctx", "PM_MODEL_NUM_CTX", None), 131072),
    )
    d = LiveCfg()
    live_think = get("live", "think", "PM_LIVE_THINK", None)   # false/0 must raise, not default
    live = LiveCfg(
        hub_url=str(get("live", "hub_url", "PM_LIVE_HUB", "") or "").strip().rstrip("/"),
        runner_token=str(get("live", "runner_token", "PM_LIVE_TOKEN", "") or "").strip(),
        think=parse_live_think(d.think if live_think in (None, "") else live_think),
        batch_size=_int(get("live", "batch_size", "PM_LIVE_BATCH_SIZE", None), d.batch_size),
        title_batch_size=_int(get("live", "title_batch_size", "PM_LIVE_TITLE_BATCH_SIZE", None),
                              d.title_batch_size),
        abstract_chars=_int(get("live", "abstract_chars", "PM_LIVE_ABSTRACT_CHARS", None),
                            d.abstract_chars),
        head_fraction=_float(get("live", "head_fraction", "PM_LIVE_HEAD_FRACTION", None),
                             d.head_fraction),
        random_every=_int(get("live", "random_every", "PM_LIVE_RANDOM_EVERY", None),
                          d.random_every),
        quick_batches=_int(get("live", "quick_batches", "PM_LIVE_QUICK_BATCHES", None),
                           d.quick_batches),
        poll_ms_min=_int(get("live", "poll_ms_min", "PM_LIVE_POLL_MS_MIN", None), d.poll_ms_min),
        poll_ms_max=_int(get("live", "poll_ms_max", "PM_LIVE_POLL_MS_MAX", None), d.poll_ms_max),
    )
    root_raw = get("storage", "root", "PM_STORAGE_ROOT", "")
    root = Path(str(root_raw)).expanduser() if root_raw else _default_root()
    fan_env = os.environ.get("PM_FAN_OUT")
    fan_raw = fan_env if fan_env else raw.get("recursion", {}).get("fan_out")
    return Cfg(
        ollama=ollama,
        models=models,
        storage_root=root,
        pdf_dir=root / "pdfs",
        vault_dir=root / "vault",
        db_path=root / "papermine.db",
        cache_dir=root / "cache",
        export_dir=root / "exports",
        contact_email=str(get("contact", "email", "PM_CONTACT", "") or "").strip(),
        openalex_api_key=str(get("openalex", "api_key", "OPENALEX_API_KEY", "") or "").strip(),
        s2_api_key=str(get("semanticscholar", "api_key", "S2_API_KEY", "") or "").strip(),
        pdf_backend=str(get("pdf", "backend", "PM_PDF_BACKEND", "auto") or "auto"),
        max_depth=_int(get("recursion", "max_depth", "PM_MAX_DEPTH", None), 1),
        fan_out=_fan_out(fan_raw),
        max_papers=_int(get("recursion", "max_papers", "PM_MAX_PAPERS", None), 40),
        config_file=path,
        live=live,
    )


def _apply(target: Cfg, new: Cfg) -> None:
    for f in dataclasses.fields(Cfg):
        object.__setattr__(target, f.name, getattr(new, f.name))


def reload() -> Cfg:
    """Re-read config files + env and update ``CFG`` in place. Returns CFG."""
    _apply(CFG, load())
    return CFG


# On importlib.reload(papermine.config) keep the *same* CFG object (in place),
# so modules that imported CFG by name keep seeing current values.
try:
    CFG  # type: ignore[used-before-def]  # noqa: B018
except NameError:
    CFG = load()
else:  # pragma: no cover - only on importlib.reload
    _apply(CFG, load())  # type: ignore[has-type]


def ensure_dirs() -> None:
    """Create the storage directories (raises OSError with a clear message)."""
    for d in (CFG.pdf_dir, CFG.vault_dir, CFG.cache_dir):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise OSError(
                f"cannot create storage directory {d}: {e.strerror or e}. "
                "Set [storage].root in config.local.toml or PM_STORAGE_ROOT "
                "to a writable path."
            ) from e
