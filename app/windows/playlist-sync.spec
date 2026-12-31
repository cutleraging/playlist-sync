# Run with PyInstaller on Windows; both EXEs share the same dependency directory.
import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, copy_metadata

root = Path(SPECPATH).parents[1]
sys.path.insert(0, str(Path(SPECPATH)))
from build_support import package_data, python_license_data
runtime = Path(os.environ['PLAYLIST_SYNC_WINDOWS_RUNTIME']).resolve()
datas = package_data(root, runtime) + python_license_data(Path(sys.base_prefix))
binaries, hiddenimports = [], []
for package in ('webview', 'pythonnet', 'clr_loader', 'yt_dlp', 'yt_dlp_ejs', 'certifi', 'mutagen', 'spotapi', 'ytmusicapi', 'curl_cffi'):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports
for distribution in ('pywebview', 'yt-dlp', 'yt-dlp-ejs', 'certifi', 'mutagen', 'requests', 'urllib3', 'websockets'):
    datas += copy_metadata(distribution)
paths = [str(root / 'code'), str(root / 'app' / 'windows')]
options = dict(pathex=paths, binaries=binaries, datas=datas, hiddenimports=hiddenimports + ['clr', 'audio_qc', 'audio_review'],
               excludes=['PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'gtk', 'gi', 'AppKit', 'WebKit'],
               noarchive=False)
gui = Analysis([str(root / 'app' / 'windows' / 'host.py')], **options)
worker = Analysis([str(root / 'app' / 'windows' / 'worker.py')], **options)
gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name='Playlist Sync',
              console=False, debug=False, strip=False, upx=False)
worker_exe = EXE(PYZ(worker.pure), worker.scripts, [], exclude_binaries=True, name='playlist-sync-worker',
                 console=True, debug=False, strip=False, upx=False)
bundle = COLLECT(gui_exe, worker_exe, gui.binaries, gui.datas, worker.binaries, worker.datas,
                 name='Playlist Sync', strip=False, upx=False)
