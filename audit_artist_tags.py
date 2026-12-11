#!/usr/bin/env python3
"""
audit_artist_tags.py — Detect artist-tag anomalies inside albums:
  1. Within-album mismatches: most tracks in an album say artist X, but a
     minority say artist Y (mis-tags like the Foo Fighters "Miracle" credited
     to "Audio Adrenaline").
  2. Folder-vs-tag mismatches: the folder's artist differs from the majority
     tag artist (mis-filed albums, e.g. an Interpol album under
     "Mors Principium Est/").

Legitimate hits to ignore: compilations, remix collections, cover/tribute
albums, DJ-mix naming variants (e.g. "Tiësto" vs "DJ Tiësto"), and tie counts
(exactly half/half — the tie-break is arbitrary).

Usage:
  python audit_artist_tags.py              # scan MUSIC_ROOT
  python audit_artist_tags.py --root PATH  # scan a different root

Output: report to stdout and JSON in DATA_DIR/artist_tag_audit.json
"""
import argparse, json, os, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

AUD = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".wav", ".aiff", ".ape"}
SKIP_DIRS = {".quarantine", ".backup_disc", "Duplicates_Staging", "backups", "backup",
             "staging", "sorted", ".data", ".state", "ffmpeg", "Sorted"}


def get_artist(path):
    """Read the artist tag (Vorbis/ID3/MP4 key variants)."""
    try:
        from mutagen import File as MFile
        m = MFile(path)
        if m is None:
            return None
        for key in ("artist", "TPE1", "albumartist", "TPE2", "aART"):
            a = m.get(key)
            if a:
                return str(a[0]) if isinstance(a, list) else str(a)
    except Exception:
        return None
    return None


def norm(s: str) -> str:
    s = (s or "").lower().replace("’", "'").replace("‘", "'")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def album_folders(root: Path):
    """Yield (relpath, abspath) for depth-2 album folders (Artist/Album)."""
    out = []
    for dp, dns, fns in os.walk(root):
        rel = os.path.relpath(dp, root)
        if rel == ".":
            continue
        parts = rel.split(os.sep)
        if any(p.startswith(".") or p in SKIP_DIRS for p in parts):
            dns[:] = []
            continue
        if len(parts) == 2:
            out.append((rel, dp))
        if len(parts) >= 3:
            dns[:] = []  # don't descend; CD subfolder files are read via the parent walk
    return out


def audio_files_recursive(folder: str):
    files = []
    for subdp, _subdns, subfns in os.walk(folder):
        for fn in subfns:
            if os.path.splitext(fn)[1].lower() in AUD:
                files.append(os.path.join(subdp, fn))
    return files


def main():
    ap = argparse.ArgumentParser(description="Artist-tag audit: within-album + folder-vs-tag mismatches.")
    ap.add_argument("--root", default=str(config.MUSIC_ROOT), help="library root (default: MUSIC_ROOT)")
    ap.add_argument("--out", default=None, help="output JSON path (default: DATA_DIR/artist_tag_audit.json)")
    args = ap.parse_args()

    root = Path(args.root)
    if not root.exists():
        print(f"ERROR: root not found: {root}")
        sys.exit(2)

    folders = album_folders(root)
    print(f"Album folders: {len(folders)}", flush=True)

    mismatches = []
    folder_mismatch = []
    for idx, (rel, dp) in enumerate(folders):
        files = audio_files_recursive(dp)
        if len(files) < 2:
            continue
        artists = {}
        file_artist = {}
        for p in files:
            a = get_artist(p)
            if a:
                artists[a] = artists.get(a, 0) + 1
                file_artist[p] = a
        if not artists:
            continue
        maj = max(artists, key=artists.get)
        minorities = {a: c for a, c in artists.items() if a != maj}
        if minorities:
            bad = [os.path.basename(p) for p, a in file_artist.items() if a != maj]
            mismatches.append({"folder": rel, "majority": maj, "counts": artists,
                               "minority_files": bad})
        folder_artist = rel.split(os.sep)[0]
        if norm(folder_artist) != norm(maj):
            folder_mismatch.append({"folder": rel, "folder_artist": folder_artist,
                                    "tag_artist": maj, "counts": artists})
        if (idx + 1) % 500 == 0:
            print(f"  {idx + 1}/{len(folders)} mismatches={len(mismatches)} "
                  f"folder_mismatch={len(folder_mismatch)}", flush=True)

    print()
    print("=" * 70)
    print("ARTIST TAG AUDIT")
    print("=" * 70)
    print(f"Within-album artist mismatches: {len(mismatches)}")
    for m_ in mismatches:
        print(f"  {m_['folder']}  majority={m_['majority']!r} counts={m_['counts']}")
        for f in m_["minority_files"]:
            print(f"      minority: {f}")
    print()
    print(f"Folder-vs-tag mismatches: {len(folder_mismatch)}")
    for m_ in folder_mismatch:
        print(f"  {m_['folder']}  folder={m_['folder_artist']!r} tag={m_['tag_artist']!r} counts={m_['counts']}")

    out = Path(args.out) if args.out else config.DATA_DIR / "artist_tag_audit.json"
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        json.dump({"mismatches": mismatches, "folder_mismatch": folder_mismatch},
                  open(out, "w"), indent=1, ensure_ascii=False)
        print(f"\nReport written: {out}")
    except Exception as e:
        print(f"\n(could not write report: {e})")


if __name__ == "__main__":
    main()
