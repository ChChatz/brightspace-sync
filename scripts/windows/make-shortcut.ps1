# Creates a Desktop shortcut to sync.cmd.
# Run via create-shortcut.cmd. One-time setup; safe to re-run (it overwrites).

$ErrorActionPreference = 'Stop'

$here   = Split-Path -Parent $MyInvocation.MyCommand.Path
$target = Join-Path $here 'sync.cmd'

if (-not (Test-Path $target)) {
    Write-Host "ERROR: sync.cmd not found next to this script ($target)" -ForegroundColor Red
    exit 1
}

# Resolve Desktop through the known-folder API: it is OneDrive-redirected on this
# machine, so a hardcoded %USERPROFILE%\Desktop would land in the wrong place.
$desktop = [Environment]::GetFolderPath('Desktop')
if (-not $desktop -or -not (Test-Path $desktop)) {
    Write-Host "ERROR: could not locate your Desktop folder." -ForegroundColor Red
    exit 1
}

$linkPath = Join-Path $desktop 'Brightspace Sync.lnk'

$shell    = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($linkPath)
$shortcut.TargetPath       = $target
$shortcut.WorkingDirectory = $here
$shortcut.Description      = 'Sign in if needed, then sync Brightspace course files'
$shortcut.WindowStyle      = 1
$shortcut.Save()

if (Test-Path $linkPath) {
    Write-Host ''
    Write-Host '============================================' -ForegroundColor Green
    Write-Host ' Desktop shortcut created.' -ForegroundColor Green
    Write-Host ''
    Write-Host "   $linkPath"
    Write-Host "   -> $target"
    Write-Host ''
    Write-Host ' Double-click "Brightspace Sync" any time.'
    Write-Host ' It signs you in only if the session has lapsed,'
    Write-Host ' then downloads whatever is new.'
    Write-Host '============================================' -ForegroundColor Green
} else {
    Write-Host 'ERROR: the shortcut was not created.' -ForegroundColor Red
    exit 1
}
