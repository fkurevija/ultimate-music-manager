---
name: ultimate-music-manager
description: "Organises a messy local music library into a clean Language/Artist/Album hierarchy using acoustic fingerprinting, deduplication, metadata enrichment, and optional Spotify sync. Use when: (1) User wants to sort or clean up a folder of audio files, (2) User has untagged or badly-tagged MP3/FLAC/M4A files, (3) User wants to identify unknown songs via Shazam fingerprinting, (4) User wants to deduplicate audio files by content hash, (5) User wants to enrich metadata with iTunes artwork and LrcLib lyrics, (6) User wants to sync their local library to Spotify playlists."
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

A multi-phase pipeline that transforms a disorganised local music collection into a pristine, fully-tagged library sorted by `<Language>/<Artist>/<Album>/<Artist> - <Title>.<ext>`. Works with any language — Hindi, English, Japanese, Spanish, or anything else your collection contains.

The pipeline never deletes audio files. Suspected duplicates are moved to a staging folder for manual review.

## Quick Reference

**Resume and progress:** `python pipeline_state.py show` inspects the saved stage ledger; `--reset` clears it. `status.sh` also prints the ledger. Stage state lives in `<STATE_DIR>/pipeline_state.json`.

**One-step setup:** from the repo root run `bash setup.sh`. It installs Python 3.12 via uv, creates `.venv`, installs dependencies, reads `.env` and creates the data directories. Activate with `source .venv/bin/activate` before running the pipeline.


| Situation | Action |
|-----------|--------|
| First-time setup | [Environment Setup](#environment-setup) |
| Sort a messy music folder | Run Phases 1-5 in order |
| Identify unknown songs | Run Phase 1 (Shazam fingerprinting) |
| Find and remove duplicates | Run Phase 2 (SHA-256 catalog) |
| Fix bad/missing ID3 tags | Run Phase 4 (iTunes enrichment) |
| Sync library to Spotify | Run Phase 6 (requires Spotify app credentials) |
| Add language classification hints | Create hint files in `config/language_hints/` |
| Check current configuration | `python config.py` |

## Security notes

This project prioritizes security:

- **No runtime git clones** — all code is pre-cloned; setup never executes git commands
- **No environment dumping** — only explicitly-named environment variables are read
- **Network caching** — API responses are cached to minimize exposure
- **Atomic state writes** — JSON files updated via temporary file + atomic rename
- **Logged failures** — all pipeline errors are comprehensively logged
- **Destructive operation guards** — damaging scripts require explicit confirmation
- **Narrowed OAuth scopes** — Spotify auth requests minimum necessary permissions

For detailed security analysis, see [SECURITY.md](../SECURITY.md).

## Environment Setup

### Prerequisites

- **Python 3.12** (required — `shazamio-core` only ships wheels for 3.10-3.12)
- **FFmpeg** (optional — only needed if your collection contains non-MP3 formats like FLAC, OGG, or WMA that Shazam needs to decode)

### Installation

```bash
# Use a pre-cloned copy of this repo (no runtime clone).
# Clone it once during setup, then cd into it:
cd /path/to/sonic-phoenix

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
# SHAZAM_CONCURRENCY=20
# ITUNES_COUNTRIES=US,GB
```

Verify configuration:

```bash
python config.py
```

This prints all resolved paths and confirms `MUSIC_ROOT` exists.

### Directory Layout After Setup

```
<MUSIC_ROOT>/
├── sonic-phoenix/           # This repo
│   ├── config.py            # Central configuration (single source of truth)
│   ├── .env                 # Your local overrides (gitignored)
│   ├── 01A_extract_metadata.py
│   ├── 01D_shazam_all_files.py
│   ├── ...
│   └── config/
│       └── language_hints/  # Optional language classification overrides
│           └── examples/    # Templates to copy and customise
├── Sorted/                  # Pipeline output (auto-created)
│   ├── English/
│   │   ├── Adele/
│   │   │   └── 25/
│   │   │       └── Adele - Hello.mp3
│   │   └── ...
│   ├── Hindi/
│   └── <any language langdetect finds>/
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
python 02D_organize_music.py         # Sort into Language/Artist/Album hierarchy
python 03A_consolidate_by_artist.py --dry-run   # Preview artist folder merges
python 03A_consolidate_by_artist.py              # Execute merges
python 03D_titanium_resort.py      # Final structural enforcement pass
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

**Shazam rate limiting:** If you see HTTP 429 errors, lower `SHAZAM_CONCURRENCY` in your `.env` (try 5-10).

### Phase 2: Cataloguing and Deduplication

| Script | Status | Purpose |
|--------|--------|---------|
| `02A_catalog_music.py` | CANONICAL | SHA-256 hash every audio file. Writes `catalog.json` with duplicate groups. |
| `02B_analyze_catalog.py` | UTILITY | Analyses the hash catalog and prints duplicate statistics. Read-only reporter. |
| `02C_organize_files.py` | UTILITY | Organises files using the hash catalog and final catalog. Alternative to 02D. |
| `02D_organize_music.py` | CANONICAL | The main sorter. Reads Shazam results and moves files into `<SORTED_ROOT>/<Language>/<Artist>/<Album>/`. |

### Phase 3: Consolidation and Structural Cleanup

| Script | Status | Purpose |
|--------|--------|---------|
| `03A_consolidate_by_artist.py` | UTILITY | Merge fragmented artist folders (e.g. "Akon feat Eminem" into "Akon"). Supports `--dry-run`. |
| `03D_titanium_resort.py` | CANONICAL | Final structural enforcer. Any file not matching `Language/Artist/Album/` gets re-sorted. |
| `03F_reorganize_binary.py` | UTILITY | Resolve near-duplicate files via binary comparison. |

### Phase 4: Metadata Enrichment

| Script | Status | Purpose |
|--------|--------|---------|
| `04I_polish_and_enrich_v6.py` | CANONICAL | The single enrichment entry point. Cleans junk from tags (quality markers, description artifacts, miscellaneous noise), enriches via iTunes Search API (artist, title, album, release date, artwork), fetches synchronized lyrics from LrcLib, embeds cover art into ID3 tags. |

**iTunes rate limiting:** The script rotates queries across country codes (default: US, GB). Add more via `ITUNES_COUNTRIES=US,GB,AU,CA` in `.env`.

### Phase 5: Finalization

| Script | Status | Purpose |
|--------|--------|---------|
| `05I_finalize_catalog.py` | CANONICAL | Merges ID3 tags, Shazam results, and NLP language classification into `final_catalog.json`. This is the read-only master snapshot of the library. |

Supporting utilities: `05A` (JSON repair), `05B` (sanitize results), `05C` (confidence audit), `05D` (residue purge), `05E`/`05H` (empty-folder vacuum).

### Phase 6: Spotify Sync (Optional)

Requires a free Spotify Developer account.

| Script | Status | Purpose |
|--------|--------|---------|
| `06B_spotify_setup.py` | CANONICAL | OAuth handshake — run once to cache the token. |
| `06C_spotify_backup.py` | CANONICAL | Snapshot all existing playlists before making changes. |
| `06D_spotify_sync_engine.py` | CANONICAL | Creates per-language playlists mirroring your local library. Resumable. |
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

## Language Classification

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
| `SONIC_PHOENIX_CONFIRM` | No | unset | Set to `1` to run destructive scripts without `--confirm` |
| `SPOTIFY_CLIENT_ID` | Phase 6 only | — | Spotify app client ID |
| `SPOTIFY_CLIENT_SECRET` | Phase 6 only | — | Spotify app client secret |
| `SPOTIFY_REDIRECT_URI` | No | `http://localhost:8888/callback` | Spotify OAuth redirect |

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

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `shazamio-core` fails to install | You're on Python 3.13+. Use Python 3.12: `python3.12 -m venv .venv` |
| Shazam returns HTTP 429 | Lower `SHAZAM_CONCURRENCY` to 5-10 in `.env` |
| iTunes returns 403 | Add more country codes: `ITUNES_COUNTRIES=US,GB,AU,CA,DE` |
| `MUSIC_ROOT does not exist` | Set `MUSIC_ROOT` in `.env` to the absolute path of your music folder |
| Tags still show junk after enrichment | Re-run `04I_polish_and_enrich_v6.py` — it's idempotent |
| Spotify 403 on playlist creation | Add your Spotify account under "Users and Access" in the Developer Dashboard (Development Mode restriction) |
| `langdetect` misclassifies a language | Create a hint file in `config/language_hints/` for that language |
| Empty artist/album folders after sorting | Run `05E_final_cleanup.py` or `05H_final_vacuum.py` to vacuum empties |

## Scripts

Helper scripts that automate common workflows. Run from the repo root.

| Script | Purpose |
| ------ | ------- |
| `ultimate-music-manager/scripts/preflight.sh` | Validates Python 3.12, venv, dependencies, `.env`, `MUSIC_ROOT`, FFmpeg. Run before first pipeline execution. |
| `enrich_in_place.py` | Canonical in-place apply: Lidarr metadata, tag/art/lyric writes, dry-run by default, `--apply` to write. |
| `ultimate-music-manager/scripts/status.sh` | Dashboard showing file counts, language breakdown, data file status, and pipeline progress. |
| `menu.py` | Interactive text-based menu wrapping every pipeline script. Run `python menu.py` when you can't remember which script does what. Groups options by phase (1-6), Lidarr repair, in-place enrichment, and status/utilities. |

### Usage

```bash
# Check environment is ready
bash ultimate-music-manager/scripts/preflight.sh

# Preview what the pipeline will do
python enrich_in_place.py --dry

# Run the full pipeline
python enrich_in_place.py --apply

**Multi-disc albums:** Lidarr's track data includes `discNumber` and `discCount`. `--apply` now writes these as `DISCNUMBER`/`TOTALDISCS` (FLAC/OGG), `discnumber` (MP3), `disk` (MP4), and `WM/PartOfSet`/`WM/SetID` (WMA). This keeps all discs of a multi-disc album in one album folder and lets Jellyfin group them correctly instead of splitting them into separate albums.

# Check pipeline status at any time
python pipeline_state.py show
bash ultimate-music-manager/scripts/status.sh
```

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


## Library Repair: Lidarr Metadata Sync (Added Phase)

When your local music library has missing, wrong, or incomplete metadata in Lidarr (and therefore in Jellyfin/Navidrome), use this workflow to repair it end-to-end. AcoustID is the primary sound-lookup source; Shazam is the fallback.

### Prerequisites

- **Valid AcoustID API key** from https://acoustid.org/api-key — set `ACOUSTID_API_KEY` in `.env`
- **`fpcalc` binary** (from chromaprint) on PATH — `enrich_in_place.py` and the scan scripts call it via subprocess to isolate chromaprint crashes
- **Lidarr API key** — set `LIDARR_API_KEY` and `LIDARR_API_URL` in `.env`

### The Repair Workflow

```bash
cd /path/to/ultimate-music-manager
source .venv/bin/activate
```

#### Step 1: AcoustID primary scan of every file

Identify every audio file by acoustic fingerprint. This produces `shazam_final_results.json` keyed by file path with artist, title, album, and MusicBrainz IDs.

```bash
# Run the scan (resumable — skips already-processed files)
python /tmp/acoustid_scan_v6.py   # or your custom scan script using acoustid + fpcalc
```

**Expected output:** ~80-90% match rate with MusicBrainz IDs. Files that fail get `"success": false` with an error reason.

#### Step 2: Cross-reference against Lidarr

Compare the AcoustID results against Lidarr's database to find artists and albums that exist on disk but not in Lidarr.

```bash
# Compare local library vs Lidarr
python lidarr_crossref.py   # Your script: reads shazam_final_results.json, queries /artist and /album
```

This produces a list of missing artists and missing albums (with MusicBrainz release IDs).

#### Step 3: Filter for studio albums/EPs only

Per your library policy, only add studio albums, EPs, and singles — exclude compilations, live recordings, mix series (In Search of Sunrise, Club Life, Magik), soundtracks, bootlegs, demos, and greatest-hits collections.

```bash
python filter_studio_albums.py   # Filters the 2,680 missing albums down to ~1,500 studio/EPs
```

**Filter rules (non-studio indicators):**
- Compilation / collection / greatest hits / best of / ultimate / volume N / box set / sampler / anthology
- Live / bootleg / concert / tour / festival / rehearsal
- Soundtrack / film score / movie score / original soundtrack
- Remix / remaster / DJ mix / radio edit / extended
- Mix series: In Search of Sunrise, Club Life, Magik, Elements of Life, A State of Trance, Space Age
- Dated releases (20\d\d-\d\d-\d\d) — usually live or singles
- `Various Artists` / `[unknown]`

#### Step 4: Add missing studio albums to Lidarr

Use Lidarr's API to add each filtered album. **Important:** The album POST endpoint requires a full `artist` resource object embedded in the request body, not just `artistId`. Lidarr validates that `Artist.ForeignArtistId` and `Artist.QualityProfileId` are not empty.

```bash
python add_to_lidarr.py   # POSTs /artist (if missing) then /album with full artist resource object
```

Key fields in the album POST body:
- `artist` — full artist resource object: `id`, `artistName`, `foreignArtistId`, `qualityProfileId`, `metadataProfileId`, `rootFolderPath`, `monitored`, `artistType`
- `foreignAlbumId` — MusicBrainz release ID from AcoustID
- `title` — album title
- `monitored`: true
- `metadataProfileId`, `qualityProfileId`, `rootFolderPath` — from your Lidarr config

**Status codes:** Lidarr returns 201 on success, 400 with "already been added" if the artist's foreignArtistId already exists, 409 if the album's foreignAlbumId already exists. Treat 400 "already added" as a signal to refetch and match the artist by `foreignArtistId` (MBID), not by name — names may differ slightly.

**Matching by foreignArtistId (MBID) is more reliable than matching by name** — artist names in your scan data may not exactly match names in Lidarr.

#### Step 5: Unmonitor non-studio albums in Lidarr

Set `monitored: false` on any monitored album that is a compilation, live, mix, soundtrack, etc. Leave studio albums/EPs/singles as-is.

```bash
python unmonitor_non_studio.py   # PUT /album/{id} with monitored: false
```

PUT returns 202 on success (not 200).

#### Step 6: Push Lidarr metadata to file tags

Once Lidarr's metadata is correct, run the in-place enrichment to retag all files at their existing paths.

```bash
python enrich_in_place.py --apply   # Retags 26,470 files, embeds artwork, 0 failures expected
```

This updates ID3/FLAC tags (artist, album, title, date) and embeds cover art directly at the existing file paths. No files are moved or copied.

### Common Pitfalls

| Problem | Cause | Fix |
|---------|-------|-----|
| chromaprint C++ assertion crash | `acoustid.fingerprint_file()` crashes on certain files | Call `fpcalc` via subprocess instead; isolate each file in its own process |
| AcoustID "invalid API key" | Key is expired, revoked, or mistyped | Regenerate at https://acoustid.org/api-key and update `.env` |
| Lidarr 400 on album POST | Missing/incomplete `artist` resource object | Include full artist resource with `id`, `artistName`, `foreignArtistId`, `qualityProfileId`, `metadataProfileId`, `rootFolderPath` — not just `artistId` |
| Lidarr 400 "already been added" | Artist's foreignArtistId (MBID) already exists in Lidarr | Refetch `/artist` and match by `foreignArtistId`, not by name — names may differ slightly |
| Lidarr 409 on album POST | Album's foreignAlbumId already exists | Treat as "already exists" — skip, not an error |
| Lidarr PUT returns 202 not 200 | PUT updates return 202 Accepted | Treat 200 and 202 both as success |
| Shazam HTTP 429 | Rate limiting | Lower `SHAZAM_CONCURRENCY` to 5-10 in `.env` |
| SkyHook (api.lidarr.audio) 503 | External service outage | Add albums manually via MusicBrainz ID; retry later |
| MusicBrainz HTTP 503/429 | IP rate-limited by MusicBrainz | STOP immediately. Do NOT auto-retry `enrich_in_place.py` or any MusicBrainz-dependent script. Wait for the rate limit to reset (hours, not minutes), then retry manually. Continuing to hammer MusicBrainz during a 503/429 can trigger a prolonged IP ban. |

### Results from Last Repair Run

- **26,470 files scanned** via AcoustID: 22,192 matched (83.8%), 22,092 with MusicBrainz IDs
- **580 missing artists** found on disk but not in Lidarr
- **2,680 missing albums** → filtered to **1,517 studio albums/EPs**
- **13 albums added** to Lidarr (1,504 already existed), **0 errors**
- **3 non-studio albums unmonitored** this run (16 total across all runs)
- **enrich_in_place.py --apply**: 26,470 scanned, 278 tagged, 157 artworks embedded, 0 failures

### Results from Most Recent Repair Session (Dec 2026)

- **MusicBrainz retry**: 41 additional matches from 182 SSL-erroring lookups → **83 total matched, 136 no-match, 65 still erroring** (likely rate-limited)
- **Release-group classification**: 83 matches → **51 studio/EPs, 32 non-studio** (skipped per studio-only rule), 0 errors after retry with longer delays
- **Artist MBIDs**: 31 unique artists resolved via MusicBrainz (retry logic for 503s); Klaus Adamaschek & Shiregreen not found in MusicBrainz
- **Added to Lidarr**: **15 new studio albums** (35 already existed, 0 errors)
- **Deleted from disk**: **33 albums** (32 non-studio + Klaus Adamaschek & Shiregreen) — none were in Lidarr, so no unmonitor needed
- **enrich_in_place.py --apply**: 26,286 scanned, 18 newly tagged, 21,704 resumed, 0 failures
- **Disc tag fix**: Merged `12 Vinyl 01`/`12 Vinyl 02` subfolders for Rhapsody of Fire - Dark Wings of Steel into one folder; all 12 files tagged disc 1+2 of 2

### Keeping the Lidarr DB in sync after library repairs

Deleting/moving folders in a repair leaves Lidarr's `TrackFiles` rows pointing at
paths that no longer exist. Do **not** run a full `RescanFolders` for this: it
walks the whole root and unlinks thousands of valid rows while the audio remains
(measured 23,882 -> 22,074, with 1,803 removed paths still present).

`lidarr_sync.py` removes only rows whose host path is genuinely absent and
unlinks those tracks; every existing row is left alone. Dry-run by default:

```bash
python lidarr_sync.py                 # report stale rows/tracks/albums
python lidarr_sync.py --apply         # backup + one transaction + restart Lidarr
```

`--apply` requires Lidarr stopped; pass `--container <name>` (or set
`LIDARR_CONTAINER`) and it stops/restarts the container for you. Set `LIDARR_DB`
or `LIDARR_CONFIG_PATH` so it can find `lidarr.db`; `LIDARR_MUSIC_ROOT` defaults
to `/mnt/Storage/Music`, `LIDARR_CONTAINER_ROOT` to `/media/Music`.

`unmonitor_non_studio.py` now calls the sync automatically after deleting folders
(set `NO_LIDARR_SYNC=1` to skip). Add the same step after any manual deletion or
move. The script does not delete albums or re-link artists; it only removes stale
file rows. Use the album-identity repair for those.

## Beets Integration

Beets is installed at `/usr/bin/beet` with config at `/home/fkurevija/.config/beets/config.yaml`. Configured for in-place import:
- `copy: no`, `move: no` — files stay at existing paths
- `write: yes` — tags are written to files
- `autotag: yes` with `threshold: 0.90`
- Plugins: musicbrainz, discogs, fetchart, lyrics (Spotify disabled due to invalid credentials)

Scripts created during this session:
- `add_studio_to_lidarr.py` — Adds classified studio/EPs to Lidarr with full artist resource
- `retry_classify.py` — Retries MusicBrainz release-group lookups with 6s delays and 15s backoff on 503
- `lookup_artists.py` / `retry_artists.py` — Resolves artist MBIDs with 20s delays on 503
- `unmonitor_non_studio.py` — Unmonitors non-studio albums in Lidarr and deletes from disk

## References

Detailed documentation for deeper dives:

| Document | Contents |
| -------- | -------- |
| `references/data-files.md` | Schema and lineage for every JSON artifact — which script writes it, which scripts read it, full data flow diagram. |
| `references/language-hints-guide.md` | How to create language hint files, full schema, examples for Hindi/Japanese/Spanish, tips for getting classification right. |

## Design Principles

1. **Config-driven.** One `config.py` module, one `.env` file. No hardcoded paths anywhere.
2. **Language-agnostic.** No baked-in language lists. `langdetect` + optional hint files handle any language.
3. **Phased and incremental.** Each phase builds on the previous. You can stop after any phase and have a useful result.
4. **Auditable.** Every move, merge, and enrichment decision is logged to JSON in `<DATA_DIR>`.
5. **Zero-config happy path.** Clone into your music folder, create a `.env` with `MUSIC_ROOT`, and run.
6. **Rate-limit safe.** All outbound HTTP requests go through a thread-safe per-host rate limiter
   (`pipeline_utils.PerHostRateLimiter`) with a circuit breaker on HTTP 503/429. The `ThreadPoolExecutor`
   in `enrich_in_place.py` is used only for local file I/O (`mutagen` tag reads/writes, `fpcalc`); every
   network call passes through `pipeline_utils.rate_limited_urlopen` which enforces minimum inter-request
   intervals per host and trips a circuit breaker on throttling responses. AcoustID and MusicBrainz
   responses are cached to disk under `DATA_DIR/network_cache/` so resumed runs never re-query.
