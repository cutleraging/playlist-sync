#!/bin/bash

set -uo pipefail

SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)" || exit 1
REPOSITORY_DIRECTORY="$(cd "$SCRIPT_DIRECTORY/.." && pwd -P)" || exit 1
TARGET_DIRECTORY="${TARGET_DIRECTORY:-$REPOSITORY_DIRECTORY}"
LOG_DIRECTORY="${LOG_DIRECTORY:-$TARGET_DIRECTORY/logs}"
RUNS_DIRECTORY="${RUNS_DIRECTORY:-$LOG_DIRECTORY/runs}"
PLAYLIST_DIRECTORY="${PLAYLIST_DIRECTORY:-$TARGET_DIRECTORY/playlists}"
PLAYLIST_ARCHIVE_DIRECTORY="${PLAYLIST_ARCHIVE_DIRECTORY:-$TARGET_DIRECTORY/.playlist-archives}"
# Seed each playlist archive from the canonical global archive and merge new IDs back.
ARCHIVE_FILE="${ARCHIVE_FILE:-$LOG_DIRECTORY/archive.txt}"
RUN_ID="$(date '+%Y%m%dT%H%M%S')-$$"
RUN_DIRECTORY="$RUNS_DIRECTORY/$RUN_ID"
LATEST_RUN_FILE="$RUNS_DIRECTORY/latest_run.txt"

# FULL_LOG and ERROR_LOG are cumulative. Per-run queues and summaries live in
# RUN_DIRECTORY so a filtered run cannot destroy another run's retry state.
FULL_LOG="$LOG_DIRECTORY/full_log.txt"
ERROR_LOG="$LOG_DIRECTORY/error_log.txt"
RUN_FULL_LOG="$RUN_DIRECTORY/full_log.txt"
RUN_ERROR_LOG="$RUN_DIRECTORY/error_log.txt"
ERROR_SUMMARY="$RUN_DIRECTORY/error_summary.txt"
FAILURE_REASON_SUMMARY="$RUN_DIRECTORY/failure_reason_summary.txt"
FAILED_DOWNLOADS_FILE="$RUN_DIRECTORY/failed_downloads.txt"
GEO_RESTRICTED_FILE="$RUN_DIRECTORY/geo_restricted.txt"
YOUTUBE_UNAVAILABLE_FILE="$RUN_DIRECTORY/youtube_unavailable.txt"
DRM_PROTECTED_FILE="$RUN_DIRECTORY/drm_protected.tsv"
CUMULATIVE_ERROR_SUMMARY="$LOG_DIRECTORY/error_summary.txt"
CUMULATIVE_FAILURE_REASON_SUMMARY="$LOG_DIRECTORY/failure_reason_summary.txt"
CUMULATIVE_FAILED_DOWNLOADS_FILE="$LOG_DIRECTORY/failed_downloads.txt"
CUMULATIVE_GEO_RESTRICTED_FILE="$LOG_DIRECTORY/geo_restricted.txt"
CUMULATIVE_YOUTUBE_UNAVAILABLE_FILE="$LOG_DIRECTORY/youtube_unavailable.txt"
CUMULATIVE_DRM_PROTECTED_FILE="$LOG_DIRECTORY/drm_protected.tsv"
SPOTIFY_SUMMARY_FILE="$RUN_DIRECTORY/spotify_summary.tsv"
CUMULATIVE_SPOTIFY_SUMMARY_FILE="$LOG_DIRECTORY/spotify_summary.tsv"

# RUN_LOCK_DIR prevents two full runs from changing shared state at once.
# LOCK_DIR only protects individual appends made by background jobs.
RUN_LOCK_DIR="$TARGET_DIRECTORY/.sync.lockdir"
LOCK_DIR="$TARGET_DIRECTORY/.sync.append.lockdir"
RUN_LOCK_ACQUIRED=0
LATEST_RUN_TEMP=""
SYNC_LOCK_TIMEOUT="${SYNC_LOCK_TIMEOUT:-300}"
APPEND_LOCK_ATTEMPTS="${APPEND_LOCK_ATTEMPTS:-600}"

# This script downloads SoundCloud, YouTube, and YouTube Music playlists into
# folders with the same name under PLAYLIST_DIRECTORY.
#
# Key behavior:
# - Runs playlist downloads with a configurable worker limit; source-aware
#   deduplication uses strict serial mode by default to prevent first-download races.
# - Uses a macOS-compatible directory lock for safe concurrent log writes.
# - Uses a per-playlist download archive to avoid archive file write races.
# - Downloads audio as .m4a with metadata and thumbnails embedded.

YT_DLP_BIN="${YT_DLP_BIN:-yt-dlp}"
APP_YTDLP_WRAPPER="${APP_YTDLP_WRAPPER:-}"
SYNC_STOP_FILE="${SYNC_STOP_FILE:-}"
SPOTDL_BIN="${SPOTDL_BIN:-spotdl}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
NORMALIZE_TRACK_METADATA="${NORMALIZE_TRACK_METADATA:-1}"
UPDATE_YT_DLP="${UPDATE_YT_DLP:-0}"
MAX_PARALLEL="${MAX_PARALLEL:-8}"
SOUNDCLOUD_MAX_PARALLEL="${SOUNDCLOUD_MAX_PARALLEL:-1}"
# YOUTUBE_MAX_PARALLEL remains a compatibility alias for older invocations.
YOUTUBE_MAX_PARALLEL="${YOUTUBE_MAX_PARALLEL:-$MAX_PARALLEL}"
YOUTUBE_MUSIC_MAX_PARALLEL="${YOUTUBE_MUSIC_MAX_PARALLEL:-$YOUTUBE_MAX_PARALLEL}"
SPOTIFY_MAX_PARALLEL="${SPOTIFY_MAX_PARALLEL:-1}"
YT_DLP_PROXY="${YT_DLP_PROXY:-}"
YT_DLP_JS_RUNTIMES="${YT_DLP_JS_RUNTIMES:-}"
YT_DLP_REMOTE_COMPONENTS="${YT_DLP_REMOTE_COMPONENTS:-}"
SOUNDCLOUD_AUTHORIZATION="${SOUNDCLOUD_AUTHORIZATION:-}"
YOUTUBE_COOKIE_FILE="${YOUTUBE_COOKIE_FILE:-$LOG_DIRECTORY/youtube_cookies.txt}"
YOUTUBE_MUSIC_COOKIE_FILE="${YOUTUBE_MUSIC_COOKIE_FILE:-$YOUTUBE_COOKIE_FILE}"
export PLAYLIST_DIRECTORY YOUTUBE_COOKIE_FILE YOUTUBE_MUSIC_COOKIE_FILE
YOUTUBE_COOKIE_BROWSER="${YOUTUBE_COOKIE_BROWSER-chrome}"
OUTPUT_TEMPLATE="${OUTPUT_TEMPLATE:-%(title)s.%(ext)s}"
PLAYLIST_CONFIG_FILE="${PLAYLIST_CONFIG_FILE:-$REPOSITORY_DIRECTORY/playlists.tsv}"
# Source-aware deduplication reuses an existing file in each requested genre
# directory. Strict mode serializes playlist workers so two playlists cannot
# race to download the same new source before the content index is refreshed.
CONTENT_DEDUP_ENABLED="${CONTENT_DEDUP_ENABLED:-1}"
CONTENT_DEDUP_SERIAL="${CONTENT_DEDUP_SERIAL:-1}"
CONTENT_INDEX_FILE="${CONTENT_INDEX_FILE:-$LOG_DIRECTORY/content-dedup/content-index.jsonl}"
CONTENT_INDEX_READY=0
# Retry, fragment, and pacing controls; override for the connection and rate limits.
DOWNLOAD_RETRIES="${DOWNLOAD_RETRIES:-10}"
FRAGMENT_RETRIES="${FRAGMENT_RETRIES:-10}"
FILE_ACCESS_RETRIES="${FILE_ACCESS_RETRIES:-3}"
CONCURRENT_FRAGMENTS="${CONCURRENT_FRAGMENTS:-1}"
DOWNLOAD_SLEEP_INTERVAL="${DOWNLOAD_SLEEP_INTERVAL:-2}"
DOWNLOAD_SOCKET_TIMEOUT="${DOWNLOAD_SOCKET_TIMEOUT:-30}"
# A bounded second pass lets SoundCloud geo-restricted entries retry immediately
# after the containing playlist attempt. Set to 0 to disable this behavior.
GEO_RETRY_ATTEMPTS="${GEO_RETRY_ATTEMPTS:-1}"
GEO_RETRY_DELAY="${GEO_RETRY_DELAY:-0}"
# A failed YouTube Music playlist is retried with a fresh browser-cookie
# extraction before its unavailable items are sent to replacement discovery.
YOUTUBE_FRESH_COOKIE_RETRIES="${YOUTUBE_FRESH_COOKIE_RETRIES:-1}"
YOUTUBE_FRESH_COOKIE_RETRY_DELAY="${YOUTUBE_FRESH_COOKIE_RETRY_DELAY:-0}"
# Search SoundCloud DRM failures after downloads and stop at the review gate.
DRM_DISCOVERY_ENABLED="${DRM_DISCOVERY_ENABLED:-1}"
# Search YouTube first, then SoundCloud and Bandcamp, for items that remain unavailable.
YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED="${YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED:-1}"
REQUESTED_PLAYLIST=""
REQUESTED_SERVICE=""
MATCHED_PLAYLIST=0
soundcloud_playlist_names=()
soundcloud_playlist_urls=()
youtube_music_playlist_names=()
youtube_music_playlist_urls=()
spotify_playlist_names=()
spotify_playlist_urls=()

sync_stop_requested() {
    [ -n "$SYNC_STOP_FILE" ] && [ -f "$SYNC_STOP_FILE" ]
}

if [ -z "$YT_DLP_JS_RUNTIMES" ] && command -v node >/dev/null 2>&1; then
    YT_DLP_JS_RUNTIMES="node"
fi

#------------------------------------------------------------------------------
# with_lock
# Run a command while holding a bounded macOS-compatible directory lock.
# Arguments:
#   $@ = command to run while the lock is held
#------------------------------------------------------------------------------
with_lock() {
    local attempts=0
    local lock_pid

    while ! mkdir "$LOCK_DIR" 2>/dev/null; do
        lock_pid=""
        if [ -f "$LOCK_DIR/pid" ]; then
            lock_pid="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
            case "$lock_pid" in
                ''|*[!0-9]*) ;;
                *)
                    if ! kill -0 "$lock_pid" 2>/dev/null; then
                        rm -f "$LOCK_DIR/pid" 2>/dev/null || true
                        rmdir "$LOCK_DIR" 2>/dev/null || true
                        continue
                    fi
                    ;;
            esac
        elif [ "$attempts" -ge 10 ]; then
            rmdir "$LOCK_DIR" 2>/dev/null || true
            continue
        fi
        if [ "$attempts" -ge "$APPEND_LOCK_ATTEMPTS" ]; then
            echo "Timed out waiting for append lock: $LOCK_DIR" >&2
            return 1
        fi
        attempts=$((attempts + 1))
        sleep 0.1
    done

    if ! printf '%s\n' "$$" > "$LOCK_DIR/pid"; then
        rmdir "$LOCK_DIR" 2>/dev/null || true
        return 1
    fi

    "$@"
    local status=$?
    rm -f "$LOCK_DIR/pid" 2>/dev/null || true
    rmdir "$LOCK_DIR" 2>/dev/null
    return "$status"
}

#------------------------------------------------------------------------------
# acquire_run_lock
# Prevent concurrent runs from truncating state or sharing playlist archives.
# A dead owner PID is treated as a stale lock and recovered automatically.
#------------------------------------------------------------------------------
acquire_run_lock() {
    local waited=0
    local lock_pid

    while ! mkdir "$RUN_LOCK_DIR" 2>/dev/null; do
        lock_pid=""
        if [ -f "$RUN_LOCK_DIR/pid" ]; then
            lock_pid="$(cat "$RUN_LOCK_DIR/pid" 2>/dev/null || true)"
        fi

        case "$lock_pid" in
            ''|*[!0-9]*)
                ;;
            *)
                if ! kill -0 "$lock_pid" 2>/dev/null; then
                    rm -f "$RUN_LOCK_DIR/pid" 2>/dev/null
                    rmdir "$RUN_LOCK_DIR" 2>/dev/null || true
                    continue
                fi
                ;;
        esac

        if [ "$waited" -ge "$SYNC_LOCK_TIMEOUT" ]; then
            echo "Timed out waiting for active sync lock: $RUN_LOCK_DIR" >&2
            return 1
        fi
        waited=$((waited + 1))
        sleep 1
    done

    if ! printf '%s\n' "$$" > "$RUN_LOCK_DIR/pid"; then
        rmdir "$RUN_LOCK_DIR" 2>/dev/null || true
        return 1
    fi
    RUN_LOCK_ACQUIRED=1
    return 0
}

#------------------------------------------------------------------------------
# cleanup
# Release locks and stop child jobs on normal exit or interruption.
#------------------------------------------------------------------------------
cleanup() {
    local status=$?
    local child_pid
    local child_pids

    trap - EXIT INT TERM HUP

    child_pids="$(jobs -pr 2>/dev/null || true)"
    for child_pid in $child_pids; do
        kill "$child_pid" 2>/dev/null || true
    done
    for child_pid in $child_pids; do
        wait "$child_pid" 2>/dev/null || true
    done

    if [ -n "$LATEST_RUN_TEMP" ]; then
        rm -f "$LATEST_RUN_TEMP" 2>/dev/null || true
    fi
    rm -f "$LOCK_DIR/pid" 2>/dev/null || true
    rmdir "$LOCK_DIR" 2>/dev/null || true
    if [ "$RUN_LOCK_ACQUIRED" -eq 1 ]; then
        rm -f "$RUN_LOCK_DIR/pid" 2>/dev/null || true
        rmdir "$RUN_LOCK_DIR" 2>/dev/null || true
    fi

    exit "$status"
}

#------------------------------------------------------------------------------
# _append_line
# Append a single line to a file.
# Arguments:
#   $1 = file path
#   $2 = line to append
#------------------------------------------------------------------------------
_append_line() {
    local file_path="$1"
    local line="$2"
    printf '%s\n' "$line" >> "$file_path"
}

#------------------------------------------------------------------------------
# _append_file
# Append one file into another.
# Arguments:
#   $1 = destination file
#   $2 = source file
#------------------------------------------------------------------------------
_append_file() {
    local dest_file="$1"
    local src_file="$2"
    cat "$src_file" >> "$dest_file"
}

#------------------------------------------------------------------------------
# log_message
# Write a timestamped message to stdout and append it to the full log safely.
#------------------------------------------------------------------------------
log_message() {
    local message="$(date): [$RUN_ID] $1"
    echo "$message"
    if ! with_lock _append_line "$FULL_LOG" "$message"; then
        echo "Unable to append to $FULL_LOG" >&2
        return 1
    fi
    if ! with_lock _append_line "$RUN_FULL_LOG" "$message"; then
        echo "Unable to append to $RUN_FULL_LOG" >&2
        return 1
    fi
}

die() {
    echo "Error: $*" >&2
    exit 1
}

validate_positive_integer() {
    case "$1" in
        ''|*[!0-9]*) return 1 ;;
    esac
    [ "$1" -ge 1 ]
}

validate_nonnegative_integer() {
    case "$1" in
        ''|*[!0-9]*) return 1 ;;
    esac
    [ "$1" -ge 0 ]
}

validate_playlist_name() {
    case "$1" in
        ''|.|..|*/*|*\\*|*[[:cntrl:]]*) return 1 ;;
    esac
}

validate_playlist_url() {
    case "$1" in
        http://*|https://*) ;;
        *) return 1 ;;
    esac
    case "$1" in
        *[[:cntrl:]]*) return 1 ;;
    esac
}

resolve_yt_dlp() {
    if [ "$UPDATE_YT_DLP" = "1" ]; then
        command -v "$PYTHON_BIN" >/dev/null 2>&1 || die "Python interpreter not found: $PYTHON_BIN"
        echo "Updating yt-dlp with $PYTHON_BIN..."
        "$PYTHON_BIN" -m pip install --upgrade "yt-dlp[default]" || die "yt-dlp update failed"
    fi

    if [ -x "$YT_DLP_BIN" ]; then
        return 0
    fi
    if command -v "$YT_DLP_BIN" >/dev/null 2>&1; then
        YT_DLP_BIN="$(command -v "$YT_DLP_BIN")"
        return 0
    fi
    die "yt-dlp not found. Install it or set YT_DLP_BIN; use --update-yt-dlp to update it explicitly."
}

resolve_spotdl() {
    if [ -x "$SPOTDL_BIN" ]; then
        return 0
    fi
    if command -v "$SPOTDL_BIN" >/dev/null 2>&1; then
        SPOTDL_BIN="$(command -v "$SPOTDL_BIN")"
        return 0
    fi
    die "spotDL not found. Install it or set SPOTDL_BIN; Spotify discovery cannot proceed without metadata access."
}

#------------------------------------------------------------------------------
# normalize_downloaded_tracks
# Make new and existing M4A files title-only and update embedded title/artist
# tags. The Python utility skips damaged files and writes a run-local manifest.
#------------------------------------------------------------------------------
normalize_downloaded_tracks() {
    local normalizer="$SCRIPT_DIRECTORY/normalize_track_metadata.py"
    local report_directory="$RUN_DIRECTORY/metadata-normalization"
    local normalizer_output

    [ "$NORMALIZE_TRACK_METADATA" = "1" ] || return 0
    [ -f "$normalizer" ] || {
        log_message "Track normalizer not found: $normalizer"
        return 1
    }
    command -v "$PYTHON_BIN" >/dev/null 2>&1 || {
        log_message "Python interpreter not found for track normalization: $PYTHON_BIN"
        return 1
    }

    log_message "Normalizing M4A filenames and title/artist metadata..."
    if normalizer_output="$("$PYTHON_BIN" -B "$normalizer" --root "$TARGET_DIRECTORY" --apply --report-dir "$report_directory" --quiet 2>&1)"; then
        log_message "Track normalization completed: $normalizer_output"
        return 0
    fi
    log_message "Track normalization failed: $normalizer_output"
    return 1
}

#------------------------------------------------------------------------------
# build_content_index
# Build the source-aware index used to reuse existing files across genre
# folders. The index is rebuilt at run start so stale paths and tags cannot
# silently direct a copy operation to the wrong file.
#------------------------------------------------------------------------------
content_dedup_helper() {
    printf '%s/content_dedup.py' "$SCRIPT_DIRECTORY"
}

build_content_index() {
    local index_output
    local helper

    [ "$CONTENT_DEDUP_ENABLED" = "1" ] || return 0
    helper="$(content_dedup_helper)"
    [ -f "$helper" ] || {
        log_message "Content deduplication helper not found: $helper"
        return 1
    }
    command -v "$PYTHON_BIN" >/dev/null 2>&1 || {
        log_message "Python interpreter not found for content deduplication: $PYTHON_BIN"
        return 1
    }
    if ! index_output="$("$PYTHON_BIN" -B "$helper" build \
        --root "$TARGET_DIRECTORY" \
        --index "$CONTENT_INDEX_FILE" 2>&1)"; then
        log_message "Unable to build content index: $index_output"
        return 1
    fi
    CONTENT_INDEX_READY=1
    log_message "Content deduplication index ready: $index_output"
    return 0
}

refresh_content_index_for_playlist() {
    local playlist_directory="$1"
    local index_output
    local helper

    [ "$CONTENT_DEDUP_ENABLED" = "1" ] || return 0
    [ "$CONTENT_INDEX_READY" -eq 1 ] || return 0
    helper="$(content_dedup_helper)"
    if ! index_output="$("$PYTHON_BIN" -B "$helper" refresh \
        --root "$TARGET_DIRECTORY" \
        --index "$CONTENT_INDEX_FILE" \
        --directory "$playlist_directory" 2>&1)"; then
        log_message "Unable to refresh content index for $playlist_directory: $index_output"
        return 1
    fi
    log_message "Content index refreshed for $playlist_directory: $index_output"
    return 0
}

#------------------------------------------------------------------------------
# print_usage
# Show command-line usage for playlist filtering.
#------------------------------------------------------------------------------
print_usage() {
    echo "Usage: $0 [--config FILE] [--playlist NAME] [--service soundcloud|youtube|youtube-music|spotify] [--update-yt-dlp]"
    echo "Playlist configuration defaults to $PLAYLIST_CONFIG_FILE. TSV columns: service, playlist_name, playlist_url."
    echo "Blank lines and lines beginning with # are ignored; service values are soundcloud, youtube-music, or spotify."
    echo "Logs default to LOG_DIRECTORY=TARGET_DIRECTORY/logs; override TARGET_DIRECTORY for an isolated library."
    echo "M4A filenames and title/artist tags are normalized after each run; set NORMALIZE_TRACK_METADATA=0 to disable."
    echo "Source-aware content deduplication is enabled by default; existing files are copied into matching genre folders instead of re-downloaded."
    echo "Set CONTENT_DEDUP_ENABLED=0 to disable it or CONTENT_DEDUP_SERIAL=0 to retain playlist parallelism with weaker race protection."
    echo "SoundCloud geo errors trigger GEO_RETRY_ATTEMPTS immediate playlist retries (default: 1)."
    echo "YouTube failures retry with fresh browser cookies; set YOUTUBE_FRESH_COOKIE_RETRIES=0 to disable."
    echo "SoundCloud DRM errors trigger a YouTube replacement review queue; set DRM_DISCOVERY_ENABLED=0 to disable."
    echo "Remaining YouTube-unavailable items trigger SoundCloud/Bandcamp replacement review; set YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED=0 to disable."
    echo "Spotify uses spotDL for metadata and a review-gated independently hosted audio source; set SPOTDL_BIN, SPOTDL_ARGS, and SPOTIFY_MAX_PARALLEL as needed."
    echo "Examples:"
    echo "  $0"
    echo "  $0 --config /path/to/playlists.tsv"
    echo "  $0 --playlist \"Glass Cafe\""
    echo "  $0 --playlist \"Glass Cafe\" --service soundcloud"
    echo "  $0 --playlist \"Amapiano\" --service youtube-music"
    echo "  $0 --playlist \"Spotify Test\" --service spotify"
    echo "  GEO_RETRY_ATTEMPTS=2 YT_DLP_PROXY=socks5://127.0.0.1:1080 $0 --service soundcloud"
    echo "  UPDATE_YT_DLP=1 $0 --playlist \"Glass Cafe\""
}

#------------------------------------------------------------------------------
# normalize_string
# Trim leading/trailing whitespace and lowercase a string for comparisons.
#------------------------------------------------------------------------------
normalize_string() {
    local value="$1"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    printf '%s' "$value" | tr '[:upper:]' '[:lower:]'
}

#------------------------------------------------------------------------------
# trim_string
# Trim leading and trailing whitespace without changing letter case.
#------------------------------------------------------------------------------
trim_string() {
    local value="$1"

    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    printf '%s' "$value"
}

#------------------------------------------------------------------------------
# playlist_entry_exists
# Return success when a service already contains a case-insensitive playlist
# name. Names are checked per service because the same output folder can be
# intentionally populated from both SoundCloud and YouTube Music.
#------------------------------------------------------------------------------
playlist_entry_exists() {
    local service="$1"
    local playlist_name="$2"
    local existing_name
    local normalized_name

    normalized_name="$(normalize_string "$playlist_name")"
    case "$service" in
        SoundCloud)
            if [ "${#soundcloud_playlist_names[@]}" -gt 0 ]; then
                for existing_name in "${soundcloud_playlist_names[@]}"; do
                    [ "$(normalize_string "$existing_name")" = "$normalized_name" ] && return 0
                done
            fi
            ;;
        "YouTube Music")
            if [ "${#youtube_music_playlist_names[@]}" -gt 0 ]; then
                for existing_name in "${youtube_music_playlist_names[@]}"; do
                    [ "$(normalize_string "$existing_name")" = "$normalized_name" ] && return 0
                done
            fi
            ;;
        Spotify)
            if [ "${#spotify_playlist_names[@]}" -gt 0 ]; then
                for existing_name in "${spotify_playlist_names[@]}"; do
                    [ "$(normalize_string "$existing_name")" = "$normalized_name" ] && return 0
                done
            fi
            ;;
    esac
    return 1
}

#------------------------------------------------------------------------------
# append_playlist_entry
# Add one validated row to the service-specific arrays used by the workers.
#------------------------------------------------------------------------------
append_playlist_entry() {
    local service="$1"
    local playlist_name="$2"
    local playlist_url="$3"

    if playlist_entry_exists "$service" "$playlist_name"; then
        die "Duplicate playlist name for $service in $PLAYLIST_CONFIG_FILE: $playlist_name"
    fi

    case "$service" in
        SoundCloud)
            soundcloud_playlist_names[${#soundcloud_playlist_names[@]}]="$playlist_name"
            soundcloud_playlist_urls[${#soundcloud_playlist_urls[@]}]="$playlist_url"
            ;;
        "YouTube Music")
            youtube_music_playlist_names[${#youtube_music_playlist_names[@]}]="$playlist_name"
            youtube_music_playlist_urls[${#youtube_music_playlist_urls[@]}]="$playlist_url"
            ;;
        Spotify)
            spotify_playlist_names[${#spotify_playlist_names[@]}]="$playlist_name"
            spotify_playlist_urls[${#spotify_playlist_urls[@]}]="$playlist_url"
            ;;
        *)
            die "Unsupported playlist service: $service"
            ;;
    esac
}

#------------------------------------------------------------------------------
# load_playlist_config
# Read service, playlist_name, and playlist_url rows from a TSV file. Blank
# lines and comments are ignored; a header row is optional. The parser avoids
# eval so playlist values remain data when they are passed to yt-dlp.
#------------------------------------------------------------------------------
load_playlist_config() {
    local config_file="$1"
    local line_number=0
    local data_rows=0
    local line=""
    local tab
    local service_field=""
    local playlist_name_field=""
    local playlist_url_field=""
    local extra_field=""
    local normalized_service

    [ -f "$config_file" ] || die "Playlist configuration file not found: $config_file"
    [ -r "$config_file" ] || die "Playlist configuration file is not readable: $config_file"
    tab="$(printf '\t')"

    while IFS= read -r line || [ -n "$line" ]; do
        line_number=$((line_number + 1))
        line="${line%$'\r'}"
        line="$(trim_string "$line")"
        case "$line" in
            ''|\#*) continue ;;
        esac

        case "$line" in
            *"$tab"*"$tab"*"$tab"*)
                die "Playlist configuration line $line_number has more than three tab-separated fields: $config_file"
                ;;
            *"$tab"*"$tab"*) ;;
            *)
                die "Playlist configuration line $line_number must contain service, playlist_name, and playlist_url separated by tabs: $config_file"
                ;;
        esac

        service_field=""
        playlist_name_field=""
        playlist_url_field=""
        extra_field=""
        IFS="$tab" read -r service_field playlist_name_field playlist_url_field extra_field <<< "$line"
        service_field="$(trim_string "$service_field")"
        playlist_name_field="$(trim_string "$playlist_name_field")"
        playlist_url_field="$(trim_string "$playlist_url_field")"

        [ -z "$extra_field" ] || die "Playlist configuration line $line_number has more than three fields: $config_file"

        if [ "$data_rows" -eq 0 ] &&
            [ "$(normalize_string "$service_field")" = "service" ] &&
            [ "$(normalize_string "$playlist_name_field")" = "playlist_name" ] &&
            { [ "$(normalize_string "$playlist_url_field")" = "playlist_url" ] || [ "$(normalize_string "$playlist_url_field")" = "url" ]; }; then
            continue
        fi

        case "$(normalize_string "$service_field")" in
            soundcloud|sc)
                normalized_service="SoundCloud"
                ;;
            youtube|yt|youtube-music|youtube_music|ytmusic|music)
                normalized_service="YouTube Music"
                ;;
            spotify|sp)
                normalized_service="Spotify"
                ;;
            *)
                die "Invalid service on playlist configuration line $line_number: $service_field (use soundcloud, youtube-music, or spotify)"
                ;;
        esac

        validate_playlist_name "$playlist_name_field" || die "Unsafe playlist name on configuration line $line_number: $playlist_name_field"
        validate_playlist_url "$playlist_url_field" || die "Invalid playlist URL on configuration line $line_number: $playlist_url_field"
        append_playlist_entry "$normalized_service" "$playlist_name_field" "$playlist_url_field"
        data_rows=$((data_rows + 1))
    done < "$config_file"

    [ "$data_rows" -gt 0 ] || die "Playlist configuration contains no playlist rows: $config_file"
}

#------------------------------------------------------------------------------
# is_netscape_cookie_file
# Return success when a cookie file looks like a yt-dlp-compatible Netscape file.
#------------------------------------------------------------------------------
is_netscape_cookie_file() {
    local cookie_file="$1"

    [ -f "$cookie_file" ] || return 1

    awk -F '\t' '
        BEGIN { valid = 1 }
        /^#HttpOnly_/ || (/^[^#]/ && !/^[[:space:]]*$/) {
            if (NF != 7 || $2 !~ /^(TRUE|FALSE)$/ || $4 !~ /^(TRUE|FALSE)$/ ||
                ($5 != "" && $5 !~ /^[0-9]+(\.[0-9]+)?$/)) {
                valid = 0
            } else {
                records++
            }
            next
        }
        /^[[:space:]]*$/ || /^#/ { next }
        { valid = 0 }
        END { exit (valid && records > 0) ? 0 : 1 }
    ' "$cookie_file"
}

# yt-dlp saves a --cookies file when each process exits. Give each background
# playlist worker its own snapshot so concurrent YouTube jobs cannot truncate
# or rewrite the canonical cookie export while another worker is loading it.
copy_cookie_file_for_job() {
    local source_file="$1"
    local destination_file="$2"

    cp "$source_file" "$destination_file" || return 1
    chmod 600 "$destination_file" || return 1
}

#------------------------------------------------------------------------------
# playlist_matches_filter
# Return success when the playlist should run under the current filter.
#------------------------------------------------------------------------------
playlist_matches_filter() {
    local playlist_name="$1"

    [ -z "$REQUESTED_PLAYLIST" ] && return 0
    [ "$(normalize_string "$playlist_name")" = "$(normalize_string "$REQUESTED_PLAYLIST")" ]
}

#------------------------------------------------------------------------------
# service_matches_filter
# Return success when the service should run under the current filter.
#------------------------------------------------------------------------------
service_matches_filter() {
    local service_name="$1"
    local normalized_requested
    local normalized_service

    [ -z "$REQUESTED_SERVICE" ] && return 0

    normalized_requested="$(normalize_string "$REQUESTED_SERVICE")"
    normalized_service="$(normalize_string "$service_name")"

    case "$normalized_requested" in
        soundcloud|sc)
            [ "$normalized_service" = "soundcloud" ]
            ;;
        youtube|yt|youtube-music|youtube_music|ytmusic|music)
            [ "$normalized_service" = "youtube music" ]
            ;;
        spotify|sp)
            [ "$normalized_service" = "spotify" ]
            ;;
        *)
            [ "$normalized_service" = "$normalized_requested" ]
            ;;
    esac
}

#------------------------------------------------------------------------------
# append_job_log
# Append the contents of a temporary per-job log file into the full log safely.
#------------------------------------------------------------------------------
append_job_log() {
    local job_log="$1"

    [ -f "$job_log" ] || return 0
    with_lock _append_file "$FULL_LOG" "$job_log" || return 1
    with_lock _append_file "$RUN_FULL_LOG" "$job_log"
}

#------------------------------------------------------------------------------
# append_error_log
# Append the contents of a temporary per-job error log into the error log safely.
#------------------------------------------------------------------------------
append_error_log() {
    local job_error_log="$1"

    [ -f "$job_error_log" ] || return 0
    with_lock _append_file "$ERROR_LOG" "$job_error_log" || return 1
    with_lock _append_file "$RUN_ERROR_LOG" "$job_error_log" || return 1
}

#------------------------------------------------------------------------------
# append_failed_downloads
# Append the contents of a temporary failed-download report into the shared file.
#------------------------------------------------------------------------------
append_failed_downloads() {
    local job_failed_log="$1"

    [ -f "$job_failed_log" ] || return 0
    with_lock _append_file "$FAILED_DOWNLOADS_FILE" "$job_failed_log"
}

#------------------------------------------------------------------------------
# append_geo_restricted
# Append the contents of a temporary geo-restricted report into the shared file.
#------------------------------------------------------------------------------
append_geo_restricted() {
    local job_geo_log="$1"

    [ -f "$job_geo_log" ] || return 0
    with_lock _append_file "$GEO_RESTRICTED_FILE" "$job_geo_log"
}

#------------------------------------------------------------------------------
# append_youtube_unavailable
# Append the contents of a temporary unavailable-video report into the shared file.
#------------------------------------------------------------------------------
append_youtube_unavailable() {
    local job_unavailable_log="$1"

    [ -f "$job_unavailable_log" ] || return 0
    with_lock _append_file "$YOUTUBE_UNAVAILABLE_FILE" "$job_unavailable_log"
}

#------------------------------------------------------------------------------
# append_drm_protected
# Append structured SoundCloud DRM IDs for the post-sync YouTube search stage.
#------------------------------------------------------------------------------
append_drm_protected() {
    local job_drm_log="$1"

    [ -f "$job_drm_log" ] || return 0
    with_lock _append_file "$DRM_PROTECTED_FILE" "$job_drm_log"
}

#------------------------------------------------------------------------------
# archive_name_for_playlist
# Return a filesystem-safe archive name for one service/playlist pair.
#------------------------------------------------------------------------------
archive_name_for_playlist() {
    local service="$1"
    local name="$2"
    local archive_name

    archive_name="$(printf '%s__%s' "$service" "$name" | tr '[:upper:]' '[:lower:]')"
    archive_name="$(printf '%s' "$archive_name" | sed 's/[^[:alnum:]._-][^[:alnum:]._-]*/_/g; s/^_*//; s/_*$//')"
    printf '%s.txt' "$archive_name"
}

_merge_archive() {
    local destination="$1"
    local source="$2"
    local temporary_file="${destination}.tmp.$$"
    local merge_status=0

    [ -f "$source" ] || return 0
    if [ -f "$destination" ]; then
        cat "$destination" "$source" 2>/dev/null | sort -u > "$temporary_file" || merge_status=$?
    else
        cat "$source" 2>/dev/null | sort -u > "$temporary_file" || merge_status=$?
    fi
    if [ "$merge_status" -ne 0 ]; then
        rm -f "$temporary_file" 2>/dev/null || true
        return 1
    fi
    if ! mv "$temporary_file" "$destination"; then
        rm -f "$temporary_file" 2>/dev/null || true
        return 1
    fi
}

initialize_playlist_archive() {
    local playlist_archive_file="$1"

    with_lock _merge_archive "$playlist_archive_file" "$ARCHIVE_FILE" || return 1
}

merge_playlist_archives_into_global() {
    local playlist_archive_file

    for playlist_archive_file in "$PLAYLIST_ARCHIVE_DIRECTORY"/*.txt; do
        [ -f "$playlist_archive_file" ] || continue
        case "${playlist_archive_file##*/}" in
            ._*) continue ;;
        esac
        [ "$playlist_archive_file" = "$ARCHIVE_FILE" ] && continue
        with_lock _merge_archive "$ARCHIVE_FILE" "$playlist_archive_file" || return 1
    done
}

#------------------------------------------------------------------------------
# parse_job_log_for_failures
# Extract verbose error details and a failed-download list from a yt-dlp job log.
# Arguments:
#   $1 = service label
#   $2 = playlist name
#   $3 = playlist URL
#   $4 = job log path
#   $5 = verbose error log path
#   $6 = failed downloads path
#   $7 = geo-restricted path
#   $8 = youtube unavailable path
#   $9 = SoundCloud DRM queue path
#------------------------------------------------------------------------------
parse_job_log_for_failures() {
    local service="$1"
    local playlist_name="$2"
    local playlist_url="$3"
    local job_log="$4"
    local job_error_log="$5"
    local job_failed_log="$6"
    local job_geo_log="$7"
    local job_unavailable_log="$8"
    local job_drm_log="$9"

    # Desktop workers overlap console output. Their final structured events
    # retain each source's own identity and metadata, including successful retries.
    if [ -n "$APP_YTDLP_WRAPPER" ] && "$PYTHON_BIN" -B "$SCRIPT_DIRECTORY/download_failures.py" \
        "$service" "$playlist_name" "$playlist_url" "$job_log" \
        "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log"; then
        return 0
    fi

    awk \
        -v service="$service" \
        -v playlist_name="$playlist_name" \
        -v playlist_url="$playlist_url" \
        -v error_file="$job_error_log" \
        -v failed_file="$job_failed_log" \
        -v geo_file="$job_geo_log" \
        -v unavailable_file="$job_unavailable_log" \
        -v drm_file="$job_drm_log" '
function trim(value) {
    sub(/^[[:space:]]+/, "", value)
    sub(/[[:space:]]+$/, "", value)
    return value
}

function current_label() {
    if (track_title != "") {
        return track_title
    }
    if (track_source != "") {
        return track_source
    }
    return playlist_name
}

function youtube_direct_url(error_text, fallback, candidate_id) {
    candidate_id = error_text
    if (candidate_id ~ /\[youtube\] [A-Za-z0-9_-]+:/) {
        sub(/^.*\[youtube\] /, "", candidate_id)
        sub(/:.*/, "", candidate_id)
        if (length(candidate_id) == 11 && candidate_id ~ /^[A-Za-z0-9_-]+$/) {
            return "https://www.youtube.com/watch?v=" candidate_id
        }
    }
    if (fallback ~ /^https?:\/\/(www\.)?(youtube\.com|music\.youtube\.com|m\.youtube\.com|youtu\.be)\//) {
        return fallback
    }
    return ""
}

BEGIN {
    item_label = "playlist"
    track_title = ""
    track_source = playlist_url
}

/^\[download\] Downloading item [0-9]+ of [0-9]+$/ {
    item_label = $4 " of " $6
    track_title = ""
    track_source = playlist_url
    next
}

/^\[track\] / {
    track_line = substr($0, 9)
    delete parts
    split_count = split(track_line, parts, / \|\| /)
    track_title = trim(parts[1])

    if (split_count > 1) {
        track_source = trim(parts[2])
    }
    next
}

/Extracting URL: / {
    track_source = $0
    sub(/^.*Extracting URL: /, "", track_source)
    track_source = trim(track_source)
    next
}

/^ERROR: / {
    error_message = substr($0, 8)
    failed_song = current_label()
    if (service == "SoundCloud" && tolower(error_message) ~ /drm protected/ && match(error_message, /\[soundcloud\] [0-9]+:/)) {
        soundcloud_id = substr(error_message, RSTART + 13, RLENGTH - 14)
        failed_song = "SoundCloud track " soundcloud_id
        drm_source = playlist_url
        if (tolower(track_source) ~ /^https?:\/\/(www\.)?soundcloud\.com\// && tolower(track_source) !~ /\/sets\//) {
            drm_source = track_source
        }
        track_source = playlist_url
        print playlist_name "\t" soundcloud_id "\t" drm_source >> drm_file
    }
    is_geo_restricted = (tolower(error_message) ~ /geo restriction/ || tolower(error_message) ~ /not available from your location/)
    is_youtube_unavailable = (service == "YouTube Music" && tolower(error_message) ~ /video unavailable/)
    original_youtube_url = ""
    if (is_youtube_unavailable) {
        original_youtube_url = youtube_direct_url(error_message, track_source)
    }

    print "Playlist: " playlist_name >> error_file
    print "Service: " service >> error_file
    print "Item: " item_label >> error_file
    print "Song: " failed_song >> error_file
    print "Source: " track_source >> error_file
    if (original_youtube_url != "") {
        print "YouTube URL: " original_youtube_url >> error_file
    }
    print "Error: " error_message >> error_file
    print "" >> error_file

    print playlist_name " | " failed_song " | " track_source " | " error_message >> failed_file

    if (is_geo_restricted) {
        print playlist_name "\t" failed_song "\t" track_source "\t" error_message >> geo_file
    }

    if (is_youtube_unavailable) {
        print playlist_name "\t" failed_song "\t" original_youtube_url "\t" track_source "\t" error_message >> unavailable_file
    }
}
' "$job_log"
}

#------------------------------------------------------------------------------
# run_download
# Run a single playlist download, capture per-job logs, and merge them safely.
# Arguments:
#   $1 = service label (e.g. SoundCloud, YouTube Music)
#   $2 = playlist name
#   $3 = playlist URL
#   $4... = extra yt-dlp arguments
#------------------------------------------------------------------------------
run_download() {
    local service="$1"
    local name="$2"
    local url="$3"
    shift 3

    local job_log
    local job_error_log
    local job_failed_log
    local job_geo_log
    local job_unavailable_log
    local job_drm_log
    local job_content_entries=""
    local job_content_plan=""
    local job_content_archive=""
    local job_content_log=""
    local job_attempt_log
    local previous_attempt_log
    local playlist_archive_file
    local download_status
    local tee_status
    local retry_download_status
    local retry_tee_status
    local fresh_cookie_retry_count=0
    local fresh_retry_download_status
    local fresh_retry_tee_status
    local skip_cookie_arg
    local cmd_arg
    local geo_retry_count=0
    local parse_status=0
    local postprocess_status=0
    local content_prepare_output
    local content_preflight_status
    local job_cookie_file=""
    local -a pipeline_status
    local -a extra_args
    local -a cmd
    local -a fresh_cmd
    local -a content_preflight_cmd

    if ! validate_playlist_name "$name"; then
        log_message "Refusing unsafe playlist directory name: $name"
        return 1
    fi

    job_log="$(mktemp "$RUN_DIRECTORY/job-log.XXXXXX")" || return 1
    job_error_log="$(mktemp "$RUN_DIRECTORY/job-error.XXXXXX")" || { rm -f "$job_log"; return 1; }
    job_failed_log="$(mktemp "$RUN_DIRECTORY/job-failed.XXXXXX")" || { rm -f "$job_log" "$job_error_log"; return 1; }
    job_geo_log="$(mktemp "$RUN_DIRECTORY/job-geo.XXXXXX")" || { rm -f "$job_log" "$job_error_log" "$job_failed_log"; return 1; }
    job_unavailable_log="$(mktemp "$RUN_DIRECTORY/job-unavailable.XXXXXX")" || {
        rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log"
        return 1
    }
    job_drm_log="$(mktemp "$RUN_DIRECTORY/job-drm.XXXXXX")" || {
        rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log"
        return 1
    }
    if [ "$CONTENT_DEDUP_ENABLED" = "1" ] && [ "$CONTENT_INDEX_READY" -eq 1 ]; then
        if ! mkdir -p "$RUN_DIRECTORY/content-dedup"; then
            log_message "Unable to create content-dedup run directory for $name"
            rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log"
            return 1
        fi
        job_content_entries="$(mktemp "$RUN_DIRECTORY/content-dedup/entries.XXXXXX")" || {
            rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log"
            return 1
        }
        job_content_plan="$(mktemp "$RUN_DIRECTORY/content-dedup/plan.XXXXXX")" || {
            rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log" "$job_content_entries"
            return 1
        }
        job_content_archive="$(mktemp "$RUN_DIRECTORY/content-dedup/archive.XXXXXX")" || {
            rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log" "$job_content_entries" "$job_content_plan"
            return 1
        }
        job_content_log="$(mktemp "$RUN_DIRECTORY/content-dedup/materialize.XXXXXX")" || {
            rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log" "$job_content_entries" "$job_content_plan" "$job_content_archive"
            return 1
        }
    fi
    job_attempt_log=""
    previous_attempt_log=""
    playlist_archive_file="$PLAYLIST_ARCHIVE_DIRECTORY/$(archive_name_for_playlist "$service" "$name")"
    extra_args=("$@")

    if ! mkdir -p "$PLAYLIST_DIRECTORY/$name" || ! touch "$playlist_archive_file" || ! initialize_playlist_archive "$playlist_archive_file"; then
        log_message "Unable to initialize output or archive for $service playlist: $name"
        rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log" "$job_content_entries" "$job_content_plan" "$job_content_archive" "$job_content_log"
        return 1
    fi
    log_message "Synchronizing $service playlist: $name ($url)"

    cmd=(
        "$YT_DLP_BIN"
        --ignore-errors
        --no-abort-on-error
        --yes-playlist
        --continue
        --no-overwrites
        --format "bestaudio/best"
        --extract-audio
        --audio-format "m4a"
        --audio-quality 0
        --add-metadata
        --replace-in-metadata "title" "\s+\[[0-9]{6,}\]$" ""
        # The embed-thumbnail postprocessor handles supported image formats.
        # Forced JPEG conversion fails before download for some SoundCloud art.
        --embed-thumbnail
        --newline
        --retries "$DOWNLOAD_RETRIES"
        --fragment-retries "$FRAGMENT_RETRIES"
        --file-access-retries "$FILE_ACCESS_RETRIES"
        --concurrent-fragments "$CONCURRENT_FRAGMENTS"
        --socket-timeout "$DOWNLOAD_SOCKET_TIMEOUT"
        --retry-sleep "http:exp=1:30"
        --sleep-interval "$DOWNLOAD_SLEEP_INTERVAL"
        --geo-bypass
        --download-archive "$playlist_archive_file"
        --print "before_dl:[track] %(title)s || %(webpage_url)s"
        --output "$PLAYLIST_DIRECTORY/$name/$OUTPUT_TEMPLATE"
    )

    if [ "${APP_NO_YTDLP_CONFIG:-0}" = "1" ]; then
        cmd+=(--ignore-config)
    fi

    if [ -n "$YT_DLP_PROXY" ]; then
        cmd+=(--proxy "$YT_DLP_PROXY")
    fi

    if [ "$service" = "SoundCloud" ] && [ -n "$SOUNDCLOUD_AUTHORIZATION" ]; then
        cmd+=(--add-header "Authorization: $SOUNDCLOUD_AUTHORIZATION")
    fi

    # Account cookies are scoped to the selected service. Never use a YouTube
    # session for SoundCloud or pass a SoundCloud token to YouTube requests.
    if [ "$service" = "SoundCloud" ]; then
        if [ -n "${SOUNDCLOUD_COOKIE_FILE:-}" ] && is_netscape_cookie_file "$SOUNDCLOUD_COOKIE_FILE"; then
            cmd+=(--cookies "$SOUNDCLOUD_COOKIE_FILE")
        elif [ -n "${SOUNDCLOUD_COOKIE_BROWSER:-}" ]; then
            cmd+=(--cookies-from-browser "$SOUNDCLOUD_COOKIE_BROWSER")
        fi
    fi

    if [ -n "$YT_DLP_JS_RUNTIMES" ]; then
        cmd+=(--js-runtimes "$YT_DLP_JS_RUNTIMES")
    fi

    if [ -n "$YT_DLP_REMOTE_COMPONENTS" ]; then
        cmd+=(--remote-components "$YT_DLP_REMOTE_COMPONENTS")
    fi

    if [ "$service" = "YouTube Music" ]; then
        if is_netscape_cookie_file "$YOUTUBE_MUSIC_COOKIE_FILE"; then
            job_cookie_file="$(mktemp "$RUN_DIRECTORY/job-cookies.XXXXXX")" || {
                log_message "Unable to create an isolated YouTube cookie snapshot for $name"
                rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log" "$job_content_entries" "$job_content_plan" "$job_content_archive" "$job_content_log"
                return 1
            }
            if ! copy_cookie_file_for_job "$YOUTUBE_MUSIC_COOKIE_FILE" "$job_cookie_file"; then
                log_message "Unable to copy the YouTube cookie file for $name"
                rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log" "$job_cookie_file" "$job_content_entries" "$job_content_plan" "$job_content_archive" "$job_content_log"
                return 1
            fi
            cmd+=(--cookies "$job_cookie_file")
        elif [ -f "$YOUTUBE_MUSIC_COOKIE_FILE" ]; then
            log_message "Ignoring invalid Netscape cookie file: $YOUTUBE_MUSIC_COOKIE_FILE"
            if [ -n "$YOUTUBE_COOKIE_BROWSER" ]; then
                log_message "Falling back to cookies from browser: $YOUTUBE_COOKIE_BROWSER"
                cmd+=(--cookies-from-browser "$YOUTUBE_COOKIE_BROWSER")
            fi
        elif [ -n "$YOUTUBE_COOKIE_BROWSER" ]; then
            log_message "Cookie file not found; using cookies from browser: $YOUTUBE_COOKIE_BROWSER"
            cmd+=(--cookies-from-browser "$YOUTUBE_COOKIE_BROWSER")
        else
            log_message "No YouTube cookie source configured"
        fi
    fi

    # Flat-playlist metadata lets the content index identify an existing
    # source before yt-dlp starts a media download. Matching files are copied
    # into this genre directory and their source IDs are added to the local
    # archive, so the main playlist pass skips them. A failed preflight falls
    # back to the normal playlist download to preserve coverage.
    if [ "$CONTENT_DEDUP_ENABLED" = "1" ] && [ "$CONTENT_INDEX_READY" -eq 1 ]; then
        content_preflight_cmd=(
            "${cmd[@]}"
            --flat-playlist
            --dump-json
            --no-download-archive
            --no-warnings
            "${extra_args[@]}"
            "$url"
        )
        if "${content_preflight_cmd[@]}" > "$job_content_entries" 2>> "$job_log"; then
            if content_prepare_output="$("$PYTHON_BIN" -B "$(content_dedup_helper)" prepare \
                --root "$TARGET_DIRECTORY" \
                --index "$CONTENT_INDEX_FILE" \
                --entries "$job_content_entries" \
                --target-dir "$PLAYLIST_DIRECTORY/$name" \
                --service "$service" \
                --playlist "$name" \
                --output-plan "$job_content_plan" \
                --archive-out "$job_content_archive" \
                --log "$job_content_log" 2>&1)"; then
                log_message "Content deduplication prepared $name: $content_prepare_output"
            else
                log_message "Content deduplication preparation failed for $name: $content_prepare_output"
            fi
            # A partial preparation can still have materialized some files.
            # Publish those successful source IDs before the direct fallback
            # so yt-dlp does not download the copies a second time.
            if [ -s "$job_content_archive" ] && ! with_lock _merge_archive "$playlist_archive_file" "$job_content_archive"; then
                log_message "Unable to publish reused source IDs to $playlist_archive_file"
                postprocess_status=1
            fi
        else
            content_preflight_status=$?
            log_message "Content deduplication preflight failed for $name (status $content_preflight_status); using direct playlist download"
        fi
    fi

    cmd+=("${extra_args[@]}" "$url")
    if [ -n "$APP_YTDLP_WRAPPER" ]; then
        cmd[0]="$APP_YTDLP_WRAPPER"
    fi

    job_attempt_log="$(mktemp "$RUN_DIRECTORY/job-attempt.XXXXXX")" || {
        rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log" "$job_cookie_file" "$job_content_entries" "$job_content_plan" "$job_content_archive" "$job_content_log"
        return 1
    }
    APP_PLAYLIST_NAME="$name" YT_DLP_REAL_BIN="$YT_DLP_BIN" "${cmd[@]}" 2>&1 | tee "$job_attempt_log"
    pipeline_status=("${PIPESTATUS[@]}")
    download_status="${pipeline_status[0]:-1}"
    tee_status="${pipeline_status[1]:-1}"
    if [ "$tee_status" -ne 0 ]; then
        download_status=1
    fi
    if ! cat "$job_attempt_log" >> "$job_log"; then
        postprocess_status=1
    fi

    # A stale exported cookie file can make an otherwise valid YouTube Music
    # item appear unavailable. Extract the browser cookies again for a final
    # playlist pass. The current attempt log becomes authoritative for queues;
    # the combined job log still retains both attempts for diagnosis.
    while ! sync_stop_requested && [ "$service" = "YouTube Music" ] && \
        [ "$fresh_cookie_retry_count" -lt "$YOUTUBE_FRESH_COOKIE_RETRIES" ] && \
        [ -n "$YOUTUBE_COOKIE_BROWSER" ] && \
        { [ "$download_status" -ne 0 ] || grep -Eiq '^ERROR: ' "$job_attempt_log"; }; do
        fresh_cookie_retry_count=$((fresh_cookie_retry_count + 1))
        if [ "$YOUTUBE_FRESH_COOKIE_RETRY_DELAY" -gt 0 ]; then
            sleep "$YOUTUBE_FRESH_COOKIE_RETRY_DELAY"
        fi
        log_message "Retrying failed YouTube Music playlist with fresh cookies from browser: $name (attempt $fresh_cookie_retry_count/$YOUTUBE_FRESH_COOKIE_RETRIES; browser=$YOUTUBE_COOKIE_BROWSER)"
        fresh_cmd=()
        skip_cookie_arg=0
        for cmd_arg in "${cmd[@]}"; do
            if [ "$skip_cookie_arg" -eq 1 ]; then
                skip_cookie_arg=0
                continue
            fi
            case "$cmd_arg" in
                --cookies|--cookies-from-browser)
                    skip_cookie_arg=1
                    continue
                    ;;
            esac
            fresh_cmd+=("$cmd_arg")
        done
        # yt-dlp accepts options after the URL; keeping this as a new argument
        # avoids touching the canonical cookie export or the first command.
        fresh_cmd+=(--cookies-from-browser "$YOUTUBE_COOKIE_BROWSER")
        previous_attempt_log="$job_attempt_log"
        job_attempt_log="$(mktemp "$RUN_DIRECTORY/job-attempt.XXXXXX")" || {
            log_message "Unable to create fresh-cookie retry log for YouTube Music playlist: $name"
            postprocess_status=1
            job_attempt_log="$previous_attempt_log"
            break
        }
        APP_PLAYLIST_NAME="$name" YT_DLP_REAL_BIN="$YT_DLP_BIN" "${fresh_cmd[@]}" 2>&1 | tee "$job_attempt_log"
        pipeline_status=("${PIPESTATUS[@]}")
        fresh_retry_download_status="${pipeline_status[0]:-1}"
        fresh_retry_tee_status="${pipeline_status[1]:-1}"
        if [ "$fresh_retry_tee_status" -ne 0 ]; then
            fresh_retry_download_status=1
        fi
        if ! cat "$job_attempt_log" >> "$job_log"; then
            postprocess_status=1
        fi
        rm -f "$previous_attempt_log"
        download_status="$fresh_retry_download_status"
    done

    # A playlist-level retry is the safest immediate retry available here:
    # SoundCloud geo failures can occur before yt-dlp exposes a direct track URL.
    # The per-playlist archive makes the second pass skip successful tracks.
    while [ "$service" = "SoundCloud" ] && \
        [ "$geo_retry_count" -lt "$GEO_RETRY_ATTEMPTS" ] && \
        grep -Eiq 'ERROR: \[soundcloud\].*(geo restriction|not available from your location)' "$job_attempt_log"; do
        geo_retry_count=$((geo_retry_count + 1))
        if [ "$GEO_RETRY_DELAY" -gt 0 ]; then
            sleep "$GEO_RETRY_DELAY"
        fi
        log_message "Immediately retrying geo-restricted SoundCloud playlist: $name (attempt $geo_retry_count/$GEO_RETRY_ATTEMPTS)"
        previous_attempt_log="$job_attempt_log"
        job_attempt_log="$(mktemp "$RUN_DIRECTORY/job-attempt.XXXXXX")" || {
            log_message "Unable to create immediate geo-retry log for SoundCloud playlist: $name"
            postprocess_status=1
            job_attempt_log="$previous_attempt_log"
            break
        }
        APP_PLAYLIST_NAME="$name" YT_DLP_REAL_BIN="$YT_DLP_BIN" "${cmd[@]}" 2>&1 | tee "$job_attempt_log"
        pipeline_status=("${PIPESTATUS[@]}")
        retry_download_status="${pipeline_status[0]:-1}"
        retry_tee_status="${pipeline_status[1]:-1}"
        if [ "$retry_tee_status" -ne 0 ]; then
            retry_download_status=1
        fi
        if ! cat "$job_attempt_log" >> "$job_log"; then
            postprocess_status=1
        fi
        rm -f "$previous_attempt_log"
        download_status="$retry_download_status"
    done

    parse_job_log_for_failures \
        "$service" \
        "$name" \
        "$url" \
        "$job_attempt_log" \
        "$job_error_log" \
        "$job_failed_log" \
        "$job_geo_log" \
        "$job_unavailable_log" \
        "$job_drm_log"
    parse_status=$?

    # Refresh after every playlist, including a preflight fallback. Direct
    # downloads made after a failed metadata pass must be visible to the next
    # serial worker or the same source could be fetched twice.
    if [ "$CONTENT_DEDUP_ENABLED" = "1" ] && [ "$CONTENT_INDEX_READY" -eq 1 ] && \
        ! refresh_content_index_for_playlist "$PLAYLIST_DIRECTORY/$name"; then
        postprocess_status=1
    fi

    append_job_log "$job_log" || postprocess_status=1
    append_error_log "$job_error_log" || postprocess_status=1
    append_failed_downloads "$job_failed_log" || postprocess_status=1
    append_geo_restricted "$job_geo_log" || postprocess_status=1
    append_youtube_unavailable "$job_unavailable_log" || postprocess_status=1
    append_drm_protected "$job_drm_log" || postprocess_status=1
    # Publish completed archive entries before the next worker is launched.
    with_lock _merge_archive "$ARCHIVE_FILE" "$playlist_archive_file" || postprocess_status=1

    if [ "$download_status" -ne 0 ]; then
        log_message "yt-dlp failed for $service playlist: $name (status $download_status)"
    elif [ "$parse_status" -ne 0 ] || [ "$postprocess_status" -ne 0 ]; then
        log_message "Post-processing failed for $service playlist: $name"
    else
        log_message "Finished $service playlist: $name"
    fi

    rm -f "$job_log" "$job_error_log" "$job_failed_log" "$job_geo_log" "$job_unavailable_log" "$job_drm_log" "$job_attempt_log" "$job_cookie_file" "$job_content_entries" "$job_content_plan" "$job_content_archive" "$job_content_log"

    if [ "$download_status" -ne 0 ]; then
        return "$download_status"
    fi
    if [ "$parse_status" -ne 0 ]; then
        return "$parse_status"
    fi
    return "$postprocess_status"
}

#------------------------------------------------------------------------------
# wait_for_available_slot
# Block until the number of active background jobs is below the requested limit.
# This avoids wait -n so it works with the default Bash 3.2 on macOS.
#------------------------------------------------------------------------------
wait_for_available_slot() {
    local max_parallel="$1"

    while [ "$(jobs -rp | wc -l | tr -d ' ')" -ge "$max_parallel" ]; do
        sleep 1
    done
}

#------------------------------------------------------------------------------
# run_playlist_group
# Start downloads for a playlist array in parallel and wait for them to finish.
# Arguments:
#   $1 = service label
#   $2 = name of playlist names array
#   $3 = name of playlist URLs array
#   $4 = max parallel downloads for the group
#   $5... = extra yt-dlp arguments
#------------------------------------------------------------------------------
run_playlist_group() {
    local service="$1"
    local names_var="$2"
    local urls_var="$3"
    local max_parallel="$4"
    shift 4

    local names_len
    local urls_len
    local group_status=0
    local job_pid
    local i
    local group_matches=0
    local playlist_name
    local playlist_url
    local effective_max_parallel="$max_parallel"
    local -a job_pids=()
    eval "names_len=\${#${names_var}[@]}"
    eval "urls_len=\${#${urls_var}[@]}"

    if [ "$names_len" -ne "$urls_len" ]; then
        log_message "Playlist configuration mismatch for $service: $names_len names, $urls_len URLs"
        return 1
    fi

    if sync_stop_requested; then
        log_message "Stop requested; not starting $service playlists."
        return 0
    fi

    if ! service_matches_filter "$service"; then
        log_message "Skipping $service downloads because of the service filter: $REQUESTED_SERVICE"
        return 0
    fi

    if [ "$CONTENT_DEDUP_ENABLED" = "1" ] && [ "$CONTENT_DEDUP_SERIAL" = "1" ]; then
        effective_max_parallel=1
        log_message "Starting $service downloads with MAX_PARALLEL=1 (source-aware content deduplication serial mode)..."
    else
        log_message "Starting $service downloads with MAX_PARALLEL=$max_parallel..."
    fi

    for ((i = 0; i < names_len; i++)); do
        if sync_stop_requested; then
            log_message "Stop requested; remaining $service playlists were not started."
            break
        fi
        eval "playlist_name=\${${names_var}[${i}]}"
        eval "playlist_url=\${${urls_var}[${i}]}"

        if ! playlist_matches_filter "$playlist_name"; then
            continue
        fi

        group_matches=1
        MATCHED_PLAYLIST=1
        wait_for_available_slot "$effective_max_parallel"
        run_download "$service" "$playlist_name" "$playlist_url" "$@" &
        job_pids+=("$!")
    done

    if [ "$group_matches" -eq 0 ]; then
        if [ -n "$REQUESTED_PLAYLIST" ]; then
            log_message "No matching $service playlist found for filter: $REQUESTED_PLAYLIST"
        fi
        return 0
    fi

    for job_pid in "${job_pids[@]}"; do
        if ! wait "$job_pid"; then
            group_status=1
        fi
    done

    return "$group_status"
}

#------------------------------------------------------------------------------
# run_spotify_playlist
# Discover one Spotify playlist, preserve its review-gated mapping state, and
# download only rows explicitly marked APPROVED. Spotify mappings and summary
# files are kept outside the yt-dlp archive merge.
#------------------------------------------------------------------------------
run_spotify_playlist() {
    local name="$1"
    local url="$2"
    local archive_filename
    local archive_stem
    local playlist_archive_file
    local mapping_file
    local manifest_file
    local summary_file
    local spotify_directory="$RUN_DIRECTORY/spotify_matches"
    local discovery_status=0
    local download_status=0
    local helper_status=0

    if ! validate_playlist_name "$name"; then
        log_message "Refusing unsafe Spotify playlist directory name: $name"
        return 1
    fi
    archive_filename="$(archive_name_for_playlist "spotify" "$name")"
    archive_stem="${archive_filename%.txt}"
    playlist_archive_file="$PLAYLIST_ARCHIVE_DIRECTORY/$archive_filename"
    mapping_file="$PLAYLIST_ARCHIVE_DIRECTORY/${archive_stem}.mappings.tsv"
    manifest_file="$spotify_directory/${archive_stem}.tsv"
    summary_file="$spotify_directory/${archive_stem}.summary.tsv"

    if ! mkdir -p "$spotify_directory" "$PLAYLIST_DIRECTORY/$name" || \
        ! touch "$playlist_archive_file" || \
        ! initialize_playlist_archive "$playlist_archive_file"; then
        log_message "Unable to initialize Spotify output or archive: $name"
        return 1
    fi

    log_message "Discovering Spotify playlist metadata: $name ($url)"
    "$SCRIPT_DIRECTORY/find_spotify_matches.sh" \
        --run-dir "$spotify_directory" \
        --playlist-name "$name" \
        --playlist-url "$url" \
        --output "$manifest_file" \
        --mapping-file "$mapping_file" \
        --summary "$summary_file" \
        --spotdl "$SPOTDL_BIN" \
        --yt-dlp "$YT_DLP_BIN"
    discovery_status=$?
    if [ "$discovery_status" -ne 0 ]; then
        log_message "Spotify metadata discovery failed for $name; review $spotify_directory"
    fi

    if [ -f "$mapping_file" ]; then
        log_message "Downloading previously approved Spotify mappings for $name"
        "$SCRIPT_DIRECTORY/download_spotify_matches.sh" \
            --file "$mapping_file" \
            --target-directory "$TARGET_DIRECTORY" \
            --playlist-directory "$PLAYLIST_DIRECTORY" \
            --playlist-name "$name" \
            --archive-file "$playlist_archive_file" \
            --summary "$summary_file" \
            --run-dir "$spotify_directory" \
            --content-index "$CONTENT_INDEX_FILE" \
            --yt-dlp "$YT_DLP_BIN"
        download_status=$?
        if [ "$download_status" -ne 0 ]; then
            log_message "Approved Spotify mapping download failed for $name; review $summary_file"
        fi
    fi

    if [ "$CONTENT_DEDUP_ENABLED" = "1" ] && [ "$CONTENT_INDEX_READY" -eq 1 ] && \
        ! refresh_content_index_for_playlist "$PLAYLIST_DIRECTORY/$name"; then
        helper_status=1
    fi

    if [ -f "$manifest_file" ]; then
        log_message "Spotify review manifest for $name: $manifest_file"
        log_message "Approve rows in $mapping_file, then run: PLAYLIST_DIRECTORY=\"$PLAYLIST_DIRECTORY\" bash \"$SCRIPT_DIRECTORY/download_spotify_matches.sh\" --file \"$mapping_file\" --target-directory \"$TARGET_DIRECTORY\" --playlist-directory \"$PLAYLIST_DIRECTORY\" --playlist-name \"$name\" --archive-file \"$playlist_archive_file\" --summary \"$summary_file\" --run-dir \"$spotify_directory\" --yt-dlp \"$YT_DLP_BIN\""
    fi

    if [ "$discovery_status" -ne 0 ] || [ "$download_status" -ne 0 ] || [ "$helper_status" -ne 0 ]; then
        return 1
    fi
    return 0
}

#------------------------------------------------------------------------------
# run_spotify_playlist_group
# Run Spotify playlist jobs with an independent, conservative concurrency
# limit. Review state is keyed by Spotify track ID and never enters archive.txt
# unless an actual audio source is materialized.
#------------------------------------------------------------------------------
run_spotify_playlist_group() {
    local names_len
    local urls_len
    local group_status=0
    local job_pid
    local i
    local group_matches=0
    local playlist_name
    local playlist_url
    local effective_max_parallel="$SPOTIFY_MAX_PARALLEL"
    local -a job_pids=()

    eval "names_len=\${#spotify_playlist_names[@]}"
    eval "urls_len=\${#spotify_playlist_urls[@]}"
    if [ "$names_len" -ne "$urls_len" ]; then
        log_message "Playlist configuration mismatch for Spotify: $names_len names, $urls_len URLs"
        return 1
    fi
    [ "$names_len" -gt 0 ] || return 0
    if ! service_matches_filter "Spotify"; then
        log_message "Skipping Spotify downloads because of the service filter: $REQUESTED_SERVICE"
        return 0
    fi

    for ((i = 0; i < names_len; i++)); do
        eval "playlist_name=\${spotify_playlist_names[${i}]}"
        if playlist_matches_filter "$playlist_name"; then
            group_matches=1
            MATCHED_PLAYLIST=1
        fi
    done
    if [ "$group_matches" -eq 0 ] && [ -n "$REQUESTED_PLAYLIST" ]; then
        log_message "No matching Spotify playlist found for filter: $REQUESTED_PLAYLIST"
        return 0
    fi

    resolve_spotdl
    if [ "$CONTENT_DEDUP_ENABLED" = "1" ] && [ "$CONTENT_DEDUP_SERIAL" = "1" ]; then
        effective_max_parallel=1
        log_message "Starting Spotify downloads with SPOTIFY_MAX_PARALLEL=1 (source-aware content deduplication serial mode)..."
    else
        log_message "Starting Spotify downloads with SPOTIFY_MAX_PARALLEL=$SPOTIFY_MAX_PARALLEL..."
    fi

    for ((i = 0; i < names_len; i++)); do
        eval "playlist_name=\${spotify_playlist_names[${i}]}"
        eval "playlist_url=\${spotify_playlist_urls[${i}]}"
        if ! playlist_matches_filter "$playlist_name"; then
            continue
        fi
        eval "playlist_url=\${spotify_playlist_urls[${i}]}"
        wait_for_available_slot "$effective_max_parallel"
        run_spotify_playlist "$playlist_name" "$playlist_url" &
        job_pids+=("$!")
    done

    for job_pid in "${job_pids[@]}"; do
        if ! wait "$job_pid"; then
            group_status=1
        fi
    done
    return "$group_status"
}

# Aggregate all per-playlist Spotify counters while retaining explicit zero
# rows for every review/reporting category.
aggregate_spotify_summaries() {
    local summary_directory="$RUN_DIRECTORY/spotify_matches"
    local temporary_summary="${SPOTIFY_SUMMARY_FILE}.tmp"
    local summary_file
    local -a summary_files

    mkdir -p "$summary_directory" || return 1
    summary_files=()
    for summary_file in "$summary_directory"/*.summary.tsv; do
        [ -f "$summary_file" ] || continue
        case "${summary_file##*/}" in
            ._*) continue ;;
        esac
        summary_files[${#summary_files[@]}]="$summary_file"
    done
    if [ "${#summary_files[@]}" -eq 0 ]; then
        summary_files=(/dev/null)
    fi
    awk -F '\t' '
BEGIN {
    category[1] = "Spotify metadata failure"
    category[2] = "Authentication required or failed"
    category[3] = "Unsupported local track or episode"
    category[4] = "Unavailable Spotify item"
    category[5] = "No audio candidate"
    category[6] = "Ambiguous candidate"
    category[7] = "Pending review"
    category[8] = "Approved mapping download failed"
    category[9] = "Successfully downloaded"
    category[10] = "Already present or reused"
}
FNR == 1 { next }
NF >= 2 { counts[$1] += $2 }
END {
    print "category\tcount"
    for (category_index = 1; category_index <= 10; category_index++) {
        print category[category_index] "\t" (counts[category[category_index]] + 0)
    }
}
' "${summary_files[@]}" > "$temporary_summary" 2>/dev/null || return 1
    if ! mv "$temporary_summary" "$SPOTIFY_SUMMARY_FILE"; then
        rm -f "$temporary_summary" 2>/dev/null || true
        return 1
    fi
}

# Playlist rows are loaded from PLAYLIST_CONFIG_FILE after command-line parsing.
# Parse optional filters before starting downloads.
while [ "$#" -gt 0 ]; do
    case "$1" in
        --config)
            if [ "$#" -lt 2 ]; then
                echo "Missing value for --config"
                print_usage
                exit 1
            fi
            PLAYLIST_CONFIG_FILE="$2"
            shift 2
            ;;
        --playlist)
            if [ "$#" -lt 2 ]; then
                echo "Missing value for --playlist"
                print_usage
                exit 1
            fi
            REQUESTED_PLAYLIST="$2"
            shift 2
            ;;
        --service)
            if [ "$#" -lt 2 ]; then
                echo "Missing value for --service"
                print_usage
                exit 1
            fi
            REQUESTED_SERVICE="$2"
            shift 2
            ;;
        --update-yt-dlp)
            UPDATE_YT_DLP=1
            shift
            ;;
        -h|--help)
            print_usage
            exit 0
            ;;
        *)
            if [ -z "$REQUESTED_PLAYLIST" ]; then
                REQUESTED_PLAYLIST="$1"
                shift
            else
                echo "Unknown argument: $1"
                print_usage
                exit 1
            fi
            ;;
    esac
done

load_playlist_config "$PLAYLIST_CONFIG_FILE"

case "$UPDATE_YT_DLP" in
    0|1) ;;
    *) die "UPDATE_YT_DLP must be 0 or 1" ;;
esac

case "$NORMALIZE_TRACK_METADATA" in
    0|1) ;;
    *) die "NORMALIZE_TRACK_METADATA must be 0 or 1" ;;
esac

case "$DRM_DISCOVERY_ENABLED" in
    0|1) ;;
    *) die "DRM_DISCOVERY_ENABLED must be 0 or 1" ;;
esac

case "$YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED" in
    0|1) ;;
    *) die "YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED must be 0 or 1" ;;
esac

case "$CONTENT_DEDUP_ENABLED" in
    0|1) ;;
    *) die "CONTENT_DEDUP_ENABLED must be 0 or 1" ;;
esac

case "$CONTENT_DEDUP_SERIAL" in
    0|1) ;;
    *) die "CONTENT_DEDUP_SERIAL must be 0 or 1" ;;
esac

for parallel_limit in \
    "$MAX_PARALLEL" \
    "$SOUNDCLOUD_MAX_PARALLEL" \
    "$YOUTUBE_MAX_PARALLEL" \
    "$YOUTUBE_MUSIC_MAX_PARALLEL" \
    "$SPOTIFY_MAX_PARALLEL" \
    "$SYNC_LOCK_TIMEOUT" \
    "$APPEND_LOCK_ATTEMPTS" \
    "$DOWNLOAD_RETRIES" \
    "$FRAGMENT_RETRIES" \
    "$FILE_ACCESS_RETRIES" \
    "$CONCURRENT_FRAGMENTS"; do
    validate_positive_integer "$parallel_limit" || die "Parallelism and lock limits must be positive integers"
done

validate_nonnegative_integer "$GEO_RETRY_ATTEMPTS" || die "GEO_RETRY_ATTEMPTS must be a non-negative integer"
validate_nonnegative_integer "$DOWNLOAD_SLEEP_INTERVAL" || die "DOWNLOAD_SLEEP_INTERVAL must be a non-negative integer"
validate_nonnegative_integer "$GEO_RETRY_DELAY" || die "GEO_RETRY_DELAY must be a non-negative integer"
validate_nonnegative_integer "$YOUTUBE_FRESH_COOKIE_RETRIES" || die "YOUTUBE_FRESH_COOKIE_RETRIES must be a non-negative integer"
validate_nonnegative_integer "$YOUTUBE_FRESH_COOKIE_RETRY_DELAY" || die "YOUTUBE_FRESH_COOKIE_RETRY_DELAY must be a non-negative integer"

mkdir -p "$TARGET_DIRECTORY" "$LOG_DIRECTORY" "$RUNS_DIRECTORY" "$PLAYLIST_DIRECTORY" "$PLAYLIST_ARCHIVE_DIRECTORY" || die "Unable to initialize runtime directories"
acquire_run_lock || die "Unable to acquire sync lock"
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

resolve_yt_dlp

mkdir -p "$RUN_DIRECTORY" || die "Unable to create run directory: $RUN_DIRECTORY"
touch "$FULL_LOG" "$ERROR_LOG" "$RUN_FULL_LOG" "$RUN_ERROR_LOG" "$ERROR_SUMMARY" "$FAILURE_REASON_SUMMARY" "$ARCHIVE_FILE" \
    "$FAILED_DOWNLOADS_FILE" "$GEO_RESTRICTED_FILE" "$YOUTUBE_UNAVAILABLE_FILE" "$DRM_PROTECTED_FILE" \
    "$CUMULATIVE_ERROR_SUMMARY" "$CUMULATIVE_FAILURE_REASON_SUMMARY" "$CUMULATIVE_FAILED_DOWNLOADS_FILE" \
    "$CUMULATIVE_GEO_RESTRICTED_FILE" "$CUMULATIVE_YOUTUBE_UNAVAILABLE_FILE" "$CUMULATIVE_DRM_PROTECTED_FILE" \
    "$SPOTIFY_SUMMARY_FILE" "$CUMULATIVE_SPOTIFY_SUMMARY_FILE" || \
    die "Unable to initialize run files"
if ! build_content_index; then
    die "Unable to initialize source-aware content deduplication"
fi
LATEST_RUN_TEMP="$RUNS_DIRECTORY/.latest_run.$$.tmp"
if ! printf '%s\n' "$RUN_DIRECTORY" > "$LATEST_RUN_TEMP" || ! mv "$LATEST_RUN_TEMP" "$LATEST_RUN_FILE"; then
    rm -f "$LATEST_RUN_TEMP" 2>/dev/null || true
    LATEST_RUN_TEMP=""
    die "Unable to update latest-run pointer"
fi
LATEST_RUN_TEMP=""

if [ -n "$REQUESTED_PLAYLIST" ]; then
    log_message "Playlist filter active: $REQUESTED_PLAYLIST"
fi

if [ -n "$REQUESTED_SERVICE" ]; then
    log_message "Service filter active: $REQUESTED_SERVICE"
fi

overall_status=0
if ! run_playlist_group \
    "SoundCloud" \
    soundcloud_playlist_names \
    soundcloud_playlist_urls \
    "$SOUNDCLOUD_MAX_PARALLEL" \
    --sleep-requests 1.5 \
    --extractor-retries 10 \
    --retry-sleep "extractor:exp=15:120"; then
    overall_status=1
fi
if ! run_playlist_group \
    "YouTube Music" \
    youtube_music_playlist_names \
    youtube_music_playlist_urls \
    "$YOUTUBE_MUSIC_MAX_PARALLEL" \
    --user-agent "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36" \
    --add-header "Accept-Language:en-US,en;q=0.5"; then
    overall_status=1
fi
if ! sync_stop_requested && ! run_spotify_playlist_group; then
    overall_status=1
fi
if ! aggregate_spotify_summaries; then
    log_message "Unable to aggregate Spotify review summaries"
    overall_status=1
fi

if [ -n "$REQUESTED_PLAYLIST" ] && [ "$MATCHED_PLAYLIST" -eq 0 ]; then
    log_message "No configured playlist matched the requested filter: $REQUESTED_PLAYLIST"
    overall_status=1
fi

if ! merge_playlist_archives_into_global; then
    log_message "Unable to merge per-playlist archives into $ARCHIVE_FILE"
    overall_status=1
fi

if ! normalize_downloaded_tracks; then
    overall_status=1
fi
if ! build_content_index; then
    log_message "Unable to rebuild source-aware content index after metadata normalization"
    overall_status=1
fi

if ! sync_stop_requested && [ "$DRM_DISCOVERY_ENABLED" -eq 1 ] && [ -s "$DRM_PROTECTED_FILE" ]; then
    log_message "Searching YouTube for SoundCloud DRM replacements..."
    if ! "$SCRIPT_DIRECTORY/find_drm_replacements.sh" \
        --run-dir "$RUN_DIRECTORY" \
        --output "$RUN_DIRECTORY/drm_replacements.tsv" \
        --yt-dlp "$YT_DLP_BIN"; then
        log_message "DRM replacement discovery failed; review the discovery log in $RUN_DIRECTORY"
        overall_status=1
    fi
elif [ "$DRM_DISCOVERY_ENABLED" -eq 0 ]; then
    log_message "SoundCloud DRM replacement discovery disabled by DRM_DISCOVERY_ENABLED=0"
fi

if ! sync_stop_requested && [ "$YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED" -eq 1 ] && [ -s "$YOUTUBE_UNAVAILABLE_FILE" ]; then
    log_message "Searching YouTube first, then SoundCloud and Bandcamp, for unavailable YouTube tracks..."
    if ! "$SCRIPT_DIRECTORY/find_youtube_replacements.sh" \
        --run-dir "$RUN_DIRECTORY" \
        --output "$RUN_DIRECTORY/youtube_replacements.tsv" \
        --yt-dlp "$YT_DLP_BIN"; then
        log_message "YouTube replacement discovery failed; review the discovery log in $RUN_DIRECTORY"
        overall_status=1
    fi
elif [ "$YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED" -eq 0 ]; then
    log_message "YouTube replacement discovery disabled by YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED=0"
fi

# Process this run's error log to show only songs with errors and reasons.
log_message "Processing error log..."
if ! awk '
BEGIN { OFS=": " }
/^Playlist: / { playlist = substr($0, 11) }
/^Error: / {
    if ($0 ~ /HTTP Error 429/ || $0 ~ /Too Many Requests/) {
        reason = "Rate limited"
    } else if ($0 ~ /Unable to download JSON metadata/) {
        reason = "Unauthorized access"
    } else if (tolower($0) ~ /video unavailable/) {
        reason = "YouTube video unavailable"
    } else if (tolower($0) ~ /netscape format cookies file/) {
        reason = "Invalid or concurrently rewritten cookie file"
    } else if (tolower($0) ~ /drm protected/) {
        reason = "DRM protected"
    } else if (tolower($0) ~ /format not found/) {
        reason = "No downloadable audio format"
    } else if ($0 ~ /not available from your location/) {
        reason = "Geo-restricted"
    } else if (tolower($0) ~ /playlist does not exist/) {
        reason = "Playlist not found"
    } else {
        reason = "Unknown error"
    }
    print playlist, reason
}
' "$RUN_ERROR_LOG" | sort | uniq -c > "$ERROR_SUMMARY"; then
    overall_status=1
fi

# Group this run's failed songs by the same classifications used in ERROR_SUMMARY.
if ! awk '
function classify_error(error_line) {
    if (error_line ~ /HTTP Error 429/ || error_line ~ /Too Many Requests/) {
        return "Rate limited"
    } else if (error_line ~ /Unable to download JSON metadata/) {
        return "Unauthorized access"
    } else if (tolower(error_line) ~ /video unavailable/) {
        return "YouTube video unavailable"
    } else if (tolower(error_line) ~ /netscape format cookies file/) {
        return "Invalid or concurrently rewritten cookie file"
    } else if (tolower(error_line) ~ /drm protected/) {
        return "DRM protected"
    } else if (tolower(error_line) ~ /format not found/) {
        return "No downloadable audio format"
    } else if (error_line ~ /not available from your location/) {
        return "Geo-restricted"
    } else if (tolower(error_line) ~ /playlist does not exist/) {
        return "Playlist not found"
    }
    return "Unknown error"
}

BEGIN { OFS="\t" }
/^Error: / { counts[classify_error($0)]++ }
END {
    for (reason in counts) {
        print counts[reason], reason
    }
}
' "$RUN_ERROR_LOG" | sort -nr > "$FAILURE_REASON_SUMMARY"; then
    overall_status=1
fi

total_failed_downloads=0
if [ -s "$FAILURE_REASON_SUMMARY" ]; then
    total_failed_downloads="$(awk -F '\t' '{ total += $1 } END { print total + 0 }' "$FAILURE_REASON_SUMMARY")"
fi

for state_file in "$FAILED_DOWNLOADS_FILE" "$GEO_RESTRICTED_FILE" "$YOUTUBE_UNAVAILABLE_FILE" "$DRM_PROTECTED_FILE"; do
    if ! sort -u "$state_file" -o "$state_file"; then
        overall_status=1
    fi
done

if [ -s "$FAILED_DOWNLOADS_FILE" ]; then
    log_message "One or more items failed; see $FAILED_DOWNLOADS_FILE"
    overall_status=1
fi

if ! cp "$ERROR_SUMMARY" "$CUMULATIVE_ERROR_SUMMARY" || \
    ! cp "$FAILURE_REASON_SUMMARY" "$CUMULATIVE_FAILURE_REASON_SUMMARY" || \
    ! cp "$FAILED_DOWNLOADS_FILE" "$CUMULATIVE_FAILED_DOWNLOADS_FILE" || \
    ! cp "$GEO_RESTRICTED_FILE" "$CUMULATIVE_GEO_RESTRICTED_FILE" || \
    ! cp "$YOUTUBE_UNAVAILABLE_FILE" "$CUMULATIVE_YOUTUBE_UNAVAILABLE_FILE" || \
    ! cp "$DRM_PROTECTED_FILE" "$CUMULATIVE_DRM_PROTECTED_FILE" || \
    ! cp "$SPOTIFY_SUMMARY_FILE" "$CUMULATIVE_SPOTIFY_SUMMARY_FILE"; then
    log_message "Unable to update latest log snapshots in $LOG_DIRECTORY"
    overall_status=1
fi

log_message "Downloads completed; detailed error summary saved to $ERROR_SUMMARY."
if ! cat "$ERROR_SUMMARY" >> "$FULL_LOG"; then
    overall_status=1
fi
if ! cat "$ERROR_SUMMARY" >> "$RUN_FULL_LOG"; then
    overall_status=1
fi

printf '\n%s\n' "============================================================"
printf '%s\n' "SYNC SUMMARY"
printf '%s\n' "============================================================"
if sync_stop_requested; then
    printf 'Status: STOPPED\n'
    overall_status=130
elif [ "$overall_status" -eq 0 ]; then
    printf 'Status: SUCCESS\n'
else
    printf 'Status: COMPLETED WITH ISSUES\n'
fi
printf 'Run: %s\n' "$RUN_ID"
printf 'Failed items: %s\n' "$total_failed_downloads"

printf '\nFailure breakdown:\n'
if [ -s "$FAILURE_REASON_SUMMARY" ]; then
    awk -F '\t' '
BEGIN {
    reason[1] = "Rate limited"
    reason[2] = "Unauthorized access"
    reason[3] = "YouTube video unavailable"
    reason[4] = "Invalid or concurrently rewritten cookie file"
    reason[5] = "DRM protected"
    reason[6] = "No downloadable audio format"
    reason[7] = "Geo-restricted"
    reason[8] = "Playlist not found"
    reason[9] = "Unknown error"
}
{ counts[$2] += $1 }
END {
    for (reason_index = 1; reason_index <= 9; reason_index++) {
        printf "  %-48s %5d\n", reason[reason_index], counts[reason[reason_index]] + 0
    }
}
' "$FAILURE_REASON_SUMMARY"
else
    printf '  %-48s %5d\n' "Rate limited" 0
    printf '  %-48s %5d\n' "Unauthorized access" 0
    printf '  %-48s %5d\n' "YouTube video unavailable" 0
    printf '  %-48s %5d\n' "Invalid or concurrently rewritten cookie file" 0
    printf '  %-48s %5d\n' "DRM protected" 0
    printf '  %-48s %5d\n' "No downloadable audio format" 0
    printf '  %-48s %5d\n' "Geo-restricted" 0
    printf '  %-48s %5d\n' "Playlist not found" 0
    printf '  %-48s %5d\n' "Unknown error" 0
fi
printf '  %-48s %5d\n' "Total failed songs/items" "$total_failed_downloads"

printf '\nSpotify review/download breakdown:\n'
if [ -s "$SPOTIFY_SUMMARY_FILE" ]; then
    awk -F '\t' '{ if (NR > 1) printf "  %-48s %5d\n", $1, $2 + 0 }' "$SPOTIFY_SUMMARY_FILE"
else
    printf '  %-48s %5d\n' "Spotify metadata failure" 0
    printf '  %-48s %5d\n' "Authentication required or failed" 0
    printf '  %-48s %5d\n' "Unsupported local track or episode" 0
    printf '  %-48s %5d\n' "Unavailable Spotify item" 0
    printf '  %-48s %5d\n' "No audio candidate" 0
    printf '  %-48s %5d\n' "Ambiguous candidate" 0
    printf '  %-48s %5d\n' "Pending review" 0
    printf '  %-48s %5d\n' "Approved mapping download failed" 0
    printf '  %-48s %5d\n' "Successfully downloaded" 0
    printf '  %-48s %5d\n' "Already present or reused" 0
fi

printf '\nReplacement review queues:\n'
if [ -f "$RUN_DIRECTORY/drm_replacements.tsv" ]; then
    drm_review_rows="$(awk 'NR > 1 { rows++ } END { print rows + 0 }' "$RUN_DIRECTORY/drm_replacements.tsv")"
    printf '  SoundCloud DRM: READY FOR REVIEW (%s rows)\n' "$drm_review_rows"
    printf '    Review: %s\n' "$RUN_DIRECTORY/drm_replacements.tsv"
    printf '    Download after approval: bash "%s" --file "%s"\n' \
        "$SCRIPT_DIRECTORY/download_drm_replacements.sh" \
        "$RUN_DIRECTORY/drm_replacements.tsv"
elif [ -s "$DRM_PROTECTED_FILE" ]; then
    printf '  SoundCloud DRM: DISCOVERY FAILED\n'
    printf '    Rerun: bash "%s" --run-dir "%s"\n' \
        "$SCRIPT_DIRECTORY/find_drm_replacements.sh" \
        "$RUN_DIRECTORY"
else
    printf '  SoundCloud DRM: none detected\n'
fi

if [ -f "$RUN_DIRECTORY/youtube_replacements.tsv" ]; then
    youtube_review_rows="$(awk 'NR > 1 { rows++ } END { print rows + 0 }' "$RUN_DIRECTORY/youtube_replacements.tsv")"
    printf '  YouTube unavailable: READY FOR REVIEW (%s rows)\n' "$youtube_review_rows"
    printf '    Review: %s\n' "$RUN_DIRECTORY/youtube_replacements.tsv"
    printf '    Download after approval: bash "%s" --file "%s"\n' \
        "$SCRIPT_DIRECTORY/download_youtube_replacements.sh" \
        "$RUN_DIRECTORY/youtube_replacements.tsv"
elif [ -s "$YOUTUBE_UNAVAILABLE_FILE" ]; then
    printf '  YouTube unavailable: DISCOVERY FAILED\n'
    printf '    Rerun: bash "%s" --run-dir "%s"\n' \
        "$SCRIPT_DIRECTORY/find_youtube_replacements.sh" \
        "$RUN_DIRECTORY"
else
    printf '  YouTube unavailable: none detected\n'
fi

printf '\nDetails:\n'
printf '  Run directory: %s\n' "$RUN_DIRECTORY"
printf '  Full log: %s\n' "$RUN_FULL_LOG"
printf '  Failure details: %s\n' "$FAILED_DOWNLOADS_FILE"
printf '  Failure counts: %s\n' "$FAILURE_REASON_SUMMARY"
printf '  Spotify counts: %s\n' "$SPOTIFY_SUMMARY_FILE"
printf '%s\n' "============================================================"

exit "$overall_status"
