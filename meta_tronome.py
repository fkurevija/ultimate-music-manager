"""Opt-in routing of metadata-provider calls through the meta-tronome proxy.

meta-tronome is a caching, per-service rate-limiting reverse proxy. When
``META_TRONOME_URL`` is set, direct calls to the metadata services it
supports are redirected to ``<META_TRONOME_URL>/proxy/<service>/<path>``.
When it is unset (the default) every function here returns its input
unchanged, so the pipeline behaves exactly as before -- fully opt-in.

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
_state: dict = {"key": None, "backend": None}
_probe_cache: dict = {}  # url -> (monotonic_ts, ok)
_asked: set = set()     # urls we've already prompted about in this process


def auto_mode() -> bool:
    """True when the stack marker requests automatic proxying."""
    return str(os.environ.get(AUTO_ENV) or "").strip().lower() in _TRUTHY


def _explicit_url() -> str:
    return (os.environ.get("META_TRONOME_URL") or "").rstrip("/")


def _proxy_base() -> str:
    """The proxy base to use when routed through the proxy."""
    return _explicit_url() or DEFAULT_STACK_URL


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


def _resolve(ask=None) -> str:
    """Resolve the backend: 'proxy' or 'direct'."""
    if not auto_mode():
        # Explicit configuration (or nothing) -- no probing, as before.
        return "proxy" if _explicit_url() else "direct"
    # Auto mode (stack marker): assume desired, verify, then fall back on failure.
    url = _proxy_base()
    if _probe(url):
        return "proxy"
    logger.warning(
        "meta-tronome unreachable at %s in auto mode (META_TRONOME_AUTO); "
        "falling back to direct + local limiter",
        url,
    )
    if ask is not None:
        return "direct" if ask(url) else "proxy"
    # Non-interactive / no ask: safe direct fallback (already logged).
    return "direct"


def _current_backend() -> str:
    key = (auto_mode(), _explicit_url())
    if _state["key"] != key:
        _state["key"] = key
        _state["backend"] = _resolve(None)
    return _state["backend"]


def setup(ask=None) -> str:
    """Resolve the backend now (call once at run start) and cache it.

    ``ask(url) -> bool`` is consulted at most once per process when auto mode
    finds the proxy unreachable; return True to fall back to direct + local
    limiter, False to stay on the proxy. Returns the resolved backend.
    """
    key = (auto_mode(), _explicit_url())
    _state["key"] = key
    _state["backend"] = _resolve(ask)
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