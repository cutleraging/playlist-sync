#!/bin/bash

set -euo pipefail

SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)"
if [ -n "${BUNDLE_RUNTIME_DIRECTORY:-}" ]; then
    bash "$SCRIPT_DIRECTORY/app/macos/verify-runtime.sh" "$BUNDLE_RUNTIME_DIRECTORY"
fi
APP_NAME="Playlist Sync.app"
BUILD_DIRECTORY="${BUILD_DIRECTORY:-$SCRIPT_DIRECTORY/build/macos}"
WORKSPACE_ROOT="$(mktemp -d "${TMPDIR:-/private/tmp}/playlist-sync-build.XXXXXX")"
cleanup_workspace() {
    if [ "${KEEP_BUILD_WORKSPACE:-0}" = "1" ]; then
        printf 'Kept app build workspace: %s\n' "$WORKSPACE_ROOT" >&2
    else
        rm -rf "$WORKSPACE_ROOT"
    fi
}
trap cleanup_workspace EXIT
mkdir -p "$BUILD_DIRECTORY"
APP_PATH="$WORKSPACE_ROOT/$APP_NAME"
CONTENTS="$APP_PATH/Contents"
MACOS="$CONTENTS/MacOS"
RESOURCES="$CONTENTS/Resources"

mkdir -p "$MACOS" "$RESOURCES/web" "$RESOURCES/code" "$RESOURCES/runtime/bin"

swiftc -target arm64-apple-macos12.0 -parse-as-library -O -whole-module-optimization \
    -framework AppKit \
    -framework WebKit -framework Security \
    "$SCRIPT_DIRECTORY/app/macos/PlaylistSyncApp.swift" \
    "$SCRIPT_DIRECTORY/app/macos/PlaylistValidation.swift" \
    "$SCRIPT_DIRECTORY/app/macos/AccountAuthentication.swift" \
    "$SCRIPT_DIRECTORY/app/macos/AccountSettingsEditor.swift" \
    "$SCRIPT_DIRECTORY/app/macos/RunMetrics.swift" \
    -o "$MACOS/PlaylistSync.arm64" \
    -module-cache-path "$WORKSPACE_ROOT/module-cache/arm64"
swiftc -target x86_64-apple-macos12.0 -parse-as-library -O -whole-module-optimization \
    -framework AppKit \
    -framework WebKit -framework Security \
    "$SCRIPT_DIRECTORY/app/macos/PlaylistSyncApp.swift" \
    "$SCRIPT_DIRECTORY/app/macos/PlaylistValidation.swift" \
    "$SCRIPT_DIRECTORY/app/macos/AccountAuthentication.swift" \
    "$SCRIPT_DIRECTORY/app/macos/AccountSettingsEditor.swift" \
    "$SCRIPT_DIRECTORY/app/macos/RunMetrics.swift" \
    -o "$MACOS/PlaylistSync.x86_64" \
    -module-cache-path "$WORKSPACE_ROOT/module-cache/x86_64"
xcrun lipo -create "$MACOS/PlaylistSync.arm64" "$MACOS/PlaylistSync.x86_64" -output "$MACOS/PlaylistSync"
rm "$MACOS/PlaylistSync.arm64" "$MACOS/PlaylistSync.x86_64"

swiftc -O \
    -module-cache-path "$WORKSPACE_ROOT/module-cache/icon-generator" \
    "$SCRIPT_DIRECTORY/app/macos/PlaylistSyncAppIcon.swift" \
    -o "$WORKSPACE_ROOT/generate-playlist-sync-icon"
"$WORKSPACE_ROOT/generate-playlist-sync-icon" "$WORKSPACE_ROOT/PlaylistSyncAppIcon.png"
python3 "$SCRIPT_DIRECTORY/app/macos/build_app_icon.py" \
    "$WORKSPACE_ROOT/PlaylistSyncAppIcon.png" \
    "$RESOURCES/AppIcon-v2.icns" --renderer "$WORKSPACE_ROOT/generate-playlist-sync-icon"

cp "$SCRIPT_DIRECTORY/app/web/index.html" "$SCRIPT_DIRECTORY/app/web/styles.css" "$SCRIPT_DIRECTORY/app/web/app.js" "$RESOURCES/web/"
cp "$WORKSPACE_ROOT/PlaylistSyncAppIcon.png" "$RESOURCES/web/app-icon.png"

CODE_FILES=(
    sync_v4.sh
    app_playlist_runner.py
    download_artwork.py
    download_settings.py
    download_concurrency.py
    download_failures.py
    audio_processing.py
    audio_qc.py
    audio_review.py
    audio_metadata.py
    sync_events.py
    desktop_platform.py
    desktop_sync.py
    playlist_library.py
    source_metadata.py
    spotify_catalog.py
    recording_identity.py
    spotify_playlist.py
    account_connection.py
    soundcloud_quality.py
    content_dedup.py
    normalize_track_metadata.py
    find_drm_replacements.sh
    download_drm_replacements.sh
    drm_replacements.py
    find_youtube_replacements.sh
    download_youtube_replacements.sh
    youtube_replacements.py
)
for file in "${CODE_FILES[@]}"; do
    cp "$SCRIPT_DIRECTORY/code/$file" "$RESOURCES/code/$file"
done
chmod 755 "$RESOURCES/code"/*.sh "$RESOURCES/code/app_playlist_runner.py"

# A release builder can provide relocatable runtime components. The app still
# checks these tools before enabling Sync, and can also use standard install
# locations during local development.
if [ -n "${BUNDLE_RUNTIME_DIRECTORY:-}" ]; then
    for required_file in bin/python3 bin/yt-dlp bin/ffmpeg bin/ffprobe bin/qjs THIRD_PARTY_NOTICES.txt; do
        if [ ! -e "$BUNDLE_RUNTIME_DIRECTORY/$required_file" ]; then
            echo "Bundled runtime is missing: $required_file" >&2
            exit 1
        fi
    done
    (
        PYTHONHOME="$BUNDLE_RUNTIME_DIRECTORY/Python.framework/Versions/Current" \
            "$BUNDLE_RUNTIME_DIRECTORY/bin/python3" -B -c 'import ssl, hashlib, certifi, mutagen, requests, urllib3, websockets, yt_dlp, yt_dlp_ejs, spotapi, ytmusicapi'
        "$BUNDLE_RUNTIME_DIRECTORY/bin/qjs" -e 'if (1 + 1 !== 2) throw new Error("QuickJS check failed")'
        "$BUNDLE_RUNTIME_DIRECTORY/bin/ffmpeg" -version >/dev/null
        "$BUNDLE_RUNTIME_DIRECTORY/bin/ffprobe" -version >/dev/null
    )
    cp -R "$BUNDLE_RUNTIME_DIRECTORY/." "$RESOURCES/runtime/"
    while IFS= read -r link; do
        [ -e "$link" ] || rm "$link"
    done < <(find "$RESOURCES/runtime" -type l)
    chmod 755 "$RESOURCES/runtime/bin"/* 2>/dev/null || true
    for binary in "$RESOURCES/runtime/bin/ffmpeg" "$RESOURCES/runtime/bin/ffprobe" "$RESOURCES/runtime/bin/qjs" "$RESOURCES/runtime/lib/"*.dylib; do
        [ -f "$binary" ] || continue
        if [[ "$(file -b "$binary")" == *Mach-O* ]]; then
            codesign --force --sign - "$binary" >/dev/null
        fi
    done
fi

# Exercise the exact script the installed app launches for SoundCloud metadata.
if [ -n "${BUNDLE_RUNTIME_DIRECTORY:-}" ]; then
    PYTHONHOME="$RESOURCES/runtime/Python.framework/Versions/Current" \
        "$RESOURCES/runtime/bin/python3" -B "$RESOURCES/code/source_metadata.py" --help >/dev/null
else
    python3 -B "$RESOURCES/code/source_metadata.py" --help >/dev/null
fi

cat > "$CONTENTS/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>en</string>
  <key>CFBundleExecutable</key><string>PlaylistSync</string>
  <key>CFBundleIconFile</key><string>AppIcon-v2.icns</string>
  <key>CFBundleIdentifier</key><string>org.local.playlistsync</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>Playlist Sync</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleSupportedPlatforms</key><array><string>MacOSX</string></array>
  <key>CFBundleShortVersionString</key><string>0.7.8</string>
  <key>CFBundleVersion</key><string>23</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
</dict>
</plist>
PLIST
printf 'APPL????' > "$CONTENTS/PkgInfo"

# The source volume's default permissions are private. A shared app bundle
# must be readable by the other Mac accounts that install it.
chmod -R a+rX "$APP_PATH"
chmod 644 "$CONTENTS/Info.plist" "$CONTENTS/PkgInfo"
chmod 755 "$MACOS/PlaylistSync"

# This repository is stored on a volume that writes AppleDouble sidecars.
# They are Finder metadata, not bundle resources, and codesign rejects them.
find "$APP_PATH" -name '._*' -delete

# Ad-hoc signing gives the app a consistent bundle signature for local launch.
# A shareable release still needs the owner’s Developer ID signing and notarization.
codesign --force --deep --sign - "$APP_PATH"
# Strip filesystem-generated Finder sidecars once the signature has been
# written, then verify the exact bundle that will be handed to testers.
find "$APP_PATH" -name '._*' -delete
codesign --verify --deep --strict "$APP_PATH"

OUTPUT_APP="$BUILD_DIRECTORY/$APP_NAME"
OUTPUT_ZIP="$BUILD_DIRECTORY/Playlist Sync macOS.zip"
rm -rf "$OUTPUT_APP" "$OUTPUT_ZIP"
ditto "$APP_PATH" "$OUTPUT_APP"
find "$OUTPUT_APP" -name '._*' -delete
rm -f "$BUILD_DIRECTORY/._Playlist Sync macOS.zip"
codesign --verify --deep --strict "$OUTPUT_APP"
printf 'Built app: %s\n' "$OUTPUT_APP"
if [ -n "${BUNDLE_RUNTIME_DIRECTORY:-}" ]; then
    PACKAGE_ROOT="$WORKSPACE_ROOT/Playlist Sync"
    mkdir -p "$PACKAGE_ROOT"
    ditto "$APP_PATH" "$PACKAGE_ROOT/Playlist Sync.app"
    cp "$SCRIPT_DIRECTORY/app/README.md" "$PACKAGE_ROOT/README.txt"
    chmod 644 "$PACKAGE_ROOT/README.txt"
    ditto -c -k --sequesterRsrc --keepParent "$PACKAGE_ROOT" "$OUTPUT_ZIP"
    rm -f "$BUILD_DIRECTORY/._Playlist Sync macOS.zip"
    printf 'Built shareable Mac package: %s\n' "$OUTPUT_ZIP"
else
    printf 'No shareable ZIP was created. Pass BUNDLE_RUNTIME_DIRECTORY to include required runtime tools.\n'
fi
