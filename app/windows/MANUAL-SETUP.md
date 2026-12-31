# Approved setup in the existing Windows VM

Latest result, 2026-10-17: WebView2 155.0.4283.60 and .NET Full Release 533509 were verified. The installed Python 3.15 ARM64 was retained; approved official CPython 3.13.16 x64 was installed per-user after SHA-256 and Windows Authenticode checks, with installer exit code 0. It reports `win-amd64` and the standard GIL-enabled ABI. The Windows ZIP now passes directory/extracted-ZIP offline checks and renders its GUI under ARM64 emulation. See [validation](../../.scratch/windows-desktop-app/validation-20261017.md). The user-approved `RemoteSigned` change applies only to the current PowerShell process; persistent scopes remain unchanged. Earlier setup notes below are historical.

The user approved official x64 Python, WebView2, and project-local build dependencies. Later inventory reports .NET Full Release `0x82405` (533509) in both registry views, meeting the requirement; no .NET installation is needed. Python and WebView2 keys were absent. Guest input automation remains unavailable, and prior ineffective guest input/Parallels CLI operations must not be repeated. No installer has been run by the agent.

## Download and verify in Windows

1. Download [Python 3.13.16 Windows installer (64-bit)](https://www.python.org/ftp/python/3.13.16/python-3.13.16-amd64.exe), linked from the [official release page](https://www.python.org/downloads/release/python-31316/). This standard x64 build matches the initial package strategy under Windows 11 ARM emulation. Do not choose the install manager, native ARM64 or free-threaded variants.
2. Open [Microsoft WebView2](https://developer.microsoft.com/en-us/microsoft-edge/webview2/), select **Evergreen Bootstrapper → Download**, and review its runtime agreement. The explicit **accept-and-download** step accepts Microsoft terms covering automatic updates, data collection and U.S. arbitration provisions. The agent has not accepted it. The user must review and accept it themselves if they agree. The bootstrapper selects the host runtime architecture.
3. With both files in Windows Downloads, run this verification block in normal, non-admin PowerShell. It launches neither installer; stop on any error.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $pythonSetup = Join-Path $env:USERPROFILE 'Downloads\python-3.13.16-amd64.exe'
    $webviewSetup = Join-Path $env:USERPROFILE 'Downloads\MicrosoftEdgeWebview2Setup.exe'
    $expected = 'fb4f9f5d438b2396da0086dc70b935c530cb578e37adc6d354f7ad2037fee83b'
    if ((Get-FileHash -LiteralPath $pythonSetup -Algorithm SHA256).Hash -ne $expected) {
        throw 'Python checksum mismatch: do not run it.'
    }
    foreach ($item in @(@($pythonSetup, 'Python Software Foundation'), @($webviewSetup, 'Microsoft Corporation'))) {
        $signature = Get-AuthenticodeSignature -LiteralPath $item[0]
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch [regex]::Escape($item[1])) {
            throw "Installer signature not verified: $($item[0]) / $($signature.Status)"
        }
        "VERIFIED: $($item[0]) / $($signature.SignerCertificate.Subject)"
    }
}
```

The agent downloaded the Python installer to Mac temporary storage on 2026-10-17 and verified that SHA-256 against Python.org. Its embedded certificate subject is Python Software Foundation, issued under Microsoft ID Verified Code Signing. Certificate extraction on macOS does not validate Windows Authenticode trust/timestamp; the block above must verify the actual guest files. No WebView2 installer was downloaded by the agent because the explicit agreement was left pending.

## Install manually

Run the verified Python installer normally. Choose **Customize installation**, keep **pip**, and deselect the **Python launcher**. On Advanced Options keep all-users installation, environment/PATH changes, file associations, debug and free-threaded binaries off. Set the location to the expanded `%LOCALAPPDATA%\Programs\Python\Python313` path. Review its license information and choose Install yourself. Do not select **Disable path length limit** afterward; that is a separate system-setting change.

Run the verified WebView2 bootstrapper normally, without Run as administrator. Non-elevated setup supports per-user installation; Microsoft's existing machine-wide Edge Updater can select/replace it with a machine-wide runtime. Stop at unexpected elevation or security-setting requests. Do not bypass warnings or change security settings.

## Minimal post-install verification

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -I -B -c "import sys,sysconfig; print(sys.version); print(sysconfig.get_platform()); print('freeThreaded=',bool(sysconfig.get_config_var('Py_GIL_DISABLED')))"
$wv = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
foreach ($v in '64','32') { foreach ($h in 'HKLM','HKCU') { "$h / $v-bit"; reg.exe query "$h\$wv" /v pv "/reg:$v" } }
```

Expected Python: 3.13.16, `win-amd64`, `freeThreaded=False`. At least one WebView2 `pv` must exceed `0.0.0.0`; absent alternate views may still print errors. These checks do not establish successful GUI rendering.

## Build handoff

The guest-visible project folder remains unknown. Open the actual `youtube-dl_sync` folder through Windows File Explorer, then open PowerShell there; do not guess a `\\Mac`/`\\psf` share. Confirm `Test-Path .\build-windows-app.ps1` returns True. Follow [README.md](README.md) for project-local venv installation, runtime staging and the build. Stop and report a script-policy block; no execution-policy bypass is authorized. No Windows ZIP or runtime test exists yet. The expected eventual artifact is `build/windows/Playlist Sync Windows x64.zip`, with extracted-ZIP checks and actual GUI testing reported separately.
