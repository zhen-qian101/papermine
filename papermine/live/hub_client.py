"""HTTP client for the runner side of the live hub (docs/live-search.md §4.2).

``pm live serve`` talks to the dashboard Worker's ``/live-runner/*`` routes:

* ``POST /live-runner/poll``    ``{runner_id, version, busy, after_cmd, hub_id?}``
  -> ``{commands, poll_ms, max_cmd_id, hub_id?, open_ids?}``
* ``POST /live-runner/events``  ``{runner_id, events: [{rseq, search_id?, type, data}]}``
  (<= 200) -> ``{ok, last_seq, ignored?, ignored_ids?, duplicates?}``
* ``PUT  /live-runner/digests/:paper_id``  ``{digest, meta}`` -> ``{ok}``

Standard library only (urllib), JSON in and out. Rules that keep the bearer
token (``[live].runner_token``, the Worker's ``RUNNER_TOKEN``) safe:

* it is sent only over https, or plain http to a loopback host (``wrangler dev``);
* it is never logged, printed or put in an exception message (``repr`` hides
  it, and every message is scrubbed of it);
* redirects are never followed: urllib would replay the ``Authorization``
  header to the new host (for example a Cloudflare Access login page when
  Access wrongly covers ``/live-runner/*``).

Errors are typed so the runner can decide what to do:

* :class:`HubAuthError`      401, 403, or 503 "RUNNER_TOKEN is not set": fix the
  token or the Worker secret; retrying cannot help;
* :class:`HubRequestError`   another 4xx: the hub refused this request (``status``);
  do not send it again unchanged;
* :class:`HubProtocolError`  a redirect or a non-JSON answer: hub_url probably
  does not point at the dashboard Worker;
* :class:`HubUnavailable`    network trouble, 408/429/5xx after the retries.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

RUNNER_PREFIX = "/live-runner"
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_RETRIES = 3            # attempts per request (the runner retries again later)
MAX_WAIT_S = 60.0              # cap for Retry-After and the exponential backoff
_RETRYABLE_EXC = (urllib.error.URLError, http.client.HTTPException, ConnectionError,
                  TimeoutError, OSError)

HUB_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")   # a hub's storage id (crypto.randomUUID)

TOKEN_HELP = ("[live] runner_token in config.local.toml (or PM_LIVE_TOKEN) must equal the "
              "Worker secret RUNNER_TOKEN: make one with `pm live token`, then "
              "`cd dashboard && npx wrangler secret put RUNNER_TOKEN`")


class HubError(RuntimeError):
    """Base class; ``status`` is the HTTP status when there was one."""

    def __init__(self, msg: str, *, status: Optional[int] = None):
        super().__init__(msg)
        self.status = status


class HubConfigError(HubError):
    """hub_url or the token is missing or unusable (nothing was sent)."""


class HubAuthError(HubError):
    """The hub refused the runner's credentials (fatal until the config is fixed)."""


class HubRequestError(HubError):
    """The hub refused this request (4xx other than auth)."""


class HubProtocolError(HubError):
    """A redirect or an answer that is not a JSON object."""


class HubUnavailable(HubError):
    """Network failure, timeout or 408/429/5xx after the retries (try again later)."""


# ------------------------------------------------------------------ URL checks
def _is_loopback(hostname: str) -> bool:
    if hostname in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def hub_base(url: str) -> str:
    """Validate a hub origin (``[live].hub_url`` / ``--hub``) and return it
    without a trailing slash. https is required unless the host is loopback,
    the same rule as ``llm/ollama._endpoint`` for the Ollama key."""
    raw = (url or "").strip().rstrip("/")
    if not raw:
        raise HubConfigError("No hub URL: set [live] hub_url in config.local.toml (or "
                             "PM_LIVE_HUB, or pass --hub), e.g. "
                             "https://papermine-dashboard.<subdomain>.workers.dev")
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HubConfigError(f"Invalid hub URL {raw!r}: use the dashboard Worker's origin, "
                             "e.g. https://papermine-dashboard.<subdomain>.workers.dev")
    if parts.username or parts.password or parts.query or parts.fragment \
            or parts.path not in ("", "/"):
        # the runner routes are root-anchored (/live-runner/*), so a path is a mistake
        raise HubConfigError(f"Invalid hub URL {raw!r}: give only the origin (scheme, host "
                             "and port; no path, user:password@, ?query or #fragment).")
    if parts.scheme != "https" and not _is_loopback(parts.hostname):
        raise HubConfigError(f"Refusing to send the runner token over plain http to "
                             f"{parts.hostname}; use https (plain http only for "
                             "localhost / 127.0.0.1, i.e. `wrangler dev`).")
    return raw


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turn every 3xx into an HTTPError instead of following it (the default
    handler would resend the Authorization header to the Location host)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


# ------------------------------------------------------------------ client
class HubClient:
    """Runner API client. Thread-safe (no shared mutable state per request).

    ``retries``: attempts per request for transient failures, with exponential
    backoff (``backoff * 2**attempt``, jittered, honouring ``Retry-After``,
    capped at :data:`MAX_WAIT_S`). ``sleep`` is injectable for tests.
    :attr:`should_stop` (set by the runner to its stop flag): once it is true, a
    request makes no further attempt and its backoff wait ends (within ~0.25 s; an
    injected ``sleep`` is not cut short), and every request that starts after it gets
    one attempt of at most :attr:`stop_timeout`. So a stop waits for the attempt in
    flight (at most ``timeout``), then at most ``stop_timeout`` per later request.
    """

    def __init__(self, base_url: str, token: str, *, timeout: float = DEFAULT_TIMEOUT_S,
                 retries: int = DEFAULT_RETRIES, backoff: float = 1.0,
                 user_agent: Optional[str] = None,
                 sleep: Optional[Callable[[float], None]] = None):
        self.base_url = hub_base(base_url)
        token = (token or "").strip()
        if not token:
            raise HubConfigError("No runner token: set [live] runner_token in config.local.toml "
                                 "(or PM_LIVE_TOKEN). `pm live token` writes a new one; give "
                                 "the Worker the same value with "
                                 "`cd dashboard && npx wrangler secret put RUNNER_TOKEN`.")
        self.__token = token                 # name-mangled: not in vars() dumps by accident
        self.timeout = float(timeout)
        self.retries = max(1, int(retries))
        self.backoff = max(0.0, float(backoff))
        if user_agent is None:
            from .. import __version__
            user_agent = f"papermine/{__version__} (live runner)"
        self.user_agent = user_agent
        self._sleep = sleep                  # None: time.sleep in slices, ended by should_stop
        self._opener = urllib.request.build_opener(_NoRedirect())
        self.should_stop: Callable[[], bool] = lambda: False
        self.stop_timeout = self.timeout     # per request once should_stop() (runner sets it)

    def __repr__(self) -> str:
        return f"HubClient({self.base_url!r}, token=***)"

    # -------------------------------------------------------------- API
    def poll(self, runner_id: str, version: str, busy: bool, after_cmd: int, *,
             hub_id: Optional[str] = None, retries: Optional[int] = None,
             timeout: Optional[float] = None) -> dict:
        """``{commands: [...], poll_ms, max_cmd_id, hub_id?, open_ids?}`` (commands with
        ``cmd_id > after_cmd``; ``max_cmd_id`` = the highest id the hub ever issued;
        ``hub_id``, when the hub sends it, changes only when its storage is reset;
        ``open_ids``: unfinished searches whose ``search.create`` is at or below
        ``after_cmd``, only for a poll carrying the hub's own ``hub_id``).
        ``hub_id``: the one the runner stored for this hub (omitted when None); the hub
        takes ``after_cmd`` as an acknowledgement only when it equals its own.
        ``busy``: the runner is working on a glm unit or has glm work queued (the hub
        then answers within about 5 s instead of 15 s)."""
        body: dict[str, Any] = {"runner_id": runner_id, "version": version,
                                "busy": bool(busy), "after_cmd": int(after_cmd)}
        if hub_id:
            body["hub_id"] = hub_id
        return self._request("POST", "/poll", body, retries=retries, timeout=timeout)

    def post_events(self, events: list[dict], *, runner_id: Optional[str] = None,
                    retries: Optional[int] = None, timeout: Optional[float] = None) -> dict:
        """Deliver <= 200 events ``[{rseq?, search_id, type, data}]``; returns
        ``{ok, last_seq, ignored?, ignored_ids?, duplicates?}``. With ``runner_id`` the
        hub skips events whose ``rseq`` is at or below what it already stored for that
        runner, so sending a chunk again (after a lost answer) is harmless."""
        body: dict[str, Any] = {"events": events}
        if runner_id:
            body["runner_id"] = runner_id
        return self._request("POST", "/events", body, retries=retries, timeout=timeout)

    def put_digest(self, paper_id: str, digest: dict, meta: dict, *,
                   retries: Optional[int] = None, timeout: Optional[float] = None) -> dict:
        """Store a finished digest on the hub (paper ids contain ':' and '/', so the
        whole id is percent-encoded into one path segment; the hub decodes it)."""
        path = "/digests/" + urllib.parse.quote(paper_id, safe="")
        return self._request("PUT", path, {"digest": digest, "meta": meta}, retries=retries,
                             timeout=timeout)

    # -------------------------------------------------------------- transport
    def _scrub(self, text: str) -> str:
        return text.replace(self.__token, "***") if self.__token else text

    def _wait(self, attempt: int, retry_after: Optional[float]) -> float:
        if retry_after is not None:
            return min(MAX_WAIT_S, retry_after)
        return min(MAX_WAIT_S, self.backoff * (2 ** attempt) * random.uniform(0.8, 1.2))

    def _pause(self, seconds: float) -> None:
        """The backoff wait; without an injected ``sleep`` it ends early once
        :attr:`should_stop` is true (a Retry-After may ask for up to a minute)."""
        if self._sleep is not None:
            self._sleep(seconds)
            return
        end = time.monotonic() + seconds
        while not self.should_stop():
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 0.25))

    def _request(self, method: str, path: str, body: Any, *,
                 retries: Optional[int] = None, timeout: Optional[float] = None) -> dict:
        url = self.base_url + RUNNER_PREFIX + path
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":"),
                          default=str).encode("utf-8")
        headers = {"Authorization": f"Bearer {self.__token}",
                   "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": self.user_agent}
        attempts = self.retries if retries is None else max(1, int(retries))
        per_call = self.timeout if timeout is None else max(0.1, float(timeout))
        if self.should_stop():
            # the runner is stopping: one short attempt, whatever the caller asked for
            attempts, per_call = 1, min(per_call, max(0.1, float(self.stop_timeout)))
        last: Optional[HubError] = None
        for attempt in range(attempts):
            if attempt and self.should_stop():
                break                           # the runner is stopping: no more tries
            retry_after: Optional[float] = None
            try:
                req = urllib.request.Request(url, data=data, headers=headers, method=method)
                with self._opener.open(req, timeout=per_call) as resp:
                    raw = resp.read()
                    status = resp.status
                return self._decode(raw, status, path)
            except urllib.error.HTTPError as e:
                err = self._http_error(e, path)
                if not isinstance(err, HubUnavailable):
                    raise err from None
                last = err
                retry_after = _retry_after(e.headers)
            except HubError:
                raise
            except _RETRYABLE_EXC as e:
                last = HubUnavailable(self._scrub(
                    f"hub request {method} {RUNNER_PREFIX}{path} failed: "
                    f"{type(e).__name__}: {' '.join(str(e).split())[:200]}"))
            if attempt < attempts - 1 and not self.should_stop():
                self._pause(self._wait(attempt, retry_after))
        raise last or HubUnavailable(f"hub request {method} {RUNNER_PREFIX}{path} failed")

    def _decode(self, raw: bytes, status: int, path: str) -> dict:
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise HubProtocolError(
                f"the hub answered {RUNNER_PREFIX}{path} (HTTP {status}) with something that is "
                "not JSON: is hub_url the dashboard Worker, deployed with live search?",
                status=status) from None
        if not isinstance(obj, dict):
            raise HubProtocolError(f"the hub answered {RUNNER_PREFIX}{path} with JSON that is "
                                   "not an object", status=status)
        return obj

    def _http_error(self, e: urllib.error.HTTPError, path: str) -> HubError:
        code = int(e.code)
        try:
            raw = e.read(4096)
        except Exception:  # noqa: BLE001 - the status alone is enough
            raw = b""
        detail = _detail(raw)
        where = f"{RUNNER_PREFIX}{path}"
        if 300 <= code < 400:
            loc = urllib.parse.urlsplit(e.headers.get("Location") or "").hostname or "?"
            return HubProtocolError(
                f"the hub redirected {where} (HTTP {code}) to {loc}; not followed. Is Cloudflare "
                "Access protecting /live-runner/*? Only /api/live and /api/live/* belong in the "
                "Access application (the runner signs in with its token).", status=code)
        if code == 401:
            return HubAuthError(f"runner token rejected by the hub (HTTP 401). {TOKEN_HELP}.",
                                status=code)
        if code == 503 and "RUNNER_TOKEN" in detail:
            return HubAuthError("the hub has no RUNNER_TOKEN secret (HTTP 503). Set it with "
                                "`cd dashboard && npx wrangler secret put RUNNER_TOKEN` (the "
                                "same value as [live] runner_token), then restart the runner.",
                                status=code)
        if code == 403:
            return HubAuthError(
                f"the hub refused the runner (HTTP 403 on {where}): is Cloudflare Access or a "
                "WAF rule in front of /live-runner/*? The runner authenticates with its token "
                "only.", status=code)
        msg = self._scrub(f"hub {code} on {where}" + (f": {detail}" if detail else ""))
        if code in (408, 425, 429) or code >= 500:
            return HubUnavailable(msg, status=code)
        if code == 404 and path == "/poll":
            msg += " (is hub_url the dashboard Worker, deployed with live search?)"
        return HubRequestError(msg, status=code)


def _retry_after(headers) -> Optional[float]:
    v = headers.get("Retry-After") if headers is not None else None
    if not v:
        return None
    try:
        return max(0.0, float(v))
    except ValueError:
        return None


def _detail(raw: bytes) -> str:
    """The hub's ``{"error": "..."}`` message, else a short plain-text excerpt."""
    text = raw.decode("utf-8", "replace").strip()
    try:
        obj = json.loads(text)
    except ValueError:
        obj = None
    if isinstance(obj, dict) and isinstance(obj.get("error"), str):
        text = obj["error"]
    elif text.startswith("<"):
        return "(HTML page)"
    return " ".join(text.split())[:300]
