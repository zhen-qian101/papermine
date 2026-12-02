"""LLM client over the Ollama Cloud API (``POST {host}/api/chat``).

Every LLM call in papermine goes through here — we do NOT use the Anthropic
API. Models: ``CFG.models.summarize`` / ``CFG.models.screen`` (default
``glm-5.3-flash``) for the v0.3 pipeline, ``CFG.ollama.model`` (default
``gemma4:31b``) for the legacy ``pm add`` lineage/theme calls.

Behaviour worth knowing:

* Thinking shares the ``num_predict`` budget. A reply that stops with
  ``done_reason == "length"`` is *truncated* even when it has content; that
  raises :class:`OllamaTruncated`. :func:`chat` retries such a call once at the
  SAME think level with a larger output budget (``max(2*num_predict, 65536)``);
  it never lowers the thinking effort (user requirement: glm-5.3-flash runs at
  "high"/"max"). The glm models (``CFG.models.summarize``/``screen``) default
  to ``CFG.models.think`` ("max") and ``CFG.models.num_predict/num_ctx``.
* Ollama's ``format`` JSON schema is not enforced by every cloud model, so
  :func:`chat_json` parses robustly (:func:`_extract_json`), checks the expected
  top-level type and makes ONE repair call on failure.
* Transient network failures (HTTP 429/5xx, dropped connections, short reads,
  timeouts) are retried with backoff, honouring ``Retry-After``.
* A cross-process file-lock semaphore (:class:`_CloudSlot`) keeps at most
  ``CFG.ollama.max_concurrency`` requests in flight across ALL papermine
  processes of this user, whatever their storage root.
* The bearer key is only ever sent over https (or to a loopback host).
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..config import CFG, parse_think

try:
    import fcntl  # POSIX only; concurrency guard degrades to no-op elsewhere
except ImportError:  # pragma: no cover
    fcntl = None


class OllamaError(RuntimeError):
    """User-facing, recoverable LLM failure."""


class OllamaTruncated(OllamaError):
    """The model hit ``num_predict`` (``done_reason == 'length'``)."""

    def __init__(self, msg: str, *, content: str = "", thinking: str = "",
                 eval_count: int = 0):
        super().__init__(msg)
        self.content = content
        self.thinking = thinking
        self.eval_count = eval_count


class OllamaJSONError(OllamaError):
    """The reply could not be parsed as JSON of the expected type."""

    def __init__(self, msg: str, *, text: str = ""):
        super().__init__(msg)
        self.text = text


# --------------------------------------------------------------------------- slot
def _lock_dir() -> Path:
    """Per-user lock directory, independent of the storage root."""
    if os.environ.get("PM_LOCK_DIR"):
        return Path(os.environ["PM_LOCK_DIR"])
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg and Path(xdg).is_dir():
        return Path(xdg) / "papermine-locks"
    return Path.home() / ".cache" / "papermine" / "locks"


class _CloudSlot:
    """Cross-process semaphore over the shared cloud-model slots.

    Ollama Cloud caps how many models you may run at once (plan limit). This
    file-lock semaphore ensures ALL papermine processes of this user together
    hold at most ``CFG.ollama.max_concurrency`` in-flight requests to the
    configured host, leaving the rest of the plan for other projects. Locks
    live in a per-user directory (see :func:`_lock_dir`), named by a hash of
    the host, so processes with different storage roots still share them. The
    lock is held only for the duration of one request.
    """

    WARN_AFTER = 60.0  # seconds of waiting before telling the user

    def __init__(self, n: int):
        self.n = max(1, int(n))
        self.dir = _lock_dir()
        self.tag = hashlib.sha1(CFG.ollama.host.encode("utf-8")).hexdigest()[:10]
        self._fh = None

    def __enter__(self):
        if fcntl is None:
            return self
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise OllamaError(f"cannot create lock directory {self.dir}: {e}") from e
        started = time.monotonic()
        next_warn = started + self.WARN_AFTER
        while True:
            for i in range(self.n):
                path = self.dir / f"cloud_{self.tag}_slot{i}.lock"
                fh = open(path, "w")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._fh = fh
                    return self
                except OSError as e:
                    fh.close()
                    if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                        raise OllamaError(f"cannot lock {path}: {e}") from e
            now = time.monotonic()
            if now >= next_warn:
                print(f"papermine: waiting {now - started:.0f}s for an Ollama cloud slot "
                      f"(max_concurrency={self.n})...", file=sys.stderr)
                next_warn = now + self.WARN_AFTER
            time.sleep(0.5)  # all slots busy — wait and retry

    def __exit__(self, *exc):
        if self._fh is not None:
            fcntl.flock(self._fh, fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None
        return False


# --------------------------------------------------------------------------- transport
@dataclass
class LLMReply:
    content: str
    thinking: str
    eval_count: int
    done_reason: str
    model: str = ""


_RETRYABLE_STATUS = (429, 500, 502, 503, 504)
_RETRYABLE_EXC = (urllib.error.URLError, http.client.HTTPException, ConnectionError,
                  TimeoutError, json.JSONDecodeError)


def _is_loopback(hostname: str) -> bool:
    if hostname in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _endpoint(path: str) -> str:
    """Validate the configured host and build the URL (never leaks the key)."""
    host = (CFG.ollama.host or "").strip().rstrip("/")
    parts = urllib.parse.urlsplit(host)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise OllamaError(
            f"Invalid Ollama host {host!r}: it must be an http(s) URL such as "
            "https://ollama.com ([ollama].host or PM_OLLAMA_HOST)."
        )
    if parts.scheme != "https" and not _is_loopback(parts.hostname):
        raise OllamaError(
            f"Refusing to send the Ollama API key over plain http to {parts.hostname}; "
            "use https (or a loopback host)."
        )
    return host + path


def _retry_after(headers) -> Optional[float]:
    if headers is None:
        return None
    v = headers.get("Retry-After")
    if not v:
        return None
    try:
        return max(0.0, float(v))
    except ValueError:
        return None


def _post(path: str, payload: dict, *, timeout: int, retries: int = 3) -> dict:
    url = _endpoint(path)
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {CFG.ollama.api_key}",
        "Content-Type": "application/json",
    }
    last: Optional[OllamaError] = None
    for attempt in range(retries):
        final = attempt == retries - 1
        wait = min(20.0, 3.0 * (attempt + 1))
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            # Hold a cloud slot only while the request is actually in flight.
            with _CloudSlot(CFG.ollama.max_concurrency):
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
            return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                detail = ""
            if e.code in (401, 403):
                raise OllamaError(
                    "Ollama auth failed — check [ollama].api_key in config.local.toml "
                    "(or OLLAMA_API_KEY)."
                ) from None
            if e.code not in _RETRYABLE_STATUS:
                raise OllamaError(f"Ollama {e.code}: {detail}") from None
            last = OllamaError(f"Ollama {e.code}: {detail}")
            ra = _retry_after(e.headers)
            wait = min(120.0, ra) if ra is not None else min(30.0, 5.0 * (attempt + 1))
        except _RETRYABLE_EXC as e:
            last = OllamaError(f"Ollama request failed: {type(e).__name__}: {e}")
        except ValueError as e:  # malformed URL etc. — not transient
            raise OllamaError(f"Ollama request failed: {e}") from None
        if not final:
            time.sleep(wait)
    raise last or OllamaError("Ollama request failed after retries")


# --------------------------------------------------------------------------- chat
def _chat_once(prompt: str, *, system: Optional[str], model: str, think: bool | str,
               num_predict: int, num_ctx: int, timeout: int) -> LLMReply:
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "think": think,  # always explicit, so think=False really disables it
        "options": {"num_ctx": num_ctx, "num_predict": num_predict},
    }
    data = _post("/api/chat", payload, timeout=timeout)
    msg = data.get("message", {}) or {}
    reply = LLMReply(
        content=(msg.get("content") or "").strip(),
        thinking=(msg.get("thinking") or "").strip(),
        eval_count=int(data.get("eval_count") or 0),
        done_reason=data.get("done_reason", "") or "",
        model=model,
    )
    if reply.done_reason == "length":
        raise OllamaTruncated(
            f"{model} hit num_predict={num_predict} (eval_count={reply.eval_count}, "
            f"think={think!r}); the "
            + ("answer is truncated." if reply.content else "model produced no answer."),
            content=reply.content, thinking=reply.thinking, eval_count=reply.eval_count,
        )
    if not reply.content:
        raise OllamaError(f"{model} returned an empty response.")
    return reply


def chat(
    prompt: str,
    *,
    system: Optional[str] = None,
    model: Optional[str] = None,
    think: Any = None,
    num_predict: Optional[int] = None,
    num_ctx: Optional[int] = None,
    timeout: int = 600,
) -> LLMReply:
    """Single-turn chat. Returns the visible content (thinking kept separately).

    ``model`` defaults to ``CFG.ollama.model``. ``think`` / ``num_predict`` /
    ``num_ctx`` default per model: the glm pipeline models
    (``CFG.models.summarize``/``screen``) use ``CFG.models.think`` ("max") and
    ``CFG.models.num_predict``/``num_ctx``; any other model uses the
    ``[ollama]`` settings. On :class:`OllamaTruncated` the call is retried once
    at the SAME think level with ``num_predict = max(2*num_predict, 65536)``
    (thinking effort is never lowered); a second truncation is raised.
    """
    if not CFG.ollama.api_key:
        raise OllamaError(
            "No Ollama API key configured. Set [ollama].api_key in config.local.toml "
            "or the OLLAMA_API_KEY env var."
        )
    eff_model = model or CFG.ollama.model
    d_think, d_predict, d_ctx = _defaults_for(eff_model)
    eff_think = d_think if think is None else parse_think(think)
    eff_predict = num_predict or d_predict
    kw = dict(
        system=system,
        model=eff_model,
        num_ctx=num_ctx or d_ctx,
        timeout=timeout,
    )
    try:
        return _chat_once(prompt, think=eff_think, num_predict=eff_predict, **kw)
    except OllamaTruncated as e:
        bigger = max(2 * eff_predict, 65536)
        print(f"papermine: {e} Retrying once with num_predict={bigger} "
              f"(think={eff_think!r} unchanged).", file=sys.stderr)
        return _chat_once(prompt, think=eff_think, num_predict=bigger, **kw)


def _defaults_for(model: str) -> tuple[Any, int, int]:
    """(think, num_predict, num_ctx) defaults for ``model``."""
    m = CFG.models
    if model in (m.summarize, m.screen):
        return m.think, m.num_predict, m.num_ctx
    o = CFG.ollama
    return o.think, o.num_predict, o.num_ctx


_REPAIR_SYSTEM = (
    "You repair malformed JSON. Output only the corrected JSON value — no prose, "
    "no code fences, no comments."
)


def _expected_type(expected: Any) -> Optional[type]:
    if expected is None:
        return None
    if expected in (dict, list):
        return expected
    names = {"dict": dict, "object": dict, "list": list, "array": list}
    if isinstance(expected, str) and expected.lower() in names:
        return names[expected.lower()]
    raise ValueError(f"expected must be dict, list or None, not {expected!r}")


def chat_json(prompt: str, *, system: Optional[str] = None, expected: Any = None,
              repair: bool = True, **kw) -> Any:
    """Chat and parse the reply as JSON (fences, prose and ``<think>`` tolerated).

    ``expected`` (``dict`` or ``list``) is the required top-level type. On a
    parse/type failure and ``repair=True``, ONE repair call asks the same model
    to return only valid JSON of that type. Raises :class:`OllamaJSONError`
    (an :class:`OllamaError`) if that fails too; truncation raises
    :class:`OllamaTruncated` and is never "repaired".
    """
    exp = _expected_type(expected)
    reply = chat(prompt, system=system, **kw)
    try:
        return _extract_json(reply.content, exp)
    except OllamaJSONError:
        if not repair:
            raise
    kind = {dict: "a JSON object", list: "a JSON array"}.get(exp, "valid JSON")
    repair_prompt = (
        f"The text below was supposed to be {kind} but it is not valid JSON "
        f"(or not of that type). Return ONLY {kind} with the same content, "
        "fixing syntax (quotes, commas, brackets, escapes) and dropping any prose. "
        "Do not add new information.\n\nTEXT:\n" + reply.content[:400_000]
    )
    # Same model AND same think level as the original call (never lowered).
    rk = {k: kw[k] for k in ("model", "think", "num_predict", "num_ctx", "timeout")
          if k in kw}
    fixed = chat(repair_prompt, system=_REPAIR_SYSTEM, **rk)
    return _extract_json(fixed.content, exp)


# --------------------------------------------------------------------------- JSON parsing
_THINK_TAG = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"```[ \t]*([A-Za-z0-9_-]*)[ \t]*\n?(.*?)```", re.S)
_MAX_CANDIDATES = 400


def _type_ok(v: Any, exp: Optional[type]) -> bool:
    if exp is None:
        return isinstance(v, (dict, list))
    return isinstance(v, exp)


def _coerce_type(v: Any, exp: Optional[type]) -> Any:
    """Unwrap the common wrapper shapes: {"items": [...]} for a list, [{...}] for a dict."""
    if exp is list and isinstance(v, dict):
        lists = [x for x in v.values() if isinstance(x, list)]
        if len(lists) == 1:
            return lists[0]
    if exp is dict and isinstance(v, list) and len(v) == 1 and isinstance(v[0], dict):
        return v[0]
    return v


def _top_level_starts(text: str):
    """Indices of '{' / '[' that open a bracket at nesting depth 0.

    Strings are tracked only inside brackets, so quotes in surrounding prose do
    not confuse the scan; this keeps us from returning an inner fragment of a
    truncated outer value.
    """
    depth, in_str, esc = 0, False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"' and depth > 0:
            in_str = True
        elif ch in "{[":
            if depth == 0:
                yield i
            depth += 1
        elif ch in "}]" and depth > 0:
            depth -= 1


def _scan(text: str, exp: Optional[type]) -> tuple[bool, Any]:
    dec = json.JSONDecoder()
    # Pass 1: values that start at bracket depth 0 (skips inner fragments).
    for n, i in enumerate(_top_level_starts(text)):
        if n >= _MAX_CANDIDATES:
            break
        try:
            v, _ = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            continue
        v = _coerce_type(v, exp)
        if _type_ok(v, exp):
            return True, v
    # Pass 2 (prose with unbalanced brackets before the JSON): any start whose
    # value runs to the end of the text, followed by bracket/quote-free prose.
    tried = 0
    for i, ch in enumerate(text):
        if ch not in "{[":
            continue
        tried += 1
        if tried > _MAX_CANDIDATES:
            break
        try:
            v, end = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            continue
        rest = text[end:]
        if any(c in rest for c in '{}[]"'):
            continue
        v = _coerce_type(v, exp)
        if _type_ok(v, exp):
            return True, v
    return False, None


def _extract_json(text: str, expected: Any = None) -> Any:
    """Parse an LLM reply as JSON of the expected top-level type.

    Order: whole text → each fenced block → depth-0 ``{``/``[`` positions with
    ``raw_decode`` (trailing prose ignored) → a conservative tail fallback.
    Raises :class:`OllamaJSONError` if nothing of the right type is found.
    """
    exp = _expected_type(expected)
    text = _THINK_TAG.sub("", text or "").strip()
    candidates = [text]
    candidates += [m.group(2).strip() for m in _FENCE.finditer(text)]
    for cand in candidates:
        try:
            v = _coerce_type(json.loads(cand), exp)
        except json.JSONDecodeError:
            continue
        if _type_ok(v, exp) or (exp is None and cand is text):
            return v
    for cand in candidates[1:] + [text]:
        ok, v = _scan(cand, exp)
        if ok:
            return v
    want = {dict: "object", list: "array"}.get(exp, "value")
    raise OllamaJSONError(f"model reply is not a valid JSON {want}: {text[:160]!r}",
                          text=text)


def healthcheck(model: Optional[str] = None) -> str:
    """Quick round-trip; returns the model's short reply or raises OllamaError."""
    r = chat("Reply with exactly: OK", model=model, num_predict=2000, timeout=120)
    return r.content
