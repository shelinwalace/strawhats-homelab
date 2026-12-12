# Start the USB HUD automatically 20 s after you log in (no admin needed, no console window).
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyw = (Get-Command pyw).Source
$action  = New-ScheduledTaskAction -Execute $pyw -Argument "`"$here\usb_screen.py`"" -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; $trigger.Delay = "PT20S"
$set     = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "STRAWHATS USB" -Action $action -Trigger $trigger -Settings $set -Force | Out-Null
Write-Host "Task 'STRAWHATS USB' registered."
