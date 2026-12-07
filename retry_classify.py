#!/usr/bin/env python3
"""Retry release-group classification for 74 erroring MusicBrainz matches."""
import json
import time
import urllib.request
import ssl

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

import config
import meta_tronome

UA = {'User-Agent': config.MUSICBRAINZ_USER_AGENT}
MB_BASE = meta_tronome.proxy_url("https://musicbrainz.org/ws/2/release/")

def mb_get(url, retries=5):
    for attempt in range(retries):
        try:
            headers = {**UA, **(meta_tronome.proxy_auth_header() if meta_tronome.is_proxy_request(url) else {})}
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
                return json.loads(r.read().decode()), None
        except Exception as e:
            err = str(e)
            if attempt < retries - 1:
                wait = 15 * (attempt + 1)
                print(f"  retry {attempt+1}/{retries} in {wait}s: {err[:60]}")
                time.sleep(wait)
            else:
                return None, err

def main():
    errors = json.load(open('/tmp/classify_errors.json'))
    studio = []
    non_studio = []
    still_errors = []

    print(f"Retrying {len(errors)} release-group lookups...")

    for i, e in enumerate(errors, 1):
        mbid = e['mbid']
        artist = e['artist']
        album = e['album']
        print(f"[{i:2d}/{len(errors)}] {artist} - {album}", end=' ... ', flush=True)

        data, err = mb_get(f"{MB_BASE}{mbid}?inc=release-groups&fmt=json")
        if err:
            print(f"ERR: {err[:50]}")
            still_errors.append({**e, 'err': err})
            continue

        rg = data.get('release-group', {})
        primary = rg.get('primary-type')

        if primary in ('Album', 'EP'):
            studio.append({**e, 'rg_primary': primary})
            print(f"{primary}")
        else:
            non_studio.append({**e, 'rg_primary': primary, 'rg_secondary': rg.get('secondary-types', [])})
            print(f"{primary} (SKIP)")

        time.sleep(6)  # Be kind to MusicBrainz

    # Merge with existing classified results
    existing_studio = json.load(open('/tmp/studio_matches_to_add.json'))
    existing_non_studio = json.load(open('/tmp/non_studio_matches.json'))

    all_studio = existing_studio + studio
    all_non_studio = existing_non_studio + non_studio

    json.dump(all_studio, open('/tmp/studio_matches_to_add.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(all_non_studio, open('/tmp/non_studio_matches.json', 'w'), indent=2, ensure_ascii=False)
    json.dump(still_errors, open('/tmp/still_classify_errors.json', 'w'), indent=2, ensure_ascii=False)

    print(f"\n=== Results ===")
    print(f"New studio/EPs: {len(studio)}")
    print(f"New non-studio: {len(non_studio)}")
    print(f"Still errors: {len(still_errors)}")
    print(f"Total studio/EPs: {len(all_studio)}")
    print(f"Total non-studio: {len(all_non_studio)}")

if __name__ == '__main__':
    main()