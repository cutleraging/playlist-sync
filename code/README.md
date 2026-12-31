# Code

`sync_v4.sh` is the current supported entry point; `sync_v3.sh` is retained for compatibility. It loads service, playlist-name, and playlist-URL rows from the root `playlists.tsv` file, validates the configuration, acquires a run lock, downloads playlists in bounded parallel workers under `playlists/`, writes per-job logs, maintains per-playlist archives, and publishes new archive entries into `logs/archive.txt` after each completed playlist. Use `--config FILE` or `PLAYLIST_CONFIG_FILE` to select another TSV. Spotify rows use spotDL for metadata only and require explicit approval before an independently hosted audio source is downloaded. When a SoundCloud playlist reports a geo restriction, it performs one immediate bounded playlist retry by default; successful tracks already in the per-playlist archive are skipped. Configure `GEO_RETRY_ATTEMPTS=0` to disable this or `YT_DLP_PROXY` to route the attempt through a proxy.

The Spotify helper targets spotDL's v4 `save` operation and writes a `.spotdl`
metadata file before any candidate resolution or download. Keep the executable
selected by `SPOTDL_BIN` pinned in the environment used for a reproducible run;
use `SPOTDL_ARGS="--user-auth"` for a private playlist after completing spotDL's
one-time OAuth login. If the built-in Spotify client reports `QUOTA_EXCEEDED`,
configure a personal Spotify API client in spotDL's local config and use a
separate cache path; this is an upstream API limit, not a mapping failure. The
fixture tests use a fake executable and do not require Spotify credentials.

The TSV columns are `service`, `playlist_name`, and `playlist_url`. Supported
service values are `soundcloud`, `youtube-music`, and `spotify`; blank lines, comments, and
an optional header row are accepted. Playlist names must be safe directory
names, and duplicate names within one service are rejected.

`retry_geo_restricted.sh` reads the latest run pointer in `logs/runs/latest_run.txt` and retries entries from `geo_restricted.txt`. Use `--run-dir` to select a specific run. It shares the same output naming, archive, cookie, proxy, retry, and fragment settings as v4.

`content_dedup.py` maintains the source-aware index used by `sync_v4.sh`.
Before each playlist download, v4 performs a flat-playlist metadata pass,
copies already-indexed source files into the requested genre directory, and
adds their source IDs to the playlist archive. Only sources absent from the
index reach the media download. SHA-256 hashes are retained for keyless files
and same-name collision checks. Strict mode serializes playlist workers so a
new source cannot be downloaded concurrently by two genre playlists; set
`CONTENT_DEDUP_SERIAL=0` only when accepting weaker race protection.

`spotify_playlist.py`, `find_spotify_matches.sh`, and
`download_spotify_matches.sh` implement the Spotify review gate. Discovery
writes run-specific `spotify_matches/*.tsv` evidence and persistent
`.playlist-archives/spotify__*.mappings.tsv` state. Rows are `PENDING` until
manually changed to `APPROVED`; only approved direct YouTube, SoundCloud track,
or Bandcamp track/album URLs are downloaded. Spotify IDs are retained in MP4
provenance and the content index, while only the actual audio-source extractor
ID is written to the per-playlist yt-dlp archive.

`normalize_track_metadata.py` is the title/artist post-processor. It splits the
first ungrouped `Artist - Title` separator, writes `©nam` and `©ART` MP4 tags,
and renames the audio file to `Title.m4a`. Parenthesized separators are retained
as part of a title, and trailing numeric SoundCloud IDs such as `[1911074822]`
are removed. Existing files are never overwritten: collisions use
`Title (2).m4a`, with the artist still stored only in metadata. The default is a
dry run; use `--apply` to change files. Each run writes a JSONL manifest and
summary under `logs/metadata-normalization/` and updates its normalized-path
state; files without an ungrouped separator retain their existing artist tag.
Damaged files are reported and skipped. It requires Python 3 and `mutagen`.

`find_drm_replacements.sh` and `download_drm_replacements.sh` wrap
`drm_replacements.py`. The `discover` command resolves SoundCloud DRM IDs,
searches YouTube for duration-checked candidates, and writes a review TSV with
the original and proposed replacement URLs; `download` re-validates the edited
YouTube URL and only processes rows explicitly marked `APPROVED`. The downloader
enables Node when available and `ejs:github` by default for current YouTube
challenge solving, then applies the reviewed SoundCloud title/artist
metadata before the library normalizer runs. Override `YT_DLP_JS_RUNTIMES` or
`YT_DLP_REMOTE_COMPONENTS` when needed. Validate with `--dry-run` and consider
`--strict-duration` before approving replacement media. An extended DRM queue
row may also supply source title, artist, and duration after the SoundCloud URL;
when SoundCloud blocks its metadata, discovery uses those supplied values to
continue the same YouTube search and review workflow.

`find_youtube_replacements.sh` and `download_youtube_replacements.sh` wrap
`youtube_replacements.py`. A failed YouTube Music playlist gets one fresh
browser-cookie retry first. Items still reporting `Video unavailable` are
written to `youtube_unavailable.txt` with a recovered direct YouTube URL when
possible. The `discover` command searches YouTube first for alternate uploads;
it prefers a candidate whose duration check passes and searches SoundCloud and
Bandcamp only when YouTube has no credible duration-matched candidate. It
writes `youtube_replacements.tsv` with the proposed replacement service and
URL, a separate `youtube_candidate_*` record, fallback candidate fields,
title/artist scores, and duration checks. Review or replace `replacement_url`,
set `replacement_service` to `youtube`, `soundcloud`, or `bandcamp`, and mark
only confirmed rows `APPROVED`; the `download` command re-validates the edited
URL and duration before writing into the original playlist directory. YouTube replacement
validation and downloads use the configured private cookie snapshot or
`YOUTUBE_COOKIE_BROWSER`, along with the same JavaScript/EJS settings as the
DRM replacement workflow. The normal sync stops at this review gate and never
downloads these replacements automatically. Metadata validation uses five
yt-dlp request retries, five-second request pacing, and up to three outer
validation attempts with 5/10/20-second backoff. Permanent
DRM/copyright errors are reported without retrying. Override these settings
with `YOUTUBE_REPLACEMENT_METADATA_RETRIES`,
`YOUTUBE_REPLACEMENT_METADATA_RETRY_SLEEP`,
`YOUTUBE_REPLACEMENT_SLEEP_REQUESTS`,
`YOUTUBE_REPLACEMENT_METADATA_ATTEMPTS`, and
`YOUTUBE_REPLACEMENT_METADATA_RETRY_DELAY_SECONDS`. Download retries remain
bounded and can be tuned with the `YOUTUBE_REPLACEMENT_*_RETRIES` settings; do
not add a hard-coded SoundCloud authorization token. After a partial run, use
`bash code/download_youtube_replacements.sh --file REVIEW.tsv
--retry-failed-file RUN/failed.tsv` to retry only the rows that still failed.

`archive/` contains retired `sync.sh`, `sync_v2.sh`, `sync_windows.sh`, and `Archive.zip`. These files document earlier implementations and should not be used for normal synchronization; they may reference obsolete paths or archive names.

The active Bash entry points are macOS-compatible and resolve the repository root from this directory. Set `TARGET_DIRECTORY` to isolate a test library, `PLAYLIST_DIRECTORY` to override the media root, and `LOG_DIRECTORY` when logs must be stored elsewhere. YouTube jobs copy a valid Netscape cookie export from `logs/youtube_cookies.txt` to a private per-job file because yt-dlp rewrites `--cookies` files on exit; the source export is not modified by the sync. Track normalization runs automatically after downloads; set `NORMALIZE_TRACK_METADATA=0` to opt out. Edit `playlists.tsv` rather than changing playlist entries in `sync_v4.sh`.
