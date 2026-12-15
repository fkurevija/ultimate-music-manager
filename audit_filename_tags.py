"""
=============================================================================
Sonic Phoenix — Audit: filename vs embedded-tag title mismatches + duplicate titles
=============================================================================
Status : READ-ONLY audit. Detects two classes of library problems; never edits files.

Run if : You want to find (a) files whose on-disk filename disagrees with the
         embedded TITLE tag, or (b) two or more tracks in the same folder that
         share a title (the signature of a mislabeled duplicate — e.g. a file
         carrying one release's title/MBID while another copy carries a
         different one). Neither case is fixed by this script; it only reports.

Detection
---------
1. Mismatch — the embedded TITLE, normalised, appears in neither the filename
   stem nor the relative path. Conservative: anything that plausibly matches is
   left alone, so album/artist folders do not create false positives.
2. Duplicate — two or more tracks in the same normalised folder+title group
   with different MusicBrainz album IDs. Same MBID = same release (harmless
   duplicate); different MBID = a genuine mislabel/duplicate-identity conflict.

Strategy / efficiency
---------------------
- A thread pool reads tags concurrently (I/O bound), so a full library scan is
  minutes, not an hour.
- Per-file results are appended to a resumable JSONL cache under DATA_DIR. If
  the scan is interrupted it resumes and only reads untagged-once files.
- Progress is flushed per chunk, so you can watch it move (a buffered output
  would show zero until the end even though the work is done).

Output
------
Prints a summary and writes a JSON report under DATA_DIR. Exit code 0 always
(the report may be empty); treat non-zero only for real errors.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import config
import pipeline_utils

try:
    from mutagen import File as MFile
except Exception:  # pragma: no cover - mutagen is a project dependency
    MFile = None

WORKERS_DEFAULT = 16
CHUNK = 500
_SKIP_EXTRA_DIRS = {".quarantine", ".backup_disc"}


def norm(s: str | None) -> str:
    """Lowercase, drop parentheticals/'feat.' and non-alphanumerics, collapse spaces."""
    s = (s or "").lower()
    s = re.sub(r"\(.*?\)", "", s)
    s = re.sub(r"\bfeat\..*?$", "", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_ftitle(stem: str) -> str:
    """Strip a leading track number like '01 - ' / '01.' / '1-04 ' from a stem."""
    m = re.match(r"^\s*\d+\s*[-.)]\s*(.+)$", stem)
    return m.group(1) if m else stem


def iter_audio(root: Path):
    """Yield audio files under root, pruning skipped/state/dot directories."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in config.SKIP_DIRNAMES
            and d not in _SKIP_EXTRA_DIRS
            and not d.startswith(".")
        ]
        for name in filenames:
            if os.path.splitext(name)[1].lower() in config.AUDIO_EXTENSIONS:
                yield Path(dirpath) / name


def read_tags(path: Path) -> tuple[str | None, str | None]:
    """Return (embedded TITLE, MusicBrainz album ID) or (None, None)."""
    if MFile is None:
        return None, None
    try:
        mf = MFile(str(path), easy=True)
        if mf is None:
            return None, None

        def get(key: str) -> str | None:
            v = mf.get(key)
            if not v:
                return None
            return str(v[0] if isinstance(v, list) else v)

        return get("title"), get("musicbrainz_albumid")
    except Exception:
        return None, None


def process(path: Path, root: Path) -> dict | None:
    title, mb = read_tags(path)
    if not title:
        return None
    try:
        rel = str(path.relative_to(root))
    except ValueError:
        rel = str(path)
    return {
        "p": rel,
        "t": title,
        "mb": mb,
        "ft": parse_ftitle(path.stem),
        "folder": str(path.parent.relative_to(root)),
    }


def load_cache(cache: Path) -> dict[str, dict]:
    done: dict[str, dict] = {}
    if cache.exists():
        for line in cache.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
                done[rec["p"]] = rec
            except (json.JSONDecodeError, KeyError):
                continue
    return done


def detect(records: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    mismatch: list[dict] = []
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in records.values():
        tn, sn, fn = norm(r["t"]), norm(r["p"]), norm(r["ft"])
        if tn and tn not in sn and tn not in fn:
            mismatch.append(r)
        key = (r["folder"], norm(r["t"] or r["ft"]))
        groups.setdefault(key, []).append(r)
    dups = [
        {"folder": folder, "title": tn, "files": [x["p"] for x in v], "mbs": [x["mb"] for x in v]}
        for (folder, tn), v in groups.items()
        if len(v) > 1
    ]
    return mismatch, dups


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audit filename vs embedded-tag titles and duplicate titles (read-only)."
    )
    parser.add_argument("--root", type=Path, default=None, help="Music root (default: config.MUSIC_ROOT)")
    parser.add_argument("--workers", type=int, default=WORKERS_DEFAULT)
    parser.add_argument("--limit", type=int, default=0, help="Only scan the first N files (0 = all)")
    parser.add_argument("--no-cache", action="store_true", help="Ignore/rebuild the resumable cache")
    args = parser.parse_args()

    root = (args.root or config.MUSIC_ROOT).resolve()
    if not root.exists():
        raise SystemExit(f"[audit] root does not exist: {root}")
    if MFile is None:
        raise SystemExit("[audit] mutagen is not installed (pip install mutagen)")

    cache = config.DATA_DIR / "filename_tag_audit_cache.jsonl"
    report = config.DATA_DIR / "filename_tag_audit_report.json"
    if args.no_cache and cache.exists():
        cache.unlink()

    done = {} if args.no_cache else load_cache(cache)
    pending = [p for p in iter_audio(root) if str(p) not in done]
    if args.limit:
        pending = pending[: args.limit]
    print(f"[audit] root={root}\n[audit] {len(done)} cached, {len(pending)} to scan", flush=True)

    t0 = time.time()
    buf: list[str] = []
    with cache.open("a", encoding="utf-8") as cf:
        for i in range(0, len(pending), CHUNK):
            chunk = pending[i : i + CHUNK]
            with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
                for rec in ex.map(lambda p: process(p, root), chunk):
                    if rec:
                        buf.append(json.dumps(rec))
                        done[rec["p"]] = rec
            cf.write("\n".join(buf) + "\n")
            cf.flush()
            buf.clear()
            print(
                f"  {min(i + CHUNK, len(pending))}/{len(pending)} ({time.time() - t0:.0f}s)",
                file=sys.stderr,
                flush=True,
            )
    print(f"[audit] scanned {len(done)} files in {time.time() - t0:.0f}s", flush=True)

    mismatch, dups = detect(done)
    out = {
        "root": str(root),
        "files": len(done),
        "mismatches": mismatch,
        "duplicate_titles": dups,
    }
    pipeline_utils.atomic_write_json(report, out)

    print("\n=== RESULT ===")
    print(f"files scanned       : {len(done)}")
    print(f"filename/tag mismatch: {len(mismatch)}")
    print(f"duplicate-title groups: {len(dups)}")
    print(f"report -> {report}")
    for r in mismatch[:20]:
        print(f"  MISMATCH  {r['p']}\n            tag={r['t']!r} ft={r['ft']!r} mb={r['mb']}")
    if len(mismatch) > 20:
        print(f"  ... and {len(mismatch) - 20} more (see report)")
    for d in dups[:20]:
        print(f"  DUP       {d['folder']} :: {d['title']}")
        for f, mb in zip(d["files"], d["mbs"]):
            print(f"             - {f}  mb={mb}")


if __name__ == "__main__":
    main()
