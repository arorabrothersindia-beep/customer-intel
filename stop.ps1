<#
.SYNOPSIS
  Stop Culet: the web app, the research worker, then Postgres and SearXNG. Run stop.bat.

.DESCRIPTION
  Closes the windows start.bat opened, with everything running in them. Data stays in the
  Docker volume, so start.bat picks up where you left off; research that was under way
  resumes on the next start. Docker Desktop and Ollama keep running, since other programs may
  use them; quit them from the system tray if you want.
#>
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$PidFile = Join-Path $PSScriptRoot '.culet-pids'

Write-Host 'Stopping Culet' -ForegroundColor Cyan

# Installed as Windows services (see start.ps1): stop those. They start again with Windows.
if (Get-Service culet-web -ErrorAction SilentlyContinue) {
    foreach ($name in 'culet-worker', 'culet-web', 'culet-ollama', 'culet-db') { Stop-Service $name }
    Write-Host "`nCulet is stopped (your data is kept). Run start.bat to start it again." -ForegroundColor Green
    exit 0
}

# The windows start.bat opened, each with its whole process tree (the venv's python.exe is a
# launcher that runs the real Python as a child, so the tree matters).
$stopped = 0
if (Test-Path $PidFile) {
    foreach ($id in Get-Content $PidFile) {
        if ($id -match '^\d+$' -and (Get-Process -Id $id -ErrorAction SilentlyContinue)) {
            $ErrorActionPreference = 'Continue'
            taskkill /PID $id /T /F *> $null
            $ErrorActionPreference = 'Stop'
            $stopped++
        }
    }
    Remove-Item $PidFile -Force
}
if ($stopped) { Write-Host "   Closed the web app and research worker windows ($stopped)" -ForegroundColor Green }
else { Write-Host '   The web app and worker were not running from start.bat' }

# Postgres and SearXNG. Data is kept; "docker compose down -v" would delete it, so never that.
$ErrorActionPreference = 'Continue'
docker info *> $null
if ($LASTEXITCODE -eq 0) {
    docker compose --profile search stop
    Write-Host '   Database stopped (your data is kept)' -ForegroundColor Green
} else {
    Write-Host '   Docker is not running, so the database is already stopped'
}

Write-Host "`nCulet is stopped. Run start.bat to start it again." -ForegroundColor Green
