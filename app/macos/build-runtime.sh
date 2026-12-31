#!/bin/bash

set -euo pipefail

SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)"

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 OUTPUT_DIRECTORY" >&2
    exit 2
fi

OUTPUT_DIRECTORY="$1"
if [ -e "$OUTPUT_DIRECTORY" ] && [ -n "$(find "$OUTPUT_DIRECTORY" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    echo "Output directory must be empty: $OUTPUT_DIRECTORY" >&2
    exit 2
fi

PYTHON_VERSION="3.14.7"
YT_DLP_VERSION="2026.08.19"
QUICKJS_VERSION="0.17.0"
FFMPEG_VERSION="9.0.2"
MUTAGEN_VERSION="1.48.1"
YTDLP_EJS_VERSION="0.8.0"
CERTIFI_VERSION="2026.7.22"
REQUESTS_VERSION="2.34.2"
URLLIB3_VERSION="2.7.0"
WEBSOCKETS_VERSION="17.0.1"
CHARSET_NORMALIZER_VERSION="3.5.0"
IDNA_VERSION="3.18"
SPOTAPI_VERSION="1.2.8"
YTMUSICAPI_VERSION="1.12.1"

WORKSPACE="$(mktemp -d "${TMPDIR:-/private/tmp}/playlist-sync-runtime.XXXXXX")"
trap 'rm -rf "$WORKSPACE"' EXIT
DOWNLOADS="${DOWNLOAD_CACHE_DIRECTORY:-$WORKSPACE/downloads}"
mkdir -p "$DOWNLOADS" "$OUTPUT_DIRECTORY"

PYTHON_PKG="$DOWNLOADS/python-$PYTHON_VERSION-macos11.pkg"
YTDLP_TARBALL="$DOWNLOADS/yt-dlp.tar.gz"
FFMPEG_TARBALL="$DOWNLOADS/ffmpeg-$FFMPEG_VERSION.tar.xz"
QJS_ARM64="$DOWNLOADS/qjs-darwin-arm64"
QJS_X86_64="$DOWNLOADS/qjs-darwin-x86_64"

download_if_missing() {
    local url="$1"
    local file="$2"
    if [ ! -s "$file" ]; then
        curl --fail --location --retry 2 --output "$file" "$url"
    fi
}

download_if_missing "https://www.python.org/ftp/python/$PYTHON_VERSION/python-$PYTHON_VERSION-macos11.pkg" "$PYTHON_PKG"
download_if_missing "https://github.com/yt-dlp/yt-dlp/releases/download/$YT_DLP_VERSION/yt-dlp.tar.gz" "$YTDLP_TARBALL"
download_if_missing "https://ffmpeg.org/releases/ffmpeg-$FFMPEG_VERSION.tar.xz" "$FFMPEG_TARBALL"
download_if_missing "https://github.com/quickjs-ng/quickjs/releases/download/v$QUICKJS_VERSION/qjs-darwin-arm64" "$QJS_ARM64"
download_if_missing "https://github.com/quickjs-ng/quickjs/releases/download/v$QUICKJS_VERSION/qjs-darwin-x86_64" "$QJS_X86_64"

verify_sha256() {
    local expected="$1"
    local file="$2"
    local actual
    actual="$(shasum -a 256 "$file" | awk '{print $1}')"
    [ "$actual" = "$expected" ] || {
        echo "Checksum did not match: $file" >&2
        exit 1
    }
}

# These hashes are pinned to the upstream release files listed in the build notes.
verify_sha256 "70c5239ad2d62925d2947e46921d0ddd3d35be3d2f0a2d50db33da507dbcb419" "$PYTHON_PKG"
verify_sha256 "072aad4f2a7604e92155f61a275a4752dc64046c8f6d90df3710525d94cd37c1" "$YTDLP_TARBALL"
verify_sha256 "8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e" "$FFMPEG_TARBALL"
verify_sha256 "8be3ddfe3397d2e692e4e1e8972ee9d032a0a580505d2f8b4ea528cf1b651c11" "$QJS_ARM64"
verify_sha256 "9e5e101b4fd13cda3204222ca9f8be35412c41dcdef3745829633b7a67245412" "$QJS_X86_64"

pkgutil --expand-full "$PYTHON_PKG" "$WORKSPACE/python-expanded"
tar -xzf "$YTDLP_TARBALL" -C "$WORKSPACE"
tar -xf "$FFMPEG_TARBALL" -C "$WORKSPACE"

RUNTIME="$OUTPUT_DIRECTORY"
PYTHON_FRAMEWORK_SOURCE="$WORKSPACE/python-expanded/Python_Framework.pkg/Payload"
PYTHON_FRAMEWORK="$RUNTIME/Python.framework"
PYTHON_HOME="$PYTHON_FRAMEWORK/Versions/Current"
mkdir -p "$PYTHON_FRAMEWORK"
cp -R "$PYTHON_FRAMEWORK_SOURCE/." "$PYTHON_FRAMEWORK/"
# Python.org's package contains two unused dangling PrivateHeaders links. They
# are harmless at runtime but make strict macOS bundle verification fail.
while IFS= read -r link; do
    [ -e "$link" ] || rm "$link"
done < <(find "$PYTHON_FRAMEWORK" -type l)
mkdir -p "$RUNTIME/bin" "$RUNTIME/lib" "$RUNTIME/third-party-sources" "$RUNTIME/third-party-licenses"
cp "$FFMPEG_TARBALL" "$RUNTIME/third-party-sources/"

# Python.org's interpreter refers to the installer's absolute framework path.
# Rewrite that load command and add an in-bundle run path before using the copy.
PYTHON_FRAMEWORK_LOAD="/Library/Frameworks/Python.framework/Versions/3.14/Python"
PYTHON_FRAMEWORK_LIB_PREFIX="/Library/Frameworks/Python.framework/Versions/3.14/lib/"
add_python_rpaths() {
    local binary="$1"
    case "$binary" in
        */Resources/Python.app/Contents/MacOS/*)
            install_name_tool -add_rpath "@loader_path/../../../../" "$binary" 2>/dev/null || true
            install_name_tool -add_rpath "@loader_path/../../../../lib" "$binary" 2>/dev/null || true
            ;;
        */bin/*)
            install_name_tool -add_rpath "@executable_path/.." "$binary" 2>/dev/null || true
            install_name_tool -add_rpath "@executable_path/../lib" "$binary" 2>/dev/null || true
            ;;
        */lib/python3.14/lib-dynload/*)
            install_name_tool -add_rpath "@loader_path/../../../" "$binary" 2>/dev/null || true
            install_name_tool -add_rpath "@loader_path/../.." "$binary" 2>/dev/null || true
            ;;
        */Versions/3.14/lib/*.dylib)
            install_name_tool -add_rpath "@loader_path" "$binary" 2>/dev/null || true
            ;;
    esac
}
while IFS= read -r binary; do
    while IFS= read -r dependency; do
        case "$dependency" in
            "$PYTHON_FRAMEWORK_LOAD")
                install_name_tool -change "$dependency" "@rpath/Python" "$binary"
                add_python_rpaths "$binary"
                ;;
            "$PYTHON_FRAMEWORK_LIB_PREFIX"*.dylib)
                install_name_tool -change "$dependency" "@rpath/${dependency##*/}" "$binary"
                add_python_rpaths "$binary"
                ;;
        esac
    done < <(otool -L "$binary" 2>/dev/null | sed -n 's/^[[:space:]]*\([^[:space:]]*\) (compatibility version.*$/\1/p' | sort -u)
done < <(find "$PYTHON_FRAMEWORK/Versions/3.14" -type f \
    \( -name '*.so' -o -name '*.dylib' -o -name 'Python' -o -name 'python3.14' -o -name 'python3.14-intel64' \))
install_name_tool -id "@rpath/Python" "$PYTHON_FRAMEWORK/Versions/3.14/Python"
while IFS= read -r library; do
    install_name_tool -id "@rpath/${library##*/}" "$library"
done < <(find "$PYTHON_FRAMEWORK/Versions/3.14/lib" -maxdepth 1 -type f -name '*.dylib')

# install_name_tool invalidates Python.org's original signatures. Re-sign the
# embedded framework before invoking Python during package installation.
while IFS= read -r binary; do
    description="$(file -b "$binary")"
    case "$description" in *Mach-O*) codesign --force --sign - "$binary" >/dev/null 2>&1 ;; esac
done < <(find "$PYTHON_FRAMEWORK/Versions/3.14" -type f \
    \( -name '*.so' -o -name '*.dylib' -o -name 'Python' -o -name 'python3.14' -o -name 'python3.14-intel64' \))
codesign --force --deep --sign - "$PYTHON_FRAMEWORK"
codesign --verify --deep --strict "$PYTHON_FRAMEWORK"

PYTHON_BIN="$PYTHON_FRAMEWORK/Versions/3.14/bin/python3.14"
SITE_PACKAGES="$PYTHON_FRAMEWORK/Versions/3.14/lib/python3.14/site-packages"
mkdir -p "$SITE_PACKAGES"
PYTHONHOME="$PYTHON_HOME" "$PYTHON_BIN" -m ensurepip --upgrade --default-pip
PYTHONHOME="$PYTHON_HOME" "$PYTHON_BIN" -m pip install \
    --disable-pip-version-check \
    --no-compile \
    --only-binary=:all: \
    --target "$SITE_PACKAGES" \
    "mutagen==$MUTAGEN_VERSION" \
    "yt-dlp-ejs==$YTDLP_EJS_VERSION" \
    "certifi==$CERTIFI_VERSION" \
    "requests==$REQUESTS_VERSION" \
    "urllib3==$URLLIB3_VERSION" \
    "websockets==$WEBSOCKETS_VERSION" \
    "charset-normalizer==$CHARSET_NORMALIZER_VERSION" \
    "idna==$IDNA_VERSION" \
    "spotapi[pymongo,redis,websocket]==$SPOTAPI_VERSION" \
    "ytmusicapi==$YTMUSICAPI_VERSION"
cp -R "$WORKSPACE/yt-dlp/yt_dlp" "$SITE_PACKAGES/yt_dlp"
cp "$YTDLP_TARBALL" "$RUNTIME/third-party-sources/"
# Retain the exact catalog/search sources and their PyPI checksums with the
# binary runtime, including SpotAPI's corresponding GPL source.
PYTHONHOME="$PYTHON_HOME" "$PYTHON_BIN" - "$SPOTAPI_VERSION" "$YTMUSICAPI_VERSION" "$RUNTIME/third-party-sources" <<'PY'
import hashlib, json, pathlib, sys, urllib.request
destination = pathlib.Path(sys.argv[3])
for name, version in (("spotapi", sys.argv[1]), ("ytmusicapi", sys.argv[2])):
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as response:
        release = json.load(response)
    source = next(item for item in release["urls"] if item["packagetype"] == "sdist")
    with urllib.request.urlopen(source["url"], timeout=60) as response:
        data = response.read()
    assert hashlib.sha256(data).hexdigest() == source["digests"]["sha256"]
    (destination / source["filename"]).write_bytes(data)
PY
PYTHONHOME="$PYTHON_HOME" "$PYTHON_BIN" "$SCRIPT_DIRECTORY/merge-python-wheels.py" "$SITE_PACKAGES"
codesign --force --deep --sign - "$PYTHON_FRAMEWORK"
codesign --verify --deep --strict "$PYTHON_FRAMEWORK"
ln -s "../Python.framework/Versions/Current/bin/python3.14" "$RUNTIME/bin/python3"
cat > "$RUNTIME/bin/yt-dlp" <<'YTDLP'
#!/bin/sh
SCRIPT_DIRECTORY="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
export PYTHONHOME="$SCRIPT_DIRECTORY/../Python.framework/Versions/Current"
exec "$SCRIPT_DIRECTORY/python3" -m yt_dlp "$@"
YTDLP
chmod 755 "$RUNTIME/bin/yt-dlp"

CLANG="$(xcrun --find clang)"
SDK="$(xcrun --sdk macosx --show-sdk-path)"
JOBS="${BUILD_JOBS:-4}"
SOURCE="$WORKSPACE/ffmpeg-$FFMPEG_VERSION"
for architecture in arm64 x86_64; do
    PREFIX="$WORKSPACE/ffmpeg-$architecture"
    BUILD="$WORKSPACE/ffmpeg-build-$architecture"
    mkdir -p "$BUILD"
    (
        cd "$BUILD"
        "$SOURCE/configure" \
            --prefix="$PREFIX" \
            --target-os=darwin \
            --arch="$architecture" \
            --enable-cross-compile \
            --sysroot="$SDK" \
            --cc="$CLANG -arch $architecture" \
            --extra-cflags="-isysroot $SDK -mmacosx-version-min=12.0" \
            --extra-ldflags="-isysroot $SDK -mmacosx-version-min=12.0" \
            --enable-shared \
            --disable-static \
            --enable-pic \
            --disable-gpl \
            --disable-version3 \
            --disable-nonfree \
            --disable-ffplay \
            --disable-debug \
            --disable-doc \
            --disable-autodetect \
            --disable-x86asm \
            --enable-zlib
        make -j"$JOBS"
        make install
    )
done

for program in ffmpeg ffprobe; do
    xcrun lipo -create \
        "$WORKSPACE/ffmpeg-arm64/bin/$program" \
        "$WORKSPACE/ffmpeg-x86_64/bin/$program" \
        -output "$RUNTIME/bin/$program"
    chmod 755 "$RUNTIME/bin/$program"
    install_name_tool -add_rpath "@executable_path/../lib" "$RUNTIME/bin/$program"
    while IFS= read -r dependency; do
        case "$dependency" in
            /System/*|/usr/lib/*|@*) ;;
            *) install_name_tool -change "$dependency" "@rpath/${dependency##*/}" "$RUNTIME/bin/$program" ;;
        esac
    done < <(otool -L "$RUNTIME/bin/$program" | sed -n 's/^[[:space:]]*\([^[:space:]]*\) (compatibility version.*$/\1/p' | sort -u)
done

cp -R "$WORKSPACE/ffmpeg-arm64/lib/." "$RUNTIME/lib/"
while IFS= read -r arm_library; do
    [ -f "$arm_library" ] || continue
    case "$arm_library" in *.dylib) ;; *) continue ;; esac
    name="${arm_library##*/}"
    x86_library="$WORKSPACE/ffmpeg-x86_64/lib/$name"
    if [ -f "$x86_library" ]; then
        xcrun lipo -create "$arm_library" "$x86_library" -output "$RUNTIME/lib/$name"
    fi
done < <(find "$WORKSPACE/ffmpeg-arm64/lib" -maxdepth 1 -type f -name '*.dylib' ! -name '._*')
while IFS= read -r library; do
    [ -f "$library" ] || continue
    case "$library" in *.dylib) ;; *) continue ;; esac
    name="${library##*/}"
    install_name_tool -id "@rpath/$name" "$library"
    install_name_tool -add_rpath "@loader_path" "$library"
    while IFS= read -r dependency; do
        case "$dependency" in
            /System/*|/usr/lib/*|@*) ;;
            *) install_name_tool -change "$dependency" "@rpath/${dependency##*/}" "$library" ;;
        esac
    done < <(otool -L "$library" | sed -n 's/^[[:space:]]*\([^[:space:]]*\) (compatibility version.*$/\1/p' | sort -u)
done < <(find "$RUNTIME/lib" -maxdepth 1 -type f -name '*.dylib' ! -name '._*')

xcrun lipo -create "$QJS_ARM64" "$QJS_X86_64" -output "$RUNTIME/bin/qjs"
chmod 755 "$RUNTIME/bin/qjs"

cp "$PYTHON_FRAMEWORK/Versions/3.14/lib/python3.14/LICENSE.txt" "$RUNTIME/third-party-licenses/Python-PSF-License.txt"
cp "$WORKSPACE/yt-dlp/LICENSE" "$RUNTIME/third-party-licenses/yt-dlp-License.txt"
curl --fail --location --retry 2 --output "$RUNTIME/third-party-licenses/QuickJS-NG-License.txt" "https://raw.githubusercontent.com/quickjs-ng/quickjs/v$QUICKJS_VERSION/LICENSE"
for license in "$SITE_PACKAGES"/*.dist-info/licenses/*; do
    [ -f "$license" ] || continue
    cp "$license" "$RUNTIME/third-party-licenses/$(basename "$(dirname "$(dirname "$license")")")-$(basename "$license")"
done
cat > "$RUNTIME/THIRD_PARTY_NOTICES.txt" <<EOF
Playlist Sync includes these open-source runtime components:

Python $PYTHON_VERSION — PSF License; see third-party-licenses/Python-PSF-License.txt.
yt-dlp $YT_DLP_VERSION — Unlicense; see third-party-licenses/yt-dlp-License.txt.
yt-dlp source: third-party-sources/yt-dlp.tar.gz.
FFmpeg $FFMPEG_VERSION — configured with GPL, version 3, and nonfree components disabled. Its dynamically linked libraries and source are included under the applicable LGPL terms. Source: third-party-sources/ffmpeg-$FFMPEG_VERSION.tar.xz.
QuickJS-NG $QUICKJS_VERSION — MIT License; see third-party-licenses/QuickJS-NG-License.txt.
Python packages: mutagen $MUTAGEN_VERSION, yt-dlp-ejs $YTDLP_EJS_VERSION, certifi $CERTIFI_VERSION, requests $REQUESTS_VERSION, urllib3 $URLLIB3_VERSION, websockets $WEBSOCKETS_VERSION, charset-normalizer $CHARSET_NORMALIZER_VERSION, and idna $IDNA_VERSION. Their license files are in third-party-licenses/.
Spotify catalog: SpotAPI $SPOTAPI_VERSION (GPL-3.0), https://pypi.org/project/spotapi/$SPOTAPI_VERSION/.
YouTube Music search: ytmusicapi $YTMUSICAPI_VERSION (MIT), https://github.com/sigma67/ytmusicapi.

FFmpeg was configured for shared LGPL libraries on macOS 12+ for arm64 and x86_64. The command-line programs and libraries are separate Mach-O files inside this app bundle.
EOF

PYTHONHOME="$PYTHON_HOME" "$RUNTIME/bin/python3" -B -c 'import ssl, hashlib, certifi, mutagen, requests, urllib3, websockets, yt_dlp, yt_dlp_ejs, spotapi, ytmusicapi; print(yt_dlp.version.__version__)'
"$RUNTIME/bin/qjs" -e 'if (1 + 1 !== 2) throw new Error("QuickJS check failed")'
"$RUNTIME/bin/ffmpeg" -version >/dev/null
"$RUNTIME/bin/ffprobe" -version >/dev/null
for codec_mode in decoders encoders; do
    if ! "$RUNTIME/bin/ffmpeg" -hide_banner -"$codec_mode" 2>&1 | awk '$2 == "png" { found = 1 } END { exit !found }'; then
        echo "Bundled FFmpeg is missing the PNG $codec_mode required for playlist artwork." >&2
        exit 1
    fi
done
printf 'Built relocatable runtime: %s\n' "$RUNTIME"
bash "$SCRIPT_DIRECTORY/verify-runtime.sh" "$RUNTIME"
