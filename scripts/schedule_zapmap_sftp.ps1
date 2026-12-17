<#
Registers (or removes) the Windows Task Scheduler task that runs the automated ZapMap SFTP download.

  powershell -ExecutionPolicy Bypass -File scripts\schedule_zapmap_sftp.ps1              # register / update
  powershell -ExecutionPolicy Bypass -File scripts\schedule_zapmap_sftp.ps1 -Unschedule  # remove
  Optional: -Time "08:00"  -Workspace "D:\lct_workspace"  -Python "C:\Program Files\Python310\python.exe"

The task runs `python -m data_manager.zapmap_sftp fetch` every weekday (Mon-Fri) at 08:00 as the current user, only when the
user is logged on (no Windows password is stored). Fetch is a quick no-op when nothing new is on the server; each run is
recorded in <workspace>\zapmap_sftp\runs.jsonl and shown on /data-status.
Store the SFTP password first: python -m data_manager.zapmap_sftp set-password
No credential is passed to or stored by this script.
#>
param(
    [switch]$Unschedule,
    [string]$Time = "08:00",
    [string]$Workspace = "",
    [string]$Python = "",
    [string]$TaskName = "LCT ZapMap SFTP download"
)
$ErrorActionPreference = "Stop"

if ($Unschedule) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed scheduled task '$TaskName'."
    } else {
        Write-Host "No scheduled task '$TaskName'."
    }
    return
}

$repo = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = (Get-Command python -ErrorAction Stop).Source }
$arguments = "-m data_manager.zapmap_sftp fetch"
if ($Workspace) { $arguments += " --workspace `"$Workspace`"" }

$action = New-ScheduledTaskAction -Execute $Python -Argument $arguments -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $Time
$user = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description "Automated monthly ZapMap monitor_locations_v1 download (LAEP LCT Dashboard Data Manager). See OPERATOR_RUNBOOK.md." -Force | Out-Null
Write-Host "Scheduled '$TaskName': weekdays at $Time, as $user (only when logged on)."
Write-Host "  $Python $arguments   (in $repo)"
Write-Host "Remove with: powershell -ExecutionPolicy Bypass -File scripts\schedule_zapmap_sftp.ps1 -Unschedule"
