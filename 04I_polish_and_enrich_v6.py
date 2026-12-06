"""
=============================================================================
Sonic Phoenix — Phase 4I: Polish + enrich v6 (CANONICAL / CROWN JEWEL)
=============================================================================
Status : CANONICAL — this is the script you actually want to run for
         enrichment. It supersedes 04A, 04B, 04D, 04G, and 04H.
Run if : You have a sorted library and want canonical iTunes metadata,
         high-res cover art (sidecar + embedded), and synced/plain
         lyrics for every track.

Pipeline (per track)
--------------------
1. **Read tags or filename.** ``get_tags()`` reads ID3/Vorbis tags and
   falls back to ``<Artist> - <Title>`` filename parsing. Placeholder
   values like ``Unknown``, ``Various``, ``Soundtrack`` are ignored so
   the fallback path runs.
2. **Denoise.** ``denoise()`` strips:
     * Leading track numbers like ``01.`` / ``1-04 - ``
     * Junk tag fragments and noise patterns
     * Domain suffixes (``www.foo.com``, ``foo.in``, ``foo.cc``)
     * Bracketed annotations
     * Quality markers (``128kbps``, ``320kbps``, ``vbr``, ``hq``)
     * Underscores → spaces, redundant whitespace, trailing dashes
   Crucially, it does **NOT** strip standalone digits — the names
   "50 Cent" and "2 Chainz" survive.
3. **Build query candidates.** ``get_search_queries()`` returns up to
   three candidate strings in decreasing precision:
     a. ``"artist title"``
     b. ``"first_artist title"`` (split on ``,``)
     c. ``"title"`` only
   It also strips a leading bare numeric token (e.g. ``"04 2 Chainz"``
   → ``"2 Chainz"``).
4. **iTunes lookup with country rotation + retries.** Each query is
   tried against the iTunes Search API; ``ITUNES_COUNTRIES`` rotates
   between ``us`` and ``gb`` to dodge per-region rate limits, and a
   browser-like User-Agent header is sent. HTTP 403/429 triggers a
   5-second backoff and up to ``NETWORK_RETRY_ATTEMPTS`` retries.
5. **Strict subset matcher.** ``is_match()`` requires *both* the
   artist and title to agree (substring match on alphanumeric-only
   tokens, OR fuzzy ratio > 0.7), with one carve-out for the inverted
   case where the source had artist and title swapped.
6. **Apply the metadata.** On a confident match:
     a. Rewrite ID3/Vorbis ``artist``, ``title``, ``album`` tags.
     b. Rename the file to the official title (collision-safe).
     c. Download a 1000×1000 sidecar ``.jpg``. If Pillow is installed,
        embed it directly into the ID3 ``APIC`` frame so players that
        ignore sidecars still see the art.
     d. Fetch lyrics from LrcLib (also fuzzy-verified) and write a
        sidecar ``.txt`` (preferring synced over plain when available).

The script walks every language folder under ``SORTED_ROOT`` (skipping
``SKIP_DIRNAMES``), so it is fully language-agnostic.

Dependencies
------------
- mutagen (always)
- Pillow (optional — only used for embedded art; sidecars work without it)
=============================================================================
"""

from __future__ import annotations

import difflib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from itertools import cycle
from pathlib import Path

from shared_rate_limiter import SharedRateLimiter

from mutagen.easyid3 import EasyID3
from mutagen.flac import FLAC
from mutagen.id3 import APIC, ID3, ID3NoHeaderError
from mutagen.mp3 import MP3

import config
import pipeline_utils
import meta_tronome

_LOG = pipeline_utils.configure_logging("enrich")

ITUNES_URL = meta_tronome.proxy_url("https://itunes.apple.com/search")
LRCLIB_SEARCH_URL = meta_tronome.proxy_url("https://lrclib.net/api/search")

USER_AGENT = config.ITUNES_USER_AGENT
LRCLIB_USER_AGENT = config.LRCLIB_USER_AGENT

# Shared rate limiters so Blissful and ultimate-music-manager
# don't hammer the same services simultaneously.
_ITUNES_LIMITER = meta_tronome.NoOpWhenProxied(SharedRateLimiter())
_LRCLIB_LIMITER = meta_tronome.NoOpWhenProxied(SharedRateLimiter())

JUNK_PATTERNS = [
    r"(www\.)?[a-zA-Z0-9-]+\.(com|net|org|pk|in|me|biz|info|co|uk|cc|us)(\.[a-zA-Z]{2})?",
    r"jaynyctorrents", r"mp3zica", r"mr-jatt", r"wapking", r"freshmaza",
    r"songslover", r"pagalworld", r"djmaza", r"mp3mad", r"hungamatime",
    r"\[.*?\]", r"\(.*?\)",
    r"128kbps", r"320kbps", r"vbr", r"hq", r"cdrip",
    r"official video", r"full song", r"remix by.*", r"dj .* remix",
    r"kbps", r"original clean", r"exclusive",
]

PLACEHOLDER_TOKENS = ("unknown", "noartist", "various", "soundtrack")
DIRTY_PATH_TOKENS = ("unknown", "noartist", "songslover", "pagalworld")

# Lazy import of Pillow — embedded art is optional.
try:
    from PIL import Image  # noqa: F401  (imported for side effect / version check)
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False


# ---------------------------------------------------------------------------
# Text cleaning helpers
# ---------------------------------------------------------------------------
def denoise(text: str | None) -> str:
    """Strip junk patterns and leading track numbers without breaking digit-named artists."""
    if not text:
        return ""
    clean = re.sub(r"^(\d+[-.])+\s*", "", text)
    for pattern in JUNK_PATTERNS:
        clean = re.sub(pattern, "", clean, flags=re.IGNORECASE)
    clean = clean.replace("_", " ")
    clean = re.sub(r"\s+", " ", clean).strip(" -")
    return clean


def clean_alpha(s: str) -> str:
    """Reduce a string to ``[a-z0-9]`` only — used for tolerant substring matching."""
    return re.sub(r"[^a-z0-9]", "", s.lower())


def get_fuzzy_ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------
def is_match(q_art: str, q_tit: str, r_art: str, r_tit: str) -> bool:
    """
    Strict subset matcher.

    Requires *both* the artist AND the title to agree (substring on the
    alphanumeric-only forms, OR fuzzy ratio > 0.7), with one carve-out
    for the inverted case where the source had artist and title swapped.
    """
    c_qa, c_qt = clean_alpha(q_art), clean_alpha(q_tit)
    c_ra, c_rt = clean_alpha(r_art), clean_alpha(r_tit)
    if len(c_qa) < 2 and len(c_qt) < 2:
        return False

    art_match = False
    if len(c_qa) > 2 and (c_qa in c_ra or c_ra in c_qa):
        art_match = True
    elif len(c_qa) > 2 and get_fuzzy_ratio(c_qa, c_ra) > 0.7:
        art_match = True

    tit_match = False
    if len(c_qt) > 2 and (c_qt in c_rt or c_rt in c_qt):
        tit_match = True
    elif len(c_qt) > 2 and get_fuzzy_ratio(c_qt, c_rt) > 0.7:
        tit_match = True

    inverted_match = (
        len(c_qa) > 2 and len(c_qt) > 2
        and (c_qa in c_rt or c_rt in c_qa)
        and (c_qt in c_ra or c_ra in c_qt)
    )

    return (art_match and tit_match) or inverted_match


# ---------------------------------------------------------------------------
# Tag reading
# ---------------------------------------------------------------------------
def get_tags(file_path: Path) -> tuple[str, str]:
    """Return ``(artist, title)``, after denoising and placeholder rejection."""
    artist: str | None = None
    title: str | None = None
    try:
        if file_path.suffix.lower() == ".mp3":
            audio = EasyID3(file_path)
            artist = (audio.get("artist") or [None])[0]
            title = (audio.get("title") or [None])[0]
        elif file_path.suffix.lower() == ".flac":
            audio = FLAC(file_path)
            artist = (audio.get("artist") or [None])[0]
            title = (audio.get("title") or [None])[0]
    except Exception:  # noqa: BLE001
        pass

    # Reject placeholder tag values so the filename fallback runs.
    if artist and any(tok in clean_alpha(artist) for tok in PLACEHOLDER_TOKENS):
        artist = None

    filename = file_path.stem
    if not artist:
        if " - " in filename:
            parts = filename.split(" - ", 1)
            artist, title = parts[0], parts[1]
        else:
            artist, title = file_path.parent.name, filename

    # If the folder-derived artist is *also* a placeholder, blank it out.
    if artist and any(tok in clean_alpha(artist) for tok in PLACEHOLDER_TOKENS):
        artist = ""

    return denoise(artist), denoise(title)


# ---------------------------------------------------------------------------
# iTunes lookup
# ---------------------------------------------------------------------------
def get_search_queries(artist: str, title: str) -> list[str]:
    """Return up to three candidate query strings, in decreasing precision."""
    s_art = artist
    if s_art and s_art.split() and s_art.split()[0].isdigit():
        s_art = " ".join(s_art.split()[1:])
    s_tit = title
    if s_tit and s_tit.split() and s_tit.split()[0].isdigit():
        s_tit = " ".join(s_tit.split()[1:])

    queries: list[str] = [f"{s_art} {s_tit}".strip()]
    if s_art and "," in s_art:
        queries.append(f"{s_art.split(',')[0]} {s_tit}".strip())
    if s_tit:
        queries.append(s_tit)
    return queries


def _country_iter() -> "cycle[str]":
    """Round-robin through configured iTunes country codes (defaults to us, gb)."""
    countries = list(config.ITUNES_COUNTRIES) or ["us"]
    return cycle(countries)


_country_cycle = _country_iter()


def fetch_official(artist: str, title: str) -> dict | None:
    """Query iTunes with country rotation, retries, and the strict matcher."""
    _ITUNES_LIMITER.acquire("itunes.apple.com")
    for query in get_search_queries(artist, title):
        if len(query) < 2:
            continue

        retries = config.NETWORK_RETRY_ATTEMPTS
        while retries > 0:
            country = next(_country_cycle)
            try:
                params = urllib.parse.urlencode({
                    "term": query,
                    "entity": "musicTrack",
                    "limit": 10,
                    "country": country,
                })
                req = urllib.request.Request(
                    f"{ITUNES_URL}?{params}",
                    headers={"User-Agent": USER_AGENT},
                )
                data = pipeline_utils.urlopen_json_cached(
                    req, timeout=config.NETWORK_TIMEOUT_SECONDS
                )
                _ITUNES_LIMITER.record_request("itunes.apple.com")
                for res in data.get("results", []):
                    if is_match(
                        artist, title,
                        res.get("artistName", ""),
                        res.get("trackName", ""),
                    ):
                        return {
                            "artist": res.get("artistName", ""),
                            "title": res.get("trackName", ""),
                            "album": res.get("collectionName", "Unknown"),
                            "art_url": res.get("artworkUrl100", "").replace(
                                "100x100", "1000x1000"
                            ),
                        }
                time.sleep(1.5)  # respectful baseline
                break  # query exhausted with no match — try the next query
            except urllib.error.HTTPError as exc:
                if exc.code in (403, 429):
                    _ITUNES_LIMITER.record_backoff("itunes.apple.com", 60)
                    print(f"  [RATE LIMIT] {exc.code} on country={country}; sleeping 5s")
                    time.sleep(5)
                    retries -= 1
                else:
                    break
            except Exception:  # noqa: BLE001
                break
    return None


def fetch_lyrics(artist: str, title: str) -> str | None:
    """Fetch synced (preferred) or plain lyrics from LrcLib, fuzzy-verified."""
    _LRCLIB_LIMITER.acquire("lrclib.net")
    try:
        params = urllib.parse.urlencode({"q": f"{artist} {title}"})
        req = urllib.request.Request(
            f"{LRCLIB_SEARCH_URL}?{params}",
            headers={"User-Agent": LRCLIB_USER_AGENT},
        )
        results = pipeline_utils.urlopen_json_cached(
            req, timeout=config.NETWORK_TIMEOUT_SECONDS
        )
        _LRCLIB_LIMITER.record_request("lrclib.net")
        for res in results:
            if is_match(
                artist, title,
                res.get("artistName", ""),
                res.get("trackName", ""),
            ):
                return res.get("syncedLyrics") or res.get("plainLyrics")
    except Exception:  # noqa: BLE001
        pass
    return None


# ---------------------------------------------------------------------------
# File mutation
# ---------------------------------------------------------------------------
def rename_file(file_path: Path, official_title: str) -> Path:
    """Rename to ``<official title>.<ext>`` with collision suffixes.

    Also updates the origin map so that the ``sorted_path`` reference stays
    accurate after the move (see Finding 07).
    """
    try:
        clean_title = "".join(
            c for c in official_title if c.isalnum() or c in (" ", "-", "_")
        ).strip()
        if not clean_title:
            return file_path
        new_path = file_path.parent / f"{clean_title}{file_path.suffix}"
        if file_path == new_path:
            return file_path

        counter = 1
        while new_path.exists():
            new_path = file_path.parent / f"{clean_title} ({counter}){file_path.suffix}"
            counter += 1
        os.rename(file_path, new_path)

        # Keep the origin map's sorted_path pointing at the new location.
        try:
            origin_map = pipeline_utils.read_json(config.ORIGIN_MAP, {})
            changed = False
            for entry in origin_map.values():
                if entry.get("sorted_path") == str(file_path):
                    entry["sorted_path"] = str(new_path)
                    changed = True
            if changed:
                pipeline_utils.atomic_write_json(config.ORIGIN_MAP, origin_map)
        except Exception:
            pass  # origin map is advisory; never fail the rename on map errors
        return new_path
    except OSError:
        return file_path


def write_tags(file_path: Path, meta: dict) -> None:
    """Write canonical metadata to ID3 (mp3) or Vorbis (flac)."""
    try:
        if file_path.suffix.lower() == ".mp3":
            audio = EasyID3(file_path)
        elif file_path.suffix.lower() == ".flac":
            audio = FLAC(file_path)
        else:
            return
        audio["artist"] = meta["artist"]
        audio["title"] = meta["title"]
        audio["album"] = meta["album"]
        audio.save()
    except Exception as exc:  # noqa: BLE001
        print(f"  [TAG] {exc}")


def embed_cover(file_path: Path, art_bytes: bytes) -> None:
    """Embed JPEG art into the ID3 APIC frame (mp3 only)."""
    if file_path.suffix.lower() != ".mp3":
        return
    try:
        try:
            tags = ID3(file_path)
        except ID3NoHeaderError:
            audio = MP3(file_path)
            audio.add_tags()
            tags = audio.tags
        # Replace any existing front-cover art.
        tags.delall("APIC")
        tags.add(
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,  # front cover
                desc="Cover",
                data=art_bytes,
            )
        )
        tags.save(file_path)
    except Exception as exc:  # noqa: BLE001
        print(f"  [EMBED] {exc}")


def download_art(art_url: str) -> bytes | None:
    try:
        req = urllib.request.Request(art_url, headers={"User-Agent": USER_AGENT})
        return pipeline_utils.urlopen_bytes_cached(
            req, timeout=config.NETWORK_TIMEOUT_SECONDS
        )
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------
def _prompt_fallback(url: str) -> bool:
    """Ask the user whether to fall back to direct + limiter (D2).

    Returns True to use direct + shared limiter, False to stay on the proxy.
    Non-interactive (EOF) falls back to the safe direct path.
    """
    try:
        answer = input(
            f"meta-tronome proxy is unreachable at {url}. "
            f"Fall back to direct metadata + shared limiter for this run? [Y/n] "
        )
    except EOFError:
        return True  # non-interactive: safe fallback
    return answer.strip().lower() not in ("n", "no")


def polish_and_enrich() -> None:
    # Resolve the backend once (auto mode may prompt via _prompt_fallback),
    # then bind the proxied/direct URLs this run will use.
    meta_tronome.setup(ask=_prompt_fallback)
    global ITUNES_URL, LRCLIB_SEARCH_URL
    ITUNES_URL = meta_tronome.proxy_url("https://itunes.apple.com/search")
    LRCLIB_SEARCH_URL = meta_tronome.proxy_url("https://lrclib.net/api/search")
    print("--- Phase 4I: Polish + enrich (canonical) ---")
    config.require_music_root()
    config.ensure_dirs()

    if not config.SORTED_ROOT.exists():
        print(f"[error] {config.SORTED_ROOT} does not exist.")
        return

    files_to_process: list[Path] = []
    for root, dirs, files in os.walk(config.SORTED_ROOT):
        dirs[:] = [d for d in dirs if d not in config.SKIP_DIRNAMES]
        for f in files:
            if f.lower().endswith((".mp3", ".flac")):
                files_to_process.append(Path(root) / f)

    total = len(files_to_process)
    print(f"Found {total} tracks under {config.SORTED_ROOT}\n")

    stats = {"synced": 0, "art": 0, "embedded": 0, "lyrics": 0, "skipped": 0}

    for idx, fpath in enumerate(files_to_process):
        artist, title = get_tags(fpath)

        art_path = fpath.with_suffix(".jpg")
        lyr_path = fpath.with_suffix(".txt")

        path_clean = clean_alpha(str(fpath))
        is_clean_path = not any(tok in path_clean for tok in DIRTY_PATH_TOKENS)

        # Already enriched + clean → skip the cheap way.
        if art_path.exists() and lyr_path.exists() and is_clean_path:
            stats["skipped"] += 1
            if idx % 100 == 0:
                print(f"[{idx}/{total}] skip (clean): {title}")
            continue

        print(f"[{idx}/{total}] '{artist}' - '{title}'")

        meta = fetch_official(artist, title)
        curr_file = fpath

        if not meta:
            print("  [skip] no iTunes match")
            time.sleep(0.3)
            continue

        # 1. Tags
        write_tags(curr_file, meta)

        # 2. Rename to official title
        new_file = rename_file(curr_file, meta["title"])
        if new_file != curr_file:
            print(f"  [RENAME] {curr_file.name} -> {new_file.name}")
            curr_file = new_file

        # 3. Art (sidecar + optional embed)
        art_path = curr_file.with_suffix(".jpg")
        if not art_path.exists() and meta.get("art_url"):
            art_bytes = download_art(meta["art_url"])
            if art_bytes:
                try:
                    art_path.write_bytes(art_bytes)
                    stats["art"] += 1
                    print("  [ART] sidecar 1000x1000")
                    embed_cover(curr_file, art_bytes)
                    stats["embedded"] += 1
                except OSError as exc:
                    print(f"  [ART] {exc}")

        # 4. Lyrics — opt-in via config.lyrics_enabled() (default off).
        lyr_path = curr_file.with_suffix(".txt")
        if not lyr_path.exists() and config.lyrics_enabled():
            lyrics = fetch_lyrics(meta["artist"], meta["title"])
            if lyrics:
                try:
                    lyr_path.write_text(lyrics, encoding="utf-8")
                    stats["lyrics"] += 1
                    print("  [LYRICS] ok")
                except OSError as exc:
                    print(f"  [LYRICS] {exc}")

        stats["synced"] += 1
        print(f"  [OK] {meta['title']}")
        time.sleep(0.3)

    print("\n--- Phase 4I complete ---")
    print(f"  synced       : {stats['synced']}")
    print(f"  art sidecars : {stats['art']}")
    print(f"  art embedded : {stats['embedded']}")
    print(f"  lyrics       : {stats['lyrics']}")
    print(f"  pre-clean    : {stats['skipped']}")

    report = {"total": total, "timestamp": time.time(), **stats}
    pipeline_utils.atomic_write_json(config.ENRICHMENT_REPORT, report)
    print(f"  report       : {config.ENRICHMENT_REPORT}")


if __name__ == "__main__":
    polish_and_enrich()
