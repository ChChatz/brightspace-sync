# Registers a Windows scheduled task: "Brightspace Sync", daily at -At (default 09:45).
# Run via create-task.cmd. Safe to re-run (-Force replaces the existing task).
param(
    [ValidatePattern('^\d{1,2}:\d{2}$')]
    [string]$At = '09:45',
    [string]$Name = 'Brightspace Sync'
)

$ErrorActionPreference = 'Stop'

$here   = Split-Path -Parent $MyInvocation.MyCommand.Path
$runner = Join-Path $here 'sync-task.cmd'
$repo   = Resolve-Path (Join-Path $here '..\..')

if (-not (Test-Path $runner)) {
    Write-Host "ERROR: sync-task.cmd not found ($runner)" -ForegroundColor Red
    exit 1
}

$action = New-ScheduledTaskAction -Execute $runner -WorkingDirectory $here

# Build the time explicitly rather than parsing "9:45am", which is locale-dependent.
$h, $m = $At.Split(':')
$when = (Get-Date).Date.AddHours([int]$h).AddMinutes([int]$m)
$trigger = New-ScheduledTaskTrigger -Daily -At $when

# Interactive logon: the sync may need to show a browser window for MFA, which is
# impossible for a task running in a non-interactive session.
$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $Name `
    -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description 'Signs in if needed, then syncs Brightspace course files into local course folders.' `
    -Force | Out-Null

$task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Host 'ERROR: the task was not registered.' -ForegroundColor Red
    exit 1
}

$info = Get-ScheduledTaskInfo -TaskName $Name
Write-Host ''
Write-Host '============================================' -ForegroundColor Green
Write-Host ' Scheduled task created.' -ForegroundColor Green
Write-Host ''
Write-Host "   Name     : $Name"
Write-Host "   Runs     : every day at $At"
Write-Host "   Next run : $($info.NextRunTime)"
Write-Host "   State    : $($task.State)"
Write-Host "   Command  : $runner"
Write-Host "   Log      : $repo\state\last-run.log"
Write-Host ''
Write-Host ' Only runs while you are logged in. If the PC is off or'
Write-Host ' asleep at that time, it runs at the next opportunity.'
Write-Host ''
Write-Host ' If your school asks for MFA, a browser window appears -'
Write-Host ' sign in and the sync continues by itself.'
Write-Host ' Remove it any time:  schtasks /delete /tn "Brightspace Sync" /f'
Write-Host '============================================' -ForegroundColor Green
