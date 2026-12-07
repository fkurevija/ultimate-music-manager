#!/usr/bin/env python3
"""Look up artist MBIDs on MusicBrainz for remaining studio albums."""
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

studio = json.load(open('/tmp/studio_matches_to_add.json'))
existing = json.load(open('/tmp/artist_mbids.json'))

# Collect unique artists needing MBIDs
needed = {}
for s in studio:
    name = s['artist']
    if name not in existing or not existing[name]:
        needed[name] = None

print(f"{len(needed)} unique artists need MBIDs")

def mb_search_artist(name):
    url = meta_tronome.proxy_url("https://musicbrainz.org/ws/2/artist/")
    params = urllib.parse.urlencode({'query': f'artist:"{name}"', 'fmt': 'json', 'limit': 1})
    headers = {**UA, **(meta_tronome.proxy_auth_header() if meta_tronome.is_proxy_request(url) else {})}
    req = urllib.request.Request(f"{url}?{params}", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
            data = json.loads(r.read().decode())
        artists = data.get('artists', [])
        if artists:
            return artists[0]['id']
    except Exception as e:
        print(f"  ERROR for {name}: {e}")
    return None

results = {}
for i, name in enumerate(needed, 1):
    print(f"[{i:2d}/{len(needed)}] {name}", end=' ... ', flush=True)
    mbid = mb_search_artist(name)
    results[name] = mbid
    if mbid:
        print(f"{mbid}")
    else:
        print("NOT FOUND")
    time.sleep(6)

# Merge with existing
existing.update(results)
json.dump(existing, open('/tmp/artist_mbids.json', 'w'), indent=2, ensure_ascii=False)

missing = [k for k, v in results.items() if not v]
if missing:
    print(f"\nStill missing MBIDs for: {missing}")
print(f"\nTotal artist MBIDs: {len(existing)}")