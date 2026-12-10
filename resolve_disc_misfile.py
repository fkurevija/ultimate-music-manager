#!/usr/bin/env python3
"""Resolve disc-misfiles by the folder artist's album discography.

For each misfiled track (a track sitting in an album folder that doesn't match
its tags), look up the folder artist's album discography and re-file the track
to the studio album whose tracklist actually contains it. Lookups are split
between MusicBrainz (via meta-tronome proxy) and Discogs (via a personal access
token passed as ``?token=`` -- Discogs rejects the ``Authorization`` header for
personal tokens). Only RE-FILE where the target is a clean studio album AND the
track is verifiably in its tracklist (title match, ideally track-number match).
Everything ambiguous (live/compilation/acoustic/edit/box/promo folders, no
clean tracklist match, false-positive substring matches) is HOLD for a human.

Reads + writes are isolated: ``--dry-run`` (default) prints the plan and writes
no files. ``--apply`` moves/renumbers with a per-file backup, a manifest, a
size verify, and an automatic rollback on any mismatch.

Usage:
  python resolve_disc_misfile.py --input misfiles.jsonl            # dry-run plan
  python resolve_disc_misfile.py --input misfiles.jsonl --apply    # backup+apply+verify
  python resolve_disc_misfile.py --input misfiles.jsonl --apply --rollback

Input JSONL fields (one per line): {"path":..., "artist":..., "title":...,
"track":...}. ``artist``/``title``/``track`` fall back to the folder path and
filename when absent.

This does NOT touch tags beyond moving/renumbering the file; a separate retag
step (metaflac/eyeD3) is recommended after a re-file so the embedded album
matches the new folder.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = "/mnt/Storage/Music"
ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
AUDIO_EXT = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wv", ".aiff", ".aif", ".wma"}
DELAY = 1.0  # seconds between provider calls (be polite; meta-tronome also rate-limits)

# --- junk / non-studio filters -------------------------------------------------
JUNK_TITLE_HINTS = [
    "greatest hits", "best of", "collection", "compilation", "remix", "live",
    "essential", "platinum", "deluxe", "complete", "anthology", "single",
    "soundtrack", "ost", "instrumental", "session", "demo", "radio", "promo",
    "bootleg", "rarities", "bonus", "instrumentals", "edit", "mix",
    "remastered", "version",
]


def norm(s):
    if not s:
        return ""
    s = s.lower().replace("’", "'").replace("`", "'")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def strip_parentheticals(t):
    return re.sub(r"[\(\[]\s*[^\)\]]*[\)\]]\s*", "", t or "").strip()


def is_junk_title(t):
    t = (t or "").lower()
    return any(k in t for k in JUNK_TITLE_HINTS)


def _load_env():
    mb_key = dk_token = None
    try:
        with open(ENV_PATH) as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("META_TRONOME_API_KEY"):
                    mb_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                elif line.startswith("DISCOGS_TOKEN"):
                    dk_token = line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return mb_key, dk_token


MB_KEY, DISCOGS_TOKEN = _load_env()
PROXY = "http://127.0.0.1:8090/proxy/musicbrainz"
MB_HDR = {"X-API-Key": MB_KEY or "", "Accept": "application/json"}
DUA = "ultimate-music-manager/1.0 (contact: fkurevija@gmail.com)"


def mb_get(url, timeout=30):
    try:
        req = urllib.request.Request(url, headers=MB_HDR)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"__http__": e.code}
    except Exception as e:  # noqa: BLE001
        return {"__err__": str(e)}


def d_get(url, timeout=30):
    # Discogs personal tokens go as ?token= (the Authorization header 401s).
    url = url + ("&" if "?" in url else "?") + f"token={DISCOGS_TOKEN}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": DUA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"__http__": e.code}
    except Exception as e:  # noqa: BLE001
        return {"__err__": str(e)}


def _tracklist_matches(tracks, cands, tnum):
    """tracks: list of (title, position). Return (hit, numok, exact) or (None, False, False).

    ``exact`` is True only on a full normalized title match (not a substring),
    so partial titles like 'Still' vs 'Are We Still Friends?' are not treated
    as confirmed matches.
    """
    for ct in cands:
        for ttitle, pos in tracks:
            if norm(ttitle) == ct:
                numok = bool(tnum) and any(str(pos) == str(tnum) for _, pos in tracks)
                return (ttitle, pos), numok, True
            if ct and ct in norm(ttitle):
                numok = bool(tnum) and any(str(pos) == str(tnum) for _, pos in tracks)
                return (ttitle, pos), numok, False
    return None, False, False


def _tracks_of_release(det):
    out = []
    for m in det.get("media") or []:
        for t in m.get("tracks") or []:
            out.append((t.get("title", ""), str(t.get("position") or "")))
    return out


def _clean_release(rel):
    """True only for a clean studio album (non-comp/live/single/EP, non-junk title)."""
    rg = rel.get("release-group") or {}
    ptype = (rg.get("primary-type") or "").lower()
    if ptype not in ("album",):
        return False
    if is_junk_title(rel.get("title")):
        return False
    return True


def discogs_find(artist, title, tnum):
    """Return (album, mbid, hit, numok, 'discogs') or (None,...)."""
    q = f'artist="{artist}"' if artist else ""
    d = d_get(
        "https://api.discogs.com/database/search?"
        + urllib.parse.quote(q)
        + "&type=release&per_page=50"
    )
    if "__http__" in d or "__err__" in d:
        return None, False
    tn = norm(title)
    base = norm(strip_parentheticals(title))
    cands = [tn, base] if base and base != tn else [tn]
    for r in d.get("results") or []:
        if is_junk_title(r.get("title")):
            continue
        det = d_get(f"https://api.discogs.com/releases/{r.get('id')}")
        if "__http__" in det or "__err__" in det:
            continue
        tr = [(f.get("title", ""), str(f.get("position") or ""))
              for f in (det.get("tracklist") or [])
              if f.get("category") not in ("extra", "unknown")]
        if not tr:
            continue
        hit, numok, exact = _tracklist_matches(tr, cands, tnum)
        if hit:
            return (r.get("title"), r.get("id"), hit[0], numok, exact, "discogs"), True
    return None, False


def mb_find(artist, title, tnum):
    """Lean MB fallback: top 10 studio albums, tracklists only for those."""
    q = f"artist:{norm(artist)} AND primarytype:album"
    d = mb_get(
        f"{PROXY}/release/?query={urllib.parse.quote(q)}&fmt=json&limit=25&inc=release-group"
    )
    if "__http__" in d or "__err__" in d:
        return None, False
    albs = [r for r in (d.get("releases") or []) if _clean_release(r)][:10]
    tn = norm(title)
    base = norm(strip_parentheticals(title))
    cands = [tn, base] if base and base != tn else [tn]
    best = None
    for r in albs:
        det = mb_get(f"{PROXY}/release/{r['id']}?inc=tracks&fmt=json")
        if "__http__" in det or "__err__" in det:
            continue
        tr = _tracks_of_release(det)
        if not tr:
            continue
        hit, numok, exact = _tracklist_matches(tr, cands, tnum)
        if hit:
            cand = (r.get("title"), r.get("id"), hit[0], numok, exact, "musicbrainz")
            if numok:
                return cand, True
            if best is None:
                best = cand
    return (best, True) if best else (None, False)


def resolve_one(artist, title, tnum):
    """Return (action, album, mbid, hit, numok, exact, source, note).

    Discogs is the primary lookup; MusicBrainz is the fallback, consulted only
    when Discogs yields no confirmed match (faster, and keeps MB rate-limit
    budget for the cases Discogs can't resolve). RE-FILE only when the chosen
    service confirms via a track-number match OR an exact (non-substring) title
    match. Substring-only matches (e.g. 'Still' vs 'Are We Still Friends?') and
    any ambiguous folder (live/compilation/edit/box/promo) are HOLD.
    """
    # 1) Discogs first.
    dres, _ = discogs_find(artist, title, tnum)
    if dres and (dres[3] or dres[4]):
        return ("RE-FILE", dres[0], dres[1], dres[2], dres[3], dres[4], dres[5],
                "exact title match" if dres[4] else "")
    # 2) Discogs didn't confirm -> fall back to MB.
    mres, _ = mb_find(artist, title, tnum)
    if mres and (mres[3] or mres[4]):
        return ("RE-FILE", mres[0], mres[1], mres[2], mres[3], mres[4], mres[5],
                "exact title match" if mres[4] else "")
    # 3) Neither confirmed -> HOLD, with the reason.
    if dres:
        return "HOLD", None, None, None, False, False, None, f"discogs substring-only ({dres[2]!r})"
    if mres:
        return "HOLD", None, None, None, False, False, None, f"mb substring-only ({mres[2]!r})"
    return "HOLD", None, None, None, False, False, None, "no clean tracklist match"


def read_input(path):
    items = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            p = o.get("path")
            if not p:
                continue
            artist = o.get("artist")
            title = o.get("title")
            tnum = o.get("track")
            if not artist:
                segs = p.split("/Music/")[-1].split("/") if "/Music/" in p else p.split("/")
                artist = segs[0] if len(segs) > 1 else None
            if not title:
                title = re.sub(r"^\s*\d+[\s.\-]*", "", os.path.basename(p)).rsplit(".", 1)[0]
            if not tnum:
                m = re.match(r"^\s*(\d+)", os.path.basename(p))
                tnum = m.group(1) if m else None
            items.append({"path": p, "artist": artist, "title": title, "track": tnum})
    return items


def album_folder_for(target_album, artist):
    """Destination folder under ROOT/<artist>/<album>."""
    safe_artist = (artist or "Unknown").replace("/", "_")
    safe_album = (target_album or "Unknown").replace("/", "_")
    return os.path.join(ROOT, safe_artist, safe_album)


def apply_one(item, plan, backup_root, rollback=False):
    """Move/renumber one file per the plan. Returns (ok, msg)."""
    src = item["path"]
    dst_dir = plan.get("dst_dir") or album_folder_for(plan.get("album"), item.get("artist"))
    dst_name = plan.get("dst_name") or os.path.basename(src)
    dst = os.path.join(dst_dir, dst_name)
    if rollback:
        bkp = plan.get("backup") or os.path.join(backup_root, os.path.basename(src))
        try:
            if os.path.exists(dst):
                os.remove(dst)
            if os.path.exists(bkp):
                shutil.move(bkp, src)
            return True, "rolled back"
        except Exception as e:  # noqa: BLE001
            return False, f"rollback error: {e}"
    os.makedirs(dst_dir, exist_ok=True)
    bkp = plan.get("backup") or os.path.join(backup_root, os.path.basename(src))
    os.makedirs(os.path.dirname(bkp), exist_ok=True)
    shutil.copy2(src, bkp)
    if os.path.exists(dst) and os.path.abspath(dst) != os.path.abspath(src):
        return False, f"dst exists (refusing overwrite): {dst}"
    shutil.move(src, dst)
    if not (os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(bkp)):
        # rollback
        if os.path.exists(dst):
            os.remove(dst)
        if os.path.exists(bkp):
            shutil.move(bkp, src)
        return False, "size mismatch after move (rolled back)"
    return True, dst


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, help="JSONL of misfiled files")
    ap.add_argument("--apply", action="store_true", help="apply moves (default dry-run)")
    ap.add_argument("--rollback", action="store_true", help="undo a prior apply (needs manifest)")
    ap.add_argument("--manifest", default=None, help="apply manifest path (default: alongside input)")
    ap.add_argument("--backup-dir", default=None, help="backup root (default: /mnt/Storage/Backups)")
    ap.add_argument("--out", default=None, help="write plan JSON here")
    args = ap.parse_args()

    items = read_input(args.input)
    print(f"[resolve] {len(items)} items from {args.input}", flush=True)
    plan = []
    for i, it in enumerate(items, 1):
        action, album, mbid, hit, numok, exact, source, note = resolve_one(
            it.get("artist"), it.get("title"), it.get("track")
        )
        rec = {
            "path": it["path"], "artist": it.get("artist"), "title": it.get("title"),
            "track": it.get("track"), "action": action, "album": album, "mbid": mbid,
            "hit": hit, "numok": numok, "exact": exact, "source": source, "note": note,
        }
        if action == "RE-FILE":
            rec["dst_dir"] = album_folder_for(album, it.get("artist"))
            _t = int(it.get("track") or 1)
            _base = f"{_t:02d} - {it.get('title') or ''}".strip(" -") or os.path.basename(it["path"])
            rec["dst_name"] = _base
        plan.append(rec)
        tag = f"[{i}/{len(items)}]"
        if action == "RE-FILE":
            print(f"{tag} RE-FILE {os.path.basename(it['path'])[:40]} -> {album} "
                  f"({str(mbid)[:8]}) hit={hit!r} numok={numok} [{source}] {note}", flush=True)
        else:
            print(f"{tag} HOLD {os.path.basename(it['path'])[:40]} ({note})", flush=True)
        time.sleep(DELAY)

    rf = [p for p in plan if p["action"] == "RE-FILE"]
    hd = [p for p in plan if p["action"] == "HOLD"]
    print(f"\n[resolve] RE-FILE: {len(rf)}  HOLD: {len(hd)}", flush=True)

    if args.out:
        json.dump(plan, open(args.out, "w"), indent=1)
        print(f"[resolve] plan: {args.out}", flush=True)

    if args.rollback:
        # undo a prior apply: for each manifest entry, move the backup back to path
        man_path = args.manifest
        if not man_path or not os.path.exists(man_path):
            print(f"[resolve] --rollback needs --manifest <path> (got: {man_path})", flush=True)
            return 2
        entries = json.load(open(man_path))
        rb_ok = rb_fail = 0
        for e in entries:
            dst = e.get("dst")
            bkp = e.get("backup")
            src = e.get("path")
            try:
                if dst and os.path.exists(dst):
                    os.remove(dst)
                if bkp and os.path.exists(bkp):
                    os.makedirs(os.path.dirname(src), exist_ok=True)
                    shutil.move(bkp, src)
                rb_ok += 1
                print(f"  RB    {src} <- {bkp}", flush=True)
            except Exception as ex:  # noqa: BLE001
                rb_fail += 1
                print(f"  RBFAIL {src}: {ex}", flush=True)
        print(f"\n[resolve] rollback: restored {rb_ok}  failed {rb_fail}", flush=True)
        return 0 if rb_fail == 0 else 1

    if not args.apply:
        print("[resolve] dry-run (no files changed). Use --apply to move with backup+verify.",
              flush=True)
        return 0

    # apply
    backup_root = args.backup_dir or "/mnt/Storage/Backups"
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    apply_root = os.path.join(backup_root, f"resolve_disc_misfile_{ts}")
    os.makedirs(apply_root, exist_ok=True)
    manifest = []
    ok_n = fail_n = 0
    for p in rf:
        ok, msg = apply_one(p, p, apply_root)
        manifest.append({"path": p["path"], "dst": p["dst_dir"] + "/" + p["dst_name"],
                         "album": p["album"],
                         "backup": os.path.join(apply_root, os.path.basename(p["path"])),
                         "ok": ok})
        if ok:
            ok_n += 1
            print(f"  OK   {p['path']} -> {p['dst_dir']}/{p['dst_name']}", flush=True)
        else:
            fail_n += 1
            print(f"  FAIL {p['path']}: {msg}", flush=True)
    man_path = args.manifest or os.path.join(apply_root, "manifest.json")
    json.dump(manifest, open(man_path, "w"), indent=1)
    print(f"\n[resolve] applied: {ok_n}  failed: {fail_n}  manifest: {man_path}", flush=True)
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())