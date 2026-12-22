#!/usr/bin/env python3
"""
audit_acoustid_match.py — Identify untagged albums via MusicBrainz (meta-tronome),
with AcoustID fingerprinting as a fallback for misleading folder names.

For each untagged album folder:
  1. Parse artist+album from the folder path
  2. MusicBrainz release search by artist+album (via meta-tronome) -> releases
     with title, artist, date, track count
  3. Match: exact album title + single year + track count == file count = high confidence
  4. If no folder-name match: fpcalc one track -> AcoustID -> MB recording -> releases
     (same match rules)
Everything else is queued for manual review (no tag writes).

Read-only by default. Pass --apply to write tags (.bak_retag backups + verify +
rollback, appended to the standard retag manifest).

Usage:
  python audit_acoustid_match.py                          # dry-run, print proposals
  python audit_acoustid_match.py --apply                  # write high-confidence tags
  python audit_acoustid_match.py --limit 50               # process at most N folders
"""
import argparse, asyncio, json, os, re, shutil, subprocess, sys, time, urllib.parse, urllib.request
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

AUD = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wv", ".aiff", ".aif", ".wma"}

ENV = "/home/fkurevija/ultimate-music-manager/.env"
ACOUSTID_KEY = None
MT_KEY = None
MT_URLS = []
for line in open(ENV):
    line = line.strip()
    if line.startswith("ACOUSTID_API_KEY"):
        ACOUSTID_KEY = line.split("=", 1)[1].strip().strip('"').strip("'")
    elif line.startswith("META_TRONOME_API_KEY"):
        MT_KEY = line.split("=", 1)[1].strip().strip('"').strip("'")
    elif line.startswith("META_TRONOME_URLS"):
        MT_URLS = [u.strip() for u in line.split("=", 1)[1].split(",") if u.strip()]
if not MT_URLS:
    MT_URLS = ["http://127.0.0.1:8090"]
MT_MB_BASE = None

MB_UA = "ultimate-music-manager/1.0 (contact: fkurevija@gmail.com)"

# optional Shazam
SHAZAM_OK = False
try:
    import shazamio  # noqa: F401
    SHAZAM_OK = True
except Exception:
    SHAZAM_OK = False


def mt_get(path, service="musicbrainz"):
    global MT_MB_BASE
    if MT_MB_BASE is None:
        for u in MT_URLS:
            try:
                req = urllib.request.Request(u.rstrip("/") + "/proxy/musicbrainz/artist?query=test&fmt=json",
                                             headers={"X-API-Key": MT_KEY, "User-Agent": MB_UA})
                urllib.request.urlopen(req, timeout=5).read()
                MT_MB_BASE = u.rstrip("/")
                break
            except Exception:
                continue
        if MT_MB_BASE is None:
            MT_MB_BASE = MT_URLS[0]
    for u in MT_URLS:
        try:
            req = urllib.request.Request(f"{u.rstrip('/')}/proxy/{service}/{path}",
                                         headers={"X-API-Key": MT_KEY, "User-Agent": MB_UA})
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        except urllib.error.HTTPError as e:
            return {"__http__": e.code, "__body__": e.read().decode()[:200]}
        except Exception as e:
            return {"__err__": str(e)}
    return {"__err__": "no reachable proxy"}


def norm(s):
    s = (s or "").lower().replace("’", "'").replace("`", "'")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def ntracks(rel_data):
    if not rel_data or "media" not in rel_data:
        return None
    total = 0
    for m in rel_data["media"]:
        tc = m.get("track-count")
        if tc:
            try:
                total += int(tc)
            except (ValueError, TypeError):
                pass
    return total or None


def release_year(rel_data):
    y = rel_data.get("date") or ""
    m = re.match(r"^(\d{4})", y)
    return m.group(1) if m else ""


def is_tagged(folder):
    for p in [os.path.join(dp, fn) for dp, dns, fns in os.walk(folder)
              for fn in fns if os.path.splitext(fn)[1].lower() in AUD][:5]:
        try:
            from mutagen import File as MFile
            m = MFile(p)
            if m and (m.get("album") or m.get("artist")):
                return True
        except Exception:
            pass
    return False


def mb_search_release(artist, album):
    q = urllib.parse.quote(f'artist:"{artist}" AND release:"{album}"')
    return mt_get(f"release?query={q}&fmt=json&inc=recordings&limit=20")


def mb_recording(rid):
    return mt_get(f"recording/{rid}?inc=releases&fmt=json")


def pick_high_confidence(releases, folder_album, nfiles):
    """Return (release, date) if releases collapse to one (year, track-count) group
    matching nfiles. Multiple pressings with same year+track count = same album.
    Releases without a known date are excluded (can't confirm high confidence)."""
    cand = [x for x in releases if norm(x.get("title", "")) == norm(folder_album)]
    cand = [x for x in cand if release_year(x)]
    cand = [x for x in cand if ntracks(x) == nfiles]
    if not cand:
        return None, None
    groups = defaultdict(list)
    for x in cand:
        groups[(release_year(x), ntracks(x))].append(x)
    if len(groups) == 1:
        (year, nt), rels = next(iter(groups.items()))
        return rels[0], year
    return None, None


def apply_tags(files, album, artist, date):
    n = 0; ok = True
    from mutagen.easyid3 import EasyID3
    for p in files:
        bkp = p + ".bak_retag"
        shutil.copy2(p, bkp)
        try:
            try:
                tags = EasyID3(p)
            except Exception:
                tags = EasyID3(); tags.save(p)
            tags["album"] = album; tags["artist"] = artist
            if date: tags["date"] = str(date)
            tags.save()
            t2 = EasyID3(p)
            def s(v):
                if isinstance(v, (list, tuple)): v = v[0] if v else ""
                return str(v) if v is not None else ""
            chk = (s(t2.get("album")) == album and s(t2.get("artist")) == artist
                   and (not date or s(t2.get("date")) == str(date)))
            if not chk:
                raise ValueError("verify mismatch")
            n += 1
        except Exception:
            try: shutil.move(bkp, p)
            except Exception: pass
            ok = False
    return ok, n


def acoustid_lookup(fp, duration):
    if not ACOUSTID_KEY:
        return {"__err__": "no ACOUSTID_API_KEY"}
    data = urllib.parse.urlencode(
        {"client": ACOUSTID_KEY, "fingerprint": fp, "duration": str(int(duration))}
    ).encode()
    req = urllib.request.Request(
        "https://api.acoustid.org/v2/lookup", data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=30).read())
    except urllib.error.HTTPError as e:
        return {"__http__": e.code, "__body__": e.read().decode()[:200]}
    except Exception as e:
        return {"__err__": str(e)}


# ---- shazam (path 3) --------------------------------------------------------
async def _shazam_batch(items):
    """items: list of (folder, track_path). Returns dict folder -> (artist, title)."""
    import asyncio
    from shazamio import Shazam
    shazam = Shazam()
    results = {}
    sem = asyncio.Semaphore(5)

    async def one(folder, track):
        async with sem:
            try:
                out = await shazam.recognize(track)
            except Exception:
                return
        track_match = out.get("track") or {}
        if not track_match:
            return
        artist_block = track_match.get("artist")
        if isinstance(artist_block, dict):
            artist = artist_block.get("name")
        else:
            artist = track_match.get("subtitle")
        title = track_match.get("title")
        if artist and title:
            results[folder] = (artist, title)

    await asyncio.gather(*(one(f, t) for f, t in items))
    return results


def shazam_recognize(items):
    if not SHAZAM_OK:
        return {}
    try:
        return asyncio.run(_shazam_batch(items))
    except Exception as e:
        print(f"    [shazam batch error: {e}]")
        return {}


def main():
    ap = argparse.ArgumentParser(description="Identify untagged albums via MusicBrainz + AcoustID.")
    ap.add_argument("--apply", action="store_true", help="write high-confidence tags")
    ap.add_argument("--limit", type=int, default=0, help="max folders to process")
    args = ap.parse_args()

    ug = "/tmp/genuinely_untagged.json"
    untagged = []
    if os.path.exists(ug):
        g = json.load(open(ug))
        for artist, folders in g.items():
            for f in folders:
                untagged.append(os.path.join(config.MUSIC_ROOT, f))
    if args.limit:
        untagged = untagged[:args.limit]

    print(f"Untagged album folders to process: {len(untagged)}")
    if not untagged:
        return

    applied = []; queued = []; errors = []
    shazam_items = []  # (folder, track, artist, album, nfiles) deferred to shazam batch
    for i, folder in enumerate(untagged, 1):
        if not os.path.isdir(folder):
            continue
        files = [os.path.join(dp, fn) for dp, dns, fns in os.walk(folder)
                 for fn in fns if os.path.splitext(fn)[1].lower() in AUD]
        if not files:
            continue
        nfiles = len(files)
        if is_tagged(folder):
            print("already tagged, skipping")
            continue
        folder_artist = os.path.basename(os.path.dirname(folder))
        folder_album = os.path.basename(folder)
        print(f"[{i}/{len(untagged)}] {folder_artist} / {folder_album}", end=" ")

        matched = False
        # Path 1: folder-name MB release search
        mres = mb_search_release(folder_artist, folder_album)
        if "__http__" not in mres and "__err__" not in mres:
            releases = mres.get("releases", [])
            rel, date = pick_high_confidence(releases, folder_album, nfiles)
            if rel:
                alb_title = rel.get("title", folder_album)
                ac = rel.get("artist-credit", [])
                artist_mb = ac[0].get("name", "") if ac and isinstance(ac[0], dict) else folder_artist
                if args.apply:
                    ok, n = apply_tags(files, alb_title, artist_mb, date)
                    if ok and n == nfiles:
                        applied.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                        "album": alb_title, "artist": artist_mb, "date": date,
                                        "n": n})
                        print(f"APPLIED -> {alb_title!r} / {date} ({n}f)")
                    else:
                        print("apply failed")
                        queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                       "reason": f"apply failed ({n}/{nfiles})"})
                else:
                    queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                   "proposed": {"album": alb_title, "artist": artist_mb,
                                                "date": date}, "reason": "high (dry-run)"})
                    print(f"QUEUE   -> {alb_title!r} / {date} (dry-run)")
                matched = True
        time.sleep(0.6)

        # Path 2: AcoustID fingerprint fallback
        if not matched:
            track = files[0]
            try:
                out = subprocess.run(["fpcalc", "-json", track], capture_output=True,
                                     text=True, timeout=30)
                fd = json.loads(out.stdout)
                fp = fd["fingerprint"]; dur = int(fd["duration"])
            except Exception as e:
                print(f"fpcalc failed: {e}")
                errors.append({"folder": folder, "reason": f"fpcalc failed: {e}"})
                continue

            ares = acoustid_lookup(fp, dur)
            if "__err__" in ares or "__http__" in ares:
                print(f"acoustid error: {ares}")
                errors.append({"folder": folder, "reason": f"acoustid: {ares}"})
                continue
            results = ares.get("results", [])
            for r in results[:3]:
                rid = r["id"]
                mrec = mb_recording(rid)
                if "__http__" in mrec or "__err__" in mrec:
                    continue
                rels = mrec.get("releases", [])
                rel, date = pick_high_confidence(rels, folder_album, nfiles)
                if rel:
                    alb_title = rel.get("title", folder_album)
                    ac = mrec.get("artist-credit", [])
                    artist_mb = ac[0].get("name", "") if ac and isinstance(ac[0], dict) else folder_artist
                    if args.apply:
                        ok, n = apply_tags(files, alb_title, artist_mb, date)
                        if ok and n == nfiles:
                            applied.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                            "album": alb_title, "artist": artist_mb,
                                            "date": date, "recording_id": rid, "n": n})
                            print(f"APPLIED (acoustid) -> {alb_title!r} / {date} ({n}f)")
                        else:
                            print("apply failed")
                            queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                           "reason": f"apply failed ({n}/{nfiles})"})
                    else:
                        queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                       "proposed": {"album": alb_title, "artist": artist_mb,
                                                    "date": date, "recording_id": rid},
                                       "reason": "high (dry-run)"})
                        print(f"QUEUE   (acoustid) -> {alb_title!r} / {date} (dry-run)")
                    matched = True
                    break
                time.sleep(0.6)
        if not matched:
            if SHAZAM_OK:
                shazam_items.append((folder, files[0], folder_artist, folder_album, nfiles))
            else:
                print("no high-confidence release")
                queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                               "reason": "no high-confidence MB release"})

    # Path 3: Shazam batch for everything still unmatched
    if shazam_items and SHAZAM_OK:
        print(f"\n--- Shazam batch: {len(shazam_items)} folders ---")
        results = shazam_recognize([(f, t) for f, t, _, _, _ in shazam_items])
        for folder, track, fa, alb, nf in shazam_items:
            if folder in results:
                artist, title = results[folder]
                mres = mb_search_release(artist, title)
                if "__http__" not in mres and "__err__" not in mres:
                    releases = mres.get("releases", [])
                    rel, date = pick_high_confidence(releases, alb, nf)
                    if rel:
                        alb_title = rel.get("title", alb)
                        ac = rel.get("artist-credit", [])
                        artist_mb = ac[0].get("name", "") if ac and isinstance(ac[0], dict) else artist
                        if args.apply:
                            sfiles = [os.path.join(dp, fn) for dp, dns, fns in os.walk(folder)
                                      for fn in fns if os.path.splitext(fn)[1].lower() in AUD]
                            ok, n = apply_tags(sfiles, alb_title, artist_mb, date)
                            if ok and n == nf:
                                applied.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                                "album": alb_title, "artist": artist_mb,
                                                "date": date, "n": n})
                                print(f"APPLIED (shazam) -> {alb_title!r} / {date} ({nf}f)")
                            else:
                                print("apply failed")
                                queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                               "reason": f"apply failed ({n}/{nf})"})
                        else:
                            queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                                           "proposed": {"album": alb_title, "artist": artist_mb,
                                                        "date": date},
                                           "reason": "high (dry-run)"})
                            print(f"QUEUE   (shazam) -> {alb_title!r} / {date} (dry-run)")
                        continue
                print(f"  {folder}: Shazam -> {artist} - {title} but no high-confidence MB release")
                queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                               "reason": "shazam match, no high-confidence MB release"})
            else:
                print(f"  {folder}: Shazam no match")
                queued.append({"folder": os.path.relpath(folder, config.MUSIC_ROOT),
                               "reason": "no shazam match"})

    print(f"\n=== DONE: applied={len(applied)} queued={len(queued)} errors={len(errors)} ===")
    out = {"applied": applied, "queued_for_review": queued, "errors": errors}
    out_path = config.DATA_DIR / "acoustid_match.json"
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        json.dump(out, open(out_path, "w"), indent=1, ensure_ascii=False)
        print(f"Report: {out_path}")
    except Exception as e:
        print(f"(could not write report: {e})")
    if args.apply and applied:
        man_path = f"{config.STATE_DIR}/manifest_retag_run.json"
        try:
            man = json.load(open(man_path)) if os.path.exists(man_path) else []
        except Exception:
            man = []
        man += [{"path": str(Path(config.MUSIC_ROOT) / a["folder"]), "album": a["album"],
                 "artist": a["artist"], "date": a["date"],
                 "discogs_id": a.get("recording_id")} for a in applied]
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        json.dump(man, open(man_path, "w"), indent=1, ensure_ascii=False)
        print(f"Manifest updated: {man_path} ({len(man)} total entries)")


if __name__ == "__main__":
    main()
