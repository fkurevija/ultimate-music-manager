#!/usr/bin/env python3
"""Reconcile Lidarr's TrackFiles rows with the music filesystem.

Lidarr records every imported file in ``TrackFiles``. When a library repair
(deletes, renames or moves folders) removes files, Lidarr's database keeps rows
pointing at paths that no longer exist.  A full library ``RescanFolders`` is the
wrong tool for this: it walks the entire root and unlinks thousands of valid
``TrackFiles`` rows while the audio is still present (measured on this host:
23,882 -> 22,074 rows, 1,808 removed, 1,803 of the paths still existed).

This script does the opposite: it removes only the rows whose host path is
genuinely absent, unlinks the tracks that pointed at them, and leaves every
existing row untouched.  Dry-run by default.

``--apply`` requires Lidarr to be stopped (or stops/restarts the configured
container), backs up ``lidarr.db``, and performs one transaction.

Typical use after a repair that deleted/moved folders::

    python lidarr_sync.py                 # report what would change
    python lidarr_sync.py --apply         # back up, clean, restart Lidarr

Environment overrides: ``LIDARR_DB``, ``LIDARR_MUSIC_ROOT``,
``LIDARR_CONTAINER_ROOT``, ``LIDARR_API_URL``, ``LIDARR_API_KEY``,
``LIDARR_CONFIG_PATH`` (config.xml used to read the API key), and
``LIDARR_CONTAINER`` (docker container name for stop/start).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_MUSIC_ROOT = "/mnt/Storage/Music"
DEFAULT_CONTAINER_ROOT = "/media/Music"
DEFAULT_API_URL = "http://localhost:8686/api/v1"


def log(msg: str) -> None:
    print(msg, flush=True)


def read_api_key(config_path: str) -> str:
    """Read Lidarr's API key from config.xml (never print it)."""
    if not config_path:
        return ""
    cfg = Path(config_path)
    if cfg.is_dir():
        cfg = cfg / "config.xml"
    if not cfg.is_file():
        return ""
    xml = cfg.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"<ApiKey>(.*?)</ApiKey>", xml, re.S)
    return m.group(1).strip() if m else ""


def to_host(path: str, container_root: str, music_root: str) -> str | None:
    """Translate a Lidarr/container path to the host music path."""
    if not path:
        return None
    cr = container_root.rstrip("/") + "/"
    if path.startswith(cr):
        return music_root.rstrip("/") + path[len(container_root):]
    # Already a host path, or a download path recorded in the DB.
    if path.startswith(("/mnt/", "/home/", "/media/")) is False:
        return path
    return None


def api_is_up(api_url: str, api_key: str) -> bool:
    if not api_key:
        return False
    try:
        req = Request(f"{api_url.rstrip('/')}/system/status", headers={"X-Api-Key": api_key})
        with urlopen(req, timeout=5) as r:
            return 200 <= r.status < 300
    except (HTTPError, URLError, OSError, ValueError):
        return False


def docker_action(action: str, container: str) -> None:
    subprocess.run(["docker", action, container], check=True, capture_output=True)


def collect_stale(db_path: str, music_root: str, container_root: str):
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    stale = []
    tracked = 0
    for r in cur.execute("SELECT Id, AlbumId, Path FROM TrackFiles"):
        tracked += 1
        host = to_host(r["Path"], container_root, music_root)
        if host is None:
            # Not a library path (e.g. a download path); only stale if absent.
            host = r["Path"]
        if not os.path.exists(host):
            stale.append((r["Id"], r["AlbumId"], r["Path"], host))
    ids = [x[0] for x in stale]
    tracks = 0
    if ids:
        q = "SELECT COUNT(*) FROM Tracks WHERE TrackFileId IN (%s)" % ",".join("?" * len(ids))
        tracks = cur.execute(q, ids).fetchone()[0]
    albums = cur.execute(
        "SELECT COUNT(DISTINCT AlbumId) FROM TrackFiles WHERE Id IN (%s) AND AlbumId<>0"
        % ",".join("?" * len(ids))
    , ids).fetchone()[0] if ids else 0
    zero_file_albums = cur.execute(
        "SELECT COUNT(*) FROM Albums a WHERE NOT EXISTS (SELECT 1 FROM TrackFiles tf WHERE tf.AlbumId=a.Id)"
    ).fetchone()[0]
    con.close()
    return {
        "trackfiles_total": tracked,
        "stale_count": len(stale),
        "tracks_affected": tracks,
        "albums_affected": albums,
        "albums_with_zero_files": zero_file_albums,
        "stale": stale,
    }


def backup_db(db_path: str, backup_dir: str) -> Path:
    bdir = Path(backup_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dst = bdir / f"lidarr.db.sync-{ts}"
    shutil.copy2(db_path, dst)
    log(f"backup: {dst}")
    return dst


def apply_cleanup(db_path: str, stale_ids: list[int]) -> None:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("PRAGMA foreign_keys=OFF")
    cur.execute("CREATE TEMP TABLE stale(Id INTEGER PRIMARY KEY)")
    for i in range(0, len(stale_ids), 500):
        cur.executemany("INSERT OR IGNORE INTO stale(Id) VALUES (?)", [(x,) for x in stale_ids[i:i + 500]])
    con.commit()
    cur.execute("BEGIN IMMEDIATE")
    try:
        cur.execute("UPDATE Tracks SET TrackFileId=0 WHERE TrackFileId IN (SELECT Id FROM stale)")
        cur.execute("DELETE FROM TrackFiles WHERE Id IN (SELECT Id FROM stale)")
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        cur.close()
    con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write the cleanup (requires a backup and Lidarr stopped)")
    ap.add_argument("--db", default=os.environ.get("LIDARR_DB", ""), help="path to lidarr.db")
    ap.add_argument("--music-root", default=os.environ.get("LIDARR_MUSIC_ROOT", DEFAULT_MUSIC_ROOT),
                    help=f"host music root (default {DEFAULT_MUSIC_ROOT})")
    ap.add_argument("--container-root", default=os.environ.get("LIDARR_CONTAINER_ROOT", DEFAULT_CONTAINER_ROOT),
                    help=f"Lidarr container root (default {DEFAULT_CONTAINER_ROOT})")
    ap.add_argument("--api-url", default=os.environ.get("LIDARR_API_URL", DEFAULT_API_URL))
    ap.add_argument("--api-key", default=os.environ.get("LIDARR_API_KEY", ""))
    ap.add_argument("--config-path", default=os.environ.get("LIDARR_CONFIG_PATH", ""),
                    help="config.xml or its directory, read to obtain the API key")
    ap.add_argument("--container", default=os.environ.get("LIDARR_CONTAINER", ""),
                    help="docker container to stop/start for --apply")
    ap.add_argument("--backup-dir", default=os.environ.get("LIDARR_BACKUP_DIR", ""),
                    help="where to put the lidarr.db backup (default: next to the DB)")
    ap.add_argument("--no-lidarr-control", action="store_true",
                    help="do not check/stop/start Lidarr (for tests or external control)")
    ap.add_argument("--json", default="", help="write a JSON report here")
    args = ap.parse_args()

    db_path = args.db
    if not db_path:
        if args.config_path:
            candidate = Path(args.config_path)
            candidate = candidate / "lidarr.db" if candidate.is_dir() else candidate
            # config.xml lives next to lidarr.db
            if candidate.name == "config.xml":
                candidate = candidate.parent / "lidarr.db"
            db_path = str(candidate)
        if not db_path:
            db_path = "/config/lidarr.db"

    api_key = args.api_key or read_api_key(args.config_path) or read_api_key(
        str(Path(args.db).parent / "config.xml")
    )
    report = collect_stale(db_path, args.music_root, args.container_root)
    log(f"TrackFiles: {report['trackfiles_total']}")
    log(f"stale rows (missing on disk): {report['stale_count']}")
    log(f"tracks pointing at stale rows: {report['tracks_affected']}")
    log(f"albums affected: {report['albums_affected']}")
    log(f"albums with zero files (all reasons): {report['albums_with_zero_files']}")

    if not args.apply:
        log("dry-run only; re-run with --apply to clean")
        if args.json:
            Path(args.json).write_text(json.dumps(report, indent=2, default=str))
        return 0

    if not args.no_lidarr_control:
        if not api_key:
            log("No API key available; cannot verify Lidarr is stopped. Use --no-lidarr-control only if you stop Lidarr yourself.")
            return 2
        if api_is_up(args.api_url, api_key):
            if not args.container:
                log("Lidarr is running and no --container was given. Stop Lidarr first, or pass --container/--no-lidarr-control.")
                return 2
            log(f"stopping {args.container} ...")
            docker_action("stop", args.container)

    backup_dir = args.backup_dir or str(Path(db_path).parent)
    backup_db(db_path, backup_dir)
    try:
        apply_cleanup(db_path, [x[0] for x in report["stale"]])
    except Exception:
        if not args.no_lidarr_control and args.container:
            docker_action("start", args.container)
        raise

    after = collect_stale(db_path, args.music_root, args.container_root)
    log(f"after: stale rows={after['stale_count']} tracks_affected={after['tracks_affected']}")
    if not args.no_lidarr_control and args.container:
        log(f"starting {args.container} ...")
        docker_action("start", args.container)

    report["after"] = {k: after[k] for k in ("stale_count", "tracks_affected", "albums_affected")}
    report["backup"] = str(backup_dir)
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())