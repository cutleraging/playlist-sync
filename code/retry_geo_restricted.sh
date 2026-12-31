#!/bin/bash

set -euo pipefail

SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)"
REPOSITORY_DIRECTORY="$(cd "$SCRIPT_DIRECTORY/.." && pwd -P)" || exit 1
TARGET_DIRECTORY="${TARGET_DIRECTORY:-$REPOSITORY_DIRECTORY}"
LOG_DIRECTORY="${LOG_DIRECTORY:-$TARGET_DIRECTORY/logs}"
RUNS_DIRECTORY="${RUNS_DIRECTORY:-$LOG_DIRECTORY/runs}"
PLAYLIST_DIRECTORY="${PLAYLIST_DIRECTORY:-$TARGET_DIRECTORY/playlists}"
PLAYLIST_ARCHIVE_DIRECTORY="${PLAYLIST_ARCHIVE_DIRECTORY:-$TARGET_DIRECTORY/.playlist-archives}"
ARCHIVE_FILE="${ARCHIVE_FILE:-$LOG_DIRECTORY/archive.txt}"
LATEST_RUN_FILE="$RUNS_DIRECTORY/latest_run.txt"
REQUESTED_RUN_DIRECTORY="${RUN_DIRECTORY:-}"
SOURCE_RUN_DIRECTORY=""
RUN_ID="retry-$(date '+%Y%m%dT%H%M%S')-$$"
RETRY_RUN_DIRECTORY=""
GEO_RESTRICTED_FILE=""
RETRY_LOG=""
RETRY_FAILED_FILE=""
RUN_LOCK_DIR="$TARGET_DIRECTORY/.sync.lockdir"
RUN_LOCK_ACQUIRED=0
SYNC_LOCK_TIMEOUT="${SYNC_LOCK_TIMEOUT:-300}"
YT_DLP_BIN="${YT_DLP_BIN:-yt-dlp}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
NORMALIZE_TRACK_METADATA="${NORMALIZE_TRACK_METADATA:-1}"
SOUNDCLOUD_AUTHORIZATION="${SOUNDCLOUD_AUTHORIZATION:-}"
YT_DLP_PROXY="${YT_DLP_PROXY:-}"
YT_DLP_JS_RUNTIMES="${YT_DLP_JS_RUNTIMES:-}"
YT_DLP_REMOTE_COMPONENTS="${YT_DLP_REMOTE_COMPONENTS:-}"
YOUTUBE_COOKIE_FILE="${YOUTUBE_COOKIE_FILE:-$LOG_DIRECTORY/youtube_cookies.txt}"
YOUTUBE_MUSIC_COOKIE_FILE="${YOUTUBE_MUSIC_COOKIE_FILE:-$YOUTUBE_COOKIE_FILE}"
YOUTUBE_COOKIE_BROWSER="${YOUTUBE_COOKIE_BROWSER:-chrome}"
OUTPUT_TEMPLATE="${OUTPUT_TEMPLATE:-%(title)s.%(ext)s}"
# Keep retry behavior aligned with sync_v4 while allowing a bounded speed override.
DOWNLOAD_RETRIES="${DOWNLOAD_RETRIES:-10}"
FRAGMENT_RETRIES="${FRAGMENT_RETRIES:-10}"
FILE_ACCESS_RETRIES="${FILE_ACCESS_RETRIES:-3}"
CONCURRENT_FRAGMENTS="${CONCURRENT_FRAGMENTS:-1}"
DOWNLOAD_SLEEP_INTERVAL="${DOWNLOAD_SLEEP_INTERVAL:-2}"

print_usage() {
    echo "Usage: $0 [--run-dir DIRECTORY]"
    echo "Retries the latest sync_v4 run's geo-restricted queue by default."
    echo "Set TARGET_DIRECTORY to override the synchronization root or LOG_DIRECTORY to relocate logs."
    echo "M4A filenames and title/artist tags are normalized after retries; set NORMALIZE_TRACK_METADATA=0 to disable."
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --run-dir)
            [ "$#" -ge 2 ] || { print_usage; exit 1; }
            REQUESTED_RUN_DIRECTORY="$2"
            shift 2
            ;;
        -h|--help)
            print_usage
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            print_usage
            exit 1
            ;;
    esac
done

die() {
    echo "Error: $*" >&2
    exit 1
}

case "$SYNC_LOCK_TIMEOUT" in
    ''|0|*[!0-9]*) die "SYNC_LOCK_TIMEOUT must be a positive integer" ;;
esac

for retry_limit in "$DOWNLOAD_RETRIES" "$FRAGMENT_RETRIES" "$CONCURRENT_FRAGMENTS"; do
    case "$retry_limit" in
        ''|0|*[!0-9]*) die "Retry and fragment limits must be positive integers" ;;
    esac
done
case "$FILE_ACCESS_RETRIES" in
    ''|*[!0-9]*) die "FILE_ACCESS_RETRIES must be a non-negative integer" ;;
esac
case "$DOWNLOAD_SLEEP_INTERVAL" in
    ''|*[!0-9]*) die "DOWNLOAD_SLEEP_INTERVAL must be a non-negative integer" ;;
esac
case "$NORMALIZE_TRACK_METADATA" in
    0|1) ;;
    *) die "NORMALIZE_TRACK_METADATA must be 0 or 1" ;;
esac
if [ -n "$REQUESTED_RUN_DIRECTORY" ]; then
    SOURCE_RUN_DIRECTORY="$REQUESTED_RUN_DIRECTORY"
elif [ -f "$LATEST_RUN_FILE" ]; then
    SOURCE_RUN_DIRECTORY="$(sed -n '1p' "$LATEST_RUN_FILE")"
else
    if [ -f "$LOG_DIRECTORY/geo_restricted.txt" ]; then
        SOURCE_RUN_DIRECTORY="$LOG_DIRECTORY"
        echo "Warning: no sync_v4 latest-run pointer found; checking cumulative logs: $LOG_DIRECTORY" >&2
    else
        SOURCE_RUN_DIRECTORY="$TARGET_DIRECTORY"
        echo "Warning: no sync_v4 latest-run pointer found; checking legacy root state: $TARGET_DIRECTORY" >&2
    fi
fi

[ -n "$SOURCE_RUN_DIRECTORY" ] || die "Latest run pointer is empty"
[ -d "$SOURCE_RUN_DIRECTORY" ] || die "Run directory does not exist: $SOURCE_RUN_DIRECTORY"

GEO_RESTRICTED_FILE="$SOURCE_RUN_DIRECTORY/geo_restricted.txt"

if [ ! -s "$GEO_RESTRICTED_FILE" ]; then
    echo "No geo-restricted songs queued in $GEO_RESTRICTED_FILE"
    exit 0
fi

validate_playlist_name() {
    case "$1" in
        ''|.|..|*/*|*\\*|*[[:cntrl:]]*) return 1 ;;
    esac
}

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

# Keep yt-dlp's cookie writes isolated from the canonical export. This script
# is sequential today, but using a private snapshot keeps retry behavior safe
# if more than one retry process is ever run.
copy_cookie_file_for_job() {
    local source_file="$1"
    local destination_file="$2"

    cp "$source_file" "$destination_file" || return 1
    chmod 600 "$destination_file" || return 1
}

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

    _merge_archive "$playlist_archive_file" "$ARCHIVE_FILE" || return 1
}

merge_playlist_archives_into_global() {
    local playlist_archive_file

    for playlist_archive_file in "$PLAYLIST_ARCHIVE_DIRECTORY"/*.txt; do
        [ -f "$playlist_archive_file" ] || continue
        case "${playlist_archive_file##*/}" in
            ._*) continue ;;
        esac
        [ "$playlist_archive_file" = "$ARCHIVE_FILE" ] && continue
        _merge_archive "$ARCHIVE_FILE" "$playlist_archive_file" || return 1
    done
}

acquire_run_lock() {
    local waited=0
    local lock_pid

    while ! mkdir "$RUN_LOCK_DIR" 2>/dev/null; do
        lock_pid=""
        if [ -f "$RUN_LOCK_DIR/pid" ]; then
            lock_pid="$(cat "$RUN_LOCK_DIR/pid" 2>/dev/null || true)"
        fi
        case "$lock_pid" in
            ''|*[!0-9]*) ;;
            *)
                if ! kill -0 "$lock_pid" 2>/dev/null; then
                    rm -f "$RUN_LOCK_DIR/pid" 2>/dev/null || true
                    rmdir "$RUN_LOCK_DIR" 2>/dev/null || true
                    continue
                fi
                ;;
        esac
        [ "$waited" -lt "$SYNC_LOCK_TIMEOUT" ] || return 1
        waited=$((waited + 1))
        sleep 1
    done

    printf '%s\n' "$$" > "$RUN_LOCK_DIR/pid" || {
        rmdir "$RUN_LOCK_DIR" 2>/dev/null || true
        return 1
    }
    RUN_LOCK_ACQUIRED=1
}

cleanup() {
    local status=$?
    trap - EXIT INT TERM HUP
    if [ "$RUN_LOCK_ACQUIRED" -eq 1 ]; then
        rm -f "$RUN_LOCK_DIR/pid" 2>/dev/null || true
        rmdir "$RUN_LOCK_DIR" 2>/dev/null || true
    fi
    exit "$status"
}

mkdir -p "$TARGET_DIRECTORY" "$LOG_DIRECTORY" "$RUNS_DIRECTORY" "$PLAYLIST_ARCHIVE_DIRECTORY" || die "Unable to initialize runtime directories"
acquire_run_lock || die "Unable to acquire sync lock"
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

if [ -x "$YT_DLP_BIN" ]; then
    :
elif command -v "$YT_DLP_BIN" >/dev/null 2>&1; then
    YT_DLP_BIN="$(command -v "$YT_DLP_BIN")"
else
    die "yt-dlp not found. Install it or set YT_DLP_BIN."
fi

RETRY_RUN_DIRECTORY="$RUNS_DIRECTORY/$RUN_ID"
mkdir -p "$RETRY_RUN_DIRECTORY" || die "Unable to create retry run directory"
RETRY_LOG="$RETRY_RUN_DIRECTORY/retry_geo_restricted_log.txt"
RETRY_FAILED_FILE="$RETRY_RUN_DIRECTORY/retry_geo_restricted_failed.txt"
touch "$RETRY_LOG" "$RETRY_FAILED_FILE" "$ARCHIVE_FILE" || die "Unable to initialize retry state"

timestamp() {
    date
}

log_message() {
    local message
    message="$(timestamp): [$RUN_ID] $1"
    echo "$message" | tee -a "$RETRY_LOG"
}

normalize_downloaded_tracks() {
    local normalizer="$SCRIPT_DIRECTORY/normalize_track_metadata.py"
    local report_directory="$RETRY_RUN_DIRECTORY/metadata-normalization"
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

    log_message "Normalizing retried M4A filenames and title/artist metadata..."
    if normalizer_output="$($PYTHON_BIN -B "$normalizer" --root "$TARGET_DIRECTORY" --apply --report-dir "$report_directory" --quiet 2>&1)"; then
        log_message "Retry track normalization completed: $normalizer_output"
        return 0
    fi
    log_message "Retry track normalization failed: $normalizer_output"
    return 1
}

trim() {
    local value="$1"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    printf '%s' "$value"
}

retry_track() {
    local playlist_name="$1"
    local song_name="$2"
    local source_url="$3"
    local service
    local output_dir="$PLAYLIST_DIRECTORY/$playlist_name"
    local playlist_archive_file
    local retry_cookie_file=""
    local download_status
    local -a cmd

    validate_playlist_name "$playlist_name" || {
        log_message "Refusing unsafe playlist directory name: $playlist_name"
        return 1
    }

    case "$source_url" in
        *soundcloud.com*|*api-v2.soundcloud.com*)
            service="SoundCloud"
            ;;
        *youtube.com*|*youtu.be*)
            service="YouTube Music"
            ;;
        *)
            log_message "Unsupported retry source for $playlist_name | $song_name | $source_url"
            return 1
            ;;
    esac

    mkdir -p "$output_dir" || return 1
    playlist_archive_file="$PLAYLIST_ARCHIVE_DIRECTORY/$(archive_name_for_playlist "$service" "$playlist_name")"
    touch "$playlist_archive_file" || return 1
    initialize_playlist_archive "$playlist_archive_file" || return 1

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
        --embed-thumbnail
        --newline
        --retries "$DOWNLOAD_RETRIES"
        --fragment-retries "$FRAGMENT_RETRIES"
        --file-access-retries "$FILE_ACCESS_RETRIES"
        --concurrent-fragments "$CONCURRENT_FRAGMENTS"
        --retry-sleep "http:exp=1:30"
        --sleep-interval "$DOWNLOAD_SLEEP_INTERVAL"
        --geo-bypass
        --download-archive "$playlist_archive_file"
        --output "$output_dir/$OUTPUT_TEMPLATE"
    )

    if [ "$service" = "SoundCloud" ] && [ -n "$SOUNDCLOUD_AUTHORIZATION" ]; then
        cmd+=(--add-header "Authorization: $SOUNDCLOUD_AUTHORIZATION")
    fi

    if [ -n "$YT_DLP_PROXY" ]; then
        cmd+=(--proxy "$YT_DLP_PROXY")
    fi

    if [ -n "$YT_DLP_JS_RUNTIMES" ]; then
        cmd+=(--js-runtimes "$YT_DLP_JS_RUNTIMES")
    fi

    if [ -n "$YT_DLP_REMOTE_COMPONENTS" ]; then
        cmd+=(--remote-components "$YT_DLP_REMOTE_COMPONENTS")
    fi

    if [ "$service" = "YouTube Music" ]; then
        cmd+=(
            --user-agent "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/91.0.4472.124 Safari/537.36"
            --add-header "Accept-Language:en-US,en;q=0.5"
        )
        if is_netscape_cookie_file "$YOUTUBE_MUSIC_COOKIE_FILE"; then
            retry_cookie_file="$(mktemp "$RETRY_RUN_DIRECTORY/retry-cookies.XXXXXX")" || {
                log_message "Unable to create an isolated YouTube cookie snapshot for $playlist_name"
                return 1
            }
            if ! copy_cookie_file_for_job "$YOUTUBE_MUSIC_COOKIE_FILE" "$retry_cookie_file"; then
                log_message "Unable to copy the YouTube cookie file for $playlist_name"
                rm -f "$retry_cookie_file"
                return 1
            fi
            cmd+=(--cookies "$retry_cookie_file")
        elif [ -f "$YOUTUBE_MUSIC_COOKIE_FILE" ]; then
            log_message "Ignoring invalid Netscape cookie file: $YOUTUBE_MUSIC_COOKIE_FILE"
            if [ -n "$YOUTUBE_COOKIE_BROWSER" ]; then
                log_message "Falling back to cookies from browser: $YOUTUBE_COOKIE_BROWSER"
                cmd+=(--cookies-from-browser "$YOUTUBE_COOKIE_BROWSER")
            fi
        elif [ -n "$YOUTUBE_COOKIE_BROWSER" ]; then
            log_message "Cookie file not found; using cookies from browser: $YOUTUBE_COOKIE_BROWSER"
            cmd+=(--cookies-from-browser "$YOUTUBE_COOKIE_BROWSER")
        fi
    fi

    log_message "Retrying geo-restricted track: $playlist_name | $song_name | $source_url"

    if "${cmd[@]}" "$source_url" >> "$RETRY_LOG" 2>&1; then
        download_status=0
    else
        download_status=$?
    fi
    rm -f "$retry_cookie_file"

    if [ "$download_status" -eq 0 ]; then
        _merge_archive "$ARCHIVE_FILE" "$playlist_archive_file" || {
            log_message "Unable to merge retry archive for $playlist_name"
            printf '%s\t%s\t%s\n' "$playlist_name" "$song_name" "$source_url" >> "$RETRY_FAILED_FILE"
            return 1
        }
        log_message "Retry succeeded: $playlist_name | $song_name"
        return 0
    fi

    log_message "Retry failed: $playlist_name | $song_name"
    printf '%s\t%s\t%s\n' "$playlist_name" "$song_name" "$source_url" >> "$RETRY_FAILED_FILE"
    return 1
}

success_count=0
failure_count=0

while IFS=$'\t' read -r raw_playlist raw_song raw_source _; do
    [ -n "${raw_source:-}" ] || continue

    playlist_name="$(trim "$raw_playlist")"
    song_name="$(trim "$raw_song")"
    source_url="$(trim "$raw_source")"

    if retry_track "$playlist_name" "$song_name" "$source_url"; then
        success_count=$((success_count + 1))
    else
        failure_count=$((failure_count + 1))
    fi
done < "$GEO_RESTRICTED_FILE"

if ! merge_playlist_archives_into_global; then
    log_message "Unable to merge per-playlist archives into $ARCHIVE_FILE"
    failure_count=$((failure_count + 1))
fi

if ! normalize_downloaded_tracks; then
    failure_count=$((failure_count + 1))
fi

log_message "Geo retry completed. Successes=$success_count Failures=$failure_count"
echo "Retry log available at $RETRY_LOG"
echo "Retry failures available at $RETRY_FAILED_FILE"
echo "Retry run directory: $RETRY_RUN_DIRECTORY"

if [ "$failure_count" -gt 0 ]; then
    exit 1
fi
