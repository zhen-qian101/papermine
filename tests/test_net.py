"""Tests for papermine.net against a local http.server on 127.0.0.1 (no internet)."""

from __future__ import annotations

import gzip
import json
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from papermine import net

PDF = b"%PDF-1.4\n" + b"0123456789" * 500 + b"\n%%EOF\n"


class _State:
    def __init__(self):
        self.hits: dict[str, int] = {}
        self.times: list[tuple[str, float]] = []
        self.headers: dict[str, dict] = {}
        self.lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    state: _State

    def log_message(self, *a):  # silence
        pass

    def _count(self) -> int:
        path = self.path.split("?")[0]
        with self.state.lock:
            self.state.hits[path] = self.state.hits.get(path, 0) + 1
            self.state.times.append((path, time.monotonic()))
            self.state.headers[path] = dict(self.headers)
            return self.state.hits[path]

    def _send(self, code: int, body: bytes = b"", headers: dict | None = None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        n = self._count()
        p = self.path.split("?")[0]
        if p == "/ok":
            self._send(200, b"hello", {"Content-Type": "text/plain"})
        elif p == "/gzip":
            self._send(200, gzip.compress(b"compressed body"), {"Content-Encoding": "gzip"})
        elif p == "/flaky":
            if n <= 2:
                self._send(503, b"busy", {"Retry-After": "0"})
            else:
                self._send(200, b"finally")
        elif p == "/retry-after":
            if n == 1:
                self._send(429, b"slow down", {"Retry-After": "0.4"})
            else:
                self._send(200, b"thanks")
        elif p == "/always429":
            self._send(429, b"no")
        elif p == "/missing":
            self._send(404, b"nope")
        elif p == "/challenge":
            self._send(403, json.dumps({"name": "ChallengeRequiredError",
                                        "message": "Challenge verification required"}).encode(),
                       {"Content-Type": "application/json"})
        elif p == "/forbidden":
            self._send(403, b"forbidden")
        elif p == "/etag":
            if self.headers.get("If-None-Match") == '"v1"':
                self._send(304, b"", {"ETag": '"v1"'})
            else:
                self._send(200, b"etag body v1", {"ETag": '"v1"'})
        elif p == "/pdf":
            self._send(200, PDF, {"Content-Type": "application/pdf"})
        elif p == "/html":
            self._send(200, b"<html>not a pdf</html>", {"Content-Type": "text/html"})
        elif p == "/json":
            self._send(200, b'{"a": [1, 2]}', {"Content-Type": "application/json"})
        else:
            self._send(500, b"?")

    def do_POST(self):  # noqa: N802
        self._count()
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self._send(200, json.dumps({"echo": json.loads(body),
                                    "ctype": self.headers.get("Content-Type")}).encode())


@pytest.fixture()
def server(monkeypatch, tmp_path):
    state = _State()
    handler = type("H", (Handler,), {"state": state})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    net.reset()
    monkeypatch.setitem(net.HOST_INTERVALS, "127.0.0.1", 0.0)
    monkeypatch.setattr(net, "BACKOFF_BASE", 0.01)
    monkeypatch.setattr(net, "cache_root", lambda: tmp_path / "http")
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield base, state
    finally:
        httpd.shutdown()
        httpd.server_close()
        net.reset()


def test_fetch_ok_and_gzip(server):
    base, state = server
    assert net.fetch(base + "/ok") == b"hello"
    assert net.fetch(base + "/gzip") == b"compressed body"
    assert state.headers["/gzip"].get("Accept-Encoding") == "gzip"
    assert "papermine" in state.headers["/ok"].get("User-Agent", "")


def test_404_returns_none(server):
    base, _ = server
    assert net.fetch(base + "/missing") is None
    assert net.fetch_json(base + "/missing") is None


def test_retry_on_5xx_then_success(server):
    base, state = server
    assert net.fetch(base + "/flaky", retries=5) == b"finally"
    assert state.hits["/flaky"] == 3


def test_retry_after_is_honoured(server):
    base, state = server
    t0 = time.monotonic()
    assert net.fetch(base + "/retry-after") == b"thanks"
    assert time.monotonic() - t0 >= 0.35
    assert state.hits["/retry-after"] == 2


def test_retries_exhausted_raise_and_breaker_opens(server, monkeypatch):
    base, state = server
    monkeypatch.setattr(net, "BREAKER_THRESHOLD", 3)
    for _ in range(3):
        with pytest.raises(net.NetError):
            net.fetch(base + "/always429", retries=2)
    hits = state.hits["/always429"]
    assert hits == 6
    with pytest.raises(net.CircuitOpenError):
        net.fetch(base + "/ok")
    assert state.hits.get("/ok") is None          # short-circuited, no request sent
    net.reset()
    assert net.fetch(base + "/ok") == b"hello"


def test_success_resets_failure_count(server, monkeypatch):
    base, _ = server
    monkeypatch.setattr(net, "BREAKER_THRESHOLD", 2)
    with pytest.raises(net.NetError):
        net.fetch(base + "/always429", retries=1)
    assert net.fetch(base + "/ok") == b"hello"
    with pytest.raises(net.NetError):
        net.fetch(base + "/always429", retries=1)
    assert net.fetch(base + "/ok") == b"hello"    # still closed: failures were not consecutive


def test_challenge_and_forbidden(server):
    base, _ = server
    with pytest.raises(net.ChallengeRequired):
        net.fetch(base + "/challenge")
    with pytest.raises(net.HTTPStatusError) as ei:
        net.fetch(base + "/forbidden")
    assert ei.value.status == 403 and not isinstance(ei.value, net.ChallengeRequired)


def test_rate_limiter_spaces_requests_across_threads(server, monkeypatch):
    base, state = server
    monkeypatch.setitem(net.HOST_INTERVALS, "127.0.0.1", 0.15)
    threads = [threading.Thread(target=net.fetch, args=(base + "/ok",)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    times = sorted(t for p, t in state.times if p == "/ok")
    assert len(times) == 4
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) >= 0.12, gaps


def test_host_interval_table():
    assert net.host_interval("aclanthology.org") == 1.5
    assert net.host_interval("api2.openreview.net") == 3.2
    assert net.host_interval("example.org") == net.DEFAULT_INTERVAL


def test_etag_cache_304_path(server):
    base, state = server
    url = base + "/etag"
    assert net.fetch(url, cache=True) == b"etag body v1"
    assert net.fetch(url, cache=True) == b"etag body v1"
    assert state.hits["/etag"] == 2
    assert state.headers["/etag"].get("If-None-Match") == '"v1"'
    # within ttl: served from disk without any request
    assert net.fetch(url, cache=True, ttl=3600) == b"etag body v1"
    assert state.hits["/etag"] == 2
    assert net.cached_age(url) is not None


def test_stale_cache_used_when_network_fails(server, monkeypatch):
    base, _ = server
    url = base + "/etag"
    assert net.fetch(url, cache=True) == b"etag body v1"

    def boom(*a, **k):
        raise net.NetError("down")
    monkeypatch.setattr(net, "_request", boom)
    assert net.fetch(url, cache=True) == b"etag body v1"
    with pytest.raises(net.NetError):
        net.fetch(base + "/ok", cache=True)


def test_fetch_json_and_post(server):
    base, _ = server
    assert net.fetch_json(base + "/json") == {"a": [1, 2]}
    out = net.fetch_json(base + "/post", data={"ids": ["x", "y"]}, params={"fields": "title"})
    assert out == {"echo": {"ids": ["x", "y"]}, "ctype": "application/json"}


def test_download_file_pdf_and_crc(server, tmp_path):
    base, state = server
    dest = tmp_path / "pdfs" / "a.pdf"
    crc = f"{zlib.crc32(PDF) & 0xFFFFFFFF:08x}"
    assert net.download_file(base + "/pdf", dest, crc32=crc) == dest
    assert dest.read_bytes() == PDF
    # already valid: no new request
    assert net.download_file(base + "/pdf", dest, crc32=crc) == dest
    assert state.hits["/pdf"] == 1
    # wrong CRC on an existing file -> re-download, still mismatching -> None, file kept untouched
    bad = tmp_path / "pdfs" / "b.pdf"
    assert net.download_file(base + "/pdf", bad, crc32="deadbeef") is None
    assert not bad.exists()
    # HTML instead of PDF -> None
    assert net.download_file(base + "/html", tmp_path / "pdfs" / "c.pdf") is None
    # 404 -> None
    assert net.download_file(base + "/missing", tmp_path / "pdfs" / "d.pdf") is None
    leftovers = [p.name for p in (tmp_path / "pdfs").iterdir() if p.name.endswith(".part")]
    assert leftovers == []


def test_file_is_valid(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_bytes(PDF)
    assert net.file_is_valid(p)
    assert net.file_is_valid(p, crc32=f"{zlib.crc32(PDF) & 0xFFFFFFFF:08x}")
    assert not net.file_is_valid(p, crc32="00000000")
    p.write_bytes(b"<html>")
    assert not net.file_is_valid(p)
    assert net.file_is_valid(p, expect_pdf=False)


def test_redact_hides_keys():
    url = "https://api.openalex.org/works?filter=doi:x&api_key=SECRET123"
    assert "SECRET123" not in net.redact(url)
    assert "filter=doi" in net.redact(url)
