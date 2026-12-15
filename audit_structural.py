#!/usr/bin/env python3
"""
audit_structural.py — Detect phantom/empty album folders and year-suffix
duplicate pairs that servers index as separate (often empty) albums.

An "empty" album dir has no audio files directly inside (depth 2, Artist/Album,
or depth 3 CD/Disc subfolders). These are usually leftovers: the audio was
re-filed to a sibling like "Album (YYYY)" and the plain folder kept only
sidecars (.lrc/.nfo/artwork). In Jellyfin/Navidrome they appear as a second,
empty album entry (the Foo Fighters "In Your Honor" pattern).

Also groups album folders by normalized artist + year-stripped album name to
find duplicate pairs ("Album" vs "Album (YYYY)"), and classifies each group:
  - one_empty:   merge sidecars into the audio folder, delete the phantom
  - both_audio_same_count / both_audio_diff: need manual review

Usage:
  python audit_structural.py              # scan MUSIC_ROOT
  python audit_structural.py --root PATH  # scan a different root

Output: report to stdout and JSON in DATA_DIR/structural_audit.json
"""
import argparse, json, os, re, sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

AUD = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".wav", ".aiff", ".ape"}

# Folders that are backups/quarantine/staging, not part of the live library.
SKIP_DIRS = {".quarantine", ".backup_disc", "Duplicates_Staging", "backups", "backup",
             "staging", "sorted", ".data", ".state", "ffmpeg", "Sorted"}


def is_disc_dir(name: str) -> bool:
    return bool(re.match(r"(?i)cd\s*\d+|disc\s*\d+|disque", (name or "").strip()))


def strip_year(name: str) -> str:
    return re.sub(r"\s*\(\d{4}\)\s*$", "", name).strip()


def scan(root: Path):
    """Single walk collecting album-level dirs (depth 2, or depth 3 CD/Disc)."""
    album_dirs = []  # (relpath, has_audio_direct, file_count_direct, audio_count_recursive)
    for dp, dns, fns in os.walk(root):
        rel = os.path.relpath(dp, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth > 3:
            dns[:] = []
            continue
        # Skip hidden/state dirs (never prune the root itself)
        if rel != "." and any(p.startswith(".") or p in SKIP_DIRS for p in rel.split(os.sep)):
            dns[:] = []
            continue
        audio_direct = [f for f in fns if os.path.splitext(f)[1].lower() in AUD]
        is_album_level = (depth == 2) or (depth == 3 and is_disc_dir(os.path.basename(dp)))
        if is_album_level:
            album_dirs.append((rel, len(audio_direct) > 0, len(fns)))
    return album_dirs


def audio_count_recursive(folder: Path) -> int:
    n = 0
    for dp, dns, fns in os.walk(folder):
        n += sum(1 for f in fns if os.path.splitext(f)[1].lower() in AUD)
    return n


def all_file_count(folder: Path) -> int:
    n = 0
    for dp, dns, fns in os.walk(folder):
        n += len(fns)
    return n


def main():
    ap = argparse.ArgumentParser(description="Structural audit: empty/phantom folders + duplicate pairs.")
    ap.add_argument("--root", default=str(config.MUSIC_ROOT), help="library root (default: MUSIC_ROOT)")
    ap.add_argument("--out", default=None, help="output JSON path (default: DATA_DIR/structural_audit.json)")
    args = ap.parse_args()

    root = Path(args.root)
    if not root.exists():
        print(f"ERROR: root not found: {root}")
        sys.exit(2)

    album_dirs = scan(root)
    empty_rel = [rel for rel, has_audio, _ in album_dirs if not has_audio]

    # Classify empty dirs
    truly_empty, sidecar_only, has_audio_deep = [], [], []
    for rel in empty_rel:
        folder = root / rel
        if audio_count_recursive(folder) > 0:
            has_audio_deep.append(rel)
        elif all_file_count(folder) > 0:
            sidecar_only.append(rel)
        else:
            truly_empty.append(rel)

    # Year-suffix duplicate groups (depth-2 dirs only)
    groups = defaultdict(list)
    for rel, has_audio, _ in album_dirs:
        parts = rel.split(os.sep)
        if len(parts) == 2:
            key = (parts[0].lower(), strip_year(parts[1]).lower())
            groups[key].append(rel)
    dups = {k: v for k, v in groups.items() if len(v) > 1}

    # Classify dup groups by audio counts
    one_empty, same_count, diff_count = [], [], []
    for key, folders in dups.items():
        infos = [(rel, audio_count_recursive(root / rel)) for rel in folders]
        counts = [c for _, c in infos]
        if 0 in counts and max(counts) > 0:
            one_empty.append(infos)
        elif len(set(counts)) == 1 and counts[0] > 0:
            same_count.append(infos)
        elif max(counts) > 0:
            diff_count.append(infos)

    print("=" * 70)
    print("STRUCTURAL AUDIT")
    print("=" * 70)
    print(f"Root: {root}")
    print(f"Album dirs scanned: {len(album_dirs)}")
    print()
    print(f"EMPTY album dirs (no audio directly inside): {len(empty_rel)}")
    print(f"  has audio deeper (CD subfolders/.wma):   {len(has_audio_deep)}")
    print(f"  sidecar-only (no audio anywhere):        {len(sidecar_only)}")
    print(f"  truly empty (no files at all):           {len(truly_empty)}")
    print()
    print(f"Duplicate album groups (year-suffix/exact): {len(dups)}")
    print(f"  one folder empty (merge sidecars):       {len(one_empty)}")
    print(f"  both have audio, same count:             {len(same_count)}")
    print(f"  both have audio, different counts:       {len(diff_count)}")
    if truly_empty[:10]:
        print()
        print(f"Truly empty sample: {truly_empty[:10]}")
    if sidecar_only[:10]:
        print(f"Sidecar-only sample: {sidecar_only[:10]}")
    if one_empty[:10]:
        print()
        print("One-empty dup groups (sample):")
        for infos in one_empty[:10]:
            print(f"  {infos}")

    out = Path(args.out) if args.out else config.DATA_DIR / "structural_audit.json"
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        json.dump({
            "root": str(root),
            "album_dirs_scanned": len(album_dirs),
            "empty_total": len(empty_rel),
            "has_audio_deep": has_audio_deep,
            "sidecar_only": sidecar_only,
            "truly_empty": truly_empty,
            "dup_groups_total": len(dups),
            "dup_one_empty": one_empty,
            "dup_same_count": same_count,
            "dup_diff_count": diff_count,
        }, open(out, "w"), indent=1, ensure_ascii=False)
        print(f"\nReport written: {out}")
    except Exception as e:
        print(f"\n(could not write report: {e})")


if __name__ == "__main__":
    main()
