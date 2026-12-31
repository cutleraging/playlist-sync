"""Console worker for the windowed app; packaged beside Playlist Sync.exe."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "code"))


def main() -> int:
    # UTF-8 is essential when a Windows locale would otherwise use cp1252.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "--spotify-catalog":
        import spotify_catalog
        return spotify_catalog.main(sys.argv[2:])
    if mode == "-B" and len(sys.argv) > 2 and Path(sys.argv[2]).name == "normalize_track_metadata.py":
        # Reviewed-download helpers call PYTHON_BIN -B normalizer.py. In a
        # frozen build the module is bundled; there is no external interpreter.
        import normalize_track_metadata
        return normalize_track_metadata.main(sys.argv[3:])
    if mode == "--audio-qc":
        import playlist_library
        # The shared library CLI parses sys.argv directly. Remove our dispatch
        # flag for this invocation only, preserving --job and its path.
        original = sys.argv
        try:
            sys.argv = [original[0], *original[2:]]
            return playlist_library.main()
        finally:
            sys.argv = original
    if mode == "--audio-qc-scan":
        from audio_qc import scan_worker
        return scan_worker()
    if mode == "--desktop-sync":
        import desktop_sync
        return desktop_sync.main(sys.argv[2:])
    if mode == "--account-check":
        import account_connection
        print(json.dumps(account_connection.check(sys.argv[2]), ensure_ascii=False))
        return 0
    if mode in {"--drm", "--youtube-replacements"}:
        import drm_replacements
        import youtube_replacements
        module = drm_replacements if mode == "--drm" else youtube_replacements
        return module.main(sys.argv[2:])
    if mode == "--self-test":
        if os.name == "nt":
            import webview
            import clr
            import credentials
            assert credentials.protect(credentials.protect(b"packaged-fixture"), decrypt=True) == b"packaged-fixture"
        import certifi
        import mutagen.mp4
        import requests
        import ssl
        import yt_dlp
        import yt_dlp_ejs
        import spotapi
        import ytmusicapi
        from importlib.resources import files
        for name in ("core.min.js", "lib.min.js"):
            assert files("yt_dlp_ejs.yt.solver").joinpath(name).read_bytes(), "Bundled YouTube solver data is missing"
        import desktop_sync
        assert ssl.create_default_context(cafile=certifi.where()).get_ca_certs()
        from desktop_platform import exclusive_lock
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            with exclusive_lock(Path(directory) / "probe.lock"):
                try:
                    with exclusive_lock(Path(directory) / "probe.lock"):
                        raise AssertionError("A second writer acquired the lock")
                except RuntimeError:
                    pass
            # Exercise the packaged sync adapter with the real filename renderer.
            # Global filename trimming can otherwise truncate an absolute parent.
            library = Path(directory) / ("Long music library " * 5).strip()
            playlist = dict(name="Public Fixture", service="YouTube",
                            url="https://www.youtube.com/playlist?list=PLfixture")
            arguments = desktop_sync.download_arguments(playlist, library, Path(directory) / "state")
            options = ["--output", arguments[arguments.index("--output") + 1], "--windows-filenames"]
            if "--trim-filenames" in arguments:
                options.extend(("--trim-filenames", arguments[arguments.index("--trim-filenames") + 1]))
            parsed = yt_dlp.parse_options(options)
            with yt_dlp.YoutubeDL(dict(parsed.ydl_opts, quiet=True)) as downloader:
                filename = Path(downloader.prepare_filename(dict(id="fixture", title="Song", ext="m4a")))
            assert filename.parent == library / "Public Fixture", "Output filename escaped the playlist directory"
            assert filename.name == "Song [fixture].m4a", "Output filename lost its track identity"
        print("Worker imports, bundled CA roots, and exclusive locking passed.")
        return 0
    # Every external yt-dlp call targets this executable. No shell or scripts.
    import yt_dlp
    yt_dlp.main(sys.argv[1:])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        # Never echo environment or imported cookie contents on failures.
        print("Playlist Sync worker failed. Check the playlist, account access, and bundled tools.", file=sys.stderr)
        raise SystemExit(1)
