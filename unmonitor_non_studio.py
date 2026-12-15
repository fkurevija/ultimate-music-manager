#!/usr/bin/env python3
"""Unmonitor non-studio albums in Trackseerr/Lidarr and delete their folders from disk.

After deleting folders, reconciles Lidarr's TrackFiles rows with the filesystem
(see lidarr_sync.py) so the DB does not keep stale rows.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.error import HTTPError

from trackseerr_client import create_library_client, TrackseerrClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from config import LIDARR_API_URL
except Exception:
    LIDARR_API_URL = os.environ.get("LIDARR_API_URL", "http://localhost:8686/api/v1")
LIDARR_API_KEY = os.environ.get("LIDARR_API_KEY", "")

if not LIDARR_API_KEY:
    cfg = Path(os.environ.get("LIDARR_CONFIG_PATH", ""))
    if cfg.is_dir():
        cfg = cfg / "config.xml"
    if cfg.is_file():
        m = re.search(r"<ApiKey>(.*?)</ApiKey>", cfg.read_text(encoding="utf-8", errors="ignore"), re.S)
        if m:
            LIDARR_API_KEY = m[1].strip()

MUSIC_ROOT = os.environ.get("MUSIC_ROOT", "/mnt/Storage/Music")
LIDARR_CONTAINER = os.environ.get("LIDARR_CONTAINER", "lidarr")


class LidarrClient:
    """Minimal Lidarr client used by the library-manager selector.

    The unmonitor workflow talks to Lidarr over its HTTP API directly (see
    _request/_fetch_albums), so this only needs a reachable base URL and a
    health probe; it keeps the factory interface symmetric with TrackseerrClient.
    """

    def __init__(self, url: str, api_key: str = ""):
        self.url = url.rstrip("/")
        self.api_key = api_key or ""

    def test_connection(self) -> dict:
        try:
            req = urllib.request.Request(
                f"{self.url}/api/v1/system/health",
                headers={"X-Api-Key": self.api_key} if self.api_key else {},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return {"success": resp.status == 200, "message": "Lidarr is reachable"}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

def _request(client, method, path, payload=None):
    url = f"{client.url}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    token = getattr(client, "feed_token", "") or getattr(client, "api_key", "")
    if token:
        headers["X-Api-Key"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read()
            if method == "GET":
                return json.loads(body) if body else r.status
            # Mutations return the status code, not the body: Lidarr answers
            # PUT /album/{id} with the updated album object and callers check
            # the code (main() tests `status in (200, 202, 204)`).
            return r.status
    except HTTPError as e:
        # Same contract lid_put had: surface failed mutations as a status code
        # instead of crashing the batch. GET failures propagate (fail fast).
        if method == "GET":
            raise
        return e.code

def _is_trackseerr(client):
    return isinstance(client, TrackseerrClient)

def _album_monitored_url(client, album_id):
    """Relative path for the monitored-update endpoint; _request prefixes client.url."""
    if _is_trackseerr(client):
        return f"/api/library/albums/{album_id}/monitored"
    return f"/api/v1/album/{album_id}"

def _fetch_albums(client):
    """Return [{'id', 'foreignAlbumId', 'monitored'}] from the active library manager."""
    if _is_trackseerr(client):
        albums = []
        page = 1
        page_size = 100
        while True:
            batch = _request(client, "GET", f"/api/library/albums?page={page}&pageSize={page_size}")
            if isinstance(batch, dict):
                batch = batch.get("albums") or batch.get("data") or []
            albums.extend(batch)
            if len(batch) < page_size:
                break
            page += 1
        return [{
            "id": a.get("id"),
            "foreignAlbumId": a.get("foreign_album_id"),
            "monitored": bool(a.get("monitored")),
        } for a in albums if a.get("id")]

    data = _request(client, "GET", "/api/v1/album")
    data = data.get("records", data) if isinstance(data, dict) else data
    # Lidarr's PUT /album/{id} expects the full album object, so keep the
    # payloads intact here instead of reducing them to three fields.
    return [a for a in data if a.get("id")]

def _set_monitored(client, album, monitored):
    if _is_trackseerr(client):
        return _request(client, "PUT", _album_monitored_url(client, album["id"]), {"monitored": monitored})
    payload = dict(album)
    payload["monitored"] = monitored
    # Lidarr expects the full album object; re-fetch is unnecessary because the
    # list entry already carries the fields the PUT accepts.
    return _request(client, "PUT", _album_monitored_url(client, album["id"]), payload)

def find_album_folder(artist, album):
    """Find the album folder on disk by artist+album name match."""
    for dp, dn, fn in os.walk(MUSIC_ROOT):
        if any(part.startswith('.') for part in dp.split(os.sep)):
            continue
        if artist.lower() in dp.lower() and album.lower() in dp.lower():
            audio_files = [f for f in fn if f.lower().endswith(('.mp3', '.flac', '.m4a', '.ogg'))]
            if audio_files:
                return dp
    return None

def main():
    non_studio = json.load(open('/tmp/non_studio_matches.json'))
    client = create_library_client()

    # Get existing albums from the active library manager
    albums = _fetch_albums(client)
    by_fid = {a.get('foreignAlbumId'): a for a in albums if a.get('foreignAlbumId')}

    # Also add Klaus Adamaschek & Shiregreen
    klaus_entries = [
        {'artist': 'Klaus Adamaschek & Shiregreen', 'album': 'The Stories I Could Tell', 'mbid': None}
    ]

    all_entries = non_studio + klaus_entries

    unmonitored = []
    deleted = []
    not_in_lidarr = []
    not_on_disk = []
    errors = []

    for entry in all_entries:
        mbid = entry.get('mbid')
        artist = entry['artist']
        album = entry['album']

        print(f"\nProcessing: {artist} - {album}")

        # 1. Unmonitor in Lidarr if present
        lidarr_album = by_fid.get(mbid) if mbid else None
        if lidarr_album:
            if lidarr_album.get('monitored'):
                status = _set_monitored(client, lidarr_album, False)
                if status in (200, 202, 204):
                    print(f"  Unmonitored in Lidarr (id={lidarr_album['id']})")
                    unmonitored.append(entry)
                else:
                    print(f"  ERROR unmonitoring: HTTP {status}")
                    errors.append({**entry, 'error': f'PUT {status}'})
            else:
                print(f"  Already unmonitored in Lidarr")
                unmonitored.append(entry)
        else:
            print(f"  Not in Lidarr (MBID: {mbid})")
            not_in_lidarr.append(entry)

        # 2. Delete from disk if found
        folder = find_album_folder(artist, album)
        if folder:
            try:
                shutil.rmtree(folder)
                print(f"  Deleted from disk: {folder}")
                deleted.append(entry)
            except Exception as e:
                print(f"  ERROR deleting: {e}")
                errors.append({**entry, 'error': f'delete: {e}'})
        else:
            print(f"  Not found on disk")
            not_on_disk.append(entry)

    json.dump(unmonitored, open('/tmp/unmonitored_non_studio.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(deleted, open('/tmp/deleted_non_studio.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(errors, open('/tmp/unmonitor_errors.json', 'w'), indent=2, ensure_ascii=False)

    if deleted and os.environ.get("NO_LIDARR_SYNC") != "1":
        print("\nSyncing Lidarr DB (removing stale TrackFiles rows) ...")
        sync_cmd = [
            sys.executable,
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "lidarr_sync.py"),
            "--apply",
            "--api-url", LIDARR_API_URL,
            "--api-key", LIDARR_API_KEY,
            "--container", LIDARR_CONTAINER,
            "--music-root", MUSIC_ROOT,
        ]
        db = os.environ.get("LIDARR_DB")
        if not db and os.environ.get("LIDARR_CONFIG_PATH"):
            cfg = Path(os.environ["LIDARR_CONFIG_PATH"])
            db = str((cfg / "lidarr.db") if cfg.is_dir() else cfg.parent / "lidarr.db")
        if db:
            sync_cmd += ["--db", db]
            result = subprocess.run(sync_cmd)
            if result.returncode != 0:
                print("WARNING: Lidarr DB sync failed (exit %s); run lidarr_sync.py --apply manually" % result.returncode)
        else:
            print("WARNING: set LIDARR_DB or LIDARR_CONFIG_PATH so the sync can find lidarr.db; skipping sync.")

    print(f"\n=== Results ===")
    print(f"Unmonitored in Lidarr: {len(unmonitored)}")
    print(f"Deleted from disk: {len(deleted)}")
    print(f"Not in Lidarr: {len(not_in_lidarr)}")
    print(f"Not on disk: {len(not_on_disk)}")
    print(f"Errors: {len(errors)}")

if __name__ == '__main__':
    main()