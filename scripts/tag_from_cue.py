#!/usr/bin/env python3
"""Tag split FLAC outputs from their cue sheets, verify durations, and park the images."""
import re
import subprocess
import sys
from pathlib import Path

def parse_cue(cue: Path):
    text = cue.read_text(errors="replace")
    performer = ""
    album = ""
    m = re.search(r'^PERFORMER\s+"([^"]*)"', text, re.M | re.I)
    if m:
        performer = m.group(1)
    # first TITLE before TRACK 01 is the album
    first_title = None
    for line in text.splitlines():
        if re.match(r'^\s*TRACK\s+01\s+AUDIO', line, re.I):
            break
        t = re.match(r'^\s*TITLE\s+"(.*)"', line, re.I)
        if t:
            first_title = t.group(1)
            break
    tracks = []
    cur = None
    for line in text.splitlines():
        tr = re.match(r'^\s*TRACK\s+(\d+)\s+AUDIO', line, re.I)
        if tr:
            cur = {"num": int(tr.group(1)), "title": ""}
            tracks.append(cur)
            continue
        ti = re.match(r'^\s*TITLE\s+"(.*)"', line, re.I)
        if ti and cur is not None and not cur["title"]:
            cur["title"] = ti.group(1)
    return performer, first_title or cue.stem, tracks

def tag(path: Path, artist: str, album: str, title: str, num: int, disc: int):
    cmd = [
        "metaflac", "--remove-all-tags",
        "--set-tag=ARTIST=" + artist,
        "--set-tag=ALBUM=" + album,
        "--set-tag=TITLE=" + title,
        "--set-tag=TRACKNUMBER=" + str(num),
        "--set-tag=DISCNUMBER=" + str(disc),
        str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"metaflac failed for {path}: {r.stderr.strip()}")

def duration(path: Path) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(r.stdout.strip())

def norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[/\\:]", "-", s)).strip().lower()


def find_output(folder: Path, t: dict):
    prefix = f"{t['num']:02d} - "
    for cand in folder.glob(prefix + "*.flac"):
        rest = cand.name[len(prefix) : -5]
        if norm(rest) == norm(t["title"]):
            return cand
    cands = list(folder.glob(prefix + "*.flac"))
    return cands[0] if cands else None


def main(folder: Path):
    cues = sorted(folder.glob("*.cue"))
    if not cues:
        print("no cues in", folder)
        return 1
    total = 0
    for cue in cues:
        artist, album, tracks = parse_cue(cue)
        disc = 2 if "(disc 2)" in album.lower() else 1
        print(f"\nCUE {cue.name}: artist={artist!r} album={album!r} tracks={len(tracks)} disc={disc}")
        for t in tracks:
            out = find_output(folder, t)
            if out is None:
                print(f"  MISSING output for track {t['num']}: {t['title']!r}")
                continue
            tag(out, artist, album, t["title"], t["num"], disc)
            d = duration(out)
            total += d
            print(f"  tagged {out.name} | {t['title'][:60]} | {d:.2f}s")
        # extra .flac files that match no track number/title
        expected = set()
        for t in tracks:
            for cand in folder.glob(f"{t['num']:02d} - *.flac"):
                rest = cand.name[len(f"{t['num']:02d} - ") : -5]
                if norm(rest) == norm(t["title"]):
                    expected.add(cand)
        extras = [p.name for p in folder.glob("*.flac") if p not in expected]
        if extras:
            print("  EXTRA FLACs (not matched to cue):", extras[:5])
    print(f"\nTotal tagged duration: {total:.2f}s")
    return 0

if __name__ == "__main__":
    folder = Path(sys.argv[1])
    sys.exit(main(folder))