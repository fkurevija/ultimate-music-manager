#!/usr/bin/env python3
"""
duplicate_albums.py — Detect duplicate albums in the library and (optionally) in
connected media servers (Jellyfin / Plex / Navidrome).

A "duplicate album" is two or more album folders that resolve to the same
artist+album once normalized (case, punctuation, "I Want Out / X" prefix,
"CD NN" disc subfolders, and common suffix variants are collapsed). These are
what a server indexes as separate album entries, so they show up as duplicates
in Jellyfin/Navidrome/Plex.

Usage:
  python duplicate_albums.py                  # filesystem scan (MUSIC_ROOT)
  python duplicate_albums.py --jellyfin URL:KEY [--plex URL:TOKEN] [--navidrome URL:KEY]
                                 # also cross-check each server's album list

Output: a report to stdout and a JSON file in DATA_DIR/duplicate_albums.json
"""
import argparse, json, os, re, sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

AUD = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wv", ".aiff", ".aif", ".wma"}

# Folders that are backups/quarantine/staging, not part of the live library.
SKIP_DIRS = {".quarantine", ".backup_disc", "Duplicates_Staging", "backups", "backup",
             "staging", "sorted", ".data", ".state", "ffmpeg", "Sorted"}


def norm(s: str) -> str:
    """Normalize a name for duplicate comparison."""
    s = (s or "").lower().replace("\u2019", "'").replace("\u2018", "'")
    s = s.replace("\u2010", "-").replace("\u2011", "-").replace("\u2012", "-").replace("\u2013", "-").replace("\u2014", "-")
    s = re.sub(r"^disc\s*\d+", "", s)                 # "Disc 1" prefix
    s = re.sub(r"\bcd\s*\d+\b", " ", s)               # "CD 01" -> space (disc subfolder marker)
    s = re.sub(r"^\s*\d+\s*[-.]\s*", "", s)           # leading track/track-like numbers
    # "I Want Out / Hunting High and Low" -> "hunting high and low" (take last segment after " / ")
    if " / " in s:
        s = s.rsplit(" / ", 1)[-1]
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def disc_subdir(name: str) -> bool:
    return bool(re.match(r"^(cd|disc)\s*\d+$", (name or "").strip().lower()))


def is_audio_dir(d: Path) -> bool:
    return any(p.suffix.lower() in AUD for p in d.iterdir() if p.is_file())


def album_folders(root: Path):
    """Yield (artist_dir, album_dir, audio_count) for album folders, collapsing CD/Disc subdirs."""
    for artist_dir in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name not in SKIP_DIRS):
        for album_dir in sorted(p for p in artist_dir.iterdir() if p.is_dir()):
            # collapse CD/Disc subfolder: treat the parent as the album, note the discs
            discs = [c for c in album_dir.iterdir() if c.is_dir() and disc_subdir(c.name)]
            if discs:
                # album = parent, discs are its volumes; still one album entry
                yield artist_dir.name, album_dir, sum(1 for c in discs for p in c.rglob("*") if p.suffix.lower() in AUD)
            else:
                yield artist_dir.name, album_dir, sum(1 for p in album_dir.rglob("*") if p.suffix.lower() in AUD)


def classify(paths: list[str]) -> str:
    """Heuristic label for why the paths are duplicates."""
    names = [os.path.basename(p) for p in paths]
    if any(p.startswith(".") for p in paths):
        return "quarantine/backup copy"
    # case-only differences in artist or album basename
    if len({os.path.basename(p) for p in paths}) == 1 and len({os.path.dirname(p) for p in paths}) > 1:
        return "case/suffix variant"
    if len(set(norm(os.path.basename(p)) for p in paths)) == 1:
        return "case-only variant"
    return "duplicate album"


def scan_filesystem(root: Path):
    groups = defaultdict(list)
    for artist, album, n in album_folders(root):
        if n == 0:
            continue
        key = (norm(artist), norm(album.name))
        groups[key].append(str(album))
    dups = {k: v for k, v in groups.items() if len(v) > 1}
    return dups


# ---- optional server cross-checks -------------------------------------------------

def _jellyfin_albums(url: str, key: str):
    import urllib.request
    # get a user id
    req = urllib.request.Request(f"{url}/Users", headers={"X-API-Key": key})
    users = json.loads(urllib.request.urlopen(req, timeout=20).read())
    uid = users[0]["Id"]
    req = urllib.request.Request(
        f"{url}/Items?Recursive=true&IncludeItemTypes=Album&UserId={uid}&Fields=Path,Album,AlbumArtist&pageSize=500",
        headers={"X-API-Key": key})
    return json.loads(urllib.request.urlopen(req, timeout=30).read()).get("Items", [])


def _plex_albums(url: str, token: str):
    import urllib.request
    req = urllib.request.Request(
        f"{url}/Library/Metadata/Album?api_key={token}&includePhotos=0&limit=500")
    return json.loads(urllib.request.urlopen(req, timeout=30).read()).get("Metadata", [])


def _navidrome_albums(url: str, key: str, user: str = "admin"):
    import urllib.request
    # Navidrome: /rest/search?type=album ... simpler: /rest/albums?... varies by version;
    # fall back to scanning the configured music folder if a path is given
    return None  # handled by caller if a path is provided


def crosscheck_servers(args, fs_dups):
    report = {}
    # Jellyfin
    if args.jellyfin and ":" in args.jellyfin:
        url, key = args.jellyfin.rsplit(":", 1)
        try:
            items = _jellyfin_albums(url.rstrip("/"), key)
            groups = defaultdict(list)
            for a in items:
                groups[(norm(a.get("AlbumArtist") or a.get("Artist") or ""), norm(a.get("Album") or ""))].append(a)
            srv = {k: v for k, v in groups.items() if len(v) > 1}
            report["jellyfin"] = {"albums": len(items), "dup_groups": len(srv),
                                 "dups": [{"artist": k[0], "album": k[1], "count": len(v)} for k, v in srv.items()]}
        except Exception as e:
            report["jellyfin"] = {"error": str(e)}
    # Plex
    if args.plex and ":" in args.plex:
        url, token = args.plex.rsplit(":", 1)
        try:
            items = _plex_albums(url.rstrip("/"), token)
            groups = defaultdict(list)
            for a in items:
                groups[(norm(a.get("albumArtist") or a.get("artist") or ""), norm(a.get("title") or ""))].append(a)
            srv = {k: v for k, v in groups.items() if len(v) > 1}
            report["plex"] = {"albums": len(items), "dup_groups": len(srv),
                             "dups": [{"artist": k[0], "album": k[1], "count": len(v)} for k, v in srv.items()]}
        except Exception as e:
            report["plex"] = {"error": str(e)}
    # Navidrome: if a local music path is given, scan it with the same fs logic
    if args.navidrome_path:
        p = Path(args.navidrome_path)
        if p.exists():
            dups = scan_filesystem(p)
            report["navidrome_path"] = {"album_folders": sum(len(v) for v in _groups_count(p)),
                                       "dup_groups": len(dups),
                                       "dups": [{"artist": k[0], "album": k[1], "count": len(v), "paths": v}
                                                for k, v in dups.items()]}
        else:
            report["navidrome_path"] = {"error": f"path not found: {p}"}
    return report


def _groups_count(root: Path):
    g = defaultdict(int)
    for artist, album, n in album_folders(Path(root)):
        if n: g[(norm(artist), norm(album.name))] += 1
    return g


def main():
    ap = argparse.ArgumentParser(description="Detect duplicate albums (filesystem + optional servers).")
    ap.add_argument("--root", default=str(config.MUSIC_ROOT), help="library root (default: MUSIC_ROOT)")
    ap.add_argument("--jellyfin", help="Jellyfin URL:APIKEY")
    ap.add_argument("--plex", help="Plex URL:TOKEN")
    ap.add_argument("--navidrome-path", help="Navidrome music library path to scan (filesystem)")
    ap.add_argument("--out", default=None, help="output JSON path (default: DATA_DIR/duplicate_albums.json)")
    args = ap.parse_args()

    root = Path(args.root)
    if not root.exists():
        print(f"ERROR: root not found: {root}"); sys.exit(2)

    dups = scan_filesystem(root)
    total_folders = 0
    for artist, album, n in album_folders(root):
        if n: total_folders += 1

    print("=" * 70)
    print("DUPLICATE ALBUM CHECK")
    print("=" * 70)
    print(f"Root: {root}")
    print(f"Album folders: {total_folders}")
    print(f"Duplicate artist+album groups: {len(dups)}")
    print()
    if not dups:
        print("No duplicate album folders found.")
    else:
        for i, (k, paths) in enumerate(sorted(dups.items(), key=lambda x: -len(x[1])), 1):
            print(f"{i}. {k[0]} / {k[1]}  ({len(paths)} copies)  [{classify(paths)}]")
            for p in paths:
                print(f"     {p}")

    # optional server cross-check
    srv = crosscheck_servers(args, dups)
    if srv:
        print()
        print("--- server cross-check ---")
        for name, info in srv.items():
            if "error" in info:
                print(f"{name}: ERROR {info['error']}")
            else:
                print(f"{name}: {info.get('albums', info.get('album_folders','?'))} albums, "
                      f"{info.get('dup_groups', '?')} dup groups")

    out = Path(args.out) if args.out else config.DATA_DIR / "duplicate_albums.json"
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        json.dump({"root": str(root), "album_folders": total_folders, "dup_groups": len(dups),
                  "dups": [{"artist": k[0], "album": k[1], "count": len(v), "paths": v, "type": classify(v)}
                           for k, v in sorted(dups.items(), key=lambda x: -len(x[1]))],
                  "servers": srv},
                 open(out, "w"), indent=1, ensure_ascii=False)
        print(f"\nReport written: {out}")
    except Exception as e:
        print(f"\n(could not write report: {e})")


if __name__ == "__main__":
    main()
