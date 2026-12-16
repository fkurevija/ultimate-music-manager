---
name: ultimate-music-manager
description: "Organises a messy local music library into a clean Artist/Album hierarchy using acoustic fingerprinting, deduplication, metadata enrichment, and optional Spotify sync. Use when: (1) User wants to sort or clean up a folder of audio files, (2) User has untagged or badly-tagged MP3/FLAC/M4A files, (3) User wants to identify unknown songs via Shazam fingerprinting, (4) User wants to deduplicate audio files by content hash, (5) User wants to enrich metadata with iTunes artwork and LrcLib lyrics, (6) User wants to sync their local library to Spotify playlists."
metadata:
  openclaw:
    requires:
      env:
        - MUSIC_ROOT
      optionalEnv:
        - SPOTIFY_CLIENT_ID
        - SPOTIFY_CLIENT_SECRET
        - SPOTIFY_REDIRECT_URI
        - SHAZAM_CONCURRENCY
        - ACOUSTID_API_KEY
        - ITUNES_COUNTRIES
        - SORTED_ROOT
        - DATA_DIR
        - FFMPEG_BIN
      bins:
        - python3.12
        - git
      optionalBins:
        - ffmpeg
    primaryEnv: MUSIC_ROOT
    source: https://github.com/fkurevija/ultimate-music-manager
---

# Ultimate Music Manager

A multi-phase pipeline that transforms a disorganised local music collection into a pristine, fully-tagged library sorted by `<Artist>/<Album>/<Artist> - <Title>.<ext>`. Works with any language — Hindi, English, Japanese, Spanish, or anything else your collection contains.

The pipeline never deletes audio files. Suspected duplicates are moved to a staging folder for manual review.

## Quick Reference

**Canonical path:** default in-place enrichment; legacy/superseded scripts live in `archive/` and `--legacy-sorted` is opt-in.

**In-place mode:** `python enrich_in_place.py --dry` previews Lidarr-driven retagging/art directly on original paths; `python enrich_in_place.py --apply` applies it. Lyrics are opt-in via `--lyrics`. No Sorted tree, copies, or publish-back.

**Review-driven apply:** dry runs report `changes`, `art_changes`, and `lyric_changes` in `.data/in_place_enrichment_report.json`. Copy/edit that report, then run `python enrich_in_place.py --from-report <reviewed.json> --apply` to touch only the selected paths/actions. Pass `--lyrics` during the dry run to include lyric plans.

**Roadmap:** the only future integration item is a thin Blissful job trigger; see [`ROADMAP.md`](../ROADMAP.md).

**Resume and progress:** `python pipeline_state.py show` inspects the saved stage ledger; `--reset` clears it. `status.sh` also prints the ledger. Stage state lives in `<STATE_DIR>/pipeline_state.json`.

**One-step setup:** from the repo root run `bash setup.sh`. It installs Python 3.12 via uv, creates `.venv`, installs dependencies, reads `.env` and creates the data directories. Activate with `source .venv/bin/activate` before running the pipeline.


| Situation | Action |
|-----------|--------|
| First-time setup | [Environment Setup](#environment-setup) |
| Sort a messy music folder | Run Phases 1-5 in order |
| Identify unknown songs | Run Phase 1 with AcoustID as primary (`force_fpcalc=True`) — Shazam is fallback |
| Find and remove duplicates | Run Phase 2 (SHA-256 catalog) |
| Fix bad/missing ID3 tags | Run Phase 4 (iTunes enrichment) |
| Sync library to Spotify | Run Phase 6 (requires Spotify app credentials) |
| Restore legacy language-layout libraries | Run `04K_flatten_language_dirs.py --dry` then without `--dry` |
| Check current configuration | `python config.py` |

## Security notes (sanitized fork)

- No runtime `git clone`: code is pinned to this fork.
- No environment dumping: `MUSIC_ROOT` is read explicitly, never all env vars.
- Hook docs are agent-neutral; no other-agent config files are modified.
- Destructive utility scripts still exist and are guarded by `hooks/safety-guard.sh`; confirm before running them.

## Environment Setup

### Prerequisites

- **Python 3.12** (required — `shazamio-core` only ships wheels for 3.10-3.12)
- **FFmpeg** (optional — only needed if your collection contains non-MP3 formats like FLAC, OGG, or WMA that Shazam needs to decode)

### Installation

```bash
# Use a pre-cloned copy of this repo (no runtime clone).
# Clone it once during setup, then cd into it:
git clone https://github.com/fkurevija/ultimate-music-manager ultimate-music-manager
cd ultimate-music-manager

# Create virtual environment with Python 3.12
python3.12 -m venv .venv

# Activate
source .venv/bin/activate          # macOS / Linux
# .venv\Scripts\activate           # Windows PowerShell
# .venv\Scripts\activate.bat       # Windows cmd

# Install dependencies
pip install -r requirements.txt
```

### Configuration

Create a `.env` file in the repo root (copy from `.env.example`):

```dotenv
# REQUIRED — absolute path to the root of your music collection
MUSIC_ROOT=/path/to/your/music

# OPTIONAL — override any of these defaults:
# SORTED_ROOT=/path/to/your/music/Sorted
# DATA_DIR=/path/to/your/music/.data
# SHAZAM_CONCURRENCY=10
# ACOUSTID_API_KEY=your-acoustid-key   # optional Shazam-failure fallback
# ITUNES_COUNTRIES=US,GB

# REQUIRED for enrich_in_place.py to actually tag files (without these it scans but tags 0)
LIDARR_API_URL=http://localhost:8686/api/v1
LIDARR_API_KEY=your-lidarr-api-key
```

Verify configuration:

```bash
python config.py
```

This prints all resolved paths and confirms `MUSIC_ROOT` exists. If `LIDARR_API_KEY` is unset, `enrich_in_place.py --dry` will scan but report 0 tagged files.

### Credential Security

The `.env` file contains API keys and secrets (Lidarr API key, AcoustID key, Spotify credentials). It must remain untracked by git — never `git add .env`. Add `.env` to `.gitignore` so it is never committed, then confirm with `git check-ignore -v .env` before any commit. On this host `.gitignore` did not list `.env`, even though `.env.example` says it is ignored. If a secret is accidentally committed, it cannot be removed from remote history on protected branches: rotate the credential at the provider's dashboard immediately, then update `.env` and any other config files that reference it.

Spotify credentials must be identical in two locations: `/home/fkurevija/ultimate-music-manager/.env` (`SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`) and `/home/fkurevija/.config/beets/config.yaml` (`client_id`, `client_secret` under `spotify:`). Update both when rotating Spotify credentials. **Protected branches retain committed secrets forever** — if a secret is accidentally committed to a GitHub protected branch, force-push is declined and the secret stays in public history. Rotate the credential at the provider's dashboard immediately, then update `.env` and any other config files that reference it. `.env` is untracked — never `git add .env`.

**Credential handling rules:**
- The user owns `.env` and the beets `config.yaml`. Do not overwrite, blank, or echo secret values; the user writes rotated secrets into those files. Check that a value is set with `grep -q '^SPOTIFY_CLIENT_SECRET=.' .env && echo set`, never by printing the line.
- Read API keys through `config.py`, which reads `.env`. Do not paste keys into ad-hoc scripts: they persist in `/tmp` and in shell history.
- Stage by file name (`git add config.py .env.example`). `git add -A` or `git add .` picks up `.env`.
- Never embed a token in a git remote URL. It persists in `.git/config`. Use a credential helper, or the `gh` login on a machine that has one.
- Treat any token pasted into chat as exposed; ask the user to revoke it after the push.

**Never commit `.env` — pitfall and recovery.** `.env` contains live API keys and secrets. Never `git add .env`, `git add -A`, or `git add .` when `.env` is present — stage files by name only. If `.env` is accidentally committed:
1. **Rotate the credential at the provider's dashboard immediately** — committed secrets on protected branches stay public forever; force-push to `main` is declined by GitHub branch protection.
2. Purge `.env` from local history: `git filter-branch --index-filter 'git rm --cached --ignore-unmatch .env' --prune-empty --tag-name-filter cat -- --all`
3. `git reflog expire --expire=now --all && git gc --prune=now --aggressive`
4. Push clean history to a temp branch (e.g. `clean-main-no-env`) and reset `main` via GitHub Settings → Branches (force-push is blocked on protected `main`).
5. Add `.env` to `.gitignore` and verify: `git check-ignore -v .env`

### Directory Layout After Setup

```
<MUSIC_ROOT>/
├── ultimate-music-manager/           # This repo
│   ├── config.py            # Central configuration (single source of truth)
│   ├── .env                 # Your local overrides (gitignored)
│   ├── 01A_extract_metadata.py
│   ├── 01D_shazam_all_files.py
│   ├── ...
│   └── config/
│       └── (legacy language hints are no longer used)
│           └── examples/    # Templates to copy and customise
├── Sorted/                  # Pipeline output (auto-created)
│   ├── English/
│   │   ├── Adele/
│   │   │   └── 25/
│   │   │       └── Adele - Hello.mp3
│   │   └── ...
│   ├── Hindi/
│   └── <Artist>/
├── .data/                   # Machine-generated JSON artifacts (auto-created)
│   ├── metadata_catalog.json
│   ├── shazam_final_results.json
│   ├── catalog.json
│   ├── final_catalog.json
│   └── ...
└── <your unsorted audio files>
```

## The Pipeline

### Happy Path (Minimum Viable Run)

For a quick, effective sort of your library, run these scripts in order:

```bash
python 01A_extract_metadata.py     # Extract ID3/FLAC tags
python 01D_shazam_all_files.py     # Acoustic fingerprint every file via Shazam
python 02A_catalog_music.py        # SHA-256 hash catalog + duplicate detection
python 02D_organize_music.py         # Sort into Artist/Album hierarchy
python 03A_consolidate_by_artist.py --dry-run   # Preview artist folder merges
python 03A_consolidate_by_artist.py              # Execute merges
# 03D is disabled: language-based organisation was removed
python 04I_polish_and_enrich_v6.py # Enrich tags via iTunes + embed artwork
python 05I_finalize_catalog.py     # Lock the master catalog
```

Each script is resumable — if interrupted, re-run it and it picks up where it left off.

### Phase 1: Extraction and Identification

| Script | Status | Purpose |
|--------|--------|---------|
| `01A_extract_metadata.py` | CANONICAL | Reads existing ID3/FLAC/MP4 tags via Mutagen. Splits files into `tagged_files` and `untagged_files` in `metadata_catalog.json`. |
| `01B_shazam_identify.py` | UTILITY | Shazam-identify only the untagged files from 01A. |
| `01C_shazam_by_hash.py` | UTILITY | Propagate a single Shazam match to all byte-identical copies (via hash groups from Phase 2). |
| `01D_shazam_all_files.py` | CANONICAL | Force every audio file through Shazam regardless of existing tags. Use this when tags are unreliable. 20-way concurrent by default. |
| `01E_test_matching.py` | UTILITY | Spot-check a handful of files against Shazam to verify the pipeline is working. |

**When to use 01B vs 01D:** If your collection has clean tags on most files, use 01A then 01B (faster — only fingerprints untagged files). If tags are unreliable (generic names like "Track 01", meaningless album fields, garbled metadata), use 01D to fingerprint everything and cross-validate against the acoustic results.

**Shazam rate limiting:** If you see HTTP 429 errors, lower `SHAZAM_CONCURRENCY` in your `.env` (try 5-10). Set `ACOUSTID_API_KEY` to enable a MusicBrainz/AcoustID fallback for files Shazam misses (requires `fpcalc`).

**Pitfall — AcoustID is primary, Shazam is fallback:** `01D_shazam_all_files.py` hardcodes Shazam as primary. To use AcoustID as primary (this user's preference), bypass `01D` entirely: call `acoustid.fingerprint_file(path, force_fpcalc=True)` to generate the fingerprint via the `fpcalc` subprocess, then `acoustid.lookup(api_key, fingerprint, duration, meta=["recordings", "releases", "artists"])`. This returns MusicBrainz IDs for artist, recording, and release — needed to add missing releases to Lidarr. Shazam remains available as a fallback for files AcoustID misses.

**Pitfall — chromaprint C++ crashes on certain files:** `chromaprint.Fingerprinter()` (the default backend in `fingerprint_file()`) raises `Assertion 'length % m_num_channels == 0'` on some audio files and kills the process — it cannot be caught by Python `try/except`. Always use `force_fpcalc=True` to route fingerprint generation through the `fpcalc` subprocess instead, which returns an error code rather than crashing.

**Pitfall — Invalid AcoustID key fails silently:** An invalid key returns "No match" for every file including well-known tracks. Validate the key before any large scan by testing one known file directly (e.g. ABBA – "Mamma Mia"). Get a new key at https://acoustid.org/api-key.

**Pitfall — MusicBrainz rate limits and SSL blocks:** MusicBrainz allows approximately 1 request per second. After ~280 requests in a short window it begins returning SSL EOF errors or HTTP 503/429. **Do not retry at the same rate — do not auto-retry at all.** On 503/429, stop immediately: continued hammering risks an IP ban. Wait overnight for MusicBrainz to reset, then retry manually. Retry transient SSL EOF and 503 responses with backoff (3, 6, 9 s) only after the block has cleared, and keep normal certificate verification: MusicBrainz is a public HTTPS API and does not need it disabled. Run MusicBrainz lookups in background with `background=true` and `notify_on_complete=true`. If MusicBrainz blocks persistently, fall back to AcoustID fingerprinting on individual unmatched files instead. All outbound HTTP calls go through `pipeline_utils.rate_limited_urlopen`, which enforces per-host minimum inter-request intervals and trips a circuit breaker on 503/429 — every worker thread pauses together instead of piling onto a throttled service. See `references/api-rate-limits.md` for host intervals and circuit breaker behavior.

### Phase 2: Cataloguing and Deduplication

| Script | Status | Purpose |
|--------|--------|---------|
| `02A_catalog_music.py` | CANONICAL | SHA-256 hash every audio file. Writes `catalog.json` with duplicate groups. |
| `02B_analyze_catalog.py` | UTILITY | Analyses the hash catalog and prints duplicate statistics. Read-only reporter. |
| `02C_organize_files.py` | UTILITY | Organises files using the hash catalog and final catalog. Alternative to 02D. |
| `02D_organize_music.py` | CANONICAL | The main sorter. Moves files into `<SORTED_ROOT>/<Artist>/<Album>/` and records original homes in `origin_map.json`. |

### Phase 3: Consolidation and Structural Cleanup

| Script | Status | Purpose |
|--------|--------|---------|
| `03A_consolidate_by_artist.py` | UTILITY | Merge fragmented artist folders (e.g. "Akon feat Eminem" into "Akon"). Supports `--dry-run`. |
| `03D_titanium_resort.py` | DEPRECATED | No-op. Language-based organisation was removed. |
| `03F_reorganize_binary.py` | UTILITY | Resolve near-duplicate files via binary comparison. |

### Phase 4: Metadata Enrichment

| Script | Status | Purpose |
|--------|--------|---------|
| `04J_resort_enriched.py` | Phase 4 | Re-sorts into final folders after 4I fills Album tags. |
| `04I_polish_and_enrich_v6.py` | CANONICAL | The single enrichment entry point. Cleans junk from tags (quality markers, description artifacts, miscellaneous noise), enriches via iTunes Search API (artist, title, album, release date, artwork), fetches synchronized lyrics from LrcLib, embeds cover art into ID3 tags. |

**iTunes rate limiting:** The script rotates queries across country codes (default: US, GB). Add more via `ITUNES_COUNTRIES=US,GB,AU,CA` in `.env`.

**Pitfall — `enrich_in_place.py` uses Lidarr as metadata authority:** It fetches album data from Lidarr's API and writes it directly to file tags. If Lidarr's metadata is wrong for a release, the pipeline reproduces that error. Correct metadata in Lidarr first (via the Lidarr API or UI), then re-run `enrich_in_place.py --apply` to push corrected tags to files. `--apply` also writes `discNumber`/`discCount` from Lidarr's track API as `DISCNUMBER`/`TOTALDISCS` (FLAC/OGG), `discnumber` (MP3), `disk` (MP4), `WM/PartOfSet`/`WM/SetID` (WMA) — without these, multi-disc albums are split per disc in Jellyfin.

### Phase 5: Finalization

| Script | Status | Purpose |
|--------|--------|---------|
| `05I_finalize_catalog.py` | CANONICAL | Merges ID3 tags and Shazam results into `final_catalog.json`. |

Supporting utilities: `05A` (JSON repair), `05B` (sanitize results), `05C` (confidence audit), `05D` (residue purge), `05E`/`05H` (empty-folder vacuum).

**Pitfall — `01D_shazam_all_files.py` writes JSON only, it does not tag files:** Phase 1D produces `shazam_final_results.json` (or `shazam_hash_results.json`) — a catalog of file-path → matched artist/title. It never writes ID3/FLAC tags. To actually retag files at their existing paths, run `enrich_in_place.py --apply` which uses Lidarr as the metadata authority.

### Cross-Reference Against Lidarr

Use this workflow to find artists and albums that exist on disk but are missing from Lidarr:

1. Run AcoustID identification (primary, `force_fpcalc=True`) to get MusicBrainz IDs for every file → results land in `<DATA_DIR>/shazam_final_results.json`.
2. Walk `MUSIC_ROOT` and group every directory containing audio files into `(artist, album)` album entries. **Merge disc subdirectories** (e.g. `12 Vinyl 01`, `12 Vinyl 02`, `CD 1`, `CD 2`) into a single album entry — Lidarr tracks one release per MBID, not per physical disc folder.
3. Fetch all Lidarr artists via `GET /api/v1/artist?apikey=<KEY>` and all albums via `GET /api/v1/album?apikey=<KEY>`. Build Lidarr `(artist, album)` pairs from the API responses.
4. `missing_albums = local_pairs - lidarr_pairs` — every entry here has a MusicBrainz release ID and can be added to Lidarr via `POST /api/v1/album` (see `references/lidarr-integration.md` for the payload shape).
5. Filter out non-studio releases (compilations, live recordings, mix series, soundtracks) per the user's standing preference — only studio albums and EPs enter Lidarr.
6. Add missing artists first (`POST /api/v1/artist`), then add their albums.
7. Once Lidarr metadata is corrected, re-run `enrich_in_place.py --apply` to push corrected tags to files.

This is a targeted per-artist operation — never a library-wide scan. The missing-albums add script can process 2,000+ albums; run it in background with `background=true` and `notify_on_complete=true` to avoid foreground timeouts.

### Library Repair: Lidarr Metadata Sync (Ordered Procedure)

When your local music library has missing, wrong, or incomplete metadata in Lidarr (and therefore in Jellyfin/Navidrome), run this end-to-end workflow. AcoustID is the primary sound-lookup source; Shazam is the fallback. Only studio albums, EPs, and singles enter Lidarr — compilations, live recordings, mixes, soundtracks, bootlegs, demos, and greatest-hits collections stay unmonitored.

**Step 1 — Identify every file by acoustic fingerprint.**
Use AcoustID as primary (`force_fpcalc=True`), not Shazam. `01D_shazam_all_files.py` hardcodes Shazam as primary; bypass it and call `acoustid.fingerprint_file(path, force_fpcalc=True)` then `acoustid.lookup(api_key, fingerprint, duration, meta=["recordings","releases","artists"])`. Results land in `<DATA_DIR>/shazam_final_results.json`. Files AcoustID misses fall back to Shazam.

**Step 2 — Cross-reference against Lidarr.**
Walk `MUSIC_ROOT` and group every directory containing audio files into `(artist, album)` album entries. **Merge disc subdirectories** (e.g. `12 Vinyl 01`, `12 Vinyl 02`, `CD 1`, `CD 2`) into a single album entry — Lidarr tracks one release per MBID, not per physical disc folder. Fetch all Lidarr artists (`GET /api/v1/artist`) and albums (`GET /api/v1/album`). A disc subfolder is never an album on its own: when classification flags a folder, resolve its parent album first. Acting on one disc folder removes part of a real album. Build local `(artist, album)` pairs and Lidarr `(artist, album)` pairs. `missing_albums = local_pairs - lidarr_pairs`. Every missing entry needs a MusicBrainz release ID (from AcoustID results in `<DATA_DIR>/shazam_final_results.json`) to add to Lidarr via `POST /api/v1/album`.

**Step 3 — Classify every release by MusicBrainz type, then keep studio albums/EPs only.**
Classify by MusicBrainz release-group type, never by title keywords. Use `primary-type` (Album, EP, Single) and `secondary-types` (Live, Compilation, Remix, DJ-mix, Demo, Soundtrack, and so on). Keep Album and EP with no secondary type. Keep a Single only when no Album or EP with that title exists for the artist. Mark every other type non-studio. The decision table is in `references/release-classification.md`. Keyword matches ('edition', 'anniversary', 'special', 'live', 'EP', 'single') are not a classifier: reissues of studio albums carry those words, so use keywords only to sort candidates for review. Write filtered results to `studio_albums.json` with `artist`, `album`, `mbid_release`, `mbid_artist`.

**Step 4 — Add missing artists, then missing albums.**
POST `/api/v1/artist` for each missing artist (requires `foreignArtistId`/`mbid_artist`). Then POST `/api/v1/album` for each filtered album with a full `artist` resource object (id, artistName, foreignArtistId, qualityProfileId, metadataProfileId, rootFolderPath, monitored, artistType) — not just `artistId`. Match existing artists by `foreignArtistId` (MBID), never by name; scan data and Lidarr may render names differently. Status codes: 201 = created, 400 "already been added" = refetch artist by MBID, 409 = album already exists, skip. A read timeout on POST `/api/v1/album` does not mean the add failed: the album may already exist, so re-POST and treat 409 as success. Add only releases already classified as studio Album or EP (Step 3). An add followed by cleanup leaves unmonitored entries in Lidarr to clean up later.

**Step 4b — Run the add script in background for large batches.**
Adding 2,000+ albums can exceed foreground session limits. Use `background=true` with `notify_on_complete=true`, and monitor the add log file. The script is resumable — skipped albums (already in Lidarr by foreignAlbumId) are not re-added.

**Step 5 — Unmonitor non-studio albums.**
PUT `/api/v1/album/{id}` with `monitored: false` on any monitored compilation, live recording, mix, or soundtrack. PUT returns 202, not 200 — treat both as success. Never unmonitor a studio album or an EP: EPs are wanted. Leave singles as they are unless no Album or EP with that title exists for the artist. Do not re-monitor an album that was unmonitored on purpose; see the `lidarr` skill for chronic re-grab offenders.

The repo ships `unmonitor_non_studio.py`, which automates unmonitor + folder removal against the active library manager — Lidarr or Trackseer, chosen by reachability and Trackseer's library-manager switch, overridable with `UMM_REQUEST_BACKEND` — then reconciles Lidarr's TrackFiles rows via `lidarr_sync.py --apply` (skip with `NO_LIDARR_SYNC=1`). Trackseer mode reads `TRACKSEERR_URL` (two-r — the container is `trackseerr`) and `FEED_TOKEN`; Lidarr mode reads `LIDARR_URL`/`LIDARR_API_KEY`. It deletes folders from disk: review the non-studio list before running.

**Step 5a — Move non-studio folders out of the library, then check Lidarr.**
Only folders on the reviewed non-studio list move, each to a staging folder, never deleted (see Safety Guarantees). Moving a folder out of the library does not remove its album from Lidarr. Match each moved folder to its Lidarr album by MBID (`foreignAlbumId`) first; use fuzzy name matching only when no MBID is available (strip parentheticals, brackets, special characters, leading "the ", case-insensitive). If a moved folder's album is found in Lidarr and monitored, and its MBID or track list matches, PUT `/api/v1/album/{id}` with `monitored: false` — PUT returns 202, treat as success.

**Step 6 — Push corrected Lidarr metadata to file tags.**
Re-run `enrich_in_place.py --apply` so Lidarr's now-correct metadata is written to file ID3/FLAC tags at their existing paths. (See `Pitfall — enrich_in_place.py uses Lidarr as metadata authority` in Phase 4.)

**Verify the tags on disk, not the run summary.** `tagged: N` only proves files were written. For one multi-disc album per format present, read each file's disc tag (for example `mutagen.File(path, easy=True).tags['discnumber']`, using a Python that has mutagen installed). Jellyfin reads tags at library rescan, so check its display only after rescanning that album.

**Multi-disc support:** Lidarr's track API returns `discNumber` and `discCount`. `--apply` writes these to tags: `DISCNUMBER`/`TOTALDISCS` (FLAC/OGG), `discnumber` (MP3), `disk` (MP4), `WM/PartOfSet`/`WM/SetID` (WMA). This keeps all discs of a multi-disc album in one album folder so Jellyfin groups them as a single album instead of splitting them per disc.

This is a targeted per-artist operation — never a library-wide scan.

#### Phase 6: Spotify Sync (Optional)

Requires a free Spotify Developer account.

| Script | Status | Purpose |
|--------|--------|---------|
| `06B_spotify_setup.py` | CANONICAL | OAuth handshake — run once to cache the token. |
| `06C_spotify_backup.py` | CANONICAL | Snapshot all existing playlists before making changes. |
| `06D_spotify_sync_engine.py` | CANONICAL | Creates a single "Local Library" playlist mirroring your local library. Resumable. |
| `06E_spotify_discovery_sync.py` | CANONICAL | Cross-references local artists with Spotify listening history and generates genre-based "Essentials" playlists. |

**Spotify setup:**

1. Create an app at https://developer.spotify.com/dashboard
2. Set Redirect URI to `http://localhost:8888/callback`
3. Add to `.env`:
   ```dotenv
   SPOTIFY_CLIENT_ID=your_client_id
   SPOTIFY_CLIENT_SECRET=your_client_secret
   ```
4. Run `python 06B_spotify_setup.py` — browser opens, approve scopes, token is cached.

## Language organization removed

The pipeline uses `langdetect` (NLP) to classify tracks by language automatically. No hardcoded language list — it creates whatever folders your collection needs.

### Language Hints (Optional)

For artists that NLP can't classify from Latin-script titles (e.g. Bollywood artists romanised as "Arijit Singh"), create hint files:

```
config/language_hints/
├── examples/           # Copy and customise these templates
│   ├── English.json
│   ├── Hindi.json
│   └── README.md       # Full schema reference
├── Hindi.json          # Your custom hints (create from examples)
└── Spanish.json
```

**Hint file schema:**

```json
{
  "artists": ["Arijit Singh", "A.R. Rahman", "Shreya Ghoshal"],
  "dna": ["bollywood", "bhangra", "desi"],
  "keywords": ["ishq", "dil", "pyaar"],
  "lang_codes": ["hi", "pa"]
}
```

- `artists` — exact artist names to classify into this language
- `dna` — substrings to match in folder/file paths
- `keywords` — substrings to match in track titles
- `lang_codes` — ISO 639-1 codes that `langdetect` might return for this language

## Configuration Reference

All configuration lives in `config.py` and is driven by environment variables (set in `.env` or your shell).

| Variable | Required | Default | Purpose |
|----------|----------|---------|---------|
| `MUSIC_ROOT` | Yes | Parent of repo dir | Root of your music collection |
| `SORTED_ROOT` | No | `<MUSIC_ROOT>/Sorted` | Destination for sorted files |
| `DATA_DIR` | No | `<MUSIC_ROOT>/.data` | Machine-generated JSON artifacts |
| `DUPLICATES_STAGING` | No | `<repo>/Duplicates_Staging` | Quarantine for suspected duplicates |
| `UNIDENTIFIED_DIR` | No | `<SORTED_ROOT>/Unidentified` | Files Shazam couldn't identify |
| `FFMPEG_BIN` | No | `<MUSIC_ROOT>/ffmpeg/bin` | Portable FFmpeg path (Windows) |
| `SHAZAM_CONCURRENCY` | No | `10` | Parallel Shazam calls (lower if rate-limited) |
| `ITUNES_COUNTRIES` | No | `US,GB` | Country codes for iTunes API rotation |
| `SHAZAM_RETRY_COOLDOWN_SECONDS` | No | `3600` | Seconds before a failed Shazam lookup is retried |
| `NETWORK_CACHE_DIR` | No | `<DATA_DIR>/network_cache` | Cache for iTunes/LrcLib/artwork responses |
| `LIDARR_API_URL` | Yes, for enrich mode | `http://localhost:8686/api/v1` | Lidarr API base URL — required for `enrich_in_place.py` to fetch album metadata |
| `LIDARR_API_KEY` | Yes, for enrich mode | — | Lidarr API key — without it, `enrich_in_place.py` scans but tags 0 files |
| `SONIC_PHOENIX_CONFIRM` | No | unset | Set to `1` to run destructive scripts without `--confirm` |
| `SPOTIFY_CLIENT_ID` | Phase 6 only | — | Spotify app client ID |
| `SPOTIFY_CLIENT_SECRET` | Phase 6 only | — | Spotify app client secret |
| `SPOTIFY_REDIRECT_URI` | No | `http://localhost:8888/callback` | Spotify OAuth redirect |
| `DISCOGS_CONSUMER_KEY` | No | — | Discogs app consumer key (from https://www.discogs.com/settings/developers) |
| `DISCOGS_CONSUMER_SECRET` | No | — | Discogs app consumer secret |
| `DISCOGS_USER_AGENT` | No | dummy placeholder | User-Agent string for Discogs API requests — set real value in `.env` |
| `SOUNDCLOUD_CLIENT_ID` | No | — | Soundcloud API client ID |
| `BANDCAMP_API_KEY` | No | — | Bandcamp API key (third-party wrapper only; no official public API) |
| `BANDCAMP_API_URL` | No | `https://api.bandcamp.com/api/v1` | Bandcamp API base URL |
| `APP_USER_AGENT` | No | dummy placeholder | General application user agent — set real value in `.env` |
| `MUSICBRAINZ_USER_AGENT` | No | dummy placeholder | MusicBrainz API user agent — set real value in `.env` |
| `LRCLIB_USER_AGENT` | No | dummy placeholder | LrcLib API user agent — set real value in `.env` |
| `ITUNES_USER_AGENT` | No | dummy placeholder | iTunes API user agent — set real value in `.env` |
| `BANDCAMP_API_KEY` | No | — | Bandcamp API key (third-party wrapper only; no official public API) |
| `BANDCAMP_API_URL` | No | `https://api.bandcamp.com/api/v1` | Bandcamp API base URL |

## Supported Audio Formats

`.mp3`, `.m4a`, `.flac`, `.wav`, `.ogg`, `.wma`, `.aac`, `.opus`

## Pipeline changes (this fork)

- **Atomic state writes.** `catalog.json`, `shazam_final_results.json`, `final_catalog.json` and network cache files are written to a temp file then atomically replaced, so a crash cannot corrupt state.
- **Incremental hashing.** Repeated runs skip files whose `mtime_ns` and size haven’t changed (tracked in `hash_timestamps.json`).
- **Logged failures.** All previously silent `except: pass` sites now log the exception with stack trace to `.data/logs/pipeline.log`.
- **Confirm guard.** Destructive scripts (`05D_force_delete_residue.py`, `05F_final_scrub.py`, `total_scrub.py`, `absolute_zero_sort.py`) require `--confirm` or `SONIC_PHOENIX_CONFIRM=1`.
- **Narrowed Spotify scopes** and token cache chmodded `0o600`.
- **No runtime cloning, no environment dumping.** See [SECURITY.md](../SECURITY.md) for full scanner findings.

## Safety Guarantees

- **No deletion.** Audio files are never deleted. Duplicates are moved to `Duplicates_Staging/` for manual review.
- **No writes into the music hierarchy.** All working state lives in `<DATA_DIR>` or the repo directory.
- **Resumable.** Every script can be interrupted and re-run safely.
- **Non-destructive tags.** Enrichment writes new tags but does not remove existing valid data.

## Standing user preferences

The following preferences govern what enters the music library and how it is managed. They are not optional per-session overrides — they are the standing contract for this user's library:

1. **Release types.** Only studio albums, EPs, and singles. Official live albums, bootlegs, festival sets, radio sessions, and tour recordings are junk: remove them and keep them unmonitored so Lidarr will not re-grab them. Singles are kept — never delete them. Low-confidence matches from name-based searches go to a review list: keep the folder, do not delete, do not auto-add.
2. **Lidarr quality.** Accept any audio quality in Lidarr. Do not chase quality upgrades, and do not treat "Cutoff Unmet" as a problem to fix.
3. **Lidarr refresh strategy.** Use `RefreshArtist` for a single artist. Never run `RefreshAllMusic` or another library-wide scan, even as a diagnostic.
4. **Project name.** The project is `ultimate-music-manager`. Do not use the old name (Sonic Phoenix, SonicPhoenix) in new code, user agents, or docs. The `SONIC_PHOENIX_CONFIRM` variable predates the rename and is still the name the code reads.
5. **Continuous progress on batches.** For multi-item or long-running jobs (batch classification, Lidarr adds, cleanup sweeps), report progress at frequent checkpoints — done/total, per-item status as items complete, adds, errors — so the user can see where each item stands. Do not run silently until completion; the user wants continuous visibility, not a single final report.
6. **Keep the clone current.** The user updates the GitHub remote independently; pull `main` before using UMM in a session (fetch + divergence check + `git merge --ff-only`; procedure in `references/git-publish.md`). When cleaning up local leftovers after a pull, prove the remote supersedes them first — never delete untracked files on appearance.

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `shazamio-core` fails to install | You're on Python 3.13+. Use Python 3.12: `python3.12 -m venv .venv` |
| Shazam returns HTTP 429 | Lower `SHAZAM_CONCURRENCY` to 5-10 in `.env` |
| iTunes returns 403 | Add more country codes: `ITUNES_COUNTRIES=US,GB,AU,CA,DE` |
| `MUSIC_ROOT does not exist` | Set `MUSIC_ROOT` in `.env` to the absolute path of your music folder |
| `enrich_in_place.py --apply` scans but tags 0 files | Lidarr API credentials missing — set `LIDARR_API_URL` and `LIDARR_API_KEY` in `.env` |
| `enrich_in_place.py --apply` tags 0 files after Lidarr metadata changed | The state file at `<STATE_DIR>/in_place_state.json` marks files as "completed" with matching fingerprints, so they're skipped. Re-run `--apply --force` (confirm the flag with `grep -n 'add_argument.*force' enrich_in_place.py`). If there is no such flag, delete the file at `python -c 'import config; print(config.IN_PLACE_STATE)'` before re-running `--apply`, to force re-enrichment with updated Lidarr metadata (disc tags, titles, etc.) |
| Tags still show junk after enrichment | Re-run `04I_polish_and_enrich_v6.py` — it's idempotent |
| Spotify 403 on playlist creation | Add your Spotify account under "Users and Access" in the Developer Dashboard (Development Mode restriction) |
| AcoustID lookups return "No match" for known tracks | Invalid API key — test `acoustid.lookup()` directly with one file; get a new key at https://acoustid.org/api-key |
| `enrich_in_place.py --apply` times out on large library | 20K+ files exceed foreground session limits — run in background with `background=true` and `notify_on_complete=true`, monitor the log file |
| Language folders from an older run | Run `04K_flatten_language_dirs.py --dry`, then without `--dry` |
| Empty artist/album folders after sorting | Run `05E_final_cleanup.py` or `05H_final_vacuum.py` to vacuum empties |
| chromaprint crash (`Assertion 'length % m_num_channels == 0'`) | Use `force_fpcalc=True` in `acoustid.fingerprint_file()` — the C++ backend crashes on certain files and cannot be caught by Python |
| AcoustID scan exceeds foreground timeout (20K+ files) | Run identification in background with `background=true` and `notify_on_complete=true`; monitor `<DATA_DIR>/shazam_final_results.json` for progress |
| Invalid AcoustID key causes all "No match" | Validate the key with one known file before any large scan; get a new key at https://acoustid.org/api-key |
| Lidarr album POST returns 400 — `Artist` must not be empty | POST `/api/v1/album` requires a full `artist` resource object (`id`, `artistName`, `foreignArtistId`, `qualityProfileId`, `metadataProfileId`, `rootFolderPath`, `monitored`, `artistType`), not just `artistId`. `foreignArtistId` and `qualityProfileId` must be non-empty. |
| Lidarr 400 "already been added" on artist POST | The artist's `foreignArtistId` (MBID) already exists in Lidarr. Refetch `/api/v1/artist` and match by `foreignArtistId`, not by name — names may differ slightly between scan data and Lidarr. |
| Lidarr album POST returns 409 — `ForeignAlbumId` unique constraint | The release's `foreignAlbumId` (MBID) is already in Lidarr. Treat as "already exists" and skip — not an error. |
| Lidarr PUT `/api/v1/album/{id}` returns 202 not 200 | PUT updates return 202 Accepted. Treat 200 and 202 both as success. Lidarr PUT requires the full resource object — GET the current object first, modify the field, then PUT the entire object back. PUTting only the changed field (e.g. `{"monitored": false}`) returns HTTP 400. Same pattern applies to `/api/v1/artist/{id}`. |
| Multi-disc albums split into separate albums in Jellyfin | Disc tags are missing. Re-run `enrich_in_place.py --apply` — it writes DISCNUMBER/TOTALDISCS (FLAC/OGG), discnumber (MP3), disk (MP4), WM/PartOfSet/WM/SetID (WMA) from Lidarr's track API. This keeps all discs of one release in a single album folder. |
| A keyword filter removed folders that are real studio albums (edition, anniversary, special, live, EP, or single in the title) | Check the staging folder and any backup first. Re-acquire anything missing through Lidarr. Reclassify with MusicBrainz release-group types before any move (`references/release-classification.md`). |
| Multi-disc album files live in separate disc subdirectories (e.g. `12 Vinyl 01`, `12 Vinyl 02`) | Merge them into one `(artist, album)` entry during cross-reference. Lidarr tracks one release per MBID; disc subdirectories are physical layout only, not separate Lidarr albums. |
| Release exists on disk but not in Lidarr at all — no tags written | Add the release to Lidarr first via `POST /api/v1/album` with its MusicBrainz release ID. `enrich_in_place.py --apply` can only write disc tags, cover art, and corrected titles from Lidarr metadata; it cannot create them from nothing. |
| Bulk classifier crashes with `KeyError: 'mbid'` on entries from a no-match/still-errors JSON | Those entries carry `mbid_release`/`mbid_artist`, not a plain `mbid`. Resolve the missing ID by fallback search, then write it back into the entry (`{**entry, 'mbid': resolved}`) before any consumer indexes `entry['mbid']`, or it KeyErrors. |
| Every album in a bulk MusicBrainz search returns 'No match' / zero results (not just a few) | Auth or network failure, not missing data — a search that swallows exceptions returns empty for everything. Check the HTTP status (401/403 = missing API key on a proxied request) and update every script that builds requests to that service. An upstream fix that patches one consumer does not cover the others — and within a single script, fixing one request builder (e.g. the search) while leaving another unauthenticated (e.g. the per-resource detail GET) yields a partial 401 that only some items hit, masquerading as a flaky service. 401 usually means a missing credential or config, not a transient blip like 429/503 — retrying the same unauthenticated request won't clear it, so grep for every direct proxied request construction, not just the script or builder that errored, and add the key via `meta_tronome.proxy_auth_header()` guarded by `meta_tronome.is_proxy_request(url)`. Treat empty results as 'failed', not 'no match'. |
| Discogs search/API returns 401 with a personal access token | The token must go as a `?token=<token>` query parameter, not the `Authorization` header (Discogs rejects the header for personal tokens). Test with a known search (`/database/search?q=...&type=release&per_page=1&token=...`) before trusting it; a 401 here is a header-format problem, not necessarily a bad token. |

## Scripts

Helper scripts that automate common workflows. Run from the repo root.

| Script | Purpose |
| ------ | ------- |
| `ultimate-music-manager/scripts/preflight.sh` | Validates Python 3.12, venv, dependencies, `.env`, `MUSIC_ROOT`, FFmpeg. Run before first pipeline execution. |
| `enrich_in_place.py` | Canonical in-place apply: Lidarr metadata, tag/art/lyric writes, dry-run by default, `--apply` to write. |
| `resolve_disc_misfile.py` | Re-files misfiled tracks by the folder artist's album discography (MB+Discogs split; RE-FILE only on track-number or exact non-substring title vs a clean studio album, ambiguous/substring-only HOLD). Dry-run default; `--apply` moves/renumbers with per-file backup + manifest + size verify + auto rollback; `--rollback` restores from the manifest. NOT read-only — it mutates paths, so apply only a reviewed dry-run plan. Discogs personal token goes as `?token=` (the `Authorization` header 401s); look up via meta-tronome for MusicBrainz. |
| `unmonitor_non_studio.py` | Unmonitor non-studio albums and delete their folders against the active library manager (Lidarr or Trackseer; `UMM_REQUEST_BACKEND` overrides auto-detection), then reconcile the Lidarr DB via `lidarr_sync.py --apply` (`NO_LIDARR_SYNC=1` skips). Destructive on disk — review the non-studio list first. Trackseer env: `TRACKSEERR_URL` (two-r), `FEED_TOKEN`. |
| `ultimate-music-manager/scripts/status.sh` | Dashboard showing file counts, data file status, and pipeline progress. |
| `menu.py` | Interactive text menu wrapping every pipeline script and Lidarr repair steps. Run `python menu.py` when you can't remember which script does what. |

### Usage

```bash
# Check environment is ready
bash ultimate-music-manager/scripts/preflight.sh

# Preview what the pipeline will do
python enrich_in_place.py --dry

# Run the full pipeline (for large libraries, run in background — scans 20K+ files and can exceed foreground timeouts)
python enrich_in_place.py --apply

# Check pipeline status at any time
python pipeline_state.py show
bash ultimate-music-manager/scripts/status.sh
```

**Background execution:** `enrich_in_place.py --apply` on a large library (20K+ files, 28K+ albums) can take longer than a foreground session allows. Do not use shell-level backgrounding (`&`, `nohup`, `disown`) — use your terminal tool's `background=true` with `notify_on_complete=true`, and monitor progress by redirecting the script's output to a log and tailing its `progress: N/M` lines. Post a progress line to the user at each checkpoint (done/total, adds, errors) rather than waiting for completion.

## Adding a read-only diagnostic utility

To add a new read-only audit/diagnostic to this pipeline (flags problems without
moving/renaming/deleting audio):

- Implement it as a standalone repo-root script (not a numbered phase) that never
  modifies audio; it writes one JSON report under `DATA_DIR` (override with
  `--output`) and prints a summary. Expose `--root`, `--output`, and trial flags
  (`--limit`, `--no-checkpoint`).
- Document it: add a row to the README utility-scripts table and a schema entry
  in `references/data-files.md` (writer, readers, config key, sample schema).
- Add pytest coverage. Audio fixtures must set track numbers with the low-level
  `ID3`/`TRCK` frame, not `EasyID3` (`track` is not a valid EasyID3 key) — see
  `music-library-audit` for the seeding helper.
- Run it on the real library in the background with `notify_on_complete` when it
  exceeds the foreground window (see the background-execution note above), with a
  resumable checkpoint so an interrupted scan resumes rather than restarts.
- The bundled broken-album scanner also supports `--triage`, writing a prioritized `broken_albums_triage.csv` (worst-first tiers + suggested actions + folder detail); the tier logic lives in `music-library-audit`.
- The flagging logic and tag-grouping false-positive rules live in
  `music-library-audit`; this skill owns the repo-integration procedure only.

## Publishing repo changes

See `references/git-publish.md`. Check `git status` first, commit only named files, and pull with `--no-rebase` before pushing to `main`.

## Hook Integration

A safety guard hook prevents accidental execution of destructive utility scripts.

### Agent hook configuration

Register the hook via your agent's PreToolUse configuration:

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "Bash",
      "hooks": [{
        "type": "command",
        "command": "./ultimate-music-manager/hooks/safety-guard.sh"
      }]
    }]
  }
}
```

The hook intercepts commands referencing `05D_force_delete_residue`, `05F_final_scrub`, `total_scrub`, or `absolute_zero_sort` and injects a warning requiring explicit user confirmation. Silent (zero overhead) for all other commands.

See `hooks/HOOK.md` for details.

## References

Detailed documentation for deeper dives:

| Document | Contents |
| -------- | -------- |
| `references/data-files.md` | Schema and lineage for every JSON artifact — which script writes it, which scripts read it, full data flow diagram. |
| `references/language-hints-guide.md` | Historical guide to the retired language-hint system. |
| `menu.py` | Interactive text menu wrapping every pipeline script and Lidarr repair steps. Run `python menu.py` from the repo root. |
| `references/lidarr-integration.md` | Lidarr API integration: manual album addition when SkyHook returns 503, required `.env` credentials, POST payload shape. |
| `references/release-classification.md` | Decision table for studio vs non-studio: MusicBrainz release-group types, reissues, singles, no-MBID folders, and why name matching needs an MBID check. |
| `references/musicbrainz-lookup.md` | Querying MusicBrainz for release MBIDs: query format, folder-name normalization, retry bookkeeping, and why Spotify and Discogs cannot supply Lidarr IDs. |
| `references/git-publish.md` | Pushing repo changes to GitHub: status and staging, pull order, stash conflicts, and remote URL hygiene. |
| `references/api-rate-limits.md` | Per-host rate limiter intervals, circuit breaker behavior on HTTP 503/429, retry limits, User-Agent rules, and cross-process `shared_rate_limiter.py` usage for iTunes/LrcLib/MusicBrainz/AcoustID/Discogs. |

## Design Principles

1. **Config-driven.** One `config.py` module, one `.env` file. No hardcoded paths anywhere.
2. **No language folders.** The library is organized as Artist/Album; finished files are copied back to their original homes for media players.
3. **Phased and incremental.** Each phase builds on the previous. You can stop after any phase and have a useful result.
4. **Auditable.** Every move, merge, and enrichment decision is logged to JSON in `<DATA_DIR>`.
5. **Zero-config happy path.** Clone into your music folder, create a `.env` with `MUSIC_ROOT`, and run.
6. **Rate-limit safe.** All outbound HTTP requests go through `pipeline_utils.rate_limited_urlopen`, which enforces per-host minimum inter-request intervals and trips a circuit breaker on HTTP 503/429. Per-host intervals: `musicbrainz.org` 1.15s, `api.acoustid.org` 0.40s, `coverartarchive.org`/`archive.org` 0.50s, `apple.com` 3.10s, `lrclib.net` 0.25s. On 503/429 the circuit trips for 30s and every worker pauses together. Retries cap at 2 attempts with 15s/30s backoff, then fail fast. AcoustID and MusicBrainz responses are cached under `DATA_DIR/network_cache/`. User-Agent: `ultimate-music-manager/1.0 (contact: fkurevija@gmail.com)` — never use `example.com`. User-Agent strings are defined in `config.py` with dummy placeholder defaults and the real value is loaded from `.env` at runtime (see `references/api-rate-limits.md` — User-Agent centralization). On 503/429: stop immediately, do not auto-retry, wait until the next day. **Proxy variant (meta-tronome):** `meta_tronome.py` optionally routes MusicBrainz, iTunes, and LrcLib calls through the Docker `meta-tronome` proxy, which caches responses and enforces per-service rate limits centrally — UMM stops hitting MusicBrainz directly and no longer trips its own circuit breaker or gets rate-limited. Rewrite direct URLs with `meta_tronome.proxy_url('https://musicbrainz.org/ws/2/release/<id>')` (produces `<proxy>/proxy/musicbrainz/release/<id>`; preserves path and query). Call `meta_tronome.setup()` once at run start to resolve the backend (`proxy`/`direct`); without it the backend resolves lazily on first `proxy_url` call. The proxy is opt-in via `META_TRONOME_URLS` (comma-separated, primary first; `META_TRONOME_AUTO` enables auto-mode) or `META_TRONOME_URL` for a single endpoint. When proxied, the proxy owns rate limiting — wrap any local limiter in `meta_tronome.NoOpWhenProxied(...)` so the two don't double-throttle. If no proxy is reachable, `setup()` falls back to `direct` (consulting the `ask` callback when provided), preserving the old direct+local-limiter path.

**Pitfall — import order with meta_tronome:** `meta_tronome` reads `META_TRONOME_URLS`/`META_TRONOME_URL` straight from `os.environ` and does not load `.env` itself; `config.py` is the module that loads `.env` via `python-dotenv`. Always `import config` before `import meta_tronome` — importing `meta_tronome` first leaves the proxy env vars unset and it silently resolves to the `direct` backend, sending every MusicBrainz call to MusicBrainz and re-introducing the rate limit the proxy exists to prevent. The classification/retry scripts (`retry_classify.py`, `process_remaining.py`, `lookup_artists.py`, `retry_artists.py`) import `config` first for exactly this reason.

**Cross-process variant:** `shared_rate_limiter.py` (`SharedRateLimiter`) uses a JSON state file at `~/.shared_rate_limits.json` with `fcntl.flock` locking so multiple processes on the same host coordinate request timing. Default intervals: `musicbrainz.org` 1.1s, `api.acoustid.org` 0.4s, `itunes.apple.com` 1.0s, `lrclib.net` 1.0s, `api.discogs.com` 1.0s. `04I_polish_and_enrich_v6.py` uses it for iTunes and LrcLib calls. Call `acquire(service)` before the request, `record_request(service)` after, and `record_backoff(service, seconds)` on HTTP 429.
