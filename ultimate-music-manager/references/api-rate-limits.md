# API Rate Limits — Per-Host Intervals and Circuit Breaker

Scope: the rate-limiting subsystem in `pipeline_utils.py` and `shared_rate_limiter.py`. Use this reference when adding or modifying any outbound HTTP call in the pipeline.

## Two limiters, two scopes

| Limiter | File | Scope | Used by |
|---------|------|-------|---------|
| `PerHostRateLimiter` | `pipeline_utils.py` | In-process, thread-safe — coordinates 8 `ThreadPoolExecutor` workers | `enrich_in_place.py` (Lidarr, cover art, LrcLib) |
| `SharedRateLimiter` | `shared_rate_limiter.py` | Cross-process — coordinates multiple processes on one host via `fcntl.flock` + JSON state file at `~/.shared_rate_limits.json` | `04I_polish_and_enrich_v6.py` (iTunes, LrcLib) |

Both must be used for every outbound HTTP request. Never call `urllib.request.urlopen` or `requests.get` directly — always route through the rate limiter first.

## Per-host minimum intervals (seconds)

| Host | `pipeline_utils` interval | `shared_rate_limiter` interval | Rationale |
|------|--------------------------|-------------------------------|-----------|
| `musicbrainz.org` | 1.15s | 1.1s | Strictly under 1 req/sec per MusicBrainz API policy |
| `api.acoustid.org` | 0.40s | 0.4s | Under 3 req/sec |
| `coverartarchive.org` / `archive.org` | 0.50s | — | Conservative spacing |
| `apple.com` / `itunes.apple.com` | 3.10s | 1.0s | Under ~20 req/min |
| `lrclib.net` | 0.25s | 1.0s | Generous allowance |
| `api.discogs.com` | — | 1.0s | Under 60 req/min target |

Env override: `SHARED_RATE_LIMIT_INTERVAL_<SERVICE>` (e.g. `SHARED_RATE_LIMIT_INTERVAL_ITUNES_APPLE_COM=2.0`).

## Circuit breaker behavior

- **Trigger:** HTTP 503 or 429 from any worker thread, or a `Retry-After` response header.
- **Effect:** The host's next-allowed timestamp is advanced by 30s (default backoff) or the `Retry-After` value if larger. All worker threads pause together instead of piling onto the throttled service.
- **Clear:** A successful response clears the circuit for that host.
- **Retry cap:** Max 2 attempts on 503/429, with 15s then 30s exponential backoff. Then fail fast — do not keep retrying against a blocked host, which risks an IP ban.

## Proxy routing (meta-tronome)

When the Docker `meta-tronome` proxy is configured (`META_TRONOME_URLS` in `.env`), metadata calls go through it instead of the local limiter entirely — the proxy caches and rate-limits centrally, so the circuit breaker and per-host intervals above do not apply to proxied calls. Use `meta_tronome.proxy_url(<direct_url>)` to rewrite the URL; wrap any local limiter in `meta_tronome.NoOpWhenProxied(...)` when running under the proxy. See `meta_tronome.py` and the SKILL.md **Proxy variant** note for the full wiring and the `import config`-before-`import meta_tronome` requirement.

## Usage pattern

```python
from pipeline_utils import rate_limited_urlopen, rate_limited_retry_with_backoff

# Wrap the request — rate_limited_urlopen acquires the slot before sending
# and records success/failure after (trips circuit breaker on 503/429).
with rate_limited_urlopen(req, timeout=timeout, host=hostname) as resp:
    data = resp.read()

# Or use the retry wrapper for calls that may need backoff:
result = rate_limited_retry_with_backoff(
    lambda: _fetch_once(),
    host='musicbrainz.org',
    attempts=2,
    base_delay=15.0,
    max_delay=30.0,
)
```

For `SharedRateLimiter` (cross-process):

```python
limiter = SharedRateLimiter()
limiter.acquire('itunes.apple.com')      # blocks until slot available
response = requests.get(url)             # make the request
limiter.record_request('itunes.apple.com')  # record actual request time
if response.status_code == 429:
    limiter.record_backoff('itunes.apple.com', 60)  # push next allowed forward
```

## User-Agent rule

All outbound requests must send `User-Agent: ultimate-music-manager/1.0 (contact: fkurevija@gmail.com)`. Never use `example.com` or omit the User-Agent. This applies to MusicBrainz, AcoustID, Cover Art Archive, iTunes, and LrcLib.

## Disk caching

AcoustID and MusicBrainz responses (including negative/not-found results) are cached atomically under `DATA_DIR/network_cache/` keyed by SHA-256 of the query string. Resumed runs never re-query already-checked tracks.

## User-Agent centralization

User-Agent strings are defined in `config.py` with **dummy placeholder defaults** (e.g. `"placeholder/0.0 (contact: replace@example.com)"`) and the real value is loaded from `.env` at runtime via `os.environ.get("VAR", dummy_default)`. This means:

- `config.py` can be updated or pulled from remote without overwriting the real User-Agent in `.env`
- Real credentials never land in git — only dummy defaults are committed
- Each script reads its User-Agent from `config` (e.g. `config.MUSICBRAINZ_USER_AGENT`, `config.LRCLIB_USER_AGENT`, `config.ITUNES_USER_AGENT`, `config.APP_USER_AGENT`) rather than hardcoding a string

User-Agent vars in `config.py`:

| Variable | Env override | Dummy default |
|----------|-------------|---------------|
| `APP_USER_AGENT` | `APP_USER_AGENT` | `placeholder/0.0 (contact: replace@example.com)` |
| `MUSICBRAINZ_USER_AGENT` | `MUSICBRAINZ_USER_AGENT` | `placeholder/0.0 (contact: replace@example.com)` |
| `LRCLIB_USER_AGENT` | `LRCLIB_USER_AGENT` | `placeholder/0.0 (contact: replace@example.com)` |
| `ITUNES_USER_AGENT` | `ITUNES_USER_AGENT` | `placeholder/0.0 (contact: replace@example.com)` |
| `DISCOGS_USER_AGENT` | `DISCOGS_USER_AGENT` | `placeholder/0.0 (contact: replace@example.com)` |

Add the real value to `.env` (gitignored, never committed):

```
APP_USER_AGENT=ultimate-music-manager/1.0 (contact: fkurevija@gmail.com)
MUSICBRAINZ_USER_AGENT=ultimate-music-manager/1.0 (contact: fkurevija@gmail.com)
LRCLIB_USER_AGENT=ultimate-music-manager/1.0 (contact: fkurevija@gmail.com)
ITUNES_USER_AGENT=iTunes/12.12.9 (Windows; Microsoft Windows 10 x64) AppleWebKit/603.1.30
DISCOGS_USER_AGENT=ultimate-music-manager/1.0 (contact: fkurevija@gmail.com)
```

**Rule:** Never hardcode a User-Agent string in a script — always read it from `config`. Never commit a real User-Agent contact value to `config.py` — use the dummy default.
