#!/usr/bin/env python3
"""Sonic Phoenix — MBID-conflict scan (READ-ONLY).

Finds albums whose embedded MUSICBRAINZ_ALBUMID resolves to one release but whose
files carry more than one distinct ALBUM tag (the signature of a past one-MBID-
per-artist tag repair). Reports counts + a JSONL of conflicting MBIDs/albums.

Read-only: makes no tag/file changes. A resolution *plan* (JSONL, resumable) is
a separate explicit step after review — see skills music-library-audit
references/mbid-conflict-scan.md.

Usage:
  python audit_mbid_conflicts.py                # full scan (background on large libs)
  python audit_mbid_conflicts.py --limit 500
  python audit_mbid_conflicts.py --jsonl out.jsonl --checkpoint state.json
"""
import argparse, json, os, time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from mutagen import File as MFile
from mutagen.id3 import ID3

ROOT = "/mnt/Storage/Music"
AUDIO_EXT = {".mp3",".flac",".m4a",".aac",".ogg",".opus",".wv",".aiff",".aif",".wma"}
SKIP_DIRS = {".git",".state","quarantine","backups","backup","staging","sorted","sorted-music","tools","scripts",".hermes",".venv"}

def txt(v):
    if v is None: return None
    if isinstance(v,(list,tuple)):
        v = v[0] if v else None
        if v is None: return None
    s = str(v).strip()
    return s or None

def _id3_text(frame):
    t = getattr(frame, "text", frame)
    if isinstance(t,(list,tuple)): t = t[0] if t else None
    return txt(t)

def read_tags(path):
    ext = os.path.splitext(path)[1].lower()
    o = {"album":None,"title":None,"mbid":None}
    try: f = MFile(path)
    except Exception: return o
    if f is None: return o
    try:
        if ext == ".mp3":
            try: id3 = ID3(path)
            except Exception: id3 = f.tags or ID3()
            def g(fid):
                v = id3.getall(fid); return _id3_text(v[0]) if v else None
            o["album"]=txt(g("TALB")); o["title"]=txt(g("TIT2"))
            for fid in ("TXXX:MusicBrainz Release Id","TXXX:MUSICBRAINZ_RELEASE_ID"):
                v=id3.getall(fid)
                if v: o["mbid"]=_id3_text(v[0]); break
        elif ext == ".flac":
            g=lambda k:(f.get(k) or [None])[0] if f.get(k) else None
            o["album"]=txt(g("album")); o["title"]=txt(g("title")); o["mbid"]=txt(g("musicbrainz_albumid"))
        elif ext in (".m4a",".aac",".mp4"):
            g=lambda k:(f.get(k) or [None])[0] if f.get(k) else None
            o["album"]=txt(g("©alb")); o["title"]=txt(g("©nam"))
            for k in f.keys():
                if "MusicBrainz Album Id" in k:
                    v=f[k]; o["mbid"]=txt(v[0] if isinstance(v,(list,tuple)) else v)
                    if isinstance(o["mbid"],bytes): o["mbid"]=o["mbid"].decode("utf-8","ignore")
                    break
        else:
            g=lambda k:(f.get(k) or [None])[0] if f.get(k) else None
            o["album"]=txt(g("album")); o["title"]=txt(g("title")); o["mbid"]=txt(g("musicbrainz_albumid"))
    except Exception:
        pass
    return o

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--jsonl", default="/tmp/mbid_conflict_audit.jsonl")
    ap.add_argument("--checkpoint", default="/tmp/mbid_conflict_state.json")
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args()

    files=[]
    for dirpath, dirnames, filenames in os.walk(args.root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if os.path.splitext(fn)[1].lower() in AUDIO_EXT:
                files.append(os.path.join(dirpath, fn))
    files.sort()
    if args.limit: files = files[:args.limit]
    print(f"[scan] {len(files)} audio files under {args.root}", flush=True)

    done=set()
    if os.path.exists(args.checkpoint):
        try: done=set(json.load(open(args.checkpoint)).get("done",[]))
        except Exception: done=set()
    todo=[p for p in files if p not in done]
    print(f"[scan] {len(done)} done, {len(todo)} to go", flush=True)

    def work(p):
        try:
            t=read_tags(p); t["path"]=p; return t
        except Exception as e:
            return {"path":p,"album":None,"title":None,"mbid":None,"error":str(e)}

    t0=time.time(); rows=[]
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for i,r in enumerate(ex.map(work, todo),1):
            rows.append(r)
            if i % 2000 == 0:
                print(f"[scan] {i}/{len(todo)} ({time.time()-t0:.0f}s)", flush=True)
            if i % 1000 == 0:
                json.dump({"done": list(done | set(todo[:i]))}, open(args.checkpoint+".tmp","w"))
                os.replace(args.checkpoint+".tmp", args.checkpoint)

    with_mb = [r for r in rows if r.get("mbid")]
    by_mbid = defaultdict(list)
    for r in with_mb: by_mbid[r["mbid"]].append(r)

    conflicts = []
    for mbid, rs in by_mbid.items():
        albums = set(r["album"] for r in rs if r.get("album"))
        if len(albums) > 1:
            conflicts.append({"mbid":mbid, "albums":sorted(albums),
                             "files":len(rs),
                             "sample":[{"path":r["path"],"album":r["album"],"title":r["title"]} for r in rs[:5]]})
    conflicts.sort(key=lambda c:-c["files"])

    out=open(args.jsonl,"w")
    for c in conflicts: out.write(json.dumps(c)+"\n")
    out.close()
    print(f"[scan] files with MBID: {len(with_mb)}/{len(rows)}", flush=True)
    print(f"[scan] distinct MBIDs: {len(by_mbid)}", flush=True)
    print(f"[scan] conflicting MBIDs (>1 album tag): {len(conflicts)}", flush=True)
    print(f"[scan] report: {args.jsonl}", flush=True)
    print(f"[scan] done in {time.time()-t0:.0f}s", flush=True)

if __name__ == "__main__":
    main()
