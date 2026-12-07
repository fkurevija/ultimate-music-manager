"""Opt-in routing of metadata-provider calls through the meta-tronome proxy.

meta-tronome is a caching, per-service rate-limiting reverse proxy. When
``META_TRONOME_URL`` is set, direct calls to the metadata services it
supports are redirected to ``<META_TRONOME_URL>/proxy/<service>/<path>``.
When it is unset (the default) every function here returns its input
unchanged, so the pipeline behaves exactly as before -- fully opt-in.

Failover (B): ``META_TRONOME_URLS`` (comma-separated, primary first) adds an
ordered endpoint list so the app uses the first reachable meta-tronome and
fails over to a standby, falling back to direct only when all are unreachable.
The default stays single-endpoint (A).

The proxy is also the rate limiter for the services it fronts, so callers
should stop applying their own limiter while the proxy is active. Wrap a
local limiter in :class:`NoOpWhenProxied`, or bypass it in a shared HTTP
helper with :func:`is_proxy_request`.

Service base URLs must match meta-tronome's configured base_urls; the proxy
path is the direct URL with its service base stripped, e.g.
``https://musicbrainz.org/ws/2/release/<mbid>`` ->
``<proxy>/proxy/musicbrainz/release/<mbid>``.

Routing is deliberately scoped to the rate-limited providers the pipeline
actually uses: the call sites route musicbrainz, itunes and lrclib. Other
providers are not sent through the proxy and stay on their direct path, so
the proxy only fronts the rate-limited services it is meant to protect.
"""

from __future__ import annotations

import logging
import os
import time
import urllib.request
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# service -> direct base URL (must match meta-tronome's configured base_urls)
_SERVICES = {
    "musicbrainz": "https://musicbrainz.org/ws/2",
    "discogs": "https://api.discogs.com",
    "acoustid": "https://api.acoustid.org",
    "itunes": "https://itunes.apple.com",
    "lrclib": "https://lrclib.net",
    "shazam": "https://api.shazam.com",
}

# Stack marker: when set (any truthy value) the app auto-uses meta-tronome
# without explicit configuration. The stack sets this for opted-in apps.
AUTO_ENV = "META_TRONOME_AUTO"
# Default meta-tronome address when auto-connecting on the host (the proxy is
# published on the host at 127.0.0.1:8090). Override via META_TRONOME_URL.
DEFAULT_STACK_URL = "http://127.0.0.1:8090"
_HEALTH_TIMEOUT = 3.0
_PROBE_TTL = 30.0
_TRUTHY = {"1", "true", "yes", "on"}

# --- resolution state ------------------------------------------------------
# Keyed on (auto, explicit_url) so changing env re-resolves; caches the
# 'proxy' | 'direct' decision for the life of the process (unless re-keyed).
_state: dict = {"key": None, "backend": None, "base": None}
_probe_cache: dict = {}  # url -> (monotonic_ts, ok)
_asked: set = set()     # urls we've already prompted about in this process


def auto_mode() -> bool:
    """True when the stack marker requests automatic proxying."""
    return str(os.environ.get(AUTO_ENV) or "").strip().lower() in _TRUTHY


def _explicit_url() -> str:
    return (os.environ.get("META_TRONOME_URL") or "").rstrip("/")


def _endpoints() -> list:
    """Ordered proxy endpoints, primary first (B: active-passive failover).

    Precedence: ``META_TRONOME_URLS`` (comma-separated, primary first) >
    ``META_TRONOME_URL`` (single) > the auto-mode default. Failover engages
    when more than one endpoint is configured or auto mode is on; a single
    explicit endpoint keeps the original no-probe behavior.
    """
    raw = os.environ.get("META_TRONOME_URLS") or ""
    eps = [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]
    if eps:
        return eps
    primary = _explicit_url()
    if primary:
        return [primary]
    if auto_mode():
        return [DEFAULT_STACK_URL]
    return []


def _should_probe() -> bool:
    """Probe the backend: auto mode, or a multi-endpoint set that needs failover."""
    return auto_mode() or len(_endpoints()) > 1


def _proxy_base() -> str:
    """The proxy base to use when routed through the proxy (the chosen endpoint)."""
    backend, base = _current()
    return base if backend == "proxy" else ""


def _probe(url: str, timeout: float = _HEALTH_TIMEOUT) -> bool:
    """True if ``url`` answers meta-tronome's /health within ``timeout``."""
    now = time.monotonic()
    hit = _probe_cache.get(url)
    if hit and (now - hit[0]) < _PROBE_TTL:
        return hit[1]
    ok = False
    try:
        req = urllib.request.Request(
            f"{url}/health", headers={"User-Agent": "UMM/1.0"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ok = getattr(resp, "status", None) == 200 or resp.getcode() == 200
    except Exception:  # noqa: BLE001 - unreachable is a normal outcome
        ok = False
    _probe_cache[url] = (now, ok)
    return ok


def _resolve(ask=None) -> "tuple":
    """Resolve the backend and the base to use.

    Returns ``(backend, base)``: ``backend`` is 'proxy' or 'direct', and
    ``base`` is the reachable endpoint when proxied ('' when direct).
    Endpoints are probed in order and the first reachable is used (failover);
    when every endpoint is unreachable the backend falls back to direct,
    consulting ``ask`` for the D2 decision when one is supplied.
    """
    eps = _endpoints()
    if not eps:
        return "direct", ""
    if not _should_probe():
        # Single explicit endpoint, non-auto: no probing (unchanged).
        return "proxy", eps[0]
    for ep in eps:
        if _probe(ep):
            return "proxy", ep
    logger.warning(
        "meta-tronome unreachable at %s (tried %d endpoint(s)); "
        "falling back to direct + local limiter",
        ", ".join(eps), len(eps),
    )
    if ask is not None:
        # ``ask`` receives the primary endpoint for the D2 prompt.
        return ("direct", "") if ask(eps[0]) else ("proxy", eps[0])
    # Non-interactive / no ask: safe direct fallback (already logged).
    return "direct", ""


def _current() -> "tuple":
    """Cache ``(backend, base)`` keyed on the resolved endpoint set."""
    key = (auto_mode(), tuple(_endpoints()))
    if _state["key"] != key:
        _state["key"] = key
        _state["backend"], _state["base"] = _resolve(None)
    return _state["backend"], _state["base"]


def _current_backend() -> str:
    return _current()[0]


def setup(ask=None) -> str:
    """Resolve the backend now (call once at run start) and cache it.

    ``ask(url) -> bool`` is consulted when the endpoints are unreachable;
    return True to fall back to direct + local limiter, False to stay on the
    proxy. Returns the resolved backend ('proxy'/'direct').
    """
    key = (auto_mode(), tuple(_endpoints()))
    _state["key"] = key
    _state["backend"], _state["base"] = _resolve(ask)
    return _state["backend"]


def enabled() -> bool:
    """True when the meta-tronome proxy is the active backend."""
    return _current_backend() == "proxy"


def proxy_url(url: str) -> str:
    """Rewrite a direct metadata URL through the proxy, or return it unchanged.

    Handles service base URLs and full URLs (query strings preserved).
    """
    if _current_backend() != "proxy":
        return url
    base = _proxy_base()
    parts = urlsplit(url)
    for service, svc_base in _SERVICES.items():
        b = urlsplit(svc_base)
        if parts.netloc != b.netloc:
            continue
        base_path = b.path.rstrip("/")
        path = parts.path
        if path == base_path:
            rest = ""
        elif path.startswith(base_path + "/"):
            rest = path[len(base_path):].lstrip("/")
        else:
            continue
        query = f"?{parts.query}" if parts.query else ""
        return f"{base}/proxy/{service}/{rest}{query}"
    return url


def is_proxy_request(url: str) -> bool:
    """True if ``url`` is routed through the configured meta-tronome proxy."""
    if _current_backend() != "proxy":
        return False
    try:
        return urlsplit(url).netloc == urlsplit(_proxy_base()).netloc
    except ValueError:
        return False


class NoOpWhenProxied:
    """Wrap a limiter so it no-ops while the meta-tronome proxy owns rate limiting.

    The proxy rate-limits each service it fronts, so a caller routing through
    it should not also apply a local limiter. When the proxy is not active
    this delegates to the wrapped limiter unchanged (full behaviour preserved).
    """

    def __init__(self, inner):
        self._inner = inner

    def _active(self) -> bool:
        return _current_backend() == "proxy"

    def acquire(self, host):
        if not self._active():
            self._inner.acquire(host)

    def record_request(self, host):
        if not self._active():
            self._inner.record_request(host)

    def record_backoff(self, host, seconds):
        if not self._active():
            self._inner.record_backoff(host, seconds)


def proxy_auth_header() -> dict:
    """Return the ``X-API-Key`` header for a meta-tronome proxied request.

    Callers that resolved a proxied URL should include these headers so the
    server can authenticate them. When no key is configured the result is
    empty, so direct and unconfigured setups are unaffected.
    """
    key = os.environ.get("META_TRONOME_API_KEY", "").strip()
    return {"X-API-Key": key} if key else {}