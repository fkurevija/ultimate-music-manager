# Release classification: studio vs non-studio

Use this when deciding which releases enter Lidarr, which stay unmonitored, and which leave the library.

## Source of truth, in order

1. **MusicBrainz release group.** `GET https://musicbrainz.org/ws/2/release/<mbid>?inc=release-groups&fmt=json`, then read `release-group.primary-type` and `release-group.secondary-types`.
2. **Lidarr album rows.** Albums Lidarr already tracks carry `albumType` and `secondaryTypes`, taken from the same MusicBrainz data. Read those first, but confirm the field names with one `GET /api/v1/album/<id>` before writing a loop on them.
3. **Folder names and tags.** Evidence only, and only for releases with no MBID.

## Decision table

| Evidence | Class | Action |
|---|---|---|
| primary Album or EP, no secondary types | studio | Keep. EPs stay monitored. |
| primary Single | single | Keep only when no Album or EP with that title exists for the artist; otherwise non-studio. |
| secondary includes Live, Compilation, Remix, DJ-mix, Mixtape/Street, Demo, Soundtrack, Spokenword, Interview, or Audiobook | non-studio | Unmonitor if in Lidarr. Move out of the library only if it has no MBID and is on the reviewed list. |
| primary Broadcast or Other | non-studio | Same as above. |
| Reissue, special edition, or anniversary edition of a studio album (same release group, edition word in the title) | studio | Keep. The release group is the studio album. |
| No MBID, and the folder looks like a compilation, sampler, promo, webcast, or demo | review | List for the user. Do not auto-classify. |
| Folder is a disc subfolder (CD 1, Disc 2, `12 Vinyl 01`) | not an album | Classify the parent album, never the subfolder. |

## Rules

- Title keywords are not a classification. Edition, anniversary, special, live, EP, and single all appear in real studio releases, so a keyword filter removes albums that should stay.
- Name matching can land on a different real album once edition words are stripped. Confirm a match by MBID or track list before unmonitoring anything.
- "Remove" means move to staging. Permanent deletion happens only after the user approves the exact list.
- Classify before any Lidarr add. An add followed by cleanup leaves unmonitored entries to chase later.
- Singles are never deleted. A Single stays on disk even when it is non-studio for Lidarr monitoring — unmonitor it, don't remove the folder.
- Low-confidence name matches go to review, not deletion. A folder matched only by fuzzy similarity (no exact/sanitized MBID) is kept for the user to confirm; do not delete or auto-add it on that match alone.
