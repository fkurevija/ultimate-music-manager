"""
=============================================================================
Sonic Phoenix — Broken-album scanner + triage (read-only diagnostic)
=============================================================================
Status : UTILITY — read-only audit. Never moves, renames, or deletes anything;
         it flags suspicious albums and writes reports/triage for human review.
Run if : You want to find albums that are incomplete fragments, split across
         folders, contain duplicate tracks, or have track-number problems
         (00 / duplicate / missing numbers) — the same classes of issue that
         show up as "broken" albums in a Jellyfin/Lidarr grid.

What it does
------------
Walks MUSIC_ROOT (skipping quarantine/data/state/staging/sorted trees) and,
for every audio file, reads its tags via Mutagen. Files are grouped by
(artist, album) and each album is checked for:

  * duplicate_titles            — same title twice in one album
  * tiny_suggestive_incomplete — <=3 tracks but the name claims a full release
                                 (Remix/B-Side/Deluxe/Edition/Anniversary/...)
  * split_across_folders       — the album lives in >1 NON-disc, album-related
                                 folder (a real split, not a normal Disc1/Disc2
                                 set and not a tag collision in an unrelated folder)
  * track_00                   — a track numbered 00
  * duplicate_track_numbers    — two tracks in the SAME folder share a number
                                 (cross-folder repeats are normal for multi-disc)
  * missing_track_numbers      — some files have no usable track number

Multi-disc sets (Disc1/Disc2/... subfolders) are treated as legitimate and are
not flagged as splits. Files from OTHER albums that merely share an album tag
in an unrelated folder (compilations/samplers/mis-tags) are not treated as a
split.

Triage (--triage)
-----------------
A prioritized, actionable view of the flags, worst-first:

  Tier 1  fragments      — tiny + suggestive name   -> quarantine (junk/non-studio)
  Tier 2  splits         — album-related folders    -> review / merge
  Tier 3  duplicates     — duplicate titles/numbers -> dedupe
  Tier 4  missing-only   — untagged files           -> verify (likely benign)

Each row carries on-disk folder/file detail so you can act on it directly.
This script is intentionally NON-destructive: it reports, it does not fix.
Anything you want changed (quarantine a fragment, merge a split album) should
be a separate deliberate action.

Output
------
Writes ``DATA_DIR / broken_albums_report.json`` (atomic) and, with --triage,
``DATA_DIR / broken_albums_triage.csv`` (prioritized). Prints a summary.
Reads a resumable checkpoint (``DATA_DIR / broken_albums_scan_state.json``) so
an interrupted run can resume instead of re-reading every file.

Example
-------
    python scan_broken_albums.py --limit 2000     # quick trial
    python scan_broken_albums.py                  # full scan
    python scan_broken_albums.py --triage         # full scan + prioritized triage CSV
=============================================================================
"""

from __future__ import annotations

import argparse
import csv
import datetime
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import mutagen

import pipeline_utils
import config

EXTS = (".mp3", ".flac", ".m4a", ".ogg", ".wav", ".aac")
# Trees that are not part of the curated library (quarantine, UMM state, etc.)
SKIP_DIR_FRAGMENTS = (".quarantine", "_dedupe_quarantine", ".data", ".state",
                     "Duplicates_Staging", "Sorted", "ffmpeg")
# Album names that claim a "full" release but might be a fragment if tiny.
SUGGESTIVE = re.compile(
    r"(remix|b[- ]?side|deluxe|edition|anniversary|complet|collection|best|"
    r"greatest|essential|anthology|compilation|demo|acoustic|live|session|"
    r"rar|bootleg)", re.I)
# Subfolder names that denote a normal multi-disc partition (not a broken split).
DISC_PARTITION = re.compile(r"(disc|\bcd\b|side|dsd|sac|box|vinyl)", re.I)

TRIAGE_COLUMNS = ["tier", "artist", "album", "tracks", "folders",
                 "folder_detail", "flags", "sample", "action"]


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _tnum(s):
    """Leading integer from a TRCK value like '3', '3/12', '03' -> int|None."""
    if s is None:
        return None
    m = re.match(r"\s*(\d+)", str(s))
    return int(m.group(1)) if m else None


def _album_related(folder: str, album: str) -> bool:
    """True if a folder is plausibly part of this album (name matches, ignoring
    parenthetical qualifiers and punctuation). Used so that files from OTHER
    albums that merely share an album tag (compilations, samplers, mis-tags)
    don't get flagged as a broken split."""
    def base(s: str) -> str:
        s = _norm(s)
        s = re.sub(r"\(.*?\)", " ", s)
        s = re.sub(r"[^a-z0-9 ]+", " ", s)
        return re.sub(r"\s+", " ", s).strip()
    b = base(album)
    f = base(os.path.basename(folder))
    if not b or not f:
        return False
    if f == b:
        return True
    if len(b) >= 6 and (b in f or f in b):
        return True
    # ignore separators/colon differences entirely
    b2 = re.sub(r"[^a-z0-9]", "", b)
    f2 = re.sub(r"[^a-z0-9]", "", f)
    if b2 and f2 and (b2 == f2 or (len(b2) >= 8 and (b2 in f2 or f2 in b2))):
        return True
    return False


def _tag_text(v) -> str:
    """Extract a plain string from a mutagen tag value.

    Values differ per container: MP4 stores copyright atoms as lists
    (['text']), ID3 frames expose .text, and Vorbis/FLAC comments can be
    strings or lists. str() on a list/frame yields "['text']"/repr, so this
    normalises to the actual value.
    """
    if v is None:
        return ""
    if isinstance(v, list):
        return str(v[0]) if v else ""
    if hasattr(v, "text"):  # ID3 frame (TPE1/TALB/TIT2/TRCK)
        t = v.text
        return str(t[0]) if t else ""
    return str(v)


def read_tags(fp: Path) -> dict:
    """Read the tags we care about, per container. Returns {} if unreadable.

    Key names differ per container: MP3 -> ID3 frames (TPE1/TALB/TIT2/TRCK),
    MP4 -> copyright atoms (\\xa9art/\\xa9alb/\\xa9nam) plus a tuple-valued
    'trkn', FLAC/Ogg -> Vorbis comments (lowercase artist/album/title/track).
    Reading with the wrong keys, or str()'ing a list/frame, makes fully tagged
    files look empty, so this picks the right keys per format.
    """
    try:
        mf = mutagen.File(str(fp))
        if mf is None or mf.tags is None:
            return {}
        tags = mf.tags
        cn = mf.__class__.__name__

        def get(*keys):
            for k in keys:
                v = tags.get(k)
                if v:
                    return _tag_text(v)
            return ""

        if cn == "MP4":
            # mutagen stores the track number as [(n, total)] or (n, total)
            trkn = tags.get("trkn")
            track = ""
            if trkn:
                seq = trkn if isinstance(trkn, (list, tuple)) else [trkn]
                first = seq[0] if seq else None
                if isinstance(first, (list, tuple)) and first:
                    track = str(first[0])
                elif first is not None:
                    track = str(first)
            return {
                "artist": get("\xa9art", "\xa9artist"),
                "album": get("\xa9alb", "\xa9album"),
                "title": get("\xa9nam", "\xa9title"),
                "track": track,
            }
        if cn == "MP3":
            return {
                "artist": get("TPE1", "TPE2", "artist"),
                "album": get("TALB", "album"),
                "title": get("TIT2", "title"),
                "track": get("TRCK", "track"),
            }
        # FLAC / Ogg / others: Vorbis comments (lowercase, list- or string-valued)
        return {
            "artist": get("artist", "ARTIST"),
            "album": get("album", "ALBUM"),
            "title": get("title", "TITLE"),
            "track": get("track", "tracknumber"),
        }
    except Exception:
        return {}


def iter_audio(root: Path):
    for dp, dn, fn in os.walk(root):
        if any(frag in dp for frag in SKIP_DIR_FRAGMENTS):
            continue
        for f in fn:
            if f.lower().endswith(EXTS):
                yield Path(dp) / f


def collect_records(root: Path, limit: int | None, state_path: Path | None):
    """Read tags for every audio file under root, resumably via a checkpoint.

    Returns (records, scanned, resumed) where records is a list of
    (path_str, tags_dict).
    """
    state: dict = {}
    resumed = 0
    if state_path is not None and state_path.exists():
        try:
            loaded = pipeline_utils.read_json(state_path, default={}) or {}
            if isinstance(loaded, dict):
                state = loaded
            resumed = len(state)
        except Exception:
            state = {}

    records: list[tuple[str, dict]] = list(state.items())  # (path, tags) already read
    seen = {p for p, _ in records}  # paths already read
    scanned = resumed
    batch = 0
    for fp in iter_audio(root):
        if limit is not None and scanned >= limit:
            break
        key = str(fp)
        if key in seen:
            continue
        tags = read_tags(fp)
        records.append((key, tags))
        seen.add(key)
        scanned += 1
        batch += 1
        if batch >= 500 and state_path is not None:
            pipeline_utils.atomic_write_json(state_path, dict(records))
            batch = 0
    if state_path is not None:
        pipeline_utils.atomic_write_json(state_path, dict(records))
    return records, scanned, resumed


def build_report(records, root: Path) -> dict:
    """Group records by (artist, album) and flag suspicious albums."""
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for path, tags in records:
        na = _norm(tags.get("artist")) or "?"
        nal = _norm(tags.get("album")) or "?"
        groups[(na, nal)].append((path, tags, tags.get("artist") or "", tags.get("album") or ""))

    flags = []
    for (na, nal), items in groups.items():
        if na == "?" or nal == "?":
            continue
        orig_artist, orig_album = items[0][2], items[0][3]
        folders = {os.path.dirname(p) for p, _, _, _ in items}
        disc_folders = {f for f in folders if DISC_PARTITION.search(os.path.basename(f))}
        non_disc_folders = folders - disc_folders
        titles = [_norm(t.get("title")) for _, t, _, _ in items if t.get("title")]
        dup_titles = sorted({x for x in titles if titles.count(x) > 1})

        # Track numbers per folder: 00 / missing are album-wide; duplicate
        # numbers are only flagged within a single folder (cross-folder repeats
        # are normal for multi-disc sets).
        by_folder: dict[str, list[int]] = defaultdict(list)
        for p, t, _, _ in items:
            n = _tnum(t.get("track"))
            if n is not None:
                by_folder[os.path.dirname(p)].append(n)
        all_nums = [n for ns in by_folder.values() for n in ns]
        track00 = sorted({n for ns in by_folder.values() for n in ns if n == 0})
        dup_tnums = sorted({n for ns in by_folder.values() for n in set(ns) if ns.count(n) > 1})
        missing_nums = len(items) - len(all_nums)

        hints = []
        if dup_titles:
            hints.append({"type": "duplicate_titles", "detail": dup_titles[:10]})
        if track00:
            hints.append({"type": "track_00", "detail": track00})
        if dup_tnums:
            hints.append({"type": "duplicate_track_numbers", "detail": dup_tnums})
        if missing_nums:
            hints.append({"type": "missing_track_numbers", "detail": missing_nums})
        if len(items) <= 3 and SUGGESTIVE.search(orig_album):
            hints.append({"type": "tiny_suggestive_incomplete", "detail": len(items)})
        related_non_disc = {f for f in non_disc_folders if _album_related(f, orig_album)}
        if len(related_non_disc) >= 2:
            hints.append({"type": "split_across_folders", "detail": len(folders)})

        if hints:
            flags.append({
                "artist": orig_artist,
                "album": orig_album,
                "tracks": len(items),
                "folders": len(folders),
                "flags": hints,
                "sample_titles": [t.get("title") for _, t, _, _ in items[:8]],
            })

    flags.sort(key=lambda f: (-len(f["flags"]), f["artist"], f["album"]))
    return {
        "root": str(root),
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "scanned_files": len(records),
        "albums": len(groups),
        "flagged_albums": len(flags),
        "flag_counts": dict(Counter(h["type"] for f in flags for h in f["flags"])),
        "flags": flags,
    }


def _tier_action(types: list[str]) -> tuple[int, str]:
    if "tiny_suggestive_incomplete" in types:
        return 1, "Quarantine fragment (junk/non-studio release)"
    if "split_across_folders" in types:
        return 2, "Review split folders / merge"
    if "duplicate_titles" in types or "duplicate_track_numbers" in types:
        return 3, "Dedupe duplicate tracks/numbers"
    return 4, "Verify untagged files (likely benign)"


def build_triage(records, root: Path) -> list[dict]:
    """Prioritized, actionable rows (worst-first) with on-disk folder/file
    detail and a suggested action for each flagged album."""
    report = build_report(records, root)
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for path, tags in records:
        na = _norm(tags.get("artist")) or "?"
        nal = _norm(tags.get("album")) or "?"
        groups[(na, nal)].append((path, tags))

    def key(f): return (_norm(f["artist"]), _norm(f["album"]))

    rows = []
    for f in report["flags"]:
        items = groups.get(key(f), [])
        folders: dict[str, int] = defaultdict(int)
        for p, _t in items:
            folders[str(Path(p).parent)] += 1
        types = [h["type"] for h in f["flags"]]
        tier, action = _tier_action(types)
        rows.append({
            "tier": tier,
            "artist": f["artist"],
            "album": f["album"],
            "tracks": f["tracks"],
            "folders": len(folders),
            "folder_detail": "; ".join(f"{Path(k).name}:{v}" for k, v in list(folders.items())[:4]),
            "flags": ";".join(types),
            "sample": " | ".join(f.get("sample_titles", [])[:6]),
            "action": action,
        })

    def sortkey(r):
        if r["tier"] == 1:
            return (r["tier"], r["tracks"])
        if r["tier"] == 2:
            return (r["tier"], -r["folders"], r["tracks"])
        if r["tier"] == 3:
            return (r["tier"], -r["tracks"])
        return (r["tier"], -r["tracks"])

    rows.sort(key=sortkey)
    return rows


def _write_triage_csv(rows: list[dict], path: Path) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=TRIAGE_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Read-only scan for broken/misleading albums. Never modifies files.")
    ap.add_argument("--root", default=str(config.MUSIC_ROOT),
                    help="Music root to scan (default: config.MUSIC_ROOT)")
    ap.add_argument("--limit", type=int, default=None,
                    help="Only scan the first N audio files (trial run)")
    ap.add_argument("--output", default=None,
                    help="Report path (default: DATA_DIR/broken_albums_report.json)")
    ap.add_argument("--triage", action="store_true",
                    help="Also write a prioritized triage CSV (tiers/actions/paths)")
    ap.add_argument("--triage-output", default=None,
                    help="Triage CSV path (default: DATA_DIR/broken_albums_triage.csv)")
    ap.add_argument("--no-checkpoint", action="store_true",
                    help="Disable the resumable checkpoint")
    ap.add_argument("--refresh", action="store_true",
                    help="Clear the checkpoint first and re-read every file "
                         "(use after changing tag-reading logic or when tags look stale)")
    args = ap.parse_args(argv)

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"[error] root not found: {root}", file=sys.stderr)
        return 2
    out = Path(args.output).expanduser() if args.output else config.DATA_DIR / "broken_albums_report.json"
    state = None if args.no_checkpoint else config.DATA_DIR / "broken_albums_scan_state.json"
    if args.refresh and state is not None and state.exists():
        try:
            state.unlink()
        except OSError:
            pass

    pipeline_utils.configure_logging("scan_broken_albums")
    print(f"Scanning {root} ..." + (" (limit %d)" % args.limit if args.limit else ""))
    records, scanned, resumed = collect_records(root, args.limit, state)
    print(f"Read {scanned} files ({resumed} resumed from checkpoint).")

    report = build_report(records, root)
    pipeline_utils.atomic_write_json(out, report)

    # clear the checkpoint now that we have a full report
    if state is not None and state.exists():
        try:
            state.unlink()
        except OSError:
            pass

    print(f"\nScanned {report['scanned_files']} files across "
          f"{report['albums']} albums; {report['flagged_albums']} flagged.")
    print("Flag counts:", report["flag_counts"] or "(none)")
    for f in report["flags"][:25]:
        types = ", ".join(h["type"] for h in f["flags"])
        print(f"  [{f['tracks']} trk / {f['folders']} folder(s)] {f['artist']} — {f['album']} :: {types}")
    if len(report["flags"]) > 25:
        print(f"  ... and {len(report['flags']) - 25} more (see {out})")

    if args.triage:
        rows = build_triage(records, root)
        tri = Path(args.triage_output).expanduser() if args.triage_output \
            else config.DATA_DIR / "broken_albums_triage.csv"
        _write_triage_csv(rows, tri)
        by_tier = Counter(r["tier"] for r in rows)
        print(f"\nTriage ({len(rows)} albums, worst-first) -> {tri}")
        print("  by tier: " + ", ".join(f"T{t}={by_tier.get(t, 0)}" for t in (1, 2, 3, 4)))
        for r in rows[:20]:
            print(f"  T{r['tier']} [{r['tracks']}trk/{r['folders']}f] {r['artist']} — {r['album']} "
                  f":: {r['flags']} -> {r['action']}")
        if len(rows) > 20:
            print(f"  ... and {len(rows) - 20} more (see {tri})")

    print(f"\nReport: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
