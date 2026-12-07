#!/usr/bin/env python3
"""Process remaining 199 albums: classify, delete non-studio, add studio to Lidarr."""
import json
import time
import os
import shutil
import urllib.request
import urllib.parse
import ssl
from urllib.error import HTTPError

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

import config
import meta_tronome

UA = {'User-Agent': config.MUSICBRAINZ_USER_AGENT}
MB_BASE = meta_tronome.proxy_url("https://musicbrainz.org/ws/2/release/")
KEY = "62db651bc4b141e5ab3cd1440920c98f"
LID = "http://localhost:8686/api/v1"
MUSIC_ROOT = "/mnt/Storage/Music"

QUALITY_PROFILE_ID = 1
METADATA_PROFILE_ID = 1
ROOT_FOLDER_PATH = "/media/Music"

def mb_get(url, retries=5):
    headers = {**UA, **(meta_tronome.proxy_auth_header() if meta_tronome.is_proxy_request(url) else {})}
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
                return json.loads(r.read().decode()), None
        except Exception as e:
            err = str(e)
            if attempt < retries - 1:
                wait = 20 * (attempt + 1)
                print(f"  MB retry {attempt+1}/5 in {wait}s: {err[:60]}")
                time.sleep(wait)
            else:
                return None, err

def lid_get(path):
    req = urllib.request.Request(f"{LID}{path}?apikey={KEY}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def lid_post(path, data):
    req = urllib.request.Request(
        f"{LID}{path}?apikey={KEY}",
        data=json.dumps(data).encode(),
        headers={'Content-Type': 'application/json'}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode()
            return json.loads(body) if body else None, r.status
    except HTTPError as e:
        body = e.read().decode()
        try:
            return json.loads(body) if body else None, e.code
        except json.JSONDecodeError:
            return body, e.code

def lid_put(path, data):
    req = urllib.request.Request(
        f"{LID}{path}?apikey={KEY}",
        data=json.dumps(data).encode(),
        headers={'Content-Type': 'application/json'},
        method='PUT'
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status
    except HTTPError as e:
        return e.code

def find_album_folder(artist, album):
    for dp, dn, fn in os.walk(MUSIC_ROOT):
        if any(part.startswith('.') for part in dp.split(os.sep)):
            continue
        if artist.lower() in dp.lower() and album.lower() in dp.lower():
            audio_files = [f for f in fn if f.lower().endswith(('.mp3', '.flac', '.m4a', '.ogg'))]
            if audio_files:
                return dp
    return None

def get_artist_mbid(name):
    url = meta_tronome.proxy_url("https://musicbrainz.org/ws/2/artist/")
    params = urllib.parse.urlencode({'query': f'artist:"{name}"', 'fmt': 'json', 'limit': 1})
    req = urllib.request.Request(f"{url}?{params}", headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
            data = json.loads(r.read().decode())
        artists = data.get('artists', [])
        if artists:
            return artists[0]['id']
    except Exception:
        pass
    return None

def find_release_mbid(artist, album):
    """Search MusicBrainz for a release by artist + album name.

    Tries progressively broader queries: exact artist+album, sanitized
    (parentheticals/special chars stripped), then artist-only and album-only
    (filtered by title similarity). Falls back to the best fuzzy match.
    """
    import re as _re

    url = meta_tronome.proxy_url("https://musicbrainz.org/ws/2/release/")

    def _search(query, limit=5):
        params = urllib.parse.urlencode({'query': query, 'fmt': 'json', 'limit': limit})
        headers = {**UA, **(meta_tronome.proxy_auth_header() if meta_tronome.is_proxy_request(url) else {})}
        req = urllib.request.Request(f"{url}?{params}", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
                data = json.loads(r.read().decode())
            return data.get('releases', [])
        except Exception:
            return []

    # 1. Exact artist + album (high confidence)
    results = _search(f'artist:"{artist}" AND release:"{album}"')
    if results:
        return results[0]['id'], 'high'

    # 2. Sanitized: strip parentheticals (years, editions) and special chars (high confidence)
    sanitized = _re.sub(r'\s*\([^)]*\)\s*', ' ', album).strip()
    sanitized = _re.sub(r'[:/\\?]', '', sanitized).strip()
    if sanitized and sanitized != album:
        results = _search(f'artist:"{artist}" AND release:"{sanitized}"')
        if results:
            return results[0]['id'], 'high'

    # 3. Artist-only, filter by album title similarity (low confidence)
    if artist:
        releases = _search(f'artist:"{artist}"', limit=25)
        best = _best_match(releases, album, artist)
        if best:
            return best['id'], 'low'

    # 4. Album-only, filter by artist/title similarity (low confidence)
    if album:
        releases = _search(f'release:"{album}"', limit=25)
        best = _best_match(releases, album, artist)
        if best:
            return best['id'], 'low'

    return None, None


def _best_match(releases, target_album, target_artist):
    """Return the release whose title/artist best matches the target."""
    import re as _re
    import difflib

    def norm(s):
        s = s.lower()
        s = _re.sub(r'\s*\([^)]*\)\s*', ' ', s)
        s = _re.sub(r'[^a-z0-9 ]', '', s)
        return ' '.join(s.split())

    target_a = norm(target_album)
    target_ar = norm(target_artist)
    best, best_score = None, 0.0
    for rel in releases:
        rtitle = norm(rel.get('title', ''))
        rartist = norm((rel.get('artist-credit') or [{}])[0].get('name', ''))
        # Title similarity is the primary signal
        score = difflib.SequenceMatcher(None, target_a, rtitle).ratio()
        # Artist credit adds a small bonus
        if target_ar and rartist:
            score += 0.1 * difflib.SequenceMatcher(None, target_ar, rartist).ratio()
        if score > best_score:
            best, best_score = rel, score
    # Require a minimum similarity to avoid weak matches
    if best and best_score >= 0.6:
        return best
    return None

def main():
    # Load all remaining albums
    errors = json.load(open('/tmp/musicbrainz_still_errors_v3.json'))
    no_match = json.load(open('/tmp/musicbrainz_no_match.json'))
    all_remaining = errors + no_match
    print(f"Total remaining albums to process: {len(all_remaining)}")

    # Get existing Lidarr state
    artists = lid_get("/artist")
    artists = artists.get('records', artists) if isinstance(artists, dict) else artists
    by_foreign = {a.get('foreignArtistId'): a for a in artists if a.get('foreignArtistId')}
    print(f"Existing Lidarr artists: {len(artists)}")

    albums = lid_get("/album")
    albums = albums.get('records', albums) if isinstance(albums, dict) else albums
    by_fid = {a.get('foreignAlbumId'): a for a in albums if a.get('foreignAlbumId')}
    print(f"Existing Lidarr albums: {len(by_fid)}")

    studio_to_add = []
    non_studio_to_delete = []
    still_errors = []
    no_artist_mbid = []
    review_to_keep = []
    retry_401 = []

    def classify_one(entry):
        """Search + look up + classify one entry. Returns (kind, payload)."""
        artist = entry['artist']
        album = entry['album']
        mbid = entry.get('mbid') or entry.get('mbid_release') or ''
        confidence = 'high'
        if not mbid:
            print(f"  (no MBID, searching...)", end=' ', flush=True)
            mbid, confidence = find_release_mbid(artist, album)
            if not mbid:
                return 'still_error', {**entry, 'error': 'no release found by name'}
        data, err = mb_get(f"{MB_BASE}{mbid}?inc=release-groups&fmt=json")
        if err:
            if '401' in str(err):
                return 'retry401', entry
            return 'still_error', entry
        primary = data.get('release-group', {}).get('primary-type')
        if confidence == 'low':
            return 'review', {**entry, 'rg_primary': primary, 'mbid': mbid, 'match_confidence': confidence}
        if primary not in ('Album', 'EP', 'Single'):
            return 'delete', {**entry, 'rg_primary': primary, 'mbid': mbid}
        return 'studio', {**entry, 'rg_primary': primary, 'mbid': mbid}

    def run_pass(entries, label, requeue_401=True):
        for i, entry in enumerate(entries, 1):
            print(f"\n[{label}] {entry['artist']} - {entry['album']}", end=' ... ', flush=True)
            kind, data = classify_one(entry)
            if kind == 'studio':
                studio_to_add.append(data); print(f"{data['rg_primary']} (ADD)")
            elif kind == 'delete':
                non_studio_to_delete.append(data); print(f"{data['rg_primary']} (DELETE)")
            elif kind == 'review':
                review_to_keep.append(data); print(f"{data['rg_primary']} (REVIEW - low confidence, kept)")
            elif kind == 'retry401':
                if requeue_401:
                    retry_401.append(data); print("MB 401 - queued for retry")
                else:
                    still_errors.append(data); print("MB 401 - still failing, recorded as error")
            else:
                still_errors.append(data); print("ERROR")
            time.sleep(6)

    run_pass(all_remaining, f"1/{len(all_remaining)}")

    if retry_401:
        print(f"\n=== Retry pass: {len(retry_401)} items that hit 401 ===")
        run_pass(retry_401, f"retry/{len(retry_401)}", requeue_401=False)

    print(f"\n=== Classification Results ===")
    print(f"Studio/EPs to add: {len(studio_to_add)}")
    print(f"Non-studio to delete: {len(non_studio_to_delete)}")
    print(f"Review to keep (low confidence): {len(review_to_keep)}")
    print(f"Still errors: {len(still_errors)}")

    # Delete non-studio from disk
    deleted = []
    not_on_disk = []
    delete_errors = []

    for entry in non_studio_to_delete:
        artist = entry['artist']
        album = entry['album']
        folder = find_album_folder(artist, album)
        if folder:
            try:
                shutil.rmtree(folder)
                print(f"  Deleted: {artist} - {album}")
                deleted.append(entry)
            except Exception as e:
                print(f"  ERROR deleting {artist} - {album}: {e}")
                delete_errors.append({**entry, 'error': str(e)})
        else:
            print(f"  Not on disk: {artist} - {album}")
            not_on_disk.append(entry)

    # Add studio/EPs to Lidarr
    added = []
    skipped = []
    lidarr_errors = []

    for entry in studio_to_add:
        mbid = entry['mbid']
        artist_name = entry['artist']
        album_title = entry['album']

        # Check if already in Lidarr
        if mbid in by_fid:
            print(f"  Already in Lidarr: {artist_name} - {album_title}")
            skipped.append(entry)
            continue

        # Get or create artist
        artist_mbid = get_artist_mbid(artist_name)
        if not artist_mbid:
            print(f"  NO ARTIST MBID: {artist_name} - {album_title}")
            no_artist_mbid.append(entry)
            continue

        if artist_mbid in by_foreign:
            artist = by_foreign[artist_mbid]
        else:
            artist_data = {
                "artistName": artist_name,
                "foreignArtistId": artist_mbid,
                "qualityProfileId": QUALITY_PROFILE_ID,
                "metadataProfileId": METADATA_PROFILE_ID,
                "rootFolderPath": ROOT_FOLDER_PATH,
                "monitored": True,
                "artistType": 1,
            }
            result, status = lid_post("/artist", artist_data)
            if status in (200, 201):
                artist = result
                by_foreign[artist_mbid] = artist
            elif status == 400:
                artists = lid_get("/artist")
                artists = artists.get('records', artists) if isinstance(artists, dict) else artists
                by_foreign = {a.get('foreignArtistId'): a for a in artists if a.get('foreignArtistId')}
                if artist_mbid in by_foreign:
                    artist = by_foreign[artist_mbid]
                else:
                    lidarr_errors.append({**entry, 'error': f'Artist create {status}'})
                    continue
            else:
                lidarr_errors.append({**entry, 'error': f'Artist create {status}'})
                continue

        # Add album
        artist_resource = by_foreign[artist_mbid]
        album_data = {
            "artist": artist_resource,
            "foreignAlbumId": mbid,
            "title": album_title,
            "monitored": True,
            "qualityProfileId": QUALITY_PROFILE_ID,
            "metadataProfileId": METADATA_PROFILE_ID,
            "rootFolderPath": ROOT_FOLDER_PATH,
            "addOptions": {"searchForAlbum": False}
        }
        result, status = lid_post("/album", album_data)
        if status in (200, 201):
            print(f"  Added to Lidarr: {artist_name} - {album_title}")
            added.append(entry)
        elif status == 409:
            print(f"  Already in Lidarr: {artist_name} - {album_title}")
            skipped.append(entry)
        else:
            print(f"  ERROR adding {artist_name} - {album_title}: HTTP {status}")
            lidarr_errors.append({**entry, 'error': f'HTTP {status}'})

        time.sleep(1)

    # Save results
    json.dump(deleted, open('/tmp/deleted_non_studio_final.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(still_errors, open('/tmp/still_errors_final.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(added, open('/tmp/lidarr_added_final.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(lidarr_errors, open('/tmp/lidarr_errors_final.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(no_artist_mbid, open('/tmp/no_artist_mbid_final.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(review_to_keep, open('/tmp/review_to_keep.json', 'w'), indent=2, ensure_ascii=False)

    print(f"\n=== Final Results ===")
    print(f"Non-studio deleted from disk: {len(deleted)}")
    print(f"Not on disk: {len(not_on_disk)}")
    print(f"Delete errors: {len(delete_errors)}")
    print(f"Studio/EPs added to Lidarr: {len(added)}")
    print(f"Skipped (already existed): {len(skipped)}")
    print(f"Lidarr errors: {len(lidarr_errors)}")
    print(f"No artist MBID: {len(no_artist_mbid)}")
    print(f"Still MusicBrainz errors: {len(still_errors)}")
    print(f"Review to keep (low confidence): {len(review_to_keep)}")

if __name__ == '__main__':
    main()