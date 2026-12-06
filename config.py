"""
=============================================================================
Sonic Phoenix — Central Configuration Module
=============================================================================

This module is the SINGLE SOURCE OF TRUTH for every path, constant, and tuning
knob used by the Sonic Phoenix pipeline. Every other script imports from here,
which means a new developer can clone this repo, copy ``.env.example`` to
``.env``, point it at their own music folder, and run the pipeline unchanged.

How it works
------------
1. The module first loads environment variables from a ``.env`` file if one
   exists next to this file (via ``python-dotenv``). ``python-dotenv`` is an
   optional dependency — if it is not installed, we silently fall back to
   whatever is already set in the real process environment.
2. Every path is resolved from environment variables with sensible defaults.
   The only variable you MUST set is ``MUSIC_ROOT``; everything else is
   derived from it unless you want to override it.
3. Path constants are exposed as ``pathlib.Path`` objects so downstream
   scripts get type-safe, cross-platform path handling for free.

Required environment variables
------------------------------
MUSIC_ROOT
    Absolute path to the root of the music collection you want to organise.
    Example (Windows): ``C:\\Users\\you\\Music``
    Example (macOS):   ``/Users/you/Music``
    Example (Linux):   ``/home/you/Music``

Optional environment variables (with defaults)
----------------------------------------------
SORTED_ROOT        default: ``<MUSIC_ROOT>/Sorted``
DATA_DIR           default: ``<MUSIC_ROOT>/.data`` | Machine-generated JSON artifacts
STATE_DIR          default: ``<MUSIC_ROOT>/.state`` | Durable state: backups, origin maps, reports, stage ledger
DUPLICATES_STAGING default: ``<MUSIC_ROOT>/sonic-phoenix/Duplicates_Staging``
UNIDENTIFIED_DIR   default: ``<SORTED_ROOT>/Unidentified``
FFMPEG_BIN         default: ``<MUSIC_ROOT>/ffmpeg/bin`` (optional; only used
                   by Shazam scripts that need to decode non-MP3 formats)
SHAZAM_CONCURRENCY default: 20   (how many Shazam identify calls run in
                                  parallel — lower this if you get rate
                                  limited)
ITUNES_COUNTRIES   default: "US,GB" (comma-separated list of ITunes country
                                     codes to rotate through when enriching
                                     metadata — helps dodge rate limits)
SPOTIFY_CLIENT_ID      required ONLY for Phase 6 (Spotify sync)
SPOTIFY_CLIENT_SECRET  required ONLY for Phase 6
SPOTIFY_REDIRECT_URI   default: ``http://127.0.0.1:8888/callback``

Design notes
------------
- The module is intentionally dependency-light: it imports only the standard
  library plus an optional ``dotenv`` hook so that it can be imported by every
  script in the project without pulling in heavy runtime deps.
- Nothing in this file writes to disk. Directories are created lazily by the
  scripts that need them (``ensure_dirs()`` is a convenience helper, not a
  side effect at import time).
- Language-agnostic: the pipeline does NOT hardcode any language list. The
  langdetect library in Phase 2 will create whatever language folders your
  collection needs automatically. If you want to bias classification for a
  specific language (e.g. Bollywood / Bhangra artist names the NLP can't
  detect from Latin-script titles), drop a JSON override file under
  ``config/language_hints/`` — see README for the format.
=============================================================================
"""

from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------------------
# Optional .env loader
# ---------------------------------------------------------------------------
# We try to load a .env file sitting next to this module. This is OPTIONAL:
# the pipeline works fine if the user prefers to export environment variables
# in their shell instead. If python-dotenv is not installed, we silently skip
# this step so the import never fails on a clean checkout.
_REPO_DIR = Path(__file__).resolve().parent
_ENV_FILE = _REPO_DIR / ".env"
try:  # pragma: no cover - best-effort, not critical to correctness
    from dotenv import load_dotenv  # type: ignore

    if _ENV_FILE.exists():
        load_dotenv(_ENV_FILE)
except ImportError:
    # python-dotenv not installed — parse the simple KEY=VALUE .env format
    # locally so the skill still works on a clean machine.
    if _ENV_FILE.exists():
        for _line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _key, _value = _line.split("=", 1)
            _key, _value = _key.strip(), _value.strip().strip('"').strip("'")
            os.environ.setdefault(_key, _value)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _env_path(var_name: str, default: Path) -> Path:
    """Read a path from the environment, returning ``default`` if unset.

    The returned path is always resolved to an absolute ``pathlib.Path``.
    """
    raw = os.environ.get(var_name)
    if raw is None or raw.strip() == "":
        return default
    return Path(raw).expanduser().resolve()


def _env_int(var_name: str, default: int) -> int:
    """Read an int from the environment, tolerating whitespace and bad input."""
    raw = os.environ.get(var_name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_list(var_name: str, default: list[str]) -> list[str]:
    """Read a comma-separated list from the environment."""
    raw = os.environ.get(var_name)
    if raw is None or raw.strip() == "":
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


# ---------------------------------------------------------------------------
# Core paths
# ---------------------------------------------------------------------------
# MUSIC_ROOT is the only variable the user is REQUIRED to set. If it is
# missing we fall back to the parent of this repo folder, which is the
# expected layout when sonic-phoenix has been cloned directly into the music
# root (``<MUSIC_ROOT>/sonic-phoenix``). This is the workflow the README
# recommends and makes the zero-config experience "just work".
MUSIC_ROOT: Path = _env_path("MUSIC_ROOT", _REPO_DIR.parent)

# The destination hierarchy the pipeline builds:
#   <SORTED_ROOT>/<Language>/<Artist>/<Album>/<Artist> - <Title>.<ext>
SORTED_ROOT: Path = _env_path("SORTED_ROOT", MUSIC_ROOT / "Sorted")

# Working data: regenerable caches, metadata catalogs, Shazam results,
# enrichment reports and logs. Everything here can be recreated between
# runs and is safe to delete. Durable state (backups, origin maps, reports
# and the stage ledger) lives under STATE_DIR.
DATA_DIR: Path = _env_path("DATA_DIR", MUSIC_ROOT / ".data")

# Durable state: backups, origin maps, reports, state ledger. Unlike
# DATA_DIR this directory is NOT disposable — its contents are meant to
# survive clean re-runs of the pipeline. It is deliberately OUTSIDE
# DATA_DIR so that clearing the caches never clears rollback state.
STATE_DIR: Path = _env_path("STATE_DIR", MUSIC_ROOT / ".state")


def guard_data_dir_deletion(path: Path) -> None:
    """Refuse to delete durable state. ``DATA_DIR`` caches are disposable."""
    resolved = Path(path).resolve()
    durable = STATE_DIR.resolve()
    if resolved == durable or durable in resolved.parents:
        raise SystemExit(
            f"Refusing to delete {path}: it is durable state under "
            f"STATE_DIR={STATE_DIR}. Only DATA_DIR (caches) is disposable."
        )

# Staging area for suspected duplicates. The pipeline NEVER deletes audio;
# it only moves into this folder so the user can review and delete manually.
DUPLICATES_STAGING: Path = _env_path(
    "DUPLICATES_STAGING", _REPO_DIR / "Duplicates_Staging"
)

# Fallback destination for files Shazam could not identify. These are kept,
# not deleted, so the user can inspect them later.
UNIDENTIFIED_DIR: Path = _env_path("UNIDENTIFIED_DIR", SORTED_ROOT / "Unidentified")

# Optional: portable FFmpeg install. shazamio can use the system-wide ffmpeg
# if one is on PATH; this variable exists so developers on Windows without
# ffmpeg installed globally can drop a portable copy next to the music root
# and have the Shazam scripts pick it up automatically.
FFMPEG_BIN: Path = _env_path("FFMPEG_BIN", MUSIC_ROOT / "ffmpeg" / "bin")


# ---------------------------------------------------------------------------
# Canonical data file paths
# ---------------------------------------------------------------------------
# These are the JSON artifacts produced and consumed by the pipeline. Keeping
# the filenames centralised here means a developer can track data lineage by
# reading this one block instead of grepping scripts.

# Phase 1 — Metadata extraction (mutagen-based, pre-Shazam)
METADATA_CATALOG = DATA_DIR / "metadata_catalog.json"

# Phase 1 — Shazam acoustic identification (source of truth for tags)
SHAZAM_RESULTS = DATA_DIR / "shazam_final_results.json"
SHAZAM_HASH_RESULTS = DATA_DIR / "shazam_hash_results.json"

# Phase 2 — SHA-256 deduplication catalog
HASH_CATALOG = DATA_DIR / "catalog.json"
HASH_TIMESTAMPS = DATA_DIR / "hash_timestamps.json"

# Phase 4 — Enrichment caches and reports
ENRICHMENT_REPORT = DATA_DIR / "enrichment_report.json"
ORIGIN_MAP = DATA_DIR / "origin_map.json"
PUBLISH_REPORT: Path = DATA_DIR / "publish_report.json"
IN_PLACE_REPORT = DATA_DIR / "in_place_enrichment_report.json"
IN_PLACE_STATE = STATE_DIR / "in_place_state.json"
TAG_BACKUP_DIR: Path = STATE_DIR / "tag_backups"
MISMATCH_REPORT = DATA_DIR / "mismatch_report.json"

# Phase 5 — Finalised, read-only library snapshot
FINAL_CATALOG = DATA_DIR / "final_catalog.json"

# Phase 6 — Spotify sync state (resumable)
SPOTIFY_TOKEN_CACHE = STATE_DIR / ".spotify_token_cache"
SPOTIFY_SYNC_STATE = STATE_DIR / "spotify_sync_state.json"
SPOTIFY_DISCOVERY_STATE = STATE_DIR / "discovery_sync_state.json"
SPOTIFY_BACKUP_DIR = STATE_DIR / "spotify_backups"


# ---------------------------------------------------------------------------
# Tuning knobs
# ---------------------------------------------------------------------------
# Number of concurrent Shazam recogniser calls. 10 is a safe default
# on a residential connection; drop to 5–10 if you see HTTP 429 responses.
SHAZAM_CONCURRENCY: int = _env_int("SHAZAM_CONCURRENCY", 10)

# Optional fallback for files Shazam cannot identify. Requires an AcoustID
# API key and the fpcalc binary (from chromaprint). Without a key, the
# fallback is skipped silently and Shazam failures remain unchanged.
ACOUSTID_API_KEY: str = os.environ.get("ACOUSTID_API_KEY", "")

# Lidarr API — primary metadata source for in-place enrichment.
LIDARR_API_URL: str = os.environ.get("LIDARR_API_URL", "http://localhost:8686/api/v1")
# Optional host path to a Lidarr config.xml to read the API key from. Prefer
# LIDARR_API_KEY in .env; this path must not be hardcoded in a public repo.
LIDARR_CONFIG_PATH: str = os.environ.get("LIDARR_CONFIG_PATH", "")
LIDARR_INDEX_TTL_SECONDS: int = _env_int("LIDARR_INDEX_TTL_SECONDS", 3600)

# Retry policy for flaky network calls (Shazam, iTunes, LrcLib).
NETWORK_RETRY_ATTEMPTS: int = _env_int("NETWORK_RETRY_ATTEMPTS", 3)
NETWORK_TIMEOUT_SECONDS: int = _env_int("NETWORK_TIMEOUT_SECONDS", 60)
SHAZAM_RETRY_COOLDOWN_SECONDS: int = _env_int("SHAZAM_RETRY_COOLDOWN_SECONDS", 3600)
NETWORK_CACHE_DIR: Path = _env_path("NETWORK_CACHE_DIR", DATA_DIR / "network_cache")

# iTunes Search API country codes we rotate through to dodge regional rate
# limits. If the first country returns a 403 we retry with the next one.
ITUNES_COUNTRIES: list[str] = _env_list("ITUNES_COUNTRIES", ["US", "GB"])

# Audio file extensions the pipeline recognises. Add or remove freely.
# These are the formats that may exist in the library (discoverable).
AUDIO_EXTENSIONS: set[str] = {".mp3", ".m4a", ".flac", ".wav", ".ogg", ".wma", ".aac", ".opus"}

# Audio file extensions that are taggable (readable/writable by mutagen).
# Formats such as .ogg/.opus/.aac/.wma may be played but cannot be written
# with ID3/Vorbis/MP4 tags, so they are reported as untaggable and skipped.
TAGGABLE_EXTENSIONS: set[str] = {".mp3", ".m4a", ".flac", ".wav"}

# Lyrics are opt-in: fetched only when explicitly enabled. The default for
# the enrichment phases is off (04I does not fetch lyrics unless the policy
# below says so). This is the single source of truth for the lyric policy.
_LYRICS_ENABLED: bool = False


def lyrics_enabled(force: bool = False) -> bool:
    """Return True when lyric fetching is enabled (opt-in, default off)."""
    return force or _LYRICS_ENABLED


# ---------------------------------------------------------------------------
# Spotify credentials (Phase 6 only)
# ---------------------------------------------------------------------------
# These are read lazily at import time so Phase 1–5 scripts don't fail to
# import just because the user hasn't set up Spotify yet. Phase 6 scripts
# re-check these at run-time and emit a friendly error if they're missing.
SPOTIFY_CLIENT_ID: str | None = os.environ.get("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET: str | None = os.environ.get("SPOTIFY_CLIENT_SECRET")
SPOTIFY_REDIRECT_URI: str = os.environ.get(
    "SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback"
)
SPOTIFY_SCOPES: str = (
    "user-library-read "
    "playlist-read-private "
    "playlist-modify-public "
    "playlist-modify-private "
    "user-top-read "
    "user-follow-read"
)

# ---------------------------------------------------------------------------
# Discogs (public API — optional key for higher rate limits)
# ---------------------------------------------------------------------------
# Create a Discogs app at https://www.discogs.com/settings/developers
# and paste the credentials here. A user-agent string is also required.
DISCOGS_CONSUMER_KEY: str | None = os.environ.get("DISCOGS_CONSUMER_KEY")
DISCOGS_CONSUMER_SECRET: str | None = os.environ.get("DISCOGS_CONSUMER_SECRET")
DISCOGS_USER_AGENT: str = os.environ.get(
    "DISCOGS_USER_AGENT", "ultimate-music-manager/1.0 (contact: your-email@example.com)"
)

# General application user agent.
APP_USER_AGENT: str = os.environ.get(
    "APP_USER_AGENT", "ultimate-music-manager/1.0 (contact: your-email@example.com)"
)

# MusicBrainz user agent — required by MusicBrainz API policy.
MUSICBRAINZ_USER_AGENT: str = os.environ.get(
    "MUSICBRAINZ_USER_AGENT", "ultimate-music-manager/1.0 (contact: your-email@example.com)"
)

# LrcLib user agent.
LRCLIB_USER_AGENT: str = os.environ.get(
    "LRCLIB_USER_AGENT", "ultimate-music-manager/1.0 (contact: your-email@example.com)"
)

# iTunes user agent.
ITUNES_USER_AGENT: str = os.environ.get(
    "ITUNES_USER_AGENT", "ultimate-music-manager/1.0 (contact: your-email@example.com)"
)

# ---------------------------------------------------------------------------
# meta-tronome metadata proxy (optional)
# ---------------------------------------------------------------------------
# When set, metadata-provider calls (MusicBrainz, Discogs, AcoustID,
# iTunes, LrcLib, Shazam) are routed through this caching, rate-limiting
# proxy and the local limiter is bypassed for those services. Unset =
# direct calls with the local limiter (the default, unchanged behaviour).
META_TRONOME_URL: str = os.environ.get("META_TRONOME_URL", "")

# (B) optional active-passive failover: comma-separated, primary first.
# When more than one endpoint is set the app probes in order and uses the
# first reachable, falling back to direct only if all are unreachable.
META_TRONOME_URLS: str = os.environ.get("META_TRONOME_URLS", "")

# ---------------------------------------------------------------------------
# Soundcloud (API client ID — optional, for track/album lookup)
# ---------------------------------------------------------------------------
# Register an app at https://developers.soundcloud.com/
SOUNDCLOUD_CLIENT_ID: str | None = os.environ.get("SOUNDCLOUD_CLIENT_ID")

# ---------------------------------------------------------------------------
# Bandcamp (no official public API — optional key if using a third-party wrapper)
# ---------------------------------------------------------------------------
BANDCAMP_API_KEY: str | None = os.environ.get("BANDCAMP_API_KEY")
BANDCAMP_API_URL: str = os.environ.get(
    "BANDCAMP_API_URL", "https://api.bandcamp.com/api/v1"
)


# ---------------------------------------------------------------------------
# Directories the pipeline should skip when walking MUSIC_ROOT
# ---------------------------------------------------------------------------
# Any folder whose name appears in this set is pruned during os.walk so the
# pipeline never tries to re-process its own working state.
SKIP_DIRNAMES: set[str] = {
    "sonic-phoenix",
    ".data",
    ".state",
    ".venv",
    ".venv12",
    ".git",
    ".gemini",
    ".agents",
    "__pycache__",
    "ffmpeg",
    "Duplicates_Staging",
    ".deleted",
}


# ---------------------------------------------------------------------------
# Convenience helpers
# ---------------------------------------------------------------------------
def ensure_dirs() -> None:
    """Create all standard working directories if they do not exist.

    Scripts call this at the start of ``main()`` so a fresh checkout can run
    end-to-end without the user having to pre-create folders.
    """
    for directory in (DATA_DIR, DUPLICATES_STAGING, SORTED_ROOT, UNIDENTIFIED_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def ensure_ffmpeg_on_path() -> None:
    """Prepend ``FFMPEG_BIN`` to the process PATH if the directory exists.

    shazamio invokes ffmpeg as a subprocess to decode non-MP3 audio. On
    Windows without a global ffmpeg install it is handy to drop a portable
    build at ``<MUSIC_ROOT>/ffmpeg/`` and have the pipeline inject it
    automatically.
    """
    if FFMPEG_BIN.exists():
        current = os.environ.get("PATH", "")
        ffmpeg_str = str(FFMPEG_BIN)
        if ffmpeg_str not in current:
            os.environ["PATH"] = ffmpeg_str + os.pathsep + current


def require_music_root() -> Path:
    """Assert ``MUSIC_ROOT`` exists, raising a helpful error if not.

    Call this at the very top of every script's ``main()`` so misconfigured
    environments fail loudly and early instead of mysteriously later.
    """
    if not MUSIC_ROOT.exists():
        raise SystemExit(
            f"[config] MUSIC_ROOT does not exist: {MUSIC_ROOT}\n"
            f"         Set MUSIC_ROOT in your .env file or environment, "
            f"or clone this repo inside your music folder."
        )
    return MUSIC_ROOT


def require_spotify_credentials() -> tuple[str, str, str]:
    """Return ``(client_id, client_secret, redirect_uri)`` or raise."""
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        raise SystemExit(
            "[config] Spotify credentials missing.\n"
            "         Set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in your\n"
            "         .env file. See README.md → 'Phase 6: Spotify setup'."
        )
    return SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, SPOTIFY_REDIRECT_URI


# ---------------------------------------------------------------------------
# Human-readable summary (handy for `python -m sonic_phoenix.config` style
# sanity checks)
# ---------------------------------------------------------------------------
def describe() -> str:
    lines = [
        "Sonic Phoenix configuration",
        "---------------------------",
        f"MUSIC_ROOT          : {MUSIC_ROOT}",
        f"SORTED_ROOT         : {SORTED_ROOT}",
        f"DATA_DIR            : {DATA_DIR}",
        f"DUPLICATES_STAGING  : {DUPLICATES_STAGING}",
        f"UNIDENTIFIED_DIR    : {UNIDENTIFIED_DIR}",
        f"FFMPEG_BIN          : {FFMPEG_BIN} (exists: {FFMPEG_BIN.exists()})",
        f"SHAZAM_CONCURRENCY  : {SHAZAM_CONCURRENCY}",
        f"ITUNES_COUNTRIES    : {ITUNES_COUNTRIES}",
        f"Spotify configured  : {bool(SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET)}",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    print(describe())
