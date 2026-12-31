# Spotify Playlist Support Implementation Plan

## Purpose

Add Spotify playlist support without treating Spotify as an audio-download
source. Spotify supplies playlist and track metadata; each track is resolved to
an independently hosted, yt-dlp-supported audio source. New source mappings are
reviewed before download, and accepted mappings remain auditable and reusable.

This directory is an isolated development area. Prototype code, fixtures, and
test output stay here until the implementation passes the acceptance criteria.
Only then should the validated changes be applied to the active scripts in the
parent `code/` directory.

## Safety and scope

- Support `https://open.spotify.com/playlist/...` URLs in the first release.
- Do not extract, decrypt, record, or download Spotify-hosted audio.
- Do not delete local files when tracks disappear from a Spotify playlist.
- Do not edit Rekordbox XML or database files.
- Do not write Spotify credentials, OAuth tokens, cookies, or private URLs to
  shared logs.
- Do not merge Spotify track IDs into the global yt-dlp archive as though they
  were YouTube or SoundCloud extractor IDs.
- Default every newly resolved source mapping to `PENDING`; download only rows
  explicitly changed to `APPROVED`.
- Keep media-path behavior consistent with the current title-only M4A library.

## Development layout

```text
code/spotify-playlist-support/
├── IMPLEMENTATION_PLAN.md
├── prototype/          # New helpers and wrappers under development
├── tests/
│   └── fixtures/       # Synthetic Spotify and resolver responses
└── test-output/        # Isolated manifests, logs, archives, and test audio
```

The active library must never be used as the target during development. Set
`TARGET_DIRECTORY` and `LOG_DIRECTORY` to locations under `test-output/` for
every control-flow or real-download test.

## Recommended architecture

### 1. Spotify metadata adapter

Prototype `prototype/spotify_playlist.py` with a small typed interface that:

1. Validates a Spotify playlist URL and extracts its stable playlist ID.
2. Invokes a configurable `SPOTDL_BIN` to save playlist metadata without
   directly placing audio in the library.
3. Parses track ID, Spotify URL, playlist position, title, artists, album,
   duration, ISRC, availability, and any preloaded candidate URL.
4. Produces deterministic JSONL or TSV output for later stages.
5. Handles pagination, duplicate playlist entries, unavailable tracks, local
   files, and episodes explicitly.

Pin and document the tested spotDL version after a bounded compatibility test.
Use public-playlist access for the first milestone. Add user authentication for
private or owned playlists only after confirming the current Spotify/spotDL
flow, keeping credentials in environment variables or the tool's private cache.

### 2. Candidate resolution and review

Prototype these entry points:

- `prototype/find_spotify_matches.sh`
- `prototype/download_spotify_matches.sh`

Discovery should create a run-specific manifest such as:

```text
logs/runs/<run-id>/spotify_matches.tsv
```

Recommended columns:

```text
status
playlist_name
playlist_position
spotify_track_id
spotify_url
title
artists
album
duration_seconds
isrc
candidate_service
candidate_url
candidate_id
candidate_title
candidate_artist
candidate_duration_seconds
title_score
artist_score
duration_delta_seconds
decision_notes
```

Candidate scoring should compare normalized title, primary and featured
artists, duration, and version markers. Reject or flag live, remix, instrumental,
karaoke, sped-up, slowed, cover, and clean/explicit mismatches unless the
Spotify title indicates the same version. Prefer official artist uploads and
YouTube Topic releases when other evidence is equal.

All new rows start as `PENDING`. A future opt-in automatic policy can be
considered only after match accuracy is measured on representative playlists;
it is not part of the first implementation.

### 3. Persistent mapping state

Persist reviewed mappings separately from run logs, for example:

```text
.playlist-archives/spotify__<playlist-name>.mappings.tsv
```

Key mappings by Spotify track ID. Each accepted record should retain the
Spotify identity, actual audio-source service and ID, candidate URL, approval
time, and resulting relative media path. A later discovery pass may reuse an
unchanged approved mapping. If the resolved source or important metadata
changes, return the row to `PENDING` rather than silently replacing audio.

The `.mappings.tsv` extension deliberately keeps this state out of the existing
global merge of `.playlist-archives/*.txt` yt-dlp archives.

### 4. Approved download path

The approved downloader should reuse the repository's yt-dlp conventions:

- `--ignore-errors` and resumable partial files.
- M4A extraction with embedded metadata and artwork where permitted.
- No overwrites.
- Per-playlist yt-dlp archive using the actual audio-source extractor ID.
- Isolated cookie snapshots for parallel YouTube work.
- Node/EJS challenge settings when configured.
- Run-specific detailed logs and concise console results.

Apply the reviewed Spotify title and artist after download, then run the
existing generic metadata normalizer. Store dual provenance in the file:

- Spotify URL/ID as the catalog identity.
- YouTube, YouTube Music, SoundCloud, or Bandcamp URL as the actual audio
  source.

Never overwrite an unrelated title collision; retain the existing deterministic
numeric suffix behavior.

### 5. Active sync integration

After the prototype is validated, update `code/sync_v4.sh` to:

1. Accept `spotify` in `playlists.tsv` and `--service spotify`.
2. Add Spotify playlist name and URL arrays.
3. Extend service normalization, duplicate validation, filters, and help text.
4. Add `SPOTDL_BIN` and `SPOTIFY_MAX_PARALLEL`, with parallelism defaulting to
   one.
5. Run Spotify discovery separately from direct yt-dlp playlist groups.
6. Download already approved mappings and generate `PENDING` rows for newly
   encountered tracks.
7. Preserve the existing run lock, append locks, exit-status propagation, and
   global archive merge.

Pending review is an expected state, not a script crash. Authentication,
metadata retrieval, malformed state, or approved-download failures remain
operational failures.

### 6. Deduplication and provenance

After the download workflow is stable, update `code/content_dedup.py` to:

- Normalize Spotify track URLs to `spotify:id:<track-id>` source keys.
- Retain both the Spotify identity and the actual audio-source identity.
- Reuse an existing approved file in another requested playlist folder.
- Avoid title-only or artist-title-only equivalence.
- Add only the actual yt-dlp source ID to the local download archive when a
  file is materialized.

The Spotify mapping manifest remains the authoritative link between catalog
identity and downloaded source.

### 7. Reporting and recovery

Add the following categories to the run summary, including zero counts:

- Spotify metadata failure
- Authentication required or failed
- Unsupported local track or episode
- Unavailable Spotify item
- No audio candidate
- Ambiguous candidate
- Pending review
- Approved mapping download failed
- Successfully downloaded
- Already present or reused

At the end of the run, print the exact review manifest and the command that
downloads approved rows. Preserve detailed candidate evidence and errors in the
run directory.

## Files expected to change after prototype validation

- `code/sync_v4.sh`
- `code/content_dedup.py`
- `playlists.tsv`
- `README.md`
- `AGENTS.md`
- `logs/README.md`
- New production Spotify helper and wrapper files promoted from `prototype/`

Do not edit `code/archive/`; it contains historical snapshots.

## Test plan

### Static validation

Run the repository's existing Bash syntax and Python compilation checks, adding
the new Spotify wrappers and Python helper. Confirm `--help` and invalid service
or parallelism handling without network access.

### Fixture tests

Add sanitized fixtures covering:

- A normal playlist with multiple artists.
- Duplicate occurrences of the same Spotify track ID.
- Local tracks and podcast episodes.
- Unavailable or market-restricted items.
- Pagination.
- Exact, ambiguous, wrong-version, and no-result candidates.
- Duration boundaries and missing duration.
- Malformed spotDL output and interrupted resolver execution.
- A changed approved mapping returning to `PENDING`.
- Filename collisions and pre-existing files.

Use a fake `SPOTDL_BIN` for deterministic metadata output and
`YT_DLP_BIN=/usr/bin/true` for the first control-flow smoke tests.

### Isolated integration test

Use a small dedicated Spotify playlist and keep all output below this feature
directory:

```sh
FEATURE_DIRECTORY="$PWD/code/spotify-playlist-support"
TARGET_DIRECTORY="$FEATURE_DIRECTORY/test-output/library" \
LOG_DIRECTORY="$FEATURE_DIRECTORY/test-output/logs" \
MAX_PARALLEL=1 \
bash code/sync_v4.sh --config "$FEATURE_DIRECTORY/tests/fixtures/playlists.tsv" \
    --playlist "Spotify Test" --service spotify
```

Run discovery first and confirm that it creates only `PENDING` mappings. After
manual inspection, approve one row and run the approved downloader. Do not run
a full synchronization as part of development.

### Verification checklist

- The downloaded file is under the isolated playlist folder.
- The filename is title-only and collision-safe.
- Spotify title and artist tags are correct.
- Both Spotify and actual audio-source provenance are retained.
- Only the actual audio-source ID appears in the yt-dlp archive.
- The approved mapping persists across an unchanged rerun.
- An unchanged rerun performs no second download.
- The content index can reuse the accepted file in a second test folder.
- Removing the item from the test playlist does not delete the file.
- Logs and terminal summaries include every Spotify category.
- No credentials, cookie contents, or private tokens appear in logs.

## Acceptance criteria

The feature is ready to promote into the active code path when:

1. A configured `spotify` playlist is recognized by both configuration and CLI
   filters.
2. Discovery produces deterministic, auditable `PENDING` mappings without
   downloading audio.
3. Only explicitly `APPROVED` rows can download.
4. Approved downloads use a separately hosted source and retain dual
   provenance.
5. Reruns are idempotent and removed Spotify entries do not delete local media.
6. Deduplication, metadata normalization, archive merging, locks, and failure
   summaries continue to work for existing services.
7. Static checks, fixture tests, and the isolated one-track real smoke test all
   pass.

## External references

- Spotify playlist items and current policy notes:
  <https://developer.spotify.com/documentation/web-api/reference/get-playlists-items>
- spotDL project and sourcing model:
  <https://github.com/spotDL/spotify-downloader>
- spotDL save, archive, output, and non-deleting sync options:
  <https://spotdl.readthedocs.io/en/latest/usage/>
