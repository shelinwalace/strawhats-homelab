# STRAWHATS USB screen: (re)start the HUD sender for the Turing 3.5" screen, hidden.
#   .\start-usb.ps1          live stats
#   .\start-usb.ps1 -Demo    made-up stats, to check the look
# Browser preview of the same HUD: http://127.0.0.1:8766/
param([switch]$Demo)
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -like '*usb_screen.py*' -or $_.CommandLine -like '*usb_server.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Seconds 1
$args2 = @("`"$here\usb_screen.py`""); if ($Demo) { $args2 += "--demo" }
Start-Process -FilePath "pyw" -ArgumentList $args2 -WorkingDirectory $here -WindowStyle Hidden
Write-Host "USB HUD started. Preview: http://127.0.0.1:8766/"
