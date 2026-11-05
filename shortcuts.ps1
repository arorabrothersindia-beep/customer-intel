<#
.SYNOPSIS
  Put "Culet" and "Stop Culet" shortcuts on this user's desktop. Safe to run again.

.DESCRIPTION
  "Culet" runs start.bat and "Stop Culet" runs stop.bat, both with the Culet icon. start.bat
  runs this on a computer's first run; run it yourself to put the shortcuts back.
#>
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$desktop = [Environment]::GetFolderPath('Desktop')  # follows OneDrive when the desktop is synced
$icon = Join-Path $here 'app\static\culet.ico'
$shell = New-Object -ComObject WScript.Shell

foreach ($s in @(
    @{ Name = 'Culet'; Target = 'start.bat'; Note = 'Start Culet and open it in the browser' },
    @{ Name = 'Stop Culet'; Target = 'stop.bat'; Note = 'Stop Culet (your data is kept)' }
)) {
    $link = $shell.CreateShortcut((Join-Path $desktop "$($s.Name).lnk"))
    $link.TargetPath = Join-Path $here $s.Target
    $link.WorkingDirectory = $here
    $link.Description = $s.Note
    if (Test-Path $icon) { $link.IconLocation = "$icon,0" }
    $link.Save()
    Write-Host "   Desktop shortcut: $($s.Name)" -ForegroundColor Green
}
