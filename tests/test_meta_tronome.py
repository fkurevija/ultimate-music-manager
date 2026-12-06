"""Tests for the opt-in meta-tronome proxy helper and its wiring.

The helper is a complete no-op when META_TRONOME_URL is unset, so the
default pipeline is unchanged. These tests cover the URL rewriting for every
supported service, the limiter wrapper, the shared-opener bypass, and a
source scan that every metadata-using script wires its base URLs through
the helper.
"""

import importlib
import os
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import meta_tronome  # noqa: E402
import pipeline_utils  # noqa: E402

PROXY = "http://127.0.0.1:8080"

# (service, direct base, path appended)
_CASES = [
    ("musicbrainz", "https://musicbrainz.org/ws/2", "/release/mbid?inc=release-groups&fmt=json"),
    ("discogs", "https://api.discogs.com", "/database/search?artist=x"),
    ("acoustid", "https://api.acoustid.org", "/v2/lookup?fingerprint=x"),
    ("itunes", "https://itunes.apple.com", "/search?term=x"),
    ("lrclib", "https://lrclib.net", "/api/search?q=x"),
    ("shazam", "https://api.shazam.com", "/song/x"),
]


@pytest.fixture
def proxy_on(monkeypatch):
    monkeypatch.setenv("META_TRONOME_URL", PROXY)


@pytest.fixture
def proxy_off(monkeypatch):
    monkeypatch.delenv("META_TRONOME_URL", raising=False)


# --------------------------------------------------------------------------
# proxy_url
# --------------------------------------------------------------------------

def test_disabled_is_noop(proxy_off):
    assert meta_tronome.proxy_url("https://musicbrainz.org/ws/2/recording") == \
        "https://musicbrainz.org/ws/2/recording"
    assert meta_tronome.enabled() is False


@pytest.mark.parametrize("_service, _base, _suffix", _CASES)
def test_proxy_url_rewrites_each_service(proxy_on, _service, _base, _suffix):
    direct = _base + _suffix
    expected = f"{PROXY}/proxy/{_service}/{_suffix.lstrip('/')}"
    assert meta_tronome.proxy_url(direct) == expected


def test_proxy_url_preserves_query(proxy_on):
    direct = "https://musicbrainz.org/ws/2/release/abc?inc=release-groups&fmt=json"
    expected = (f"{PROXY}/proxy/musicbrainz/release/abc"
                "?inc=release-groups&fmt=json")
    assert meta_tronome.proxy_url(direct) == expected


def test_proxy_url_base_only(proxy_on):
    assert meta_tronome.proxy_url("https://musicbrainz.org/ws/2/artist/") == \
        f"{PROXY}/proxy/musicbrainz/artist/"


def test_proxy_url_non_service_unchanged(proxy_on):
    assert meta_tronome.proxy_url("https://lidarr.example:8686/api/v1/album") == \
        "https://lidarr.example:8686/api/v1/album"
    assert meta_tronome.proxy_url("https://example.com/ws/2/x") == \
        "https://example.com/ws/2/x"


def test_proxy_url_trailing_slash_base_ignored(proxy_on, monkeypatch):
    # A trailing slash on the configured base still matches.
    monkeypatch.setenv("META_TRONOME_URL", PROXY + "/")
    assert meta_tronome.proxy_url("https://lrclib.net/api/search") == \
        f"{PROXY}/proxy/lrclib/api/search"


# --------------------------------------------------------------------------
# is_proxy_request
# --------------------------------------------------------------------------

def test_is_proxy_request(proxy_on):
    assert meta_tronome.is_proxy_request(f"{PROXY}/proxy/lrclib/api/search") is True
    assert meta_tronome.is_proxy_request("https://lrclib.net/api/search") is False


def test_is_proxy_request_off(proxy_off):
    assert meta_tronome.is_proxy_request("http://127.0.0.1:8080/proxy/lrclib/x") is False


# --------------------------------------------------------------------------
# NoOpWhenProxied
# --------------------------------------------------------------------------

class FakeInner:
    def __init__(self):
        self.calls = []

    def acquire(self, host):
        self.calls.append(("acquire", host))

    def record_request(self, host):
        self.calls.append(("record", host))

    def record_backoff(self, host, seconds):
        self.calls.append(("backoff", host, seconds))


def test_no_op_delegates_when_off(proxy_off):
    inner = FakeInner()
    limiter = meta_tronome.NoOpWhenProxied(inner)
    limiter.acquire("h")
    limiter.record_request("h")
    limiter.record_backoff("h", 60)
    assert inner.calls == [("acquire", "h"), ("record", "h"), ("backoff", "h", 60)]


def test_no_op_suppresses_when_on(proxy_on):
    inner = FakeInner()
    limiter = meta_tronome.NoOpWhenProxied(inner)
    limiter.acquire("h")
    limiter.record_request("h")
    limiter.record_backoff("h", 60)
    assert inner.calls == []


# --------------------------------------------------------------------------
# pipeline_utils.rate_limited_urlopen bypasses the local limiter for proxy URLs
# --------------------------------------------------------------------------

class FakeLimiter:
    def __init__(self):
        self.acquired = []

    def acquire(self, host):
        self.acquired.append(host)

    def record_success(self, host):
        pass

    def record_response(self, host, code, retry_after):
        pass

    def record_failure(self, host):
        pass


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_rate_limited_open_bypasses_for_proxy_url(proxy_on, monkeypatch):
    limiter = FakeLimiter()
    monkeypatch.setattr(pipeline_utils, "_rate_limiter", limiter)
    called = {}

    def fake_urlopen(req, timeout=None):
        called["url"] = req.full_url
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    req = urllib.request.Request(f"{PROXY}/proxy/lrclib/api/search?q=x")
    with pipeline_utils.rate_limited_urlopen(req, timeout=1, host="lrclib.net"):
        pass
    assert called["url"] == f"{PROXY}/proxy/lrclib/api/search?q=x"
    assert limiter.acquired == []  # proxy owns limiting


def test_rate_limited_open_uses_limiter_for_direct(proxy_off, monkeypatch):
    limiter = FakeLimiter()
    monkeypatch.setattr(pipeline_utils, "_rate_limiter", limiter)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Resp())
    req = urllib.request.Request("https://lrclib.net/api/search?q=x")
    with pipeline_utils.rate_limited_urlopen(req, timeout=1, host="lrclib.net"):
        pass
    assert limiter.acquired == ["lrclib.net"]


# --------------------------------------------------------------------------
# Wiring completeness: every metadata-using script routes through the helper
# --------------------------------------------------------------------------

def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


@pytest.mark.parametrize("rel, needle", [
    ("lookup_artists.py", 'meta_tronome.proxy_url("https://musicbrainz.org/ws/2/artist/")'),
    ("process_remaining.py", 'MB_BASE = meta_tronome.proxy_url("https://musicbrainz.org/ws/2/release/")'),
    ("retry_artists.py", 'meta_tronome.proxy_url("https://musicbrainz.org/ws/2/artist/")'),
    ("retry_classify.py", 'MB_BASE = meta_tronome.proxy_url("https://musicbrainz.org/ws/2/release/")'),
    ("04I_polish_and_enrich_v6.py", 'meta_tronome.proxy_url("https://itunes.apple.com/search")'),
    ("04I_polish_and_enrich_v6.py", 'meta_tronome.proxy_url("https://lrclib.net/api/search")'),
    ("enrich_in_place.py", 'meta_tronome.proxy_url("https://lrclib.net/api/search")'),
])
def test_scripts_route_through_helper(rel, needle):
    src = _read(rel)
    assert "import meta_tronome" in src, f"{rel} does not import meta_tronome"
    assert needle in src, f"{rel} does not route the expected base through proxy_url"


def test_config_and_env_document_the_proxy():
    assert "META_TRONOME_URL" in _read("config.py")
    assert "META_TRONOME_URL" in _read(".env.example")


def test_config_default_is_empty():
    # config reads the env at import; in a clean test process it should be unset/empty.
    cfg = importlib.import_module("config")
    assert cfg.META_TRONOME_URL == "" or cfg.META_TRONOME_URL is None


# --------------------------------------------------------------------------
# Auto mode (stack marker) + D2 fallback
# --------------------------------------------------------------------------

@pytest.fixture
def auto_mode(monkeypatch):
    monkeypatch.setenv(meta_tronome.AUTO_ENV, "1")
    meta_tronome._state["key"] = None
    meta_tronome._state["backend"] = None
    meta_tronome._probe_cache.clear()
    meta_tronome._asked.clear()
    yield
    meta_tronome._state["key"] = None
    meta_tronome._state["backend"] = None
    meta_tronome._probe_cache.clear()
    meta_tronome._asked.clear()


def _down(monkeypatch):
    monkeypatch.setattr(meta_tronome, "_probe", lambda url, timeout=3.0: False)


def _up(monkeypatch):
    monkeypatch.setattr(meta_tronome, "_probe", lambda url, timeout=3.0: True)


def test_auto_proxy_when_up(auto_mode, monkeypatch):
    _up(monkeypatch)
    assert meta_tronome.enabled() is True
    assert meta_tronome.proxy_url("https://itunes.apple.com/search") == \
        f"{meta_tronome.DEFAULT_STACK_URL}/proxy/itunes/search"


def test_auto_direct_when_down_no_ask(auto_mode, monkeypatch):
    _down(monkeypatch)
    assert meta_tronome.enabled() is False
    assert meta_tronome.proxy_url("https://itunes.apple.com/search") == \
        "https://itunes.apple.com/search"


def test_auto_down_no_ask_is_direct(auto_mode, monkeypatch):
    _down(monkeypatch)
    assert meta_tronome.setup() == "direct"


def test_auto_ask_falls_back(auto_mode, monkeypatch):
    _down(monkeypatch)
    seen = {}
    def ask(url):
        seen["url"] = url
        return True
    assert meta_tronome.setup(ask=ask) == "direct"
    assert seen["url"] == meta_tronome.DEFAULT_STACK_URL
    assert meta_tronome.enabled() is False


def test_auto_ask_declines_stays_proxy(auto_mode, monkeypatch):
    _down(monkeypatch)
    assert meta_tronome.setup(ask=lambda url: False) == "proxy"
    assert meta_tronome.enabled() is True


def test_auto_uses_explicit_url_as_base(auto_mode, monkeypatch):
    monkeypatch.setenv("META_TRONOME_URL", "http://proxy:9999")
    _up(monkeypatch)
    assert meta_tronome.proxy_url("https://lrclib.net/api/search") == \
        "http://proxy:9999/proxy/lrclib/api/search"


def test_explicit_does_not_probe(monkeypatch):
    monkeypatch.delenv(meta_tronome.AUTO_ENV, raising=False)
    monkeypatch.setenv("META_TRONOME_URL", "http://p:1")
    def boom(*a, **k):
        raise AssertionError("explicit mode must not probe")
    monkeypatch.setattr(meta_tronome, "_probe", boom)
    meta_tronome._state["key"] = None
    assert meta_tronome.enabled() is True
    assert meta_tronome.proxy_url("https://itunes.apple.com/search") == \
        "http://p:1/proxy/itunes/search"


# --------------------------------------------------------------------------
# (B) active-passive failover over ordered endpoints (META_TRONOME_URLS)
# --------------------------------------------------------------------------

def _probe_up_only(up_urls):
    def _p(url, timeout=3.0):
        return url in up_urls
    return _p


def test_failover_prefers_primary_when_up(auto_mode, monkeypatch):
    monkeypatch.setenv("META_TRONOME_URLS", "http://p:1,http://s:1")
    monkeypatch.setattr(meta_tronome, "_probe", _probe_up_only({"http://p:1"}))
    assert meta_tronome.enabled() is True
    assert meta_tronome.proxy_url("https://itunes.apple.com/search") == \
        "http://p:1/proxy/itunes/search"


def test_failover_uses_standby_when_primary_down(auto_mode, monkeypatch):
    monkeypatch.setenv("META_TRONOME_URLS", "http://p:1,http://s:1")
    monkeypatch.setattr(meta_tronome, "_probe", _probe_up_only({"http://s:1"}))
    assert meta_tronome.enabled() is True
    assert meta_tronome.proxy_url("https://itunes.apple.com/search") == \
        "http://s:1/proxy/itunes/search"


def test_multi_endpoint_both_down_auto_falls_direct(auto_mode, monkeypatch):
    monkeypatch.setenv("META_TRONOME_URLS", "http://p:1,http://s:1")
    _down(monkeypatch)
    assert meta_tronome.enabled() is False
    assert meta_tronome.proxy_url("https://itunes.apple.com/search") == \
        "https://itunes.apple.com/search"


def test_multi_endpoint_requires_probing(monkeypatch):
    monkeypatch.delenv(meta_tronome.AUTO_ENV, raising=False)
    monkeypatch.setenv("META_TRONOME_URLS", "http://p:1,http://s:1")
    called = []
    def _p(url, timeout=3.0):
        called.append(url)
        return url == "http://s:1"
    monkeypatch.setattr(meta_tronome, "_probe", _p)
    meta_tronome._state["key"] = None
    assert meta_tronome.enabled() is True
    assert meta_tronome.proxy_url("https://itunes.apple.com/search") == \
        "http://s:1/proxy/itunes/search"
    assert called == ["http://p:1", "http://s:1"]


def test_single_explicit_still_no_probe(monkeypatch):
    # (A) default: one explicit endpoint must not probe and must not failover.
    monkeypatch.delenv(meta_tronome.AUTO_ENV, raising=False)
    monkeypatch.delenv("META_TRONOME_URLS", raising=False)
    monkeypatch.setenv("META_TRONOME_URL", "http://p:1")
    def boom(*a, **k):
        raise AssertionError("single explicit endpoint must not probe")
    monkeypatch.setattr(meta_tronome, "_probe", boom)
    meta_tronome._state["key"] = None
    assert meta_tronome.enabled() is True
    assert meta_tronome.proxy_url("https://itunes.apple.com/search") == \
        "http://p:1/proxy/itunes/search"
