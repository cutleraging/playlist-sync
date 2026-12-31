# Windows build prerequisites

## Machine and separately installed prerequisites

| Component | Official source | Scope and cost | Existing script behavior |
| --- | --- | --- | --- |
| Existing Windows session with an x64 build process: native x64, or Windows 11 ARM64 with x64 emulation | [Microsoft Windows](https://www.microsoft.com/windows), [ARM emulation](https://learn.microsoft.com/en-us/windows/arm/apps-on-arm-x86-emulation) | A valid Windows license is required. Reusing an existing PC/VM avoids buying another VM product. | Never installs, activates, purchases, or starts Windows. |
| Parallels Desktop, only if choosing the Mac VM route | [Parallels](https://www.parallels.com/products/desktop/), [separate Windows license](https://kb.parallels.com/9003) | Optional commercial software. Windows is not included in a Parallels purchase. No purchase is required by the build if a Windows PC/runner already exists. | Never installs, initializes, licenses, or starts Parallels or a VM. |
| **Standard GIL-enabled CPython 3.12/3.13 x64**, platform `win-amd64`; proposed new install: **3.13.16 x64** | [Official CPython 3.13.16](https://www.python.org/downloads/release/python-31316/), [Python.org Windows downloads](https://www.python.org/downloads/windows/) | Free under the PSF license. If needed, approve the current-user installation first. Passing `-Python` with its full path avoids a permanent PATH edit; no launcher, file-association or alias change is required. | Checks the selected interpreter, venv, standard ABI and PyInstaller x64 bootloader. Does not download/install Python. Rejects ARM64/32-bit/free-threaded Python and unsupported minor versions. |
| PowerShell 5.1 or newer | Windows PowerShell is included with Windows; [PowerShell 7](https://learn.microsoft.com/powershell/scripting/install/installing-powershell-on-windows) is optional | No separate paid product is required. No new PowerShell installation is needed if 5.1 is available. Existing script execution policy must permit the scripts. | Uses the existing shell. Does not change execution policy, registry policy, or security settings. |
| **.NET Framework 4.8 or compatible 4.8.1 Runtime** | [Microsoft Runtime download](https://dotnet.microsoft.com/en-us/download/dotnet-framework/net48), [installed Windows versions](https://learn.microsoft.com/en-us/dotnet/framework/install/on-windows-and-server) | A Windows system component, often already installed. If missing, its machine-wide installation/elevation and any restart need separate approval. The .NET SDK and Developer Pack are not required. | Does not download/install .NET. Packaged worker probes load CLR through pythonnet, so the runtime must be usable for those checks. |
| **Microsoft Edge WebView2 Evergreen Runtime**, for GUI launch/testing | [Microsoft download](https://developer.microsoft.com/en-us/microsoft-edge/webview2/), [installation scope](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution#installing-the-runtime-as-per-machine-or-per-user) | Microsoft runtime terms apply; no separate runtime purchase is part of this project. Non-elevated setup supports per-user installation; Microsoft may replace it with a machine-wide install when its machine-wide Edge Updater is present. Elevated setup is machine-wide. | Does not download/install WebView2 or launch the GUI during the build. A successful freeze/offline worker probe alone does not verify WebView2 rendering. |

## Packages installed only with explicit consent

`build-windows-app.ps1 -InstallDependencies -AllowToolExecution` creates/reuses `build/windows/venv` and runs pip there. With `-BuildDirectory`, it instead uses the isolated `venv` under that build directory; use a Windows-local directory when the source is on a Mac share to prevent AppleDouble metadata entering dependency discovery or packaging. It does not install these packages into system Python. Pip can also write its normal per-user download cache and temporary build files. The default source is [PyPI](https://pypi.org/) / `files.pythonhosted.org`; an existing approved pip mirror/configuration can affect resolution. The script does not alter that configuration.

The exact direct requirements are:

| Distribution | Pinned version | Official release |
| --- | --- | --- |
| PyInstaller | 6.11.1 | [PyPI](https://pypi.org/project/pyinstaller/6.11.1/) |
| pywebview | 5.4 | [PyPI](https://pypi.org/project/pywebview/5.4/) |
| yt-dlp | 2026.8.19 | [PyPI](https://pypi.org/project/yt-dlp/2026.8.19/) |
| yt-dlp-ejs | 0.8.0 | [PyPI](https://pypi.org/project/yt-dlp-ejs/0.8.0/) |
| Mutagen | 1.48.1 | [PyPI](https://pypi.org/project/mutagen/1.48.1/) |
| certifi | 2026.7.22 | [PyPI](https://pypi.org/project/certifi/2026.7.22/) |
| Requests | 2.34.2 | [PyPI](https://pypi.org/project/requests/2.34.2/) |
| urllib3 | 2.7.0 | [PyPI](https://pypi.org/project/urllib3/2.7.0/) |
| websockets | 17.0.1 | [PyPI](https://pypi.org/project/websockets/17.0.1/) |
| SpotAPI with pymongo, redis and websocket extras | 1.2.8 | [PyPI](https://pypi.org/project/spotapi/1.2.8/) |
| ytmusicapi | 1.12.1 | [PyPI](https://pypi.org/project/ytmusicapi/1.12.1/) |

Review the direct and transitive dependencies before installing. The Windows bridge requires pythonnet/CLR loader dependencies; PyInstaller and Requests also resolve support packages. Transitive versions are not fully locked or resolved yet, so this is not an exact complete installation manifest. The build writes `build-requirements.txt` after installation. If exact transitive versions must be approved first, resolution/report review on the chosen Windows host is a separate pending step, before installation. Pip installation can execute Python build/install backends; it is not merely copying inert files.

These packages do not require buying a commercial development-tool license. Their individual redistribution terms still apply. The package explicitly includes and verifies the selected interpreter's PSF license under `_internal/licenses/Python`. PyInstaller's [bootloader exception](https://pyinstaller.org/en/stable/license.html) does not remove obligations imposed by bundled dependencies. Mutagen is [GPL-licensed](https://github.com/quodlibet/mutagen/blob/main/COPYING); preserve its license and provide the applicable corresponding-source materials before handing the bundle to recipients.

## Native tools downloaded and staged

`app/windows/build-runtime.ps1 -AllowDownloads` downloads the following, verifies the pinned executable/archive SHA-256 values in `runtime-lock.json`, and extracts/copies files into the chosen **empty runtime staging directory** (normally under Windows `%TEMP%`). It does not install them system-wide or execute downloaded binaries.

| Tool | Download source | Files retained | License/payment |
| --- | --- | --- | --- |
| FFmpeg/FFprobe 9.0.2 x64 | [Gyan's Windows build](https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-essentials_build.zip), linked by [FFmpeg's download page](https://ffmpeg.org/download.html) | `ffmpeg.exe`, `ffprobe.exe`, supplier license/README/docs; not FFplay | This Gyan build is GPLv3, with other bundled libraries. No tool purchase is required. Corresponding-source and notice obligations apply to tester redistribution as well as public releases. |
| QuickJS-NG 0.17.0 x64 | [Official GitHub release](https://github.com/quickjs-ng/quickjs/releases/tag/v0.17.0) | `qjs.exe` and the upstream license fetched from the release tag | MIT license; no purchase required. Preserve the license. |

The scripts currently preserve notices and source links, but **do not assemble a complete corresponding-source distribution/offer** for all GPL components. Finish that handoff material before sending a tester ZIP. Building privately on the approved machine is a separate step from distributing it. See [FFmpeg's license guidance](https://ffmpeg.org/legal.html) and `THIRD-PARTY.md`.
