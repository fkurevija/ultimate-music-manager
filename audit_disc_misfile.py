#!/usr/bin/env python3
"""Sonic Phoenix — Disc-misfile / missing-disc audit (READ-ONLY).

Flags album folders where tracks are filed under the wrong album (bare-disc
strays from other releases with different track totals / MBIDs) OR where the
same release has missing/inconsistent disc numbers (a tag gap, not mis-filing).

Read-only: reports only; never moves/retags/deletes. Apply is a separate,
explicit action with a backup manifest (see skills music-library-audit
references/disc-misfile-audit.md).

Usage:
  python audit_disc_misfile.py              # full scan (background on large libs)
  python audit_disc_misfile.py --limit 500   # quick trial
  python audit_disc_misfile.py --jsonl out.jsonl --checkpoint state.json
"""
import argparse, json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from mutagen import File as MFile
from mutagen.id3 import ID3

ROOT = "/mnt/Storage/Music"
AUDIO_EXT = {".mp3",".flac",".m4a",".aac",".ogg",".opus",".wv",".aiff",".aif",".wma"}
SKIP_DIRS = {".git",".state","quarantine","backups","backup","staging","sorted","sorted-music","tools","scripts",".hermes",".venv"}
DISC_SUB = re.compile(r'^(cd|disc|side)\s*0*\d+$', re.I)
DISC_TOKEN = re.compile(r'(\d+)')

def txt(v):
    if v is None: return None
    if isinstance(v,(list,tuple)):
        v = v[0] if v else None
        if v is None: return None
    s = str(v).strip()
    return s or None

def parse_ntotal(s):
    if not s: return (None,None)
    m = re.match(r'\s*(\d+)\s*/\s*(\d+)\s*$', str(s))
    if m: return (int(m.group(1)), int(m.group(2)))
    m = re.match(r'\s*(\d+)\s*$', str(s))
    if m: return (int(m.group(1)), None)
    return (None,None)

def _id3_text(frame):
    t = getattr(frame, "text", frame)
    if isinstance(t,(list,tuple)):
        t = t[0] if t else None
    return txt(t)

def read_tags(path):
    ext = os.path.splitext(path)[1].lower()
    o = {"artist":None,"album":None,"title":None,"track":None,"track_total":None,
         "disc":None,"disc_total":None,"mbid":None}
    try:
        f = MFile(path)
    except Exception:
        return o
    if f is None: return o
    try:
        if ext == ".mp3":
            try: id3 = ID3(path)
            except Exception: id3 = f.tags or ID3()
            def g(fid):
                v = id3.getall(fid)
                return _id3_text(v[0]) if v else None
            o["artist"]=txt(g("TPE1")); o["album"]=txt(g("TALB")); o["title"]=txt(g("TIT2"))
            n,t=parse_ntotal(g("TRCK")); o["track"],o["track_total"]=n,t
            dn,dt=parse_ntotal(g("TPOS")); o["disc"],o["disc_total"]=dn,dt
            for fid in ("TXXX:MusicBrainz Release Id","TXXX:MUSICBRAINZ_RELEASE_ID"):
                v=id3.getall(fid)
                if v: o["mbid"]=_id3_text(v[0]); break
        elif ext == ".flac":
            g=lambda k:(f.get(k) or [None])[0] if f.get(k) else None
            o["artist"]=txt(g("artist")); o["album"]=txt(g("album")); o["title"]=txt(g("title"))
            n,t=parse_ntotal(g("tracknumber")); o["track"],o["track_total"]=n,t
            dn,dt=parse_ntotal(g("discnumber")); o["disc"],o["disc_total"]=dn,dt
            o["mbid"]=txt(g("musicbrainz_albumid"))
        elif ext in (".m4a",".aac",".mp4"):
            g=lambda k:(f.get(k) or [None])[0] if f.get(k) else None
            o["artist"]=txt(g("©art")); o["album"]=txt(g("©alb")); o["title"]=txt(g("©nam"))
            trk=g("trkn")
            if isinstance(trk,(list,tuple)) and trk:
                try: o["track"],o["track_total"]=int(trk[0][0]),int(trk[0][1])
                except: pass
            disk=g("disk")
            if isinstance(disk,(list,tuple)) and disk:
                try: o["disc"],o["disc_total"]=int(disk[0][0]),int(disk[0][1])
                except: pass
            for k in f.keys():
                if "MusicBrainz Album Id" in k:
                    v=f[k]; o["mbid"]=txt(v[0] if isinstance(v,(list,tuple)) else v)
                    if isinstance(o["mbid"],bytes): o["mbid"]=o["mbid"].decode("utf-8","ignore")
                    break
        else:  # ogg/opus/wav — vorbis comments (lowercase) or id3
            g=lambda k:(f.get(k) or [None])[0] if f.get(k) else None
            o["artist"]=txt(g("artist")); o["album"]=txt(g("album")); o["title"]=txt(g("title"))
            n,t=parse_ntotal(g("tracknumber")); o["track"],o["track_total"]=n,t
            dn,dt=parse_ntotal(g("discnumber")); o["disc"],o["disc_total"]=dn,dt
            o["mbid"]=txt(g("musicbrainz_albumid"))
    except Exception:
        pass
    return o

def album_folder(path):
    """Album folder = immediate parent, unless it is a disc subfolder (CD 01/Disc 1)."""
    parent = os.path.basename(os.path.dirname(path))
    if DISC_SUB.match(parent):
        return os.path.basename(os.path.dirname(os.path.dirname(path)))
    return parent

def scan_file(path):
    t = read_tags(path)
    t["path"] = path
    t["folder"] = album_folder(path)
    t["ext"] = os.path.splitext(path)[1].lower()
    return t

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--jsonl", default="/tmp/disc_misfile_audit.jsonl")
    ap.add_argument("--checkpoint", default="/tmp/disc_misfile_state.json")
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args()

    # collect audio files (skip quarantine/data/state/staging/sorted/dot-dirs)
    files = []
    for dirpath, dirnames, filenames in os.walk(args.root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if os.path.splitext(fn)[1].lower() in AUDIO_EXT:
                files.append(os.path.join(dirpath, fn))
    files.sort()
    if args.limit: files = files[:args.limit]
    total = len(files)
    print(f"[scan] {total} audio files under {args.root}", flush=True)

    # resume: skip already-processed
    done = set()
    if os.path.exists(args.checkpoint):
        try:
            done = set(json.load(open(args.checkpoint)).get("done", []))
        except Exception:
            done = set()
    todo = [p for p in files if p not in done]
    print(f"[scan] {len(done)} done, {len(todo)} to go", flush=True)

    flags = []  # per-folder aggregation
    folder_data = {}  # folder -> list of tag dicts (for aggregation)

    def work(p):
        try:
            return scan_file(p)
        except Exception as e:
            return {"path":p,"folder":os.path.basename(os.path.dirname(p)),
                    "error":str(e),"artist":None,"album":None,"title":None,
                    "track":None,"track_total":None,"disc":None,"disc_total":None,"mbid":None}

    t0=time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for i, r in enumerate(ex.map(work, todo), 1):
            folder_data.setdefault(r["folder"], []).append(r)
            if i % 2000 == 0:
                print(f"[scan] {i}/{len(todo)} ({time.time()-t0:.0f}s)", flush=True)
            if i % 500 == 0:
                json.dump({"done": list(done | set(todo[:i]))}, open(args.checkpoint+".tmp","w"))
                os.replace(args.checkpoint+".tmp", args.checkpoint)

    # aggregate per folder (legit multi-disc via CD/Disc subfolders is skipped below)
    by_folder = folder_data
    disc_sub_folders = set()
    for dirpath, dirnames, _ in os.walk(args.root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for d in dirnames:
            if DISC_SUB.match(d):
                disc_sub_folders.add(os.path.basename(dirpath))  # album folder that has a CD/Disc subfolder

    out = open(args.jsonl, "w")
    n_flags = 0
    for folder, rows in by_folder.items():
        if folder in disc_sub_folders:
            continue  # legitimate multi-disc (CD 01/Disc 01 subfolders)
        discs = [r["disc"] for r in rows if r["disc"] is not None]
        from collections import Counter
        disc_counts = Counter(discs)
        totals = [r["track_total"] for r in rows if r["track_total"]]
        # single-disc majority?
        majority_disc, majority_n = disc_counts.most_common(1)[0] if disc_counts else (None, 0)
        single_disc_majority = (majority_n / len(rows)) >= 0.8 if rows else False
        # bare-disc strays: disc present but no total (bare "1"/"2"), or different-format token,
        # with a track total differing from the folder's majority
        folder_totals = set(totals)
        strays = []
        missing_disc = []
        for r in rows:
            if r["disc"] is None:
                missing_disc.append(r)  # missing disc token (tag gap candidate)
            else:
                # bare disc (no total) and/or total differs from folder majority
                if r["disc_total"] is None or (folder_totals and r["track_total"] and r["track_total"] not in folder_totals):
                    strays.append(r)
        flags_here = []
        if single_disc_majority and strays:
            flags_here.append("disc_stray_misfile")
        if single_disc_majority and missing_disc and not strays:
            flags_here.append("disc_missing_taggap")  # missing disc token = tag gap (not mis-filing)
        if strays or missing_disc:
            n_flags += 1
            rec = {"folder":folder, "flags":flags_here, "files":len(rows),
                   "strays":[{"path":r["path"],"album":r["album"],"disc":r["disc"],
                              "track":r["track"],"total":r["track_total"],"mbid":r["mbid"]}
                             for r in strays],
                   "missing_disc":[{"path":r["path"],"album":r["album"],"disc":r["disc"],
                                    "track":r["track"],"total":r["track_total"],"mbid":r["mbid"]}
                                   for r in missing_disc]}
            out.write(json.dumps(rec)+"\n"); out.flush()
            n_flags += 0
    out.close()
    print(f"[scan] flagged folders: {n_flags}; report: {args.jsonl}", flush=True)
    print(f"[scan] done in {time.time()-t0:.0f}s", flush=True)

if __name__ == "__main__":
    main()
