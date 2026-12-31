# Playlist Sync

Keep a local music library in sync with playlists from SoundCloud, YouTube, YouTube Music and public Spotify playlists. Review uncertain matches and inspect loudness, peak levels and potential audio problems. Use the app only for material you have permission to download and process.

## Download Playlist Sync 0.7.8 beta

| System | Download | After downloading |
| --- | --- | --- |
| macOS 12 or later, Apple silicon or Intel | [Download for Mac](https://github.com/cutleraging/playlist-sync/releases/download/v0.7.8-beta/Playlist-Sync-0.7.8-macOS.zip) | Unzip and drag Playlist Sync.app to Applications. |
| Windows 10 or 11, x64 | [Download for Windows](https://github.com/cutleraging/playlist-sync/releases/download/v0.7.8-beta/Playlist-Sync-0.7.8-Windows-x64.zip) | Choose **Extract All**, then open Playlist Sync.exe inside the extracted folder. Keep the whole folder together. |

**Back up your library before opening the app.** The Mac app can start syncing on launch. Filename cleanup can change paths used by DJ software. Try an empty folder first.

The Mac app is ad hoc signed and has no Apple notarization. The Windows build is unsigned. Your system may warn you or block launch. See the [installation guide and checksums](docs/releases/0.7.8.md) and the [GitHub release](https://github.com/cutleraging/playlist-sync/releases/tag/v0.7.8-beta).

## Using Playlist Sync

- **[macOS 12 and later](app/README.md)** supports Apple silicon and Intel. Add up to 50 playlist links per folder. The app queues a sync on launch and when you save a playlist. You can prioritize songs or scan an existing folder without editing its audio.
- **[Windows x64](app/windows/README.md)** uses WebView2 and a separate Windows worker. This host uses manual sync and its own review interface. See the [Windows tester guide](app/windows/TESTING.md).
- **[Command line](code/README.md)** uses Bash on macOS. Copy `playlists.example.tsv` to `playlists.tsv` and replace the example with your own links. The desktop app manages a separate configuration.

### Audio and storage

New desktop tracks use AAC-LC in M4A, with a 256 kbps encoding target. Compatible AAC streams can be copied when no adjustment is needed. The default gain adjustment targets −10 LUFS and limits true peak to −2 dBTP. A track can finish quieter to respect the peak ceiling. Re-encoding can lose detail. A successful job keeps the completed file and its quality report without retaining a separate copy of the input. Older backups remain accessible. Existing tracks are not bulk converted.

### Playlist matching

The Mac app reads public Spotify metadata and checks YouTube Music candidates. Ambiguous matches need review. Replacement downloads require approval in the app. The shell Spotify workflow requires explicit approval of each mapping. Service access and format availability vary.

## Source tree and local files

The repository includes source, tests and packaging scripts. Personal playlists, media, account data, run logs, exports, retired scripts and local builds are excluded from Git. Download packaged builds from GitHub Releases.

| Path | Purpose |
| --- | --- |
| `code/sync_v4.sh` | Current parallel downloader and archive manager. |
| `app/` | macOS and Windows desktop hosts, shared web interface, runtime builders, and tester guides. |
| `playlists.tsv` | Editable service, playlist-name, and playlist-URL configuration loaded by `sync_v4.sh`. |
| `code/retry_geo_restricted.sh` | Retries the latest run's geo-restricted queue. |
| `code/normalize_track_metadata.py` | Converts `Artist - Title` M4A names to title-only names and updates MP4 tags. |
| `code/content_dedup.py` | Indexes source IDs/content hashes and materializes existing files into additional genre folders. |
| `code/spotify_playlist.py` | Metadata-only Spotify discovery, review mappings, and approved-source downloads. |
| `code/find_spotify_matches.sh` / `download_spotify_matches.sh` | Discover and download explicitly approved Spotify mappings. |
| `code/find_drm_replacements.sh` / `download_drm_replacements.sh` | Discover and download reviewed YouTube replacements for SoundCloud DRM failures. |
| `code/find_youtube_replacements.sh` / `download_youtube_replacements.sh` | Discover and download reviewed SoundCloud/Bandcamp replacements for unavailable YouTube tracks. |
| `logs/archive.txt` | One de-duplicated global yt-dlp download archive. |
| `.playlist-archives/` | Per-service/per-playlist archives used to avoid concurrent write races. |
| `logs/` | Cumulative logs, run-specific records, and metadata-normalization reports. |
| `rekordbox/` | Rekordbox reconciliation tools. Supply your own XML exports locally. |
| `playlists/<genre>/` | Downloaded `.m4a` files, WAV files, and thumbnails. |
| `logs/youtube_cookies.txt` | Optional Netscape-format cookies; keep private and never commit. |

## Running

Validate before downloading:

```sh
for script in code/*.sh; do bash -n "$script" || exit 1; done
python3 -B -c 'compile(open("code/normalize_track_metadata.py", encoding="utf-8").read(), "normalize_track_metadata.py", "exec")'
python3 -B -c 'compile(open("code/drm_replacements.py", encoding="utf-8").read(), "drm_replacements.py", "exec")'
python3 -B -c 'compile(open("code/youtube_replacements.py", encoding="utf-8").read(), "youtube_replacements.py", "exec")'
python3 -B -c 'compile(open("code/content_dedup.py", encoding="utf-8").read(), "content_dedup.py", "exec")'
python3 -B -c 'compile(open("code/spotify_playlist.py", encoding="utf-8").read(), "spotify_playlist.py", "exec")'
```

Edit `playlists.tsv` to add, remove, or change playlists. Each non-comment row
has three tab-separated fields: `service`, `playlist_name`, and `playlist_url`.
Use `soundcloud`, `youtube-music`, or `spotify` as the service. Blank lines and lines
beginning with `#` are ignored. The default file can be replaced with
`PLAYLIST_CONFIG_FILE=/path/to/playlists.tsv` or `--config /path/to/playlists.tsv`.

Run a bounded job while developing:

```sh
MAX_PARALLEL=1 bash code/sync_v4.sh --playlist "Glass Cafe" --service soundcloud
```

Run the full synchronization with `bash code/sync_v4.sh`. Retry geo-restricted items with `bash code/retry_geo_restricted.sh` after configuring a proxy or VPN.

Normalize an existing library (a dry run is the default):

```sh
python3 -B code/normalize_track_metadata.py --dry-run
python3 -B code/normalize_track_metadata.py --apply
```

The normalizer requires the `mutagen` Python package, preserves audio streams and
other MP4 tags, removes trailing numeric SoundCloud IDs, and writes a manifest under
`logs/metadata-normalization/`. Existing title collisions receive a deterministic
` (2)` suffix rather than being replaced.
Damaged M4A files are reported and left untouched. `sync_v4.sh` and the geo-retry
script run the normalizer automatically; set `NORMALIZE_TRACK_METADATA=0` to disable.

## Tuning and recovery

`MAX_PARALLEL` and `YOUTUBE_MUSIC_MAX_PARALLEL` control playlist workers. `SOUNDCLOUD_MAX_PARALLEL=1` is the safe default. YouTube workers use private snapshots of `YOUTUBE_MUSIC_COOKIE_FILE` because yt-dlp rewrites a `--cookies` file when it exits; the canonical cookie export is left unchanged. When a YouTube Music playlist still returns an error, `YOUTUBE_FRESH_COOKIE_RETRIES=1` makes one additional pass using a fresh `--cookies-from-browser "$YOUTUBE_COOKIE_BROWSER"` extraction. Set it to `0` to disable the second pass, or set `YOUTUBE_FRESH_COOKIE_RETRY_DELAY` to pause before it. `DOWNLOAD_SLEEP_INTERVAL=2` is the default inter-download delay; raise it after rate-limit errors or lower it for a bounded run. `CONCURRENT_FRAGMENTS=4` can speed fragmented media on a reliable connection. `DOWNLOAD_RETRIES`, `FRAGMENT_RETRIES`, and `FILE_ACCESS_RETRIES` control automatic recovery. `GEO_RETRY_ATTEMPTS=1` makes `sync_v4.sh` immediately rerun a SoundCloud playlist after a geo-restriction error; the per-playlist archive means successful tracks are skipped. Set `GEO_RETRY_ATTEMPTS=0` to disable it, and set `YT_DLP_PROXY` when the retry should use a proxy. Override `TARGET_DIRECTORY`, `PLAYLIST_DIRECTORY`, or `LOG_DIRECTORY` only when intentionally isolating a run. By default, downloads go under `playlists/`, the global archive and cookies go under `logs/`, and Rekordbox artifacts go under `rekordbox/`.

Source-aware content deduplication is enabled by default. The index at
`logs/content-dedup/content-index.jsonl` reuses an existing source file and
copies it into each requested genre directory, while strict mode serializes
playlist workers to prevent concurrent first downloads. Set
`CONTENT_DEDUP_ENABLED=0` to disable the behavior or `CONTENT_DEDUP_SERIAL=0`
to retain playlist parallelism with weaker race protection.

Spotify is a metadata/catalog service, not an audio source. Set `SPOTDL_BIN`
when using `service=spotify`; set `SPOTDL_ARGS="--user-auth"` when the
playlist requires a one-time spotDL OAuth login. If Spotify returns
`QUOTA_EXCEEDED`, configure a personal Spotify API client in spotDL's local
config and use a separate cache path; the sync cannot bypass Spotify's API
quota. `sync_v4.sh` writes a run-specific review
manifest and persistent mapping state under `.playlist-archives/`, keeps new
rows `PENDING`, and downloads only rows manually changed to `APPROVED`. The
approved source must be a direct YouTube, SoundCloud track, or Bandcamp
track/album URL. Spotify and actual-source provenance are stored together in
the M4A tags; only the actual source ID enters a yt-dlp archive. The exact
review manifest and approved-download command are printed in the run summary.

SoundCloud DRM failures are recorded in `logs/runs/<run-id>/drm_protected.tsv`. After normal downloads and metadata normalization finish, the sync searches YouTube and writes `drm_replacements.tsv` plus review instructions in that same run directory. Rows with a proposed URL and a `PASS` duration check are automatically marked `APPROVED`; `UNKNOWN` and other non-PASS rows remain `PENDING` for manual review. The sync does not download replacement media automatically. Run `bash code/download_drm_replacements.sh --file logs/runs/<run-id>/drm_replacements.tsv`. The replacement downloader re-validates the edited YouTube URL, reports a final duration comparison, enables Node/EJS challenge solving automatically when available, downloads into the original playlist folder, applies the reviewed SoundCloud title/artist metadata, uses a replacement-only archive, and normalizes the new M4A files. Override `YT_DLP_JS_RUNTIMES` or `YT_DLP_REMOTE_COMPONENTS` when needed. Set `DRM_DISCOVERY_ENABLED=0` to skip the search stage, or adjust `DRM_SEARCH_RESULTS`, `DRM_DURATION_TOLERANCE_SECONDS`, and `DRM_DURATION_TOLERANCE_RATIO` for the review heuristics.

YouTube-unavailable tracks are recorded in `logs/runs/<run-id>/youtube_unavailable.txt`; new entries include the direct original YouTube URL recovered from the yt-dlp error ID, while older four-column entries remain readable. After normal downloads, the sync searches SoundCloud with yt-dlp and Bandcamp's public search page, then writes `youtube_replacements.tsv` and review instructions. Rows show the best candidate from each service, title/artist similarity, and duration checks; a proposed replacement with `replacement_duration_check=PASS` is automatically marked `APPROVED`, while `UNKNOWN` and other non-PASS rows remain `PENDING` for manual review. The sync does not download replacement media automatically. Correct any pending `replacement_url` or `replacement_service` as needed, then run `bash code/download_youtube_replacements.sh --file logs/runs/<run-id>/youtube_replacements.tsv`. The approved downloader re-fetches replacement metadata, repeats the duration check, downloads into the original playlist folder, uses `.playlist-archives/youtube-replacements.txt`, and normalizes the new M4A files. Set `YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED=0` to skip this search stage, or adjust `YOUTUBE_REPLACEMENT_SEARCH_RESULTS`, `YOUTUBE_REPLACEMENT_METADATA_TIMEOUT_SECONDS`, `YOUTUBE_REPLACEMENT_DURATION_TOLERANCE_SECONDS`, and `YOUTUBE_REPLACEMENT_DURATION_TOLERANCE_RATIO`.

The scripts continue past individual item failures, retain resumable `.part` files, write structured failure queues, and return non-zero when an item, playlist, or post-processing step fails. At the end of each sync, the console prints failed-item counts by reason and the DRM replacement steps; the same counts are saved in `logs/runs/<run-id>/failure_reason_summary.txt`. Inspect `logs/runs/<run-id>/error_summary.txt` and the reason summary before retrying.

Files beginning with `._` and `.DS_Store` are macOS metadata, not additional audio files.

`Karaoke` is the canonical folder. The former misspelled collection was merged
on 2026-08-04; six unique tracks were added and 109 alternate encodes were
preserved in `.migration-backups/20260804-karaoke-merge/`. Migration backups
are excluded from normal synchronization and metadata normalization.

## License

Playlist Sync 0.7.8 is available under the [GNU General Public License, version 3](LICENSE), without warranty. Third-party components retain their own licenses. The [source bundle](https://github.com/cutleraging/playlist-sync/releases/download/v0.7.8-beta/Playlist-Sync-0.7.8-sources.zip) includes application code, dependency sources and build instructions.
