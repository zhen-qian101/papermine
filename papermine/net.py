"""Polite stdlib HTTP client shared by every network source.

Features
--------
* **Per-host minimum interval** between request starts, enforced across threads
  in this process (``HOST_INTERVALS``; Semantic Scholar is faster with a key).
* **Retries** on 429 / 5xx / transport errors with ``Retry-After`` (or
  OpenReview's ``RateLimit-Reset``) and exponential backoff with jitter.
* **Circuit breaker**: after ``BREAKER_THRESHOLD`` consecutive *failed calls*
  to one host (a call fails when its retries are exhausted) further calls raise
  :class:`CircuitOpenError` until ``BREAKER_COOLDOWN`` seconds have passed.
* **Conditional-GET disk cache** (``cache=True``): bodies live gzip-compressed
  under ``CFG.cache_dir/http`` keyed by ``sha1(url)``; ``ETag`` /
  ``Last-Modified`` are replayed and a 304 returns the cached body. If the
  network fails and a cached copy exists, the stale copy is returned.
* :func:`download_file`: streamed download to a temp file + atomic rename,
  ``%PDF-`` sniffing, CRC32 verification, and skip-if-already-valid.

Bot challenges (e.g. OpenReview's Cloudflare Turnstile, HTTP 403
``ChallengeRequiredError``) are never worked around: they raise
:class:`ChallengeRequired` and callers give up gracefully.
"""

from __future__ import annotations

import email.utils
import gzip
import hashlib
import http.client
import json
import logging
import os
import random
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Callable, Optional

from .config import CFG

log = logging.getLogger("papermine.net")

DEFAULT_UA = "papermine/0.3 (+https://github.com/zhen-qian101/papermine)"

# Minimum seconds between request *starts* per host (in-process, all threads).
HOST_INTERVALS: dict[str, float] = {
    "aclanthology.org": 1.5,
    "arxiv.org": 3.0,
    "export.arxiv.org": 3.0,
    "api.openalex.org": 0.12,
    "api.semanticscholar.org": 3.0,   # 1.0 when an S2 API key is configured
    "api2.openreview.net": 3.2,       # /notes/search allows 20 req/min
    "raw.githubusercontent.com": 0.2,
}
DEFAULT_INTERVAL = 1.0
S2_HOST = "api.semanticscholar.org"
S2_KEYED_INTERVAL = 1.0

RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
GONE_STATUS = {404, 410}
BACKOFF_BASE = 2.0        # seconds; attempt i waits BACKOFF_BASE * 2**i (+ jitter)
BACKOFF_MAX = 300.0       # cap for any single wait (also caps Retry-After)
BREAKER_THRESHOLD = 5     # consecutive failed calls per host before opening
BREAKER_COOLDOWN = 300.0  # seconds the breaker stays open

_SECRET_PARAMS = {"api_key", "apikey", "key", "token", "access_token", "password"}


# ----------------------------------------------------------------- errors
class NetError(RuntimeError):
    """Any network failure that the caller should treat as 'source unavailable'."""


class HTTPStatusError(NetError):
    """A non-retryable HTTP status (e.g. 400, 401, 403)."""

    def __init__(self, status: int, url: str, body: bytes = b""):
        self.status = status
        self.url = url
        self.body = body
        super().__init__(f"HTTP {status} for {redact(url)}")


class ChallengeRequired(HTTPStatusError):
    """The server demands an interactive bot challenge. Never bypassed."""


class CircuitOpenError(NetError):
    """Too many consecutive failures for this host; calls are short-circuited."""


# ----------------------------------------------------------------- helpers
def redact(url: str) -> str:
    """Drop secret-looking query parameters (api_key=...) from a URL for logs/caches."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if not parts.query:
        return url
    q = [(k, ("***" if k.lower() in _SECRET_PARAMS else v))
         for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))


def with_params(url: str, params: Optional[dict] = None) -> str:
    """Append ``params`` (None values dropped) to ``url``'s query string."""
    if not params:
        return url
    clean = {k: v for k, v in params.items() if v is not None}
    if not clean:
        return url
    sep = "&" if urllib.parse.urlsplit(url).query else "?"
    return url + sep + urllib.parse.urlencode(clean, doseq=True)


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def s2_api_key() -> str:
    """Semantic Scholar key from config/env ('' when unset). Never log it."""
    return (getattr(CFG, "s2_api_key", "") or os.environ.get("S2_API_KEY", "") or "").strip()


_overrides: set[str] = set()


def host_interval(host: str) -> float:
    """Minimum seconds between request starts for ``host``."""
    host = host.lower()
    if host == S2_HOST and s2_api_key() and host not in _overrides:
        return S2_KEYED_INTERVAL
    return HOST_INTERVALS.get(host, DEFAULT_INTERVAL)


def set_interval(host: str, seconds: float) -> None:
    """Override one host's minimum interval (tests, or a user with a faster quota)."""
    HOST_INTERVALS[host.lower()] = float(seconds)
    _overrides.add(host.lower())


def user_agent() -> str:
    return getattr(CFG, "user_agent", None) or DEFAULT_UA


def cache_root() -> Path:
    """Directory of the HTTP disk cache (``CFG.cache_dir/http``)."""
    base = getattr(CFG, "cache_dir", None) or (Path(CFG.storage_root) / "cache")
    return Path(base) / "http"


# ----------------------------------------------------------------- rate limit + breaker
_lock = threading.Lock()
_next_slot: dict[str, float] = {}
_fail_count: dict[str, int] = {}
_open_until: dict[str, float] = {}


def reset() -> None:
    """Forget all rate-limit and circuit-breaker state (tests)."""
    with _lock:
        _next_slot.clear()
        _fail_count.clear()
        _open_until.clear()


def _wait_turn(host: str) -> None:
    """Block until this host's next request slot (slots are reserved under a lock,
    so concurrent threads are serialised at the configured interval)."""
    interval = host_interval(host)
    with _lock:
        now = time.monotonic()
        slot = max(now, _next_slot.get(host, 0.0))
        _next_slot[host] = slot + interval
    delay = slot - now
    if delay > 0:
        time.sleep(delay)


def _push_back(host: str, seconds: float) -> None:
    """After a 429/Retry-After, make every thread wait at least ``seconds`` for this host."""
    with _lock:
        _next_slot[host] = max(_next_slot.get(host, 0.0), time.monotonic() + seconds)


def _check_breaker(host: str) -> None:
    with _lock:
        until = _open_until.get(host, 0.0)
    if until and time.monotonic() < until:
        raise CircuitOpenError(
            f"circuit open for {host}: {_fail_count.get(host, 0)} consecutive failures; "
            f"retry in {until - time.monotonic():.0f}s")


def _record(host: str, ok: bool) -> None:
    with _lock:
        if ok:
            _fail_count[host] = 0
            _open_until.pop(host, None)
            return
        n = _fail_count.get(host, 0) + 1
        _fail_count[host] = n
        if n >= BREAKER_THRESHOLD:
            _open_until[host] = time.monotonic() + BREAKER_COOLDOWN
            log.warning("circuit breaker opened for %s after %d consecutive failures", host, n)


def _retry_after(headers) -> Optional[float]:
    """Seconds to wait from Retry-After (delta or HTTP date) or RateLimit-Reset."""
    if headers is None:
        return None
    ra = headers.get("Retry-After")
    if ra:
        ra = ra.strip()
        try:
            return max(0.0, float(ra))
        except ValueError:
            try:
                dt = email.utils.parsedate_to_datetime(ra)
                return max(0.0, dt.timestamp() - time.time())
            except (TypeError, ValueError, IndexError):
                pass
    rr = headers.get("RateLimit-Reset")
    if rr:
        try:
            return max(0.0, float(rr)) + 1.0
        except ValueError:
            pass
    return None


def _backoff(attempt: int, base: float) -> float:
    return min(BACKOFF_MAX, base * (2 ** attempt)) * (1.0 + 0.25 * random.random())


def _is_challenge(status: int, body: bytes, final_url: str = "") -> bool:
    if "/challenge" in urllib.parse.urlsplit(final_url or "").path:
        return True
    if status != 403:
        return False
    head = body[:4000].lower()
    return (b"challengerequired" in head or b"challenge verification" in head
            or b"turnstile" in head or b"cf-chl" in head)


_TRANSIENT = (urllib.error.URLError, http.client.HTTPException, ConnectionError,
              TimeoutError, socket.timeout, ssl.SSLError, OSError)


def _request(url: str, *, method: str, data: Optional[bytes], headers: dict,
             timeout: float, retries: int, backoff: float,
             consume: Callable[[Any], Any]) -> tuple[Optional[int], Any, Any]:
    """Core retry loop. Returns ``(status, response_headers, consume(resp))``;
    ``(None, None, None)`` for 404/410; ``(304, headers, None)`` for Not Modified.
    Raises NetError subclasses on persistent or non-retryable failure."""
    host = host_of(url)
    _check_breaker(host)
    last_err: Optional[BaseException] = None
    attempts = max(1, retries)
    for attempt in range(attempts):
        _wait_turn(host)
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                final = resp.geturl() or url
                if _is_challenge(resp.status, b"", final):
                    _record(host, True)
                    raise ChallengeRequired(403, url)
                result = consume(resp)
                _record(host, True)
                return resp.status, resp.headers, result
        except urllib.error.HTTPError as e:
            status = e.code
            if status == 304:
                _record(host, True)
                return 304, e.headers, None
            if status in GONE_STATUS:
                _record(host, True)
                return None, e.headers, None
            try:
                body = e.read() or b""
            except Exception:  # noqa: BLE001
                body = b""
            if status in RETRY_STATUS:
                wait = _retry_after(e.headers)
                wait = min(BACKOFF_MAX, wait) if wait is not None else _backoff(attempt, backoff)
                last_err = HTTPStatusError(status, url, body[:2000])
                if attempt + 1 < attempts:
                    log.log(logging.WARNING if wait >= 30 else logging.INFO,
                            "HTTP %s from %s; retry %d/%d in %.1fs",
                            status, host, attempt + 1, attempts - 1, wait)
                    _push_back(host, wait)
                continue
            _record(host, True)  # the host answered definitively; not a host failure
            if _is_challenge(status, body, e.geturl() or ""):
                raise ChallengeRequired(status, url, body[:2000]) from None
            raise HTTPStatusError(status, url, body[:2000]) from None
        except ChallengeRequired:
            raise
        except _TRANSIENT as e:  # network trouble: retry with backoff
            last_err = e
            if attempt + 1 < attempts:
                wait = _backoff(attempt, backoff)
                log.info("%s for %s; retry %d/%d in %.1fs",
                         type(e).__name__, host, attempt + 1, attempts - 1, wait)
                _push_back(host, wait)
    _record(host, False)
    raise NetError(f"giving up on {redact(url)} after {attempts} attempt(s): {last_err}")


def _decode_body(resp) -> bytes:
    raw = resp.read()
    enc = (resp.headers.get("Content-Encoding") or "").lower()
    if enc == "gzip" or (enc == "" and raw[:2] == b"\x1f\x8b" and
                         "gzip" in (resp.headers.get("Content-Type") or "")):
        try:
            return gzip.decompress(raw)
        except (OSError, EOFError):
            return raw
    if enc == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


# ----------------------------------------------------------------- disk cache
def _cache_files(url: str) -> tuple[Path, Path]:
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()
    d = cache_root() / key[:2]
    return d / f"{key}.json", d / f"{key}.body.gz"


def _cache_read(url: str) -> tuple[Optional[dict], Optional[bytes]]:
    meta_p, body_p = _cache_files(url)
    try:
        meta = json.loads(meta_p.read_text("utf-8"))
        body = gzip.decompress(body_p.read_bytes())
        return meta, body
    except (OSError, ValueError, EOFError):
        return None, None


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _cache_write(url: str, body: bytes, headers) -> None:
    meta_p, body_p = _cache_files(url)
    meta = {
        "url": redact(url),
        "etag": headers.get("ETag") if headers is not None else None,
        "last_modified": headers.get("Last-Modified") if headers is not None else None,
        "stored_at": time.time(),
        "size": len(body),
    }
    try:
        _atomic_write(body_p, gzip.compress(body, compresslevel=6))
        _atomic_write(meta_p, json.dumps(meta).encode("utf-8"))
    except OSError as e:
        log.warning("could not write HTTP cache for %s: %s", redact(url), e)


def _cache_touch(url: str, meta: dict, headers) -> None:
    meta = dict(meta)
    meta["stored_at"] = time.time()
    if headers is not None:
        meta["etag"] = headers.get("ETag") or meta.get("etag")
        meta["last_modified"] = headers.get("Last-Modified") or meta.get("last_modified")
    try:
        _atomic_write(_cache_files(url)[0], json.dumps(meta).encode("utf-8"))
    except OSError:
        pass


def cached_age(url: str) -> Optional[float]:
    """Seconds since ``url`` was stored/validated in the disk cache (None if absent)."""
    meta, _ = _cache_read(url)
    return None if meta is None else max(0.0, time.time() - float(meta.get("stored_at", 0)))


# ----------------------------------------------------------------- public API
def fetch(url: str, *, method: str = "GET", data: Any = None, headers: Optional[dict] = None,
          timeout: float = 60, retries: int = 5, cache: bool = False, accept_gzip: bool = True,
          params: Optional[dict] = None, ttl: Optional[float] = None,
          backoff: float | None = None) -> Optional[bytes]:
    """HTTP request → response body bytes, or ``None`` on 404/410.

    ``data``: bytes/str body, or a dict/list (sent as JSON; implies POST).
    ``cache=True`` (GET only): conditional GET against the disk cache; a 304
    returns the cached body. ``ttl`` (seconds, extension): serve a cached body
    younger than ``ttl`` without any request. ``params`` (extension) are
    appended to the URL. ``backoff`` (extension) is the base backoff seconds.
    Raises :class:`NetError` (or a subclass) on persistent failure.
    """
    url = with_params(url, params)
    hdrs = {"User-Agent": user_agent()}
    if accept_gzip:
        hdrs["Accept-Encoding"] = "gzip"
    body: Optional[bytes] = None
    if data is not None:
        if isinstance(data, (dict, list)):
            body = json.dumps(data).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif isinstance(data, str):
            body = data.encode("utf-8")
        else:
            body = bytes(data)
        if method.upper() == "GET":
            method = "POST"
    if headers:
        hdrs.update(headers)
    method = method.upper()
    use_cache = cache and method == "GET"

    meta, cached = (_cache_read(url) if use_cache else (None, None))
    if cached is not None and ttl is not None:
        if time.time() - float(meta.get("stored_at", 0)) < ttl:
            return cached
    if cached is not None:
        if meta.get("etag"):
            hdrs["If-None-Match"] = meta["etag"]
        if meta.get("last_modified"):
            hdrs["If-Modified-Since"] = meta["last_modified"]

    try:
        status, rh, result = _request(
            url, method=method, data=body, headers=hdrs, timeout=timeout, retries=retries,
            backoff=BACKOFF_BASE if backoff is None else backoff, consume=_decode_body)
    except ChallengeRequired:
        raise
    except NetError as e:
        if cached is not None:
            log.warning("network failed for %s (%s); using cached copy", redact(url), e)
            return cached
        raise
    if status == 304:
        if cached is None:  # 304 to a request we did not make conditional
            raise NetError(f"unexpected 304 without a cached body for {redact(url)}")
        _cache_touch(url, meta, rh)
        return cached
    if status is None:
        return None
    if use_cache and result is not None:
        _cache_write(url, result, rh)
    return result


def fetch_json(url: str, **kw) -> Any:
    """:func:`fetch` + JSON decode. Returns None on 404. Sends ``Accept: application/json``."""
    headers = {"Accept": "application/json", **(kw.pop("headers", None) or {})}
    raw = fetch(url, headers=headers, **kw)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise NetError(f"invalid JSON from {redact(url)}: {e}") from None


def fetch_text(url: str, **kw) -> Optional[str]:
    """:func:`fetch` decoded as UTF-8 (replacement on errors). None on 404."""
    raw = fetch(url, **kw)
    return None if raw is None else raw.decode("utf-8", "replace")


def _file_crc32(path: Path) -> int:
    crc = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            crc = zlib.crc32(chunk, crc)
    return crc & 0xFFFFFFFF


def _looks_pdf(head: bytes) -> bool:
    return b"%PDF-" in head[:1024]


def _crc_matches(actual: int, expected: str) -> bool:
    try:
        return actual == int(expected.strip().lower().removeprefix("0x"), 16)
    except (ValueError, AttributeError):
        return False


def file_is_valid(path: Path, *, expect_pdf: bool = True, crc32: Optional[str] = None) -> bool:
    """True when ``path`` exists, is non-empty, sniffs as PDF (if expected) and
    matches ``crc32`` (if given)."""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        if expect_pdf:
            with open(path, "rb") as f:
                if not _looks_pdf(f.read(1024)):
                    return False
        if crc32 and not _crc_matches(_file_crc32(path), crc32):
            return False
        return True
    except OSError:
        return False


def download_file(url: str, dest: Path, *, expect_pdf: bool = True, crc32: Optional[str] = None,
                  timeout: float = 120, retries: int = 4) -> Optional[Path]:
    """Download ``url`` to ``dest`` atomically. Returns ``dest`` or None.

    Skips the request when ``dest`` already exists and is valid. Streams into a
    temp file in the same directory, checks the ``%PDF-`` magic (when
    ``expect_pdf``) and the CRC32 (when given, hex like ``'96890ff2'``), then
    ``os.replace``-s it into place. Returns None (and leaves no partial file) on
    404, non-PDF bodies, CRC mismatch, or network failure.
    """
    dest = Path(dest)
    if file_is_valid(dest, expect_pdf=expect_pdf, crc32=crc32):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.part")

    def consume(resp) -> tuple[int, bytes, int]:
        crc, head, n = 0, b"", 0
        with open(tmp, "wb") as f:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                if len(head) < 1024:
                    head += chunk[: 1024 - len(head)]
                crc = zlib.crc32(chunk, crc)
                n += len(chunk)
                f.write(chunk)
        return crc & 0xFFFFFFFF, head, n

    hdrs = {"User-Agent": user_agent()}
    if expect_pdf:
        hdrs["Accept"] = "application/pdf,*/*;q=0.5"
    try:
        status, _, result = _request(url, method="GET", data=None, headers=hdrs,
                                     timeout=timeout, retries=retries,
                                     backoff=BACKOFF_BASE, consume=consume)
    except NetError as e:
        log.warning("download failed for %s: %s", redact(url), e)
        _unlink(tmp)
        return None
    if status is None or result is None:
        _unlink(tmp)
        return None
    crc, head, size = result
    if size == 0 or (expect_pdf and not _looks_pdf(head)):
        log.warning("not a PDF: %s", redact(url))
        _unlink(tmp)
        return None
    if crc32 and not _crc_matches(crc, crc32):
        log.warning("CRC32 mismatch for %s: expected %s, got %08x (PDF revised? re-ingest metadata)",
                    redact(url), crc32, crc)
        _unlink(tmp)
        return None
    os.replace(tmp, dest)
    return dest


def _unlink(p: Path) -> None:
    try:
        p.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass

