[CmdletBinding()]
param([string]$PythonPath)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# Read-only: no installations, policy changes, activation, network calls, or
# program launches except an explicitly selected existing Python interpreter.
function Read-RegistryValue([string]$Hive, [string]$View, [string]$Path, [string]$Name) {
    $base = $null
    $key = $null
    $result = [ordered]@{hive=$Hive; view=$View; path=$Path; name=$Name; status='missingKey'; value=$null}
    try {
        $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey(
            [Microsoft.Win32.RegistryHive]$Hive, [Microsoft.Win32.RegistryView]$View)
        $key = $base.OpenSubKey($Path, $false)
        if ($null -ne $key) {
            $result.value = $key.GetValue($Name, $null)
            $result.status = if ($null -eq $result.value) {'missingValue'} else {'found'}
        }
    } catch {
        $result.status = 'readError'
        $result.error = $_.Exception.Message
    } finally {
        if ($null -ne $key) { $key.Dispose() }
        if ($null -ne $base) { $base.Dispose() }
    }
    [pscustomobject]$result
}

$osReport = $null
$cpuReport = $null
try {
    $system = Get-CimInstance Win32_OperatingSystem
    $osReport = [ordered]@{caption=$system.Caption; version=$system.Version; build=$system.BuildNumber; architecture=$system.OSArchitecture}
} catch { $osReport = @{status='CIM operating-system query unavailable'} }
try {
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
    $architecture = switch ([int]$cpu.Architecture) { 0 {'x86'} 9 {'x64'} 12 {'ARM64'} default {'unknown'} }
    $cpuReport = [ordered]@{architecture=$architecture; architectureCode=$cpu.Architecture; name=$cpu.Name}
} catch { $cpuReport = @{status='CIM processor query unavailable'} }

$windowsKey = 'SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$framework = @()
$webview = @()
$pythonRegistry = @()
$views = @('Registry64', 'Registry32')
foreach ($view in $views) {
    $framework += Read-RegistryValue 'LocalMachine' $view 'SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' 'Release'
    foreach ($hive in @('LocalMachine', 'CurrentUser')) {
        # Registry32 maps SOFTWARE to WOW6432Node; do not add it a second time.
        # Microsoft distribution docs, verified 2026-10-17: this is the runtime GUID.
        $webview += Read-RegistryValue $hive $view 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}' 'pv'
        $base = $null
        $pythonKey = $null
        try {
            $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey(
                [Microsoft.Win32.RegistryHive]$hive, [Microsoft.Win32.RegistryView]$view)
            $pythonKey = $base.OpenSubKey('SOFTWARE\Python', $false)
            if ($null -eq $pythonKey) {
                $pythonRegistry += [pscustomobject]@{hive=$hive; view=$view; status='missingKey'}
            } else {
                # PEP 514 includes PythonCore and other distributors, with per-tag InstallPath.
                $before = $pythonRegistry.Count
                foreach ($company in $pythonKey.GetSubKeyNames()) {
                    if ($company -eq 'PyLauncher') { continue }
                    $companyKey = $pythonKey.OpenSubKey($company, $false)
                    try {
                        foreach ($tag in $companyKey.GetSubKeyNames()) {
                            foreach ($name in @('', 'ExecutablePath')) {
                                $pythonRegistry += Read-RegistryValue $hive $view "SOFTWARE\Python\$company\$tag\InstallPath" $name
                            }
                        }
                    } finally { if ($null -ne $companyKey) { $companyKey.Dispose() } }
                }
                if ($pythonRegistry.Count -eq $before) {
                    $pythonRegistry += [pscustomobject]@{hive=$hive; view=$view; status='noEnvironmentRegistrations'}
                }
            }
        } catch {
            $pythonRegistry += [pscustomobject]@{hive=$hive; view=$view; status='readError'; error=$_.Exception.Message}
        } finally {
            if ($null -ne $pythonKey) { $pythonKey.Dispose() }
            if ($null -ne $base) { $base.Dispose() }
        }
    }
}

$candidates = @()
foreach ($name in @('python.exe', 'python3.exe', 'py.exe')) {
    foreach ($command in @(Get-Command $name -All -CommandType Application -ErrorAction SilentlyContinue)) {
        $candidates += [ordered]@{command=$name; path=$command.Source; windowsAppsAlias=($command.Source -match '\\Microsoft\\WindowsApps\\')}
    }
}

# Report files without running them. A path/registry entry alone is not proof of a
# working interpreter or its architecture; use -PythonPath only after selection.
$patterns = @(
    "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe",
    "$env:ProgramFiles\Python*\python.exe",
    "${env:ProgramFiles(x86)}\Python*\python.exe",
    "$env:SystemDrive\Python*\python.exe")
$pythonFiles = @()
$pythonFileErrors = @()
foreach ($pattern in $patterns) {
    try {
        $pythonFiles += @(Get-Item -Path $pattern -ErrorAction Stop | Select-Object -ExpandProperty FullName)
    } catch [System.Management.Automation.ItemNotFoundException] {
        # Absence is reported explicitly in pythonFileScanStatus below.
    } catch { $pythonFileErrors += $_.Exception.Message }
}

$pythonReport = $null
if ($PythonPath) {
    if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf) -or $PythonPath -match '\\Microsoft\\WindowsApps\\') {
        throw 'Select an existing interpreter executable, not a Microsoft Store execution alias. No installer will be launched.'
    }
    $metadata = & $PythonPath -I -B (Join-Path $PSScriptRoot 'inspect_python.py')
    if ($LASTEXITCODE -eq 0) { $pythonReport = ($metadata -join "`n") | ConvertFrom-Json }
    else { $pythonReport = @{status='Selected interpreter metadata query failed'; exitCode=$LASTEXITCODE} }
}

[ordered]@{
    operatingSystem=$osReport
    cpu=$cpuReport
    windowsDisplayVersion=(Read-RegistryValue 'LocalMachine' 'Registry64' $windowsKey 'DisplayVersion')
    windowsEdition=(Read-RegistryValue 'LocalMachine' 'Registry64' $windowsKey 'EditionID')
    powershellVersion=$PSVersionTable.PSVersion.ToString()
    powershellProcessArchitecture=$env:PROCESSOR_ARCHITECTURE
    frameworkRegistry=$framework
    framework48OrNewerDetected=(@($framework | Where-Object {$_.status -eq 'found' -and [long]$_.value -ge 528040}).Count -gt 0)
    webview2Registry=$webview
    pythonRegistry=$pythonRegistry
    pythonCandidates=$candidates
    pythonCommandScanStatus=$(if ($candidates.Count) {'candidatesListed'} else {'noCommandsDetected'})
    pythonFiles=@($pythonFiles | Sort-Object -Unique)
    pythonFileScanStatus=$(if ($pythonFileErrors.Count) {'readError'} elseif ($pythonFiles.Count) {'candidatesListed'} else {'noFilesInStandardLocations'})
    pythonFileErrors=$pythonFileErrors
    selectedPython=$pythonReport
    note='Read-only inventory. Missing keys, missing values and read errors are distinct. Python paths can be stale; aliases are not interpreters. No build or GUI test. No item is installed automatically.'
} | ConvertTo-Json -Depth 6
