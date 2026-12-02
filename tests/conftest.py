"""Shared pytest fixtures for papermine (all agents' tests can use these).

Hermetic by default (autouse)
-----------------------------
``papermine.config.CFG`` is built at import time, so this conftest

1. at import (before any test module imports papermine) points the process at a
   hermetic environment: ``PM_CONFIG`` -> a non-existent file (so the real
   ``config.local.toml`` and its API keys are never loaded), empty
   ``OLLAMA_API_KEY`` / ``OPENALEX_API_KEY`` / ``S2_API_KEY`` / ``PM_CONTACT``
   (``ollama.chat`` then refuses to call the LLM), and removes every other
   ``PM_*`` / ``OLLAMA_*`` variable;
2. runs every test inside :func:`pm_env`, which sets ``PM_STORAGE_ROOT`` to a
   fresh ``tmp_path / "storage"`` (and ``PM_LOCK_DIR`` to ``tmp_path / "locks"``)
   and calls ``papermine.config.reload()``. ``reload()`` updates the single CFG
   object *in place*, so every module that did ``from ..config import CFG`` sees
   the temp paths — no module reloading needed. Afterwards the environment is
   restored and CFG reloaded again;
3. blocks non-loopback network connections (and DNS lookups) for every test.
   Local servers on 127.0.0.1 / ::1 still work. Opt out with
   ``@pytest.mark.allow_network`` (never needed for unit tests).

Fixtures
--------
``pm_env``   -> :class:`PmEnv` with ``.root`` (storage root Path), ``.tmp``
             (tmp_path), ``.cfg`` (the live CFG) and ``.set(**env)`` /
             ``.unset(*names)`` which change env vars AND reload CFG, e.g.
             ``pm_env.set(PM_MODEL_SCREEN="glm-test", OLLAMA_API_KEY="dummy")``.
``pm_db``    -> an open ``sqlite3.Connection`` to the temp DB with the full
             schema (``papermine.store.db.connect()``); closed after the test.

Using ``monkeypatch.setenv`` + ``papermine.config.reload()`` inside a test also
works; ``pm_env`` restores CFG at teardown. Do not cache CFG fields in
module-level constants in package code — they would not follow ``reload()``.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_BLANK_VARS = ("OLLAMA_API_KEY", "OPENALEX_API_KEY", "S2_API_KEY", "PM_CONTACT")


def _hermetic_baseline() -> None:
    for k in list(os.environ):
        if k.startswith(("PM_", "OLLAMA_")) and k not in _BLANK_VARS:
            del os.environ[k]
    os.environ["PM_CONFIG"] = str(ROOT / "tests" / ".no-config-for-tests.toml")
    for k in _BLANK_VARS:
        os.environ[k] = ""


_hermetic_baseline()
if "papermine.config" in sys.modules:  # imported early by a plugin: refresh it
    sys.modules["papermine.config"].reload()


class PmEnv:
    """Handle returned by the ``pm_env`` fixture."""

    def __init__(self, tmp: Path, mp: pytest.MonkeyPatch):
        from papermine import config

        self.tmp = tmp
        self.root = tmp / "storage"
        self._mp = mp
        self._config = config
        self.cfg = config.CFG

    def set(self, **env: str) -> "PmEnv":
        """Set environment variables and reload CFG."""
        for k, v in env.items():
            self._mp.setenv(k, str(v))
        self._config.reload()
        return self

    def unset(self, *names: str) -> "PmEnv":
        for k in names:
            self._mp.delenv(k, raising=False)
        self._config.reload()
        return self


@pytest.fixture(autouse=True)
def pm_env(tmp_path):
    """Hermetic papermine config rooted at ``tmp_path / 'storage'`` (autouse)."""
    from papermine import config

    mp = pytest.MonkeyPatch()
    mp.setenv("PM_STORAGE_ROOT", str(tmp_path / "storage"))
    mp.setenv("PM_LOCK_DIR", str(tmp_path / "locks"))
    config.reload()
    try:
        yield PmEnv(tmp_path, mp)
    finally:
        mp.undo()
        config.reload()


@pytest.fixture
def pm_db(pm_env):
    """Open connection to the temp DB with the full schema."""
    from papermine.store import db

    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


# --------------------------------------------------------------------------- network guard
def _is_local(host) -> bool:
    if host is None:
        return True
    h = host.decode() if isinstance(host, bytes) else str(host)
    if h in ("localhost", "", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(h.split("%")[0]).is_loopback
    except ValueError:
        return False


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "allow_network: let this test open non-loopback connections")


@pytest.fixture(autouse=True)
def _block_network(request, monkeypatch):
    if request.node.get_closest_marker("allow_network"):
        yield
        return
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def _check(sock, address):
        if sock.family == getattr(socket, "AF_UNIX", object()) or not isinstance(address, tuple):
            return
        if not _is_local(address[0]):
            raise OSError(f"network access is blocked in tests (connect to {address[0]!r})")

    def connect(self, address):
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        _check(self, address)
        return real_connect_ex(self, address)

    def getaddrinfo(host, *a, **kw):
        if not _is_local(host):
            raise socket.gaierror(f"network access is blocked in tests (resolve {host!r})")
        return real_getaddrinfo(host, *a, **kw)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield
