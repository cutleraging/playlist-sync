# Windows prerequisites and approval checklist

**Current result, 2026-10-17:** standard CPython 3.13.16 x64, WebView2 155.0.4283.60 and sufficient .NET were verified. The approved per-user Python installation and process-only `RemoteSigned` change were completed. The x64 ZIP passes offline probes and renders its GUI under Windows 11 ARM64 emulation. See [validation](../../.scratch/windows-desktop-app/validation-20261017.md). Earlier inventory/approval-planning notes below predate this completed build; expanded GUI/service and native Intel/AMD QA remain pending.

**Later session update:** the user approved official x64 Python, WebView2 and project-local build dependencies. .NET Full Release `0x82405` is already sufficient; Python/WebView2 registry keys were absent. No installer has been run. [Manual setup](MANUAL-SETUP.md) gives verified sources and Windows signature gates while guest automation remains unavailable. The original checklist below does not revoke that later approval; activation, security bypass, publishing and unrelated changes remain outside scope.

No Windows build, installation, VM start, upload, or publication is authorized by this checklist. It records what a later approved run would need and do.

## Machine and separately installed prerequisites

| Component | Official source | Scope and cost | Existing script behavior |
| --- | --- | --- | --- |
| Existing Windows session with an x64 build process: native x64, or Windows 11 ARM64 with x64 emulation | [Microsoft Windows](https://www.microsoft.com/windows), [ARM emulation](https://learn.microsoft.com/en-us/windows/arm/apps-on-arm-x86-emulation) | A valid Windows license is required. Reusing an existing PC/VM avoids buying another VM product. | Never installs, activates, purchases, or starts Windows. |
| Parallels Desktop, only if choosing the Mac VM route | [Parallels](https://www.parallels.com/products/desktop/), [separate Windows license](https://kb.parallels.com/9003) | Commercial software; existing entitlement is unknown. Windows is not included in a Parallels purchase. No purchase is required by the build if a Windows PC/runner already exists. | Never installs, initializes, licenses, or starts Parallels or a VM. |
| **Standard GIL-enabled CPython 3.12/3.13 x64**, platform `win-amd64`; proposed new install: **3.13.16 x64** | [Official CPython 3.13.16](https://www.python.org/downloads/release/python-31316/), [Python.org Windows downloads](https://www.python.org/downloads/windows/) | Free under the PSF license. If needed, approve the current-user installation first. Passing `-Python` with its full path avoids a permanent PATH edit; no launcher, file-association or alias change is required. | Checks the selected interpreter, venv, standard ABI and PyInstaller x64 bootloader. Does not download/install Python. Rejects ARM64/32-bit/free-threaded Python and unsupported minor versions. |
| PowerShell 5.1 or newer | Windows PowerShell is included with Windows; [PowerShell 7](https://learn.microsoft.com/powershell/scripting/install/installing-powershell-on-windows) is optional | No separate paid product is required. No new PowerShell installation is needed if 5.1 is available. Existing script execution policy must permit the scripts. | Uses the existing shell. Does not change execution policy, registry policy, or security settings. |
| **.NET Framework 4.8 or compatible 4.8.1 Runtime** | [Microsoft Runtime download](https://dotnet.microsoft.com/en-us/download/dotnet-framework/net48), [installed Windows versions](https://learn.microsoft.com/en-us/dotnet/framework/install/on-windows-and-server) | A Windows system component, often already installed. If missing, its machine-wide installation/elevation and any restart need separate approval. The .NET SDK and Developer Pack are not required. | Does not download/install .NET. Packaged worker probes load CLR through pythonnet, so the runtime must be usable for those checks. |
| **Microsoft Edge WebView2 Evergreen Runtime**, for GUI launch/testing | [Microsoft download](https://developer.microsoft.com/en-us/microsoft-edge/webview2/), [installation scope](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution#installing-the-runtime-as-per-machine-or-per-user) | Microsoft runtime terms apply; no separate runtime purchase is part of this project. Non-elevated setup supports per-user installation; Microsoft may replace it with a machine-wide install when its machine-wide Edge Updater is present. Elevated setup is machine-wide. | Does not download/install WebView2 or launch the GUI during the build. A successful freeze/offline worker probe alone does not verify WebView2 rendering. |

The user's later manual probe establishes Windows 11 Pro build 26200 on ARM64/Apple Silicon and PowerShell 5.1.26100.8655. The Python commands shown are WindowsApps aliases, not a verified interpreter. The user confirmed there was no additional .NET/WebView2 output; the previous probe hid read failures, so that silence does not establish absence. The [path-independent manual check](inspect-prerequisites-manual.ps1) prints labels and read errors across both registry views. See [the architecture review](ARCHITECTURE.md): the current plan is the x64 package using x64 CPython under Windows 11 emulation, with actual emulated and native x64 runtime tests reported separately. No native ARM64 artifact or tested ARM compatibility is claimed.

The builder now accepts **3.12 or 3.13** x64. For a new installation, propose **CPython 3.13.16 Windows installer (64-bit)**, standard GIL-enabled build, per-user with pip, and obtain approval first. The pinned PyInstaller version documents Python 3.13 support. Python.org's old 3.12.10 Windows installer is superseded; do not choose it merely to satisfy the earlier minor-version gate. A compatible existing interpreter may be reused after verification. No Python installer has been downloaded here.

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

Approve these **and their pip-resolved dependencies** if proceeding. The Windows bridge requires pythonnet/CLR loader dependencies; PyInstaller and Requests also resolve support packages. Transitive versions are not fully locked or resolved yet, so this is not an exact complete installation manifest. The build writes `build-requirements.txt` after installation. If exact transitive versions must be approved first, resolution/report review on the chosen Windows host is a separate pending step, before installation. Pip installation can execute Python build/install backends; it is not merely copying inert files.

These packages do not require buying a commercial development-tool license. Their individual redistribution terms still apply. The package explicitly includes and verifies the selected interpreter's PSF license under `_internal/licenses/Python`. PyInstaller's [bootloader exception](https://pyinstaller.org/en/stable/license.html) does not remove obligations imposed by bundled dependencies. Mutagen is [GPL-licensed](https://github.com/quodlibet/mutagen/blob/main/COPYING); preserve its license and provide the applicable corresponding-source materials before handing the bundle to recipients.

## Native tools downloaded and staged

`app/windows/build-runtime.ps1 -AllowDownloads` downloads the following, verifies the pinned executable/archive SHA-256 values in `runtime-lock.json`, and extracts/copies files into the chosen **empty runtime staging directory** (normally under Windows `%TEMP%`). It does not install them system-wide or execute downloaded binaries.

| Tool | Download source | Files retained | License/payment |
| --- | --- | --- | --- |
| FFmpeg/FFprobe 9.0.2 x64 | [Gyan's Windows build](https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-essentials_build.zip), linked by [FFmpeg's download page](https://ffmpeg.org/download.html) | `ffmpeg.exe`, `ffprobe.exe`, supplier license/README/docs; not FFplay | This Gyan build is GPLv3, with other bundled libraries. No tool purchase is required. Corresponding-source and notice obligations apply to tester redistribution as well as public releases. |
| QuickJS-NG 0.17.0 x64 | [Official GitHub release](https://github.com/quickjs-ng/quickjs/releases/tag/v0.17.0) | `qjs.exe` and the upstream license fetched from the release tag | MIT license; no purchase required. Preserve the license. |

The scripts currently preserve notices and source links, but **do not assemble a complete corresponding-source distribution/offer** for all GPL components. Finish that handoff material before sending a tester ZIP. Building privately on the approved machine is a separate step from distributing it. See [FFmpeg's license guidance](https://ffmpeg.org/legal.html) and `THIRD-PARTY.md`.

## Approvals for the next run

1. Identify the existing Windows PC/VM and approve its use. Approve VM startup separately if applicable; do not buy or activate Windows/Parallels without separate authorization.
2. Inspect architecture and installed prerequisites first. Approve only missing prerequisite installations, with their exact source/version and user/system scope. No security-policy bypass or automatic prerequisite repair is included.
3. Approve the runtime downloads/staging (`-AllowDownloads`) and pip installation into the repo venv (`-InstallDependencies`), including resolved dependencies and normal user cache/temp writes.
4. Approve tool execution (`-AllowToolExecution`): Python/venv/pip backends, PyInstaller/import hooks, local tests, then the generated worker plus FFmpeg/FFprobe/QuickJS probes. These checks create short synthetic media in temporary directories; they do not sync playlists, use accounts, or launch the GUI.
5. After successful packaging, approve launching the actual Windows GUI and any bounded live-service test. The app then writes its own profile under `%LOCALAPPDATA%\Playlist Sync` and music to the chosen folder. Sharing/uploading/publishing the ZIP, pushing code, dispatching CI, and optional signing/certificate purchases remain separate approvals. The current beta is unsigned; no certificate purchase is required to build it.

## Earlier Parallels failure

Only the read-only request `prlctl list -a` was issued. Its wrapper printed `/bin/ps: Operation not permitted` twice and then `Failed to initialize Parallels Desktop in unattended mode`. The inventory did not return a VM list. This is a session/runtime permission/bootstrap failure, not proof that no VM exists, that its license expired, or that the installation is corrupt. No separate automatic-approval rejection was returned.

No manual initialization command or `sudo inittool` repair was issued. No denied operation was retried. That CLI attempt did not establish VM availability or licensing. Later supported desktop/manual inspection established the existing Windows 11 ARM64 VM; its entitlement was not assessed or changed. Windows packaging/runtime QA is still pending, with no uncertain build outcome.
