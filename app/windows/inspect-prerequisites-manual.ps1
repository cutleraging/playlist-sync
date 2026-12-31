# Paste this entire block into Windows PowerShell 5.1. No project path is needed.
# Uses only Windows registry/file readers; it never runs Python or an installer.
& {
    $ErrorActionPreference = 'Continue'
    $reg = "$env:SystemRoot\System32\reg.exe"
    $runtime = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    foreach ($view in '64', '32') {
        foreach ($hive in 'HKLM', 'HKCU') {
            "=== PYTHON registry: $hive / $view-bit view ==="
            & $reg query "$hive\SOFTWARE\Python" /s "/reg:$view"
            if ($LASTEXITCODE -ne 0) { 'QUERY FAILED: see diagnostic above (missing key or read error).' }
            "=== WEBVIEW2: $hive / $view-bit view ==="
            & $reg query "$hive\SOFTWARE\Microsoft\EdgeUpdate\Clients\$runtime" /v pv "/reg:$view"
            if ($LASTEXITCODE -ne 0) { 'QUERY FAILED: see diagnostic above (missing key or read error).' }
        }
        "=== .NET 4 Full: HKLM / $view-bit view ==="
        & $reg query 'HKLM\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' /v Release "/reg:$view"
        if ($LASTEXITCODE -ne 0) { 'QUERY FAILED: see diagnostic above (missing key or read error).' }
    }
    '=== PYTHON commands on PATH (no execution) ==='
    foreach ($name in 'python.exe', 'python3.exe', 'py.exe') {
        try {
            Get-Command $name -All -CommandType Application -ErrorAction Stop | ForEach-Object {
                if ($_.Source -match '\\Microsoft\\WindowsApps\\') { "STORE ALIAS: $($_.Source)" }
                elseif ($name -eq 'py.exe') { "LAUNCHER ONLY: $($_.Source)" }
                else { "FILE CANDIDATE: $($_.Source)" }
            }
        } catch { "${name}: $($_.Exception.Message)" }
    }
    '=== PYTHON files in standard install locations (no execution) ==='
    $found = $false
    foreach ($pattern in @("$env:LOCALAPPDATA\Programs\Python\Python*\python.exe",
        "$env:ProgramFiles\Python*\python.exe", "${env:ProgramFiles(x86)}\Python*\python.exe",
        "$env:SystemDrive\Python*\python.exe")) {
        try {
            Get-Item -Path $pattern -ErrorAction Stop | ForEach-Object { $found = $true; $_.FullName }
        } catch [System.Management.Automation.ItemNotFoundException] {
        } catch { "FILE READ ERROR: $($_.Exception.Message)" }
    }
    if (-not $found) { 'NO FILES FOUND IN THESE STANDARD LOCATIONS; custom installs remain possible.' }
    '=== END: read-only inventory; no Python, installer, build or GUI was launched. ==='
}
