"""Gemma (``gemma4:31b``) client over the Ollama Cloud API.

All semantic/summarization/reasoning calls in papermine go through here — we do
NOT use the Anthropic/Claude API. Thinking is enabled at the configured level
(default ``high``); because thinking tokens share the ``num_predict`` budget,
that budget is set generously in config so the visible answer isn't starved.

Endpoint: ``POST {host}/api/chat`` with ``Authorization: Bearer <key>``.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..config import CFG

try:
    import fcntl  # POSIX only; concurrency guard degrades to no-op elsewhere
except ImportError:  # pragma: no cover
    fcntl = None


class OllamaError(RuntimeError):
    """User-facing, recoverable LLM failure."""


class _CloudSlot:
    """Cross-process semaphore over the shared cloud-model slots.

    Ollama Cloud caps how many models you may run at once (plan limit). This
    file-lock semaphore ensures ALL papermine processes together hold at most
    ``CFG.ollama.max_concurrency`` in-flight Gemma requests, so papermine never
    consumes more than its share and leaves the rest for your other projects.
    The lock is held only for the duration of one request.
    """

    def __init__(self, n: int):
        self.n = max(1, int(n))
        self.dir = CFG.storage_root / ".locks"
        self._fh = None

    def __enter__(self):
        if fcntl is None:
            return self
        self.dir.mkdir(parents=True, exist_ok=True)
        while True:
            for i in range(self.n):
                fh = open(self.dir / f"gemma_slot{i}.lock", "w")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._fh = fh
                    return self
                except OSError:
                    fh.close()
            time.sleep(0.5)  # all slots busy — wait and retry

    def __exit__(self, *exc):
        if self._fh is not None:
            fcntl.flock(self._fh, fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None
        return False


@dataclass
class LLMReply:
    content: str
    thinking: str
    eval_count: int
    done_reason: str


def _post(path: str, payload: dict, *, timeout: int, retries: int = 3) -> dict:
    url = CFG.ollama.host.rstrip("/") + path
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {CFG.ollama.api_key}",
        "Content-Type": "application/json",
    }
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            # Hold a cloud slot only while the request is actually in flight.
            with _CloudSlot(CFG.ollama.max_concurrency):
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:200]
            if e.code in (429, 500, 502, 503, 504):
                last = OllamaError(f"Ollama {e.code}: {detail}")
                time.sleep(min(30, 5 * (attempt + 1)))
                continue
            if e.code in (401, 403):
                raise OllamaError(
                    "Ollama auth failed — check [ollama].api_key in config.local.toml "
                    "(or OLLAMA_API_KEY)."
                )
            raise OllamaError(f"Ollama {e.code}: {detail}")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = OllamaError(f"Ollama request failed: {e}")
            time.sleep(min(20, 3 * (attempt + 1)))
    raise last or OllamaError("Ollama request failed after retries")


def chat(
    prompt: str,
    *,
    system: Optional[str] = None,
    num_predict: Optional[int] = None,
    num_ctx: Optional[int] = None,
    timeout: int = 600,
) -> LLMReply:
    """Single-turn chat with Gemma. Returns visible content (thinking stripped out)."""
    if not CFG.ollama.api_key:
        raise OllamaError(
            "No Ollama API key configured. Set [ollama].api_key in config.local.toml "
            "or the OLLAMA_API_KEY env var."
        )
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": CFG.ollama.model,
        "messages": messages,
        "stream": False,
        "options": {
            "num_ctx": num_ctx or CFG.ollama.num_ctx,
            "num_predict": num_predict or CFG.ollama.num_predict,
        },
    }
    if CFG.ollama.think:
        payload["think"] = CFG.ollama.think

    data = _post("/api/chat", payload, timeout=timeout)
    msg = data.get("message", {}) or {}
    reply = LLMReply(
        content=(msg.get("content") or "").strip(),
        thinking=(msg.get("thinking") or "").strip(),
        eval_count=int(data.get("eval_count") or 0),
        done_reason=data.get("done_reason", ""),
    )
    if not reply.content and reply.done_reason == "length":
        raise OllamaError(
            "Model hit the token limit while thinking and produced no answer. "
            "Increase [ollama].num_predict."
        )
    if not reply.content:
        raise OllamaError("Model returned an empty response.")
    return reply


def chat_json(prompt: str, *, system: Optional[str] = None, **kw) -> object:
    """Chat and parse the reply as JSON, tolerating ```json fences and prose."""
    reply = chat(prompt, system=system, **kw)
    return _extract_json(reply.content)


def _extract_json(text: str) -> object:
    text = text.strip()
    if "```" in text:  # strip code fences
        start = text.find("```")
        fence = text[start + 3 :]
        if fence[:4].lower() == "json":
            fence = fence[4:]
        end = fence.find("```")
        if end != -1:
            text = fence[:end].strip()
    # Fall back to the outermost {...} or [...] span.
    for open_c, close_c in (("{", "}"), ("[", "]")):
        i, j = text.find(open_c), text.rfind(close_c)
        if 0 <= i < j:
            try:
                return json.loads(text[i : j + 1])
            except json.JSONDecodeError:
                continue
    return json.loads(text)  # let it raise with a clear error


def healthcheck() -> str:
    """Quick round-trip; returns the model's short reply or raises OllamaError."""
    r = chat("Reply with exactly: OK", num_predict=2000, timeout=120)
    return r.content
