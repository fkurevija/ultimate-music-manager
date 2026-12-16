# MusicBrainz release lookup

Use this when a Lidarr add needs a release MBID (`foreignAlbumId`) and the album has none.

## Query

- Search: `https://musicbrainz.org/ws/2/release/?query=artist:"<artist>" AND release:"<album>"&fmt=json&limit=5`
- Send a User-Agent with app name, version, and a contact address. Generic agents get throttled.
- Stay under 1 request per second. Back off on 503 and SSL EOF responses.
- MusicBrainz is a public read API. It needs no key and does not need certificate verification disabled — unless it is proxied through meta-tronome, which authenticates each request client-side. Include the key via `meta_tronome.proxy_auth_header()` (returns `{"X-API-Key": ...}`); without it the proxy returns 401.

## Matching

- Take an exact, case-insensitive title match first. Accept the first hit only when its artist credit matches the artist.
- Dedupe by MBID before writing to Lidarr.
- Normalize folder names before querying. `_` often stands for `:` ("Precipitate _ Evaporate" is "Precipitate: Evaporate"). Catalog numbers in parentheses, such as "(SICX 171)", break the query. Try with and without a trailing year.
- Lidarr needs both the release MBID and the artist MBID (`foreignArtistId`). An artist without an MBID cannot be added to Lidarr, and its albums cannot be added either.

## Fallback when the exact query misses

Exact `artist AND release` queries miss when the folder carries parenthetical years/editions or special characters (`"Super Trouper (1980)"`, `Floyd …and Out Come the Teeth`, `_` for `:`). Sanitize and retry, then fall back with title scoring:

1. **Sanitize** the album name: strip parenthetical and bracketed content (`(1980)`, `(Remastered)`, `[SICX 171]`), normalize `_` to `:`, and strip common punctuation. Retry `artist:"<artist>" AND release:"<sanitized>"`. A hit here is **high-confidence**.
2. **Fallback by artist or release** when still empty: query `artist:"<artist>"` (limit ~25) or `release:"<album>"` (limit ~25). Do NOT take the first hit — score each candidate by normalized title similarity (lowercase, strip punctuation/parentheticals) plus a small artist-credit bonus, and accept only above ~0.6. These are **low-confidence** matches.
3. **Route by confidence.** High-confidence matches are auto-classified. Low-confidence matches go to a review list: keep the folder, do not delete, do not auto-add to Lidarr — the user confirms the mapping first.

## Retry bookkeeping

- Write three files per run: matches, genuine no-matches, and transient errors.
- Retry only the transient file on the next run. When SSL errors are mixed into the no-match list, the list looks like real misses when most entries were failed requests.
- **A swallowed exception looks like a miss.** If the search catches all errors and returns an empty list, a 401 (missing proxy API key) or network failure produces the same output as 'no match' for every item. Log the exception or re-raise auth/status errors, otherwise a silent auth failure masquerades as a mass naming problem.

## Other providers

- Spotify and Discogs return their own IDs, not MusicBrainz release IDs. Use them to confirm a title exists or to find the right spelling, then search MusicBrainz with that spelling. They cannot feed Lidarr directly.
