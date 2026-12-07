#!/usr/bin/env python3
"""Retry MusicBrainz artist lookups for 11 missing artists."""
import json
import time
import urllib.request
import urllib.parse
import ssl

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

import config
import meta_tronome

UA = {'User-Agent': config.MUSICBRAINZ_USER_AGENT}

artists = [
    'Path of Obliteration',
    'Various Artists',
    'Klaus Adamaschek & Shiregreen',
    'My Dying Bride',
    'Municipal Waste',
    'Blood Red Throne',
    'Stratovarius',
    'CKY',
    'Linkin Park',
    'Jars of Clay',
    'Incubus',
]

def mb_search_artist(name):
    url = meta_tronome.proxy_url("https://musicbrainz.org/ws/2/artist/")
    params = urllib.parse.urlencode({'query': f'artist:"{name}"', 'fmt': 'json', 'limit': 1})
    full_url = f"{url}?{params}"
    headers = {**UA, **(meta_tronome.proxy_auth_header() if meta_tronome.is_proxy_request(full_url) else {})}
    req = urllib.request.Request(full_url, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
                data = json.loads(r.read().decode())
            artists_found = data.get('artists', [])
            if artists_found:
                return artists_found[0]['id']
            return None
        except Exception as e:
            if attempt < 2:
                wait = 20 * (attempt + 1)
                print(f"  retry {attempt+1}/3 in {wait}s: {e}")
                time.sleep(wait)
            else:
                print(f"  FAILED after 3 attempts: {e}")
                return None

existing = json.load(open('/tmp/artist_mbids.json'))

for i, name in enumerate(artists, 1):
    print(f"[{i:2d}/{len(artists)}] {name}", end=' ... ', flush=True)
    mbid = mb_search_artist(name)
    if mbid:
        existing[name] = mbid
        print(f"{mbid}")
    else:
        print("NOT FOUND")
    time.sleep(20)

json.dump(existing, open('/tmp/artist_mbids.json', 'w'), indent=2, ensure_ascii=False)
print(f"\nTotal artist MBIDs: {len(existing)}")