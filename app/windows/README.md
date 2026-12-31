# Windows build and verification

The first Windows x64 tester ZIP was built and passed offline package checks on 2026-10-17 under Windows 11 ARM64 emulation. The ZIP-extracted GUI rendered successfully from a path containing spaces and a non-ASCII character. See [the validation report](../../.scratch/windows-desktop-app/validation-20261017.md) for evidence and remaining GUI/service QA. [MANUAL-SETUP.md](MANUAL-SETUP.md) retains the prerequisite setup instructions.

The Windows implementation uses the existing HTML/CSS/JavaScript interface in a pywebview WebView2 window. The native Python host manages settings, folder selection, accounts, review decisions, and a separate worker. The worker reuses `app_playlist_runner.py`, source-aware content deduplication, metadata normalization, and the reviewed replacement modules. `desktop_sync.py` supplies orchestration without Bash, WSL, Git Bash, or a system Python on tester PCs. The macOS Swift host and its build command remain separate.

**Current handoff status:** `build/windows/Playlist Sync Windows x64.zip` exists. Final directory and ZIP-extracted Windows offline probes passed; the native source suite ran 58 tests with three platform-specific skips. Actual WebView2 rendering, native Unicode folder selection, public YouTube download and safe stop were exercised. QA caught and fixed absolute output-path truncation. The rebuilt app then downloaded the fixture into a new empty Unicode destination at the correct path, and its repeat sync skipped the unchanged file with no duplicates or archive changes. See the validation report for the exact scope and remaining clean-PC, account/service and native Intel/AMD coverage. No publication or upload occurred.

## Build locally on Windows

Review the [prerequisite, install-scope, license, and approval checklist](PREREQUISITES.md) before choosing a machine or installing anything.

For a read-only prerequisite inventory, run `./app/windows/inspect-prerequisites.ps1` in an existing non-admin Windows PowerShell session. It reads OS/CPU details, both 32-bit and 64-bit registry views, Python registrations, command locations, and standard install folders without installing anything or following Store aliases. Registry results distinguish `found`, `missingKey`, `missingValue`, and `readError`. Optionally pass `-PythonPath 'C:\full\path\python.exe'` for an already installed interpreter to query its version, architecture, and relevant distribution metadata. The probe does not import those packages, sync music, or run a build. No execution-policy bypass is included.

If the project path is not yet known in the Windows guest, paste the complete block from [inspect-prerequisites-manual.ps1](inspect-prerequisites-manual.ps1) into the existing PowerShell window from any directory. It prints labeled registry/file results and errors and never launches Python or an installer. Microsoft documents the existing WebView2 runtime identifier `{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}` in its [distribution guide](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution#detect-if-a-webview2-runtime-is-already-installed). The earlier probe's defects were silent read failures and incomplete registry-view coverage, not that identifier. A nonzero WebView2 `pv` and .NET `Release >= 528040` (`0x80ea8`) detect the required registered runtimes; successful GUI loading still needs a Windows test. Python file/registry candidates can be stale and do not establish a working x64 interpreter; no candidates in standard locations do not rule out a custom install.

Use Windows 10/11 x64, or the [Windows 11 ARM64 emulation route](ARCHITECTURE.md), with standard GIL-enabled CPython 3.12/3.13 x64 (`win-amd64`) and PowerShell 5.1 or newer. For a new interpreter installation, the proposed current release is official CPython 3.13.16 x64, subject to approval. With prerequisites already present, the app build and repo venv need no administrator access; a missing Windows runtime can require a separately approved system installation. The scripts do not install Python, WebView2, .NET, or alter execution/security policy. If a prerequisite is missing or policy blocks a script, resolve that with the owner first.

Review `requirements-build.txt` and `runtime-lock.json`. After explicitly consenting to the downloads, isolated Python dependency installation, and tool execution, run from the repository root:

```powershell
./app/windows/build-runtime.ps1 -OutputDirectory "$env:TEMP/playlist-sync-runtime" -AllowDownloads
./build-windows-app.ps1 -RuntimeDirectory "$env:TEMP/playlist-sync-runtime" -InstallDependencies -AllowToolExecution
```

Choose an empty runtime output directory. Runtime acquisition downloads pinned x64 FFmpeg 9.0.2 and QuickJS-NG 0.17.0 and checks their SHA-256 hashes before staging them. It does not execute downloaded tools. The build installs packages only under `build/windows/venv`, then builds both executables and runs offline probes. Later builds can omit `-InstallDependencies` to reuse the venv. Direct package versions are pinned; `build-requirements.txt` records all resolved dependencies in the package.

When the repository is on a Mac shared volume, pass `-BuildDirectory` with an empty Windows-local directory, for example `-BuildDirectory "$env:TEMP/playlist-sync-build"`. The isolated venv, PyInstaller work files and collected app then live under that directory; the final ZIP still goes to the repository's `build/windows` folder. Mac shared volumes can generate AppleDouble `._*` files for Windows-created files, including installed package metadata. Building locally prevents those files entering the bundle; package verification continues to reject them.

Successful output:

```text
build/windows/Playlist Sync Windows x64.zip
```

The ZIP contains an unsigned windowed app, console worker (launched without a visible console), Python and library dependencies, FFmpeg, FFprobe, QuickJS, notices, and a tester guide. WebView2 and .NET remain Windows prerequisites. The build never imports personal playlists, Mac state, media, credentials, or repo logs into the package. It does not run a sync or access an account.

Resources are explicitly allowlisted, including the supplier's documentation; Finder `._*` sidecars and unrelated runtime files are omitted. The build checks both interpreters for x64 architecture and standard ABI, and verifies PyInstaller selected its x64 bootloader. Before distributing a tester ZIP, also finish the GPL corresponding-source handoff described in `PREREQUISITES.md`; notices and upstream source links alone are not presented as a complete source distribution.

The build verifies the output folder and a freshly extracted ZIP: x64 PE headers, required resources, worker and WebView library imports, bundled TLS roots, lock contention, downloader version, QuickJS execution, AAC and 24-bit FLAC encode/probe, FLAC decoding, and PNG conversion. GUI launch, DPAPI behavior across Windows users, and real music-service access remain manual tests; see `TESTING.md`.

## Windows runner option

`.github/workflows/windows-build.yml` is a **manual** Windows Actions build. It runs only after an owner puts the code in a repository and explicitly dispatches it. It retains the tester ZIP as a workflow artifact for 14 days; it does not create a release. No code was pushed, workflow dispatched, service purchased, or artifact uploaded as part of this implementation. A local Windows machine or an already available Windows runner is sufficient; paid services are not required by the implementation.

PyInstaller does not cross-build Windows executables from macOS. This package was assembled inside the existing Parallels Windows 11 ARM64 VM, using verified standard CPython 3.13.16 x64 under emulation. WebView2 155.0.4283.60 and .NET Full Release 533509 were detected. The user approved process-only `RemoteSigned` for the existing PowerShell session; persistent policy scopes were unchanged. This is emulated x64 coverage, with native Intel/AMD testing still pending.

## Tests and inspection

On either platform, with the existing Python media dependencies available:

```sh
python3 -B -m unittest discover -s app/windows/tests -p 'test_*.py'
python3 -B -m unittest discover -s code/spotify-playlist-support/tests -p 'test_*.py'
node --check app/web/app.js
```

The Windows build runs the first suite. The legacy suite includes POSIX shell fixtures and is maintained/run on Mac; it is not reported as Windows runtime coverage. The real DPAPI test runs only on Windows, and tests needing FFmpeg skip if it is unavailable.

After obtaining a Windows ZIP, structural inspection can run on a Mac without executing Windows software:

```sh
python3 -B app/windows/verify_package.py --zip '/path/Playlist Sync Windows x64.zip'
```

On Windows, pass `--run-tools` only after consenting to execute the packaged binaries. A structural pass alone is not a runtime pass. PowerShell parsing and PyInstaller assembly also need verification on the Windows build host.

Sources: [PyInstaller platform-specific builds](https://pyinstaller.org/en/stable/operating-mode.html), [pywebview packaging](https://pywebview.flowrl.com/guide/freezing.html), [Windows web engine requirements](https://pywebview.flowrl.com/guide/web_engine.html), [Gyan Windows FFmpeg builds](https://www.gyan.dev/ffmpeg/builds/), [QuickJS-NG 0.17.0 assets](https://github.com/quickjs-ng/quickjs/releases/expanded_assets/v0.17.0).
