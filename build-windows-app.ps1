[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$RuntimeDirectory,
    [string]$Python = 'python',
    [string]$BuildDirectory,
    [switch]$InstallDependencies,
    [switch]$AllowToolExecution
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'Build the Windows executable on Windows. PyInstaller does not cross-build Windows apps on macOS.'
}
if (-not $AllowToolExecution) {
    throw 'This build runs Python, PyInstaller, and bundled tools for offline checks. Review the script, then pass -AllowToolExecution to consent.'
}
$root = $PSScriptRoot
$runtime = (Resolve-Path -LiteralPath $RuntimeDirectory).Path
foreach ($file in @('ffmpeg.exe', 'ffprobe.exe', 'qjs.exe', 'runtime-lock.json', 'runtime-manifest.json', 'FFmpeg-LICENSE.txt', 'QuickJS-LICENSE.txt')) {
    if (-not (Test-Path -LiteralPath (Join-Path $runtime $file) -PathType Leaf)) { throw "Runtime is missing $file" }
}
$outputDirectory = Join-Path $root 'build/windows'
# A Mac shared volume can create AppleDouble files inside venv metadata and the
# collected bundle. A Windows-local build directory keeps those files out of
# dependency discovery and packaging; final ZIP output stays at the repo path.
$build = if ($BuildDirectory) { [IO.Path]::GetFullPath($BuildDirectory) } else { $outputDirectory }
$venv = Join-Path $build 'venv'
New-Item -ItemType Directory -Path $build, $outputDirectory -Force | Out-Null
& $Python (Join-Path $root 'app/windows/build_support.py') --check-python
if ($LASTEXITCODE -ne 0) { throw 'Standard CPython 3.12 or 3.13 x64 is required; it is not installed by this script.' }
if ($InstallDependencies) {
    & $Python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Creating the isolated build venv failed.' }
    & (Join-Path $venv 'Scripts/python.exe') -m pip install -r (Join-Path $root 'app/windows/requirements-build.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Installing build dependencies failed.' }
}
$buildPython = Join-Path $venv 'Scripts/python.exe'
if (-not (Test-Path -LiteralPath $buildPython)) {
    throw 'Build dependencies are absent. Review requirements-build.txt and pass -InstallDependencies to install them only into build/windows/venv.'
}
& $buildPython (Join-Path $root 'app/windows/build_support.py') --check-python --check-packager
if ($LASTEXITCODE -ne 0) { throw 'The build venv must use standard CPython 3.12/3.13 x64 and the matching PyInstaller x64 bootloader.' }
Push-Location $root
$previousRuntime = $env:PLAYLIST_SYNC_WINDOWS_RUNTIME
$previousPath = $env:PATH
try {
    $env:PATH = $runtime + [IO.Path]::PathSeparator + $env:PATH
    & $buildPython -B -m unittest discover -s app/windows/tests -p 'test_*.py'
    if ($LASTEXITCODE -ne 0) { throw 'Windows source tests failed.' }
    $env:PLAYLIST_SYNC_WINDOWS_RUNTIME = $runtime
    & $buildPython -m PyInstaller --noconfirm --clean --distpath (Join-Path $build 'dist') --workpath (Join-Path $build 'work') (Join-Path $root 'app/windows/playlist-sync.spec')
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
    $app = Join-Path $build 'dist/Playlist Sync'
    Copy-Item -LiteralPath (Join-Path $root 'app/windows/TESTING.md') -Destination (Join-Path $app 'README.txt')
    Copy-Item -LiteralPath (Join-Path $root 'app/windows/THIRD-PARTY.md') -Destination $app
    & $buildPython -m pip freeze | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $app 'build-requirements.txt')
    & $buildPython (Join-Path $root 'app/windows/verify_package.py') --directory $app --run-tools
    if ($LASTEXITCODE -ne 0) { throw 'Packaged tool verification failed.' }
    $zip = Join-Path $outputDirectory 'Playlist Sync Windows x64.zip'
    # Package an explicit output allowlist; settings, cookies, media, and repo logs never enter it.
    & $buildPython (Join-Path $root 'app/windows/package_zip.py') $app $zip
    if ($LASTEXITCODE -ne 0) { throw 'Creating the portable tester ZIP failed.' }
    & $buildPython (Join-Path $root 'app/windows/verify_package.py') --zip $zip --run-tools
    if ($LASTEXITCODE -ne 0) { throw 'ZIP-extracted package verification failed.' }
    Write-Host "Built Windows x64 tester package: $zip"
    Write-Host 'Offline package checks passed. GUI and real-service testing remain separate; follow README.txt.'
} finally {
    $env:PLAYLIST_SYNC_WINDOWS_RUNTIME = $previousRuntime
    $env:PATH = $previousPath
    Pop-Location
}
