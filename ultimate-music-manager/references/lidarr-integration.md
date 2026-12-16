# Lidarr Integration Reference

## Required `.env` credentials

Set `LIDARR_API_URL` and `LIDARR_API_KEY` in `.env` for `enrich_in_place.py` to tag files.

## Lidarr is the metadata authority for `enrich_in_place.py`

`enrich_in_place.py` fetches album data from Lidarr's API and writes it directly to file tags. If Lidarr's metadata is wrong for a release, the pipeline reproduces that error. Correct metadata in Lidarr first (via the Lidarr API or UI), then re-run `enrich_in_place.py --apply` to push corrected tags to files.

## Manual album addition when SkyHook returns 503

POST to `/api/v1/album` with a full `artist` resource object (not just `artistId`):
- `artist.id` — Lidarr artist ID (integer)
- `artist.artistName` — artist name as Lidarr knows it
- `artist.foreignArtistId` — MusicBrainz artist ID (must be non-empty)
- `artist.qualityProfileId` — quality profile ID (must be non-empty)
- `artist.metadataProfileId` — metadata profile ID
- `artist.rootFolderPath` — music root path
- `artist.monitored` — boolean
- `artist.artistType` — e.g. `Group` or `Person`
- `albumType` — `Album`, `EP`, or `Single`
- `foreignAlbumId` — MusicBrainz release ID
- `title` — album title
- `monitored` — boolean
- `addOptions` — `{"searchForMissingAlbums": false, "monitor": "unknown", "albumsToMonitor": [], "monitored": false}`
- `metadataProfileId`, `qualityProfileId`, `rootFolderPath` — same values as on the artist
- `images: []` (required — NOT NULL constraint on `Albums.Images`)

### Status code handling

- `201` — album created successfully
- `400` "Artist must not be empty" — the `artist` object is missing or incomplete; include all required fields above
- `400` "already been added" — the artist's `foreignArtistId` (MBID) already exists in Lidarr. Refetch `/api/v1/artist` and match by `foreignArtistId`, not by name — names may differ slightly between scan data and Lidarr.
- `409` — the album's `foreignAlbumId` (MBID) already exists in Lidarr. Treat as "already exists" and skip — not an error.

### Artist matching

Match existing artists by `foreignArtistId` (MBID), not by `artistName`. Scan data and Lidarr may render names differently (e.g. "The 77's" vs "the 77s"). Always resolve via MBID.

### Unmonitor non-studio albums

PUT `/api/v1/album/{id}` with `monitored: false` on any monitored album that is a compilation, live recording, mix, soundtrack, etc. Leave studio albums, EPs, and singles as-is. PUT returns `202` on success (not `200`).

## Background execution

Run `--apply` in background for large libraries (20K+ files, 28K+ albums). Do not use shell-level backgrounding (`&`, `nohup`, `disown`) — use your terminal tool's `background=true` with `notify_on_complete=true` and monitor the log file.
