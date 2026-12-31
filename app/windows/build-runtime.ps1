[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$OutputDirectory,
    [switch]$AllowDownloads
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if (-not $AllowDownloads) {
    throw 'This step downloads Windows FFmpeg and QuickJS. Review runtime-lock.json, then rerun with -AllowDownloads to consent.'
}
if ((Test-Path $OutputDirectory) -and (Get-ChildItem -LiteralPath $OutputDirectory -Force | Measure-Object).Count -gt 0) {
    throw "Output directory must be empty: $OutputDirectory"
}
$lock = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'runtime-lock.json') -Raw | ConvertFrom-Json
$temporary = Join-Path ([IO.Path]::GetTempPath()) ('playlist-sync-runtime-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $temporary, $OutputDirectory -Force | Out-Null
function Get-VerifiedFile([string]$Url, [string]$Hash, [string]$Destination) {
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Destination
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $Destination).Hash.ToLowerInvariant() -ne $Hash) {
        throw "Downloaded file failed its pinned SHA-256 check: $Url"
    }
}
try {
    $archive = Join-Path $temporary 'ffmpeg.zip'
    Get-VerifiedFile $lock.ffmpeg.url $lock.ffmpeg.sha256 $archive
    Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $temporary 'ffmpeg')
    $ffmpegRoot = @(Get-ChildItem -LiteralPath (Join-Path $temporary 'ffmpeg') -Directory)
    if ($ffmpegRoot.Count -ne 1) { throw 'Unexpected FFmpeg archive layout.' }
    foreach ($name in @('ffmpeg.exe', 'ffprobe.exe')) {
        Copy-Item -LiteralPath (Join-Path $ffmpegRoot[0].FullName ('bin/' + $name)) -Destination $OutputDirectory
    }
    # Preserve the supplier's complete documentation, license, and provenance.
    Copy-Item -LiteralPath (Join-Path $ffmpegRoot[0].FullName 'LICENSE') -Destination (Join-Path $OutputDirectory 'FFmpeg-LICENSE.txt')
    Copy-Item -LiteralPath (Join-Path $ffmpegRoot[0].FullName 'README.txt') -Destination (Join-Path $OutputDirectory 'FFmpeg-README.txt')
    Copy-Item -LiteralPath (Join-Path $ffmpegRoot[0].FullName 'doc') -Destination (Join-Path $OutputDirectory 'ffmpeg-doc') -Recurse
    Get-VerifiedFile $lock.quickjs.url $lock.quickjs.sha256 (Join-Path $OutputDirectory 'qjs.exe')
    Invoke-WebRequest -UseBasicParsing -Uri ('https://raw.githubusercontent.com/quickjs-ng/quickjs/v' + $lock.quickjs.version + '/LICENSE') -OutFile (Join-Path $OutputDirectory 'QuickJS-LICENSE.txt')
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'runtime-lock.json') -Destination $OutputDirectory
    $hashes = @{}
    foreach ($name in @('ffmpeg.exe', 'ffprobe.exe', 'qjs.exe')) {
        $hashes[$name] = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $OutputDirectory $name)).Hash.ToLowerInvariant()
    }
    $hashes | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $OutputDirectory 'runtime-manifest.json') -Encoding UTF8
    Write-Host "Verified runtime staged at $OutputDirectory. No downloaded executable was run."
} finally {
    Remove-Item -LiteralPath $temporary -Recurse -Force
}
