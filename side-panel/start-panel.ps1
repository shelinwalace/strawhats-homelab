# STRAWHATS Reactor: start the server (hidden) and open the panel full-screen on the 1920x480 display.
#   .\start-panel.ps1          live data from the lab
#   .\start-panel.ps1 -Demo    made-up data, to check the look
param([switch]$Demo)

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$port = (Get-Content "$here\config.json" -Raw | ConvertFrom-Json).port

# 1. Stop an old copy (server and its SSH tunnel), then start the server hidden.
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -like '*panel_server.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Get-CimInstance Win32_Process -Filter "Name = 'ssh.exe'" |
    Where-Object { $_.CommandLine -like '*19090*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
$serverArgs = @("`"$here\panel_server.py`"")
if ($Demo) { $serverArgs += "--demo" }
Start-Process -FilePath "pyw" -ArgumentList $serverArgs -WorkingDirectory $here -WindowStyle Hidden
Start-Sleep -Seconds 4

# 2. Find the 1920x480 screen.
Add-Type -AssemblyName System.Windows.Forms
$screen = [System.Windows.Forms.Screen]::AllScreens |
    Where-Object { ($_.Bounds.Width -eq 1920 -and $_.Bounds.Height -eq 480) -or ($_.Bounds.Width -eq 480 -and $_.Bounds.Height -eq 1920) } |
    Select-Object -First 1
if (-not $screen) {
    Write-Host "No 1920x480 screen found. Screens:"
    [System.Windows.Forms.Screen]::AllScreens | Format-Table DeviceName, Bounds
    exit 1
}

# 3. Close an old panel window, then open Edge as a borderless app, full-screen on that screen.
$profileDir = "$env:LOCALAPPDATA\strawhats-panel-edge"
Get-CimInstance Win32_Process -Filter "Name = 'msedge.exe'" |
    Where-Object { $_.CommandLine -like "*strawhats-panel-edge*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
$edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
Start-Process $edge -ArgumentList @(
    "--app=http://127.0.0.1:$port/",
    "--user-data-dir=$profileDir",
    "--window-position=$($screen.Bounds.X),$($screen.Bounds.Y)",
    "--window-size=1920,480",
    "--start-fullscreen",
    "--no-first-run",
    "--disable-features=Translate"
)
Write-Host "Reactor started on $($screen.DeviceName)"
