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
* For those glm models :func:`chat` refuses (raises :class:`OllamaError`, sends
  nothing) any effective think other than ``"high"`` or ``"max"`` — booleans,
  ``"xhigh"``, ``"medium"``, ``"low"`` and None included (:data:`GLM_THINK`).
* Ollama's ``format`` JSON schema is not enforced by every cloud model, so
  :func:`chat_json` parses robustly (:func:`_extract_json`), checks the expected
  top-level type and makes ONE repair call on failure. When a list is expected,
  an array of objects wins over bracketed indices in prose before it (an empty
  array never does: it is the answer only when it comes first).
* Transient network failures (HTTP 429/5xx, dropped connections, short reads,
  timeouts) are retried with backoff, honouring ``Retry-After``.
* A cross-process file-lock semaphore (:class:`_CloudSlot`) keeps at most
  ``CFG.ollama.max_concurrency`` requests in flight across ALL papermine
  processes of this user, whatever their storage root.
* The bearer key is only ever sent over https (or to a loopback host).
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import ipaddress
import json
import os
import re
import sys
import threading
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


class SlotWaitCancelled(OllamaError):
    """A slot-wait hook gave up waiting for the shared cloud slot (nothing was sent)."""


_SLOT_HOOK = threading.local()


@contextlib.contextmanager
def slot_wait_hook(fn):
    """While active in this thread, a request that waits for the shared cloud slot
    calls ``fn(waited_seconds)`` about once a second. ``fn`` may report the wait
    (the live engine emits ``waiting_slot``) or raise :class:`SlotWaitCancelled`
    to give up; the request then raises it without sending anything."""
    prev = getattr(_SLOT_HOOK, "fn", None)
    _SLOT_HOOK.fn = fn
    try:
        yield
    finally:
        _SLOT_HOOK.fn = prev


class _CloudSlot:
    """Cross-process semaphore over the shared cloud-model slots.

    Ollama Cloud caps how many models you may run at once (plan limit). This
    file-lock semaphore ensures ALL papermine processes of this user together
    hold at most ``CFG.ollama.max_concurrency`` in-flight requests to the
    configured host, leaving the rest of the plan for other projects. Locks
    live in a per-user directory (see :func:`_lock_dir`), named by a hash of
    the host, so processes with different storage roots still share them. The
    lock is held only for the duration of one request.

    **First come, first served.** A process that releases the slot and asks
    again a few milliseconds later would otherwise always beat a process that
    is polling for it (a long ``pm summarize`` or full screening would starve
    the live-search runner). Every waiter therefore drops a ticket file
    ``queue_<host>_<time_ns>_<pid>_<thread>.wait``; only the ``n`` oldest live
    tickets may try the locks. Tickets are refreshed while waiting; a ticket
    whose process is gone, or that was not refreshed for :attr:`STALE` seconds,
    is removed by the next waiter. If tickets cannot be written the slot falls
    back to plain polling.
    """

    WARN_AFTER = 60.0   # seconds of waiting before telling the user
    POLL = 0.2          # seconds between lock attempts
    REFRESH = 5.0       # seconds between ticket mtime refreshes
    STALE = 30.0        # a ticket not refreshed for this long is dead
    HOOK_EVERY = 1.0    # seconds between slot_wait_hook calls while waiting

    def __init__(self, n: int):
        self.n = max(1, int(n))
        self.dir = _lock_dir()
        self.tag = hashlib.sha1(CFG.ollama.host.encode("utf-8")).hexdigest()[:10]
        self._fh = None

    # ------------------------------------------------------------ tickets
    def _new_ticket(self) -> Optional[Path]:
        t = self.dir / (f"queue_{self.tag}_{time.time_ns():020d}_{os.getpid()}"
                        f"_{threading.get_ident()}.wait")
        try:
            t.touch()
            return t
        except OSError:
            return None

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if pid == os.getpid():
            return True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return True
        return True

    def _my_turn(self, ticket: Path) -> bool:
        """True if ``ticket`` is among the ``n`` oldest live tickets."""
        now = time.time()
        live = []
        for t in self.dir.glob(f"queue_{self.tag}_*.wait"):
            if t != ticket:
                try:
                    pid = int(t.name.split("_")[3])
                    stale = now - t.stat().st_mtime > self.STALE or not self._pid_alive(pid)
                except (ValueError, IndexError, OSError):
                    stale = True
                if stale:
                    try:
                        t.unlink()
                    except OSError:
                        pass
                    continue
            live.append(t.name)
        live.sort()
        try:
            return live.index(ticket.name) < self.n
        except ValueError:          # our ticket vanished (cleaned by someone): just try
            return True

    def _try_locks(self) -> bool:
        for i in range(self.n):
            path = self.dir / f"cloud_{self.tag}_slot{i}.lock"
            fh = open(path, "w")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fh = fh
                return True
            except OSError as e:
                fh.close()
                if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                    raise OllamaError(f"cannot lock {path}: {e}") from e
        return False

    def __enter__(self):
        if fcntl is None:
            return self
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise OllamaError(f"cannot create lock directory {self.dir}: {e}") from e
        started = time.monotonic()
        next_warn = started + self.WARN_AFTER
        ticket = self._new_ticket()
        next_refresh = started + self.REFRESH
        next_hook = started
        hook = getattr(_SLOT_HOOK, "fn", None)
        try:
            while True:
                if (ticket is None or self._my_turn(ticket)) and self._try_locks():
                    return self
                now = time.monotonic()
                if hook is not None and now >= next_hook:
                    next_hook = now + self.HOOK_EVERY
                    hook(now - started)     # may raise SlotWaitCancelled (ticket removed below)
                if ticket is not None and now >= next_refresh:
                    try:
                        os.utime(ticket)
                    except OSError:         # removed as stale (e.g. after a suspend): re-queue
                        ticket = self._new_ticket()
                    next_refresh = now + self.REFRESH
                if now >= next_warn:
                    print(f"papermine: waiting {now - started:.0f}s for an Ollama cloud slot "
                          f"(max_concurrency={self.n})...", file=sys.stderr)
                    next_warn = now + self.WARN_AFTER
                time.sleep(self.POLL)
        finally:
            if ticket is not None:
                try:
                    ticket.unlink()
                except OSError:
                    pass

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
# The only thinking efforts the user allows for the glm pipeline models. Boolean
# true lets glm run away (empty answers); lower levels lose quality; "xhigh" is
# not one of the two levels the user signed off.
GLM_THINK = ("max", "high")


def _is_glm_model(model: str) -> bool:
    """True for the glm pipeline models (``CFG.models.summarize`` / ``screen``)."""
    m = CFG.models
    return bool(model) and model in (m.summarize, m.screen)


def check_think(model: str, think: Any) -> None:
    """Raise :class:`OllamaError` when ``think`` is not allowed for ``model``.

    For the glm pipeline models only ``"high"`` and ``"max"`` (exact strings)
    pass; every other model is unrestricted.
    """
    if _is_glm_model(model) and not (isinstance(think, str) and think in GLM_THINK):
        raise OllamaError(
            f"Refusing to call {model} with think={think!r}: the glm pipeline models must "
            "run with thinking \"max\" or \"high\" (never a boolean, \"xhigh\", \"medium\" or "
            "\"low\"). Set [models].think / PM_MODEL_THINK to \"max\" or \"high\", or pass "
            "think=\"max\"."
        )


def _chat_once(prompt: str, *, system: Optional[str], model: str, think: bool | str,
               num_predict: int, num_ctx: int, timeout: int) -> LLMReply:
    # Re-checked here because this is the one place that builds the payload:
    # a disallowed think level must never be sent, whoever calls this.
    check_think(model, think)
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

    For the glm pipeline models an effective think other than ``"high"`` /
    ``"max"`` raises :class:`OllamaError` before anything is sent
    (:func:`check_think`).
    """
    if not CFG.ollama.api_key:
        raise OllamaError(
            "No Ollama API key configured. Set [ollama].api_key in config.local.toml "
            "or the OLLAMA_API_KEY env var."
        )
    eff_model = model or CFG.ollama.model
    d_think, d_predict, d_ctx = _defaults_for(eff_model)
    try:
        eff_think = d_think if think is None else parse_think(think)
    except ValueError as e:              # e.g. think="maximum": a user-facing setting error
        raise OllamaError(str(e)) from None
    check_think(eff_model, eff_think)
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
        # A wrapper holds records ({"papers": [{...}]}) or is a lone empty list
        # ({"papers": []}). A single record's own list field (a scoring object's
        # "v": ["V1"]) is NOT a wrapper: unwrapping it returned variant ids.
        if len(lists) == 1 and (
                (lists[0] and all(isinstance(e, dict) for e in lists[0]))
                or (not lists[0] and len(v) == 1)):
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


def _records(v: Any) -> int:
    """How well a list fits ``expected=list`` (every caller wants an array of
    objects): 2 = it holds an object, 1 = empty, 0 = bare values only ("[1]")."""
    if any(isinstance(e, dict) for e in v):
        return 2
    return 0 if v else 1


def _scan(text: str, exp: Optional[type]) -> tuple[bool, Any]:
    """The first JSON value of type ``exp`` in ``text`` (prose around it ignored).

    When a list is expected and the first array holds bare values only, a later
    array holding objects wins: in "Papers [1] and [3] fit. [{...}]" the indices
    are prose, not the answer. Otherwise the first array is returned: an empty one
    found first is the answer ("[] (format: [{...}])" gives []), and one after the
    bare values is not ("Relevant: [2], [5]. []" gives [2], which
    ``live.score.check_reply`` rejects, so the batch is asked again)."""
    dec = json.JSONDecoder()
    first: list = []                          # list expected: the first array, bare values

    def take(v: Any) -> bool:                 # True: v is the answer, stop scanning
        v = _coerce_type(v, exp)
        if not _type_ok(v, exp):
            return False
        if exp is list and (_records(v) == 0 or (first and not v)):
            if not first:
                first.append(v)
            return False
        first[:] = [v]
        return True

    # Pass 1: values that start at bracket depth 0 (skips inner fragments).
    for n, i in enumerate(_top_level_starts(text)):
        if n >= _MAX_CANDIDATES:
            break
        try:
            v, _ = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            continue
        if take(v):
            return True, first[0]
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
        if take(v):
            return True, first[0]
    return (True, first[0]) if first else (False, None)


_OBJ_GAP = re.compile(r"\}(\s*)\{")


def _missing_commas(candidates: list[str], exp: Optional[type]) -> Any:
    """Last resort for arrays where glm left out the commas between objects
    (``}\\n{``, seen at think=max): insert them and parse again. A bare
    sequence of objects is wrapped in ``[...]``. Returns None if that fails."""
    for cand in candidates:
        fixed = _OBJ_GAP.sub(r"},\1{", cand)
        if fixed == cand:
            continue
        tries = [fixed]
        if fixed.lstrip().startswith("{"):
            tries.append("[" + fixed + "]")
        for t in tries:
            try:
                v = _coerce_type(json.loads(t), exp)
            except json.JSONDecodeError:
                continue
            if isinstance(v, list):
                return v
        ok, v = _scan(fixed, exp)
        if ok and isinstance(v, list) and (exp is not list or _records(v) == 2):
            return v
    return None


def _extract_json(text: str, expected: Any = None) -> Any:
    """Parse an LLM reply as JSON of the expected top-level type.

    Order: whole text → each fenced block → depth-0 ``{``/``[`` positions with
    ``raw_decode`` (trailing prose ignored) → a conservative tail fallback →
    arrays with missing commas between objects. When a list is expected and the
    reply is not one JSON value, the first array found is the answer unless it
    holds bare values only ("Papers [1] and [3] fit", indices in prose): then the
    first array holding objects found after it wins, and the bare one is returned
    only when there is none (an empty array after it does not win, see
    :func:`_scan`).
    Raises :class:`OllamaJSONError` if nothing of the right type is found.
    """
    exp = _expected_type(expected)
    text = _THINK_TAG.sub("", text or "").strip()
    candidates = [text]
    candidates += [m.group(2).strip() for m in _FENCE.finditer(text)]
    weak: list = []                     # list expected: the first array of bare values

    def answer(v: Any) -> bool:         # list expected: is v the answer, or look further?
        if _records(v) == 2 or (not v and not weak):
            return True
        if not weak and v:
            weak.append(v)
        return False

    for cand in candidates:
        try:
            v = _coerce_type(json.loads(cand), exp)
        except json.JSONDecodeError:
            continue
        if exp is list and isinstance(v, list) and cand is not text and not answer(v):
            continue                    # a fenced "[1]": look further first
        if _type_ok(v, exp) or (exp is None and cand is text):
            return v
    for cand in candidates[1:] + [text]:
        ok, v = _scan(cand, exp)
        if ok and (exp is not list or answer(v)):
            return v
    if exp in (list, None):
        v = _missing_commas(candidates[1:] + [text], exp)
        if v is not None:
            return v
    if weak:
        return weak[0]
    want = {dict: "object", list: "array"}.get(exp, "value")
    raise OllamaJSONError(f"model reply is not a valid JSON {want}: {text[:160]!r}",
                          text=text)


def healthcheck(model: Optional[str] = None) -> str:
    """Quick round-trip; returns the model's short reply or raises OllamaError."""
    r = chat("Reply with exactly: OK", model=model, num_predict=2000, timeout=120)
    return r.content
