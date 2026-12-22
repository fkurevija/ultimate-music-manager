"""Enrich an existing music library in place, using Lidarr as metadata authority.

No Sorted tree, no copies, no moves, no publish-back. Files are retagged and
embedded artwork is written directly at their existing paths. Lyrics are
written as sidecar .txt files next to the audio when enabled.

By default this is a dry run. Pass --apply to write changes.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import mutagen
import shutil
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from mutagen import File as MutagenFile
from mutagen.easyid3 import EasyID3
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, TPOS, TRCK
from mutagen.mp4 import MP4, MP4Cover
from mutagen.wave import WAVE

import config
import pipeline_utils
import meta_tronome
import pipeline_state

LRCLIB_SEARCH_URL = meta_tronome.proxy_url("https://lrclib.net/api/search")
USER_AGENT = config.APP_USER_AGENT
CONTAINER_PREFIX = "/media/Music/"


def _latin(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def close_enough(a: str, b: str, threshold: float = 0.78) -> bool:
    na, nb = _latin(a), _latin(b)
    if not na or not nb:
        return False
    if na == nb or na in nb or nb in na:
        return True
    return difflib.SequenceMatcher(None, na, nb).ratio() >= threshold


_NUMERIC_TAG_KEYS = ("tracknumber", "discnumber")


def normalize_tag_value(key: str, value) -> str:
    """Canonical form of a tag value for comparison.

    Track and disc numbers compare by integer value, so ``"04"`` and ``"4"``
    are equal and a ``"4/12"`` total suffix is ignored. Anything else is
    compared as stripped text. ``None`` normalises to ``""``.
    """
    text = str(value if value is not None else "").strip()
    if key in _NUMERIC_TAG_KEYS:
        head = text.split("/", 1)[0].strip()
        if head.isdigit():
            return str(int(head))
    return text


def get_api_key() -> str | None:
    env_key = os.environ.get("LIDARR_API_KEY", "").strip()
    if env_key:
        return env_key
    cfg = Path(config.LIDARR_CONFIG_PATH) if config.LIDARR_CONFIG_PATH else None
    if cfg is None or not cfg.exists():
        return None
    text = cfg.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"<ApiKey>(.*?)</ApiKey>", text)
    if not match:
        return None
    return match.group(1).strip()


def api_get(path: str, api_key: str) -> object:
    url = f"{config.LIDARR_API_URL.rstrip('/')}{path}"
    req = urllib.request.Request(url, headers={"X-Api-Key": api_key, "User-Agent": USER_AGENT})
    with pipeline_utils.rate_limited_urlopen(req, timeout=config.NETWORK_TIMEOUT_SECONDS) as resp:
        return json.load(resp)


def api_get_safe(path: str, api_key: str):
    """Retry + circuit breaker wrapper around the Lidarr API."""
    breaker = pipeline_utils.CircuitBreaker("lidarr")

    def call():
        breaker.check()
        try:
            result = api_get(path, api_key)
            breaker.success()
            return result
        except Exception:
            breaker.failure()
            raise

    return pipeline_utils.retry_with_backoff(call, attempts=3, base_delay=1.0)


def cached_api_get(path: str, api_key: str, *, force: bool = False):
    digest = hashlib.sha256(path.encode("utf-8")).hexdigest()[:24]
    cache = config.DATA_DIR / "lidarr_cache" / f"{digest}.json"
    if not force and cache.exists():
        try:
            payload = json.loads(cache.read_text(encoding="utf-8"))
            if time.time() - payload.get("ts", 0) < config.LIDARR_INDEX_TTL_SECONDS:
                return payload["data"]
        except (OSError, json.JSONDecodeError, KeyError):
            pass
    data = api_get_safe(path, api_key)
    pipeline_utils.atomic_write_json(cache, {"ts": time.time(), "path": path, "data": data})
    return data


def file_fingerprint(path: Path) -> list[int]:
    st = path.stat()
    return [st.st_size, st.st_mtime_ns]


def state_key(path: Path) -> str:
    return hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:24]


def load_state() -> dict:
    with pipeline_utils.file_lock("in_place_state"):
        return pipeline_utils.read_json(config.IN_PLACE_STATE, {})


def save_state(state: dict) -> None:
    with pipeline_utils.file_lock("in_place_state"):
        pipeline_utils.atomic_write_json(config.IN_PLACE_STATE, state)


def backup_tags(path: Path, current: dict) -> Path | None:
    if not current:
        return None
    # Versioned backups: a version number derived from the existing backups so
    # repeated runs never overwrite an earlier snapshot of the tags.
    key = state_key(path)
    existing = list(config.TAG_BACKUP_DIR.glob(f"{key}_*.json"))
    version = len(existing) + 1
    target = config.TAG_BACKUP_DIR / f"{key}_{version}.json"
    pipeline_utils.atomic_write_json(target, {"path": str(path), "tags": current, "ts": time.time()})
    return target


def host_path(lidarr_path: str) -> Path | None:
    p = str(lidarr_path or "")
    if p.startswith(CONTAINER_PREFIX):
        return config.MUSIC_ROOT / p[len(CONTAINER_PREFIX):]
    if p.startswith(str(config.MUSIC_ROOT)):
        return Path(p)
    return None


def build_lidarr_map(api_key: str, artist_ids: list[int], album_ids: list[int], *, force: bool = False) -> dict[str, dict]:
    """Build a mapping from local file paths to Lidarr metadata.

    Queries Lidarr's /album endpoint (optionally filtered by artist/album IDs),
    then /trackfile and /track for each album, converting container paths to
    host paths. Returns {host_path_str: metadata_dict}.
    """
    albums = cached_api_get("/album", api_key, force=force)
    if not isinstance(albums, list):
        raise SystemExit("[error] unexpected /album response")
    if album_ids:
        albums = [a for a in albums if a.get("id") in album_ids]
    if artist_ids:
        albums = [a for a in albums if a.get("artistId") in artist_ids]
    albums = [a for a in albums if (a.get("statistics") or {}).get("trackFileCount", 0) > 0]
    if not albums:
        return {}

    path_map: dict[str, dict] = {}

    def work(album: dict) -> None:
        aid = album["id"]
        try:
            trackfiles = api_get_safe(f"/trackfile?albumId={aid}", api_key)
            tracks = api_get_safe(f"/track?albumId={aid}", api_key)
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] album {aid} metadata fetch failed: {exc}")
            return
        if not isinstance(trackfiles, list) or not isinstance(tracks, list):
            return
        track_by_file = {t.get("trackFileId"): t for t in tracks if t.get("trackFileId")}
        artist = (album.get("artist") or {}).get("artistName") or "Unknown Artist"
        release = album.get("releaseDate") or ""
        year = release[:4] if release else ""
        images = album.get("images") or []
        cover = next((i.get("remoteUrl") or i.get("url") for i in images if i.get("coverType") == "cover"), None)
        for tf in trackfiles:
            hp = host_path(tf.get("path", ""))
            if hp is None:
                continue
            track = track_by_file.get(tf.get("id"), {})
            path_map[str(hp)] = {
                "artist": artist,
                "album": album.get("title") or "Unknown Album",
                "title": track.get("title") or Path(tf.get("path", "")).stem,
                "track_number": str(track.get("trackNumber") or ""),
                "year": year,
                "cover_url": cover,
                "source": "Lidarr",
                "album_id": aid,
            }

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(work, albums))
    return path_map


def acoustid_lookup(path: Path) -> dict | None:
    if not config.ACOUSTID_API_KEY:
        return None
    try:
        import acoustid
    except ImportError:
        return None
    try:
        duration, fingerprint = acoustid.fingerprint_file(str(path), force_fpcalc=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] AcoustID fingerprint failed for {path.name}: {exc}")
        return None

    # Disk cache: never re-query AcoustID for a fingerprint we've already checked.
    cache_key = f"acoustid:{fingerprint}"
    cached = pipeline_utils.read_cached_api_response(
        config.NETWORK_CACHE_DIR, cache_key, is_json=True
    )
    if cached is not None:
        return cached

    try:
        response = acoustid.lookup(
            config.ACOUSTID_API_KEY, fingerprint, duration,
            meta=["recordings", "releases", "artists"],
        )
        results = response.get("results") or []
        if not results:
            pipeline_utils.cache_api_response(
                config.NETWORK_CACHE_DIR, cache_key, {}, is_json=True
            )
            return None
        best = max(results, key=lambda r: r.get("score", 0) or 0)
        rec = (best.get("recordings") or [None])[0]
        if not rec:
            pipeline_utils.cache_api_response(
                config.NETWORK_CACHE_DIR, cache_key, {}, is_json=True
            )
            return None
        artists = rec.get("artists") or []
        artist = artists[0].get("name") if artists else None
        title = rec.get("title")
        if not artist or not title:
            pipeline_utils.cache_api_response(
                config.NETWORK_CACHE_DIR, cache_key, {}, is_json=True
            )
            return None
        releases = rec.get("releases") or []
        result = {
            "artist": artist,
            "title": title,
            "album": (releases[0].get("title") if releases else None) or "Unknown Album",
            "track_number": "",
            "year": "",
            "cover_url": None,
            "source": "AcoustID",
        }
        pipeline_utils.cache_api_response(
            config.NETWORK_CACHE_DIR, cache_key, result, is_json=True
        )
        return result
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] AcoustID failed for {path.name}: {exc}")
        return None


# ID3v2 frame ids used for WAV files (mutagen exposes no easy-tag mapping for WAVE).
_WAV_FRAME_KEYS = {
    "TPE1": "artist",
    "TIT2": "title",
    "TALB": "album",
    "TDRC": "date",
    "TRCK": "tracknumber",
    "TPOS": "discnumber",
}


def _open_wav(path: Path) -> WAVE:
    """Open a WAV for tag writes, creating an empty ID3 chunk if it has none."""
    audio = WAVE(str(path))
    if audio.tags is None:
        audio.add_tags()
    return audio


def _read_wav_tags(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    audio = WAVE(str(path))
    if audio.tags is None:
        return out
    for frame_id, key in _WAV_FRAME_KEYS.items():
        frame = audio.tags.get(frame_id)
        if frame is None or not frame.text:
            continue
        text = str(frame.text[0])
        if key == "discnumber" and "/" in text:
            disc, total = text.split("/", 1)
            out["discnumber"] = disc
            out["totaldiscs"] = total
        else:
            out[key] = text
    return out


def read_tags(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.suffix.lower() == ".wav":
        try:
            return _read_wav_tags(path)
        except Exception:  # noqa: BLE001
            return out
    try:
        audio = MutagenFile(str(path), easy=True)
        raw = audio.tags if audio is not None else None
        if raw is None:
            return out
        asf_key_map = {
            "Author": "artist",
            "Title": "title",
            "WM/AlbumTitle": "album",
            "WM/AlbumArtist": "album",
            "WM/OriginalReleaseYear": "date",
            "WM/TrackNumber": "tracknumber",
        }
        for key, value in raw.items():
            if isinstance(value, list):
                value = value[0] if value else None
            if value is None:
                continue
            canonical = asf_key_map.get(key, key)
            out[canonical] = str(value)
    except Exception:  # noqa: BLE001
        pass
    return out


def write_text_tags(path: Path, meta: dict) -> None:
    suffix = path.suffix.lower()
    artist = meta.get("artist") or "Unknown Artist"
    title = meta.get("title") or path.stem
    album = meta.get("album") or "Unknown Album"
    year = str(meta.get("year") or "")
    track = str(meta.get("track_number") or "")
    disc = str(meta.get("disc_number") or "")
    total_discs = str(meta.get("total_discs") or "")
    if suffix == ".mp3":
        audio = EasyID3(str(path))
        audio["artist"] = artist
        audio["title"] = title
        audio["album"] = album
        if year:
            audio["date"] = year
        if track:
            audio["tracknumber"] = track
        if disc:
            audio["discnumber"] = disc
        if total_discs:
            audio["discsubtitle"] = total_discs  # EasyID3 doesn't have a direct total-discs field; store in discsubtitle
        audio.save()
    elif suffix == ".flac":
        audio = FLAC(str(path))
        audio["artist"] = [artist]
        audio["title"] = [title]
        audio["album"] = [album]
        if year:
            audio["date"] = [year]
        if track:
            audio["tracknumber"] = [track]
        if disc:
            audio["DISCNUMBER"] = [disc]
        if total_discs:
            audio["TOTALDISCS"] = [total_discs]
        audio.save()
    elif suffix in (".m4a", ".mp4"):
        audio = MP4(str(path))
        audio["\xa9ART"] = [artist]
        audio["\xa9nam"] = [title]
        audio["\xa9alb"] = [album]
        if year:
            audio["\xa9day"] = [year]
        if track:
            try:
                tt = int(track)
            except ValueError:
                tt = None
            if tt:
                audio["trkn"] = [(tt, 0)]
        if disc or total_discs:
            try:
                dd = int(disc) if disc else 0
                td = int(total_discs) if total_discs else 0
                audio["disk"] = [(dd, td)]
            except ValueError:
                pass
        audio.save()

    elif suffix == ".ogg":
        audio = mutagen.oggvorbis.OggVorbis(str(path))
        audio["artist"] = [artist]
        audio["title"] = [title]
        audio["album"] = [album]
        if year:
            audio["date"] = [year]
        if track:
            audio["tracknumber"] = [track]
        if disc:
            audio["DISCNUMBER"] = [disc]
        if total_discs:
            audio["TOTALDISCS"] = [total_discs]
        audio.save()

    elif suffix == ".wma":
        audio = mutagen.asf.ASF(str(path))
        audio["Author"] = artist
        audio["Title"] = title
        audio["WM/AlbumTitle"] = album
        audio["WM/AlbumArtist"] = artist
        if year:
            audio["WM/OriginalReleaseYear"] = year
        if track:
            audio["WM/TrackNumber"] = track
        if disc:
            audio["WM/PartOfSet"] = disc
        if total_discs:
            audio["WM/SetID"] = total_discs
        audio.save()

    elif suffix == ".wav":
        audio = _open_wav(path)
        tags = audio.tags
        tags.setall("TPE1", [TPE1(encoding=3, text=[artist])])
        tags.setall("TIT2", [TIT2(encoding=3, text=[title])])
        tags.setall("TALB", [TALB(encoding=3, text=[album])])
        if year:
            tags.setall("TDRC", [TDRC(encoding=3, text=[year])])
        if track:
            tags.setall("TRCK", [TRCK(encoding=3, text=[track])])
        if disc:
            pos = f"{disc}/{total_discs}" if total_discs else disc
            tags.setall("TPOS", [TPOS(encoding=3, text=[pos])])
        audio.save()


def has_embedded_art(path: Path) -> bool:
    """Return True when the file already has embedded cover art."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".mp3":
            return bool(ID3(str(path)).getall("APIC"))
        if suffix == ".wav":
            tags = WAVE(str(path)).tags
            return bool(tags and tags.getall("APIC"))
        if suffix == ".flac":
            return bool(FLAC(str(path)).pictures)
        if suffix in (".m4a", ".mp4"):
            audio = MP4(str(path))
            return bool(audio.tags and audio.tags.get("covr"))
    except Exception:  # noqa: BLE001
        return False
    return False


def embed_art(path: Path, data: bytes) -> None:
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        tags = ID3(str(path))
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=data))
        tags.save()
    elif suffix == ".flac":
        pic = Picture()
        pic.mime = "image/jpeg"
        pic.type = 3
        pic.desc = "cover"
        pic.data = data
        audio = FLAC(str(path))
        audio.clear_pictures()
        audio.add_picture(pic)
        audio.save()
    elif suffix in (".m4a", ".mp4"):
        audio = MP4(str(path))
        audio["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()
    elif suffix == ".wav":
        audio = _open_wav(path)
        audio.tags.delall("APIC")
        audio.tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=data))
        audio.save()


def _fetch_cover_once(meta: dict) -> bytes | None:
    url = meta.get("cover_url")
    if not url:
        return None
    if url.startswith("/") and config.LIDARR_API_URL:
        url = f"{config.LIDARR_API_URL.rstrip('/')}{url}"
    cache = config.DATA_DIR / "covers" / f"{meta.get('album_id', 'unknown')}.jpg"
    if cache.exists():
        return cache.read_bytes()
    try:
        from urllib.parse import urlparse
        cover_host = urlparse(url).hostname or ""
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with pipeline_utils.rate_limited_urlopen(
            req, timeout=config.NETWORK_TIMEOUT_SECONDS, host=cover_host
        ) as resp:
            data = resp.read()
        if len(data) < 1024:
            return None
        pipeline_utils.atomic_write_bytes(cache, data)
        return data
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] cover fetch failed: {exc}")
        return None


def fetch_cover(meta: dict) -> bytes | None:
    from urllib.parse import urlparse

    url = meta.get("cover_url") or ""
    cover_host = urlparse(url).hostname or "" if url else ""
    return pipeline_utils.rate_limited_retry_with_backoff(
        lambda: _fetch_cover_once(meta),
        host=cover_host,
        attempts=2,
        base_delay=15.0,
        max_delay=30.0,
    )


def _fetch_lyrics_once(artist: str, title: str) -> str | None:
    params = urllib.parse.urlencode({"artist_name": artist, "track_name": title})
    req = urllib.request.Request(
        f"{LRCLIB_SEARCH_URL}?{params}", headers={"User-Agent": config.LRCLIB_USER_AGENT}
    )
    try:
        from urllib.parse import urlparse
        lrclib_host = urlparse(LRCLIB_SEARCH_URL).hostname or ""
        with pipeline_utils.rate_limited_urlopen(
            req, timeout=config.NETWORK_TIMEOUT_SECONDS, host=lrclib_host
        ) as resp:
            results = json.load(resp)
        for item in results if isinstance(results, list) else []:
            if close_enough(item.get("artistName", ""), artist) and close_enough(item.get("trackName", ""), title):
                return item.get("syncedLyrics") or item.get("plainLyrics")
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] lyrics fetch failed: {exc}")
    return None


def fetch_lyrics(artist: str, title: str) -> str | None:
    return pipeline_utils.rate_limited_retry_with_backoff(
        lambda: _fetch_lyrics_once(artist, title),
        host="lrclib.net",
        attempts=2,
        base_delay=15.0,
        max_delay=30.0,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write changes (default: dry run)")
    parser.add_argument("--dry", action="store_true", help="Explicit dry run")
    parser.add_argument("--album-id", type=int, action="append", default=[])
    parser.add_argument("--artist-id", type=int, action="append", default=[])
    parser.add_argument("--limit", type=int, default=0, help="Process at most N files")
    parser.add_argument("--lyrics", action="store_true",
                        help="Fetch and write LrcLib lyric sidecars (opt-in)")
    parser.add_argument("--skip-lyrics", action="store_true",
                        help="Deprecated no-op: lyrics are skipped unless --lyrics is passed")
    parser.add_argument("--skip-art", action="store_true")
    parser.add_argument("--force", action="store_true", help="Reprocess files already completed")
    parser.add_argument("--force-art", action="store_true", help="Re-embed art even if already present")
    parser.add_argument("--refresh-lidarr-index", action="store_true")
    parser.add_argument("--fixture", help="JSON fixture for offline testing")
    parser.add_argument("--from-report",
                        help="Apply only paths/actions selected in a reviewed dry-run report")
    args = parser.parse_args()
    apply = args.apply and not args.dry
    do_lyrics = args.lyrics and not args.skip_lyrics

    config.require_music_root()
    config.ensure_dirs()

    review: dict | None = None
    if args.from_report:
        raw = json.loads(Path(args.from_report).read_text(encoding="utf-8"))
        actions: dict[str, dict] = {}
        for entry in raw.get("changes", []):
            actions.setdefault(entry["path"], {})["tags"] = True
        for entry in raw.get("art_changes", []):
            actions.setdefault(entry["path"], {})["art"] = True
        for entry in raw.get("lyric_changes", []):
            actions.setdefault(entry["path"], {})["lyrics"] = True
        review = {
            "actions": actions,
            "overrides": {
                entry["path"]: entry.get("tag_changes", {})
                for entry in raw.get("changes", [])
            },
        }
        print(f"Loaded reviewed report: {len(actions)} selected file(s)")

    if args.fixture:
        fixture = json.loads(Path(args.fixture).read_text())
        path_map = {
            str(host_path(item["path"]) or Path(item["path"])): item for item in fixture
        }
        print(f"Loaded {len(path_map)} fixture entries")
    else:
        api_key = get_api_key()
        if api_key is None:
            print("[warn] No Lidarr API key found; skipping Lidarr metadata fetch.")
            path_map = {}
        else:
            print("Fetching Lidarr album index...")
            path_map = build_lidarr_map(
                api_key,
                artist_ids=list(args.artist_id),
                album_ids=list(args.album_id),
                force=args.refresh_lidarr_index,
            )
            print(f"Lidarr track map: {len(path_map)} file(s)")

    scoped_paths = set(path_map) if args.album_id or args.artist_id else None
    audio_files: list[Path] = []
    for root, dirs, files in os.walk(config.MUSIC_ROOT):
        dirs[:] = [d for d in dirs if d not in config.SKIP_DIRNAMES]
        for name in files:
            path = Path(root) / name
            suffix = path.suffix.lower()
            if suffix not in config.AUDIO_EXTENSIONS:
                continue
            if scoped_paths is not None and str(path) not in scoped_paths:
                continue
            audio_files.append(path)

    audio_files.sort()
    if review is not None:
        selected = set(review["actions"])
        audio_files = [p for p in audio_files if str(p) in selected]
    if args.limit:
        audio_files = audio_files[: args.limit]

    report = {
        "timestamp": time.time(),
        "apply": apply,
        "scanned": len(audio_files),
        "tagged": 0,
        "art_embedded": 0,
        "art_skipped": 0,
        "lyrics_written": 0,
        "lyrics_enabled": do_lyrics,
        "acoustid_recovered": 0,
        "resumed": 0,
        "verified": 0,
        "backups": 0,
        "skipped": 0,
        "untaggable_skipped": 0,
        "failed": [],
        "changes": [],
        "art_changes": [],
        "lyric_changes": [],
        "from_report": args.from_report or None,
        "selected_files": len(audio_files),
    }

    state = load_state()
    tag_write_attempted = False
    for idx, path in enumerate(audio_files, 1):
        key = state_key(path)
        fingerprint = file_fingerprint(path)
        prior = state.get(key, {})
        if (
            not args.force
            and review is None
            and prior.get("status") == "completed"
            and prior.get("fingerprint") == fingerprint
        ):
            report["resumed"] += 1
            continue

        suffix = path.suffix.lower()
        if suffix not in config.TAGGABLE_EXTENSIONS:
            report["untaggable_skipped"] += 1
            continue
        meta = path_map.get(str(path))
        if not meta:
            meta = acoustid_lookup(path)
            if meta:
                report["acoustid_recovered"] += 1
        if not meta:
            report["skipped"] += 1
            continue

        current = read_tags(path)
        desired = {
            "artist": meta.get("artist") or "Unknown Artist",
            "title": meta.get("title") or path.stem,
            "album": meta.get("album") or "Unknown Album",
            "date": str(meta.get("year") or ""),
            "tracknumber": str(meta.get("track_number") or ""),
            "discnumber": str(meta.get("disc_number") or ""),
            "totaldiscs": str(meta.get("total_discs") or ""),
        }
        if review is not None:
            for key, value in review["overrides"].get(str(path), {}).items():
                if key in desired and value:
                    desired[key] = value

        tag_diff = {
            k: v for k, v in desired.items()
            if v and normalize_tag_value(k, current.get(k)) != normalize_tag_value(k, v)
        }
        # Non-numeric track numbers (e.g. "A1", "B2") cannot be written as an
        # integer MP4 trkn value. If an already non-numeric track label exists
        # in the file, leave this field untouched instead of failing.
        if tag_diff.get("tracknumber") and not str(tag_diff["tracknumber"]).strip().isdigit():
            if str(path).lower().endswith((".m4a", ".mp3")) and current.get("tracknumber") is not None:
                if not str(current["tracknumber"]).strip().isdigit():
                    del tag_diff["tracknumber"]
        needs_art = (
            not args.skip_art
            and bool(meta.get("cover_url"))
            and (args.force_art or not has_embedded_art(path))
        )
        needs_lyrics = do_lyrics and not (
            path.with_suffix(".txt").exists()
            or path.with_suffix(".lrc").exists()
        )
        allowed = review["actions"].get(str(path), {}) if review is not None else {}
        allow_tags = review is None or allowed.get("tags", False)
        allow_art = review is None or allowed.get("art", False)
        allow_lyrics = review is None or allowed.get("lyrics", False)

        entry = {
            "path": str(path),
            "source": meta.get("source"),
            "tag_changes": tag_diff,
            "art_needed": needs_art,
            "lyrics_needed": needs_lyrics,
        }
        applied = False  # set True in the apply path only when something was written

        if not apply:
            if tag_diff:
                print(f"[DRY] {path.name}: {tag_diff}")
            if needs_art:
                report["art_changes"].append({
                    "path": str(path), "source": meta.get("source"),
                    "album_id": meta.get("album_id"), "cover_url": meta.get("cover_url"),
                })
            if needs_lyrics:
                report["lyric_changes"].append({
                    "path": str(path), "artist": desired["artist"], "title": desired["title"],
                })
            if tag_diff or needs_art or needs_lyrics:
                report["changes"].append(entry)
            pipeline_utils.log_event(
                "in_place_file", path=str(path), source=meta.get("source"),
                status="dry", tag_changes=len(tag_diff), art_needed=needs_art,
                lyrics_needed=needs_lyrics,
            )
            if idx % 100 == 0:
                print(f"progress: {idx}/{len(audio_files)}")
            continue

        if apply:
            backup = None
            try:
                # --from-report: pin artist/title/cover_url from the reviewed
                # entries so the applied values come from the review rather
                # than from the live metadata, and fail closed when the review
                # no longer matches the file's metadata.
                if review is not None:
                    reviewed_entry = None
                    for candidate in raw.get("changes", []):
                        if candidate.get("path") == str(path):
                            reviewed_entry = candidate
                            break
                    if reviewed_entry is not None:
                        for field in ("artist", "title", "cover_url"):
                            reviewed_value = reviewed_entry.get(field)
                            if reviewed_value is not None:
                                desired[field] = reviewed_value
                        for field in ("artist", "title"):
                            reviewed_value = reviewed_entry.get(field)
                            if reviewed_value is not None and reviewed_value != meta.get(field):
                                raise RuntimeError(
                                    f"review divergence on {field}: "
                                    f"{reviewed_value!r} != {meta.get(field)!r}"
                                )
                # Only back up tags we are actually about to write.
                if tag_diff and allow_tags:
                    backup = backup_tags(path, current)
                    if backup:
                        report["backups"] += 1
                if tag_diff and allow_tags:
                    write_meta = dict(meta)
                    write_meta.update({
                        "artist": desired["artist"], "title": desired["title"],
                        "album": desired["album"], "year": desired["date"],
                        "track_number": desired["tracknumber"],
                        "disc_number": desired.get("discnumber", ""),
                        "total_discs": desired.get("totaldiscs", ""),
                    })
                    tag_write_attempted = True
                    write_text_tags(path, write_meta)
                    verified = read_tags(path)
                    if any(
                        normalize_tag_value(k, verified.get(k)) != normalize_tag_value(k, v)
                        for k, v in tag_diff.items() if v
                    ):
                        raise RuntimeError("tag verification failed after write")
                    report["verified"] += 1
                    report["tagged"] += 1
                    applied = True
                if needs_art and allow_art:
                    cover = fetch_cover(meta)
                    if cover:
                        embed_art(path, cover)
                        report["art_embedded"] += 1
                        applied = True
                elif needs_art:
                    report["art_skipped"] += 1
                if needs_lyrics and allow_lyrics:
                    lyr_path = path.with_suffix(".txt")
                    lyrics = fetch_lyrics(desired["artist"], desired["title"])
                    if lyrics:
                        pipeline_utils.atomic_write_text(lyr_path, lyrics)
                        report["lyrics_written"] += 1
                        applied = True
                state[key] = {
                    "status": "completed",
                    "fingerprint": file_fingerprint(path),
                    "source": meta.get("source"),
                    "backup": str(backup) if backup else None,
                    "ts": time.time(),
                }
                save_state(state)
                pipeline_utils.log_event(
                    "in_place_file", path=str(path), source=meta.get("source"),
                    status="completed", tag_changes=len(tag_diff),
                )
            except Exception as exc:  # noqa: BLE001
                state[key] = {"status": "failed", "error": str(exc), "ts": time.time()}
                if backup:
                    state[key]["backup"] = str(backup)
                save_state(state)
                report["failed"].append({
                    "path": str(path), "error": str(exc),
                    "backup": str(backup) if backup else None,
                })
                pipeline_utils.log_event(
                    "in_place_file", path=str(path), status="failed", error=str(exc)
                )
                print(f"[FAIL] {path.name}: {exc}")
        if applied:
            report["changes"].append(entry)
        if idx % 100 == 0:
            print(f"progress: {idx}/{len(audio_files)}")

    stage_status = "completed_with_failures" if report["failed"] else "completed"
    report["stage_status"] = stage_status
    sys.argv = ["enrich_in_place.py", "mark", "enrich_in_place.py", stage_status]
    pipeline_state.main()
    pipeline_utils.atomic_write_json(config.IN_PLACE_REPORT, report)
    print(
        f"--- In-place enrichment {'APPLIED' if apply else 'DRY RUN'} ---\n"
        f"  scanned: {report['scanned']}\n"
        f"  tagged: {report['tagged']}\n"
        f"  art embedded: {report['art_embedded']}\n"
        f"  planned art changes: {len(report['art_changes'])}\n"
        f"  planned lyric changes: {len(report['lyric_changes'])}\n"
        f"  art skipped (already present): {report['art_skipped']}\n"
        f"  lyrics written: {report['lyrics_written']}\n"
        f"  AcoustID recovered: {report['acoustid_recovered']}\n"
        f"  resumed: {report['resumed']}\n"
        f"  verified: {report['verified']}\n"
        f"  failed: {len(report['failed'])}\n"
        f"  stage: {stage_status}\n"
        f"  report: {config.IN_PLACE_REPORT}"
    )
    if report["failed"]:
        print(f"--- In-place enrichment FAILED ---", file=sys.stderr)
    # Hard failures (e.g. write_text_tags raising) are surfaced to the caller
    # via a nonzero exit; a soft rejection such as a review divergence only
    # writes the report and returns.
    if report["failed"] and tag_write_attempted:
        sys.exit(1)

if __name__ == "__main__":
    main()
