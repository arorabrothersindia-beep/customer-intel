<#
.SYNOPSIS
  Start Culet on this computer: every service it needs, then the browser. Run start.bat.

.DESCRIPTION
  Safe to run again at any time: anything already running is left as it is.
    1. First run only: setup.ps1 (tools, .env with new keys, Python packages, database).
    2. Docker Desktop, started and waited for if it is not running.
    3. Postgres in Docker, then the database migrations.
    4. Ollama (the local AI model) when the settings use it, and the model if it is missing.
    5. SearXNG (free web search) when the settings choose it.
    6. The web app and the research worker, each in its own window.
    7. The sign-in page in your browser.
  stop.bat stops them again.
#>
param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$Url = 'http://127.0.0.1:8010'
$Python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$PidFile = Join-Path $PSScriptRoot '.culet-pids'  # windows this script opened, for stop.bat

function Step([string]$Text) { Write-Host "`n== $Text" -ForegroundColor Cyan }
function Ok([string]$Text) { Write-Host "   $Text" -ForegroundColor Green }
function Note([string]$Text) { Write-Host "   $Text" -ForegroundColor Yellow }
function Fail([string]$Text) { Write-Host "`n$Text" -ForegroundColor Red; exit 1 }

# Native tools write progress to stderr; under "Stop" PowerShell 5.1 treats that as an error.
function Run([string]$What, [scriptblock]$Command) {
    $ErrorActionPreference = 'Continue'
    & $Command
    if ($LASTEXITCODE -ne 0) { Fail "$What failed (exit $LASTEXITCODE). Read the message above." }
}

function Test-Url([string]$Address, [int]$TimeoutSec = 3) {
    try {
        $r = Invoke-WebRequest -Uri $Address -UseBasicParsing -TimeoutSec $TimeoutSec
        return $r.StatusCode -lt 500
    } catch { return $false }
}

function Wait-Until([string]$What, [int]$Seconds, [scriptblock]$Ready) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while (-not (& $Ready)) {
        if ((Get-Date) -gt $deadline) { Fail "$What did not start within $Seconds seconds." }
        Start-Sleep -Seconds 2
    }
}

function Update-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
}

Write-Host 'Starting Culet' -ForegroundColor Cyan

# On a server where Culet is installed as Windows services (culet-db, culet-ollama, culet-web,
# culet-worker), start those instead: they run hidden and start with Windows.
if (Get-Service culet-web -ErrorAction SilentlyContinue) {
    foreach ($name in 'culet-db', 'culet-ollama', 'culet-web', 'culet-worker') { Start-Service $name }
    Wait-Until 'The web app' 90 { Test-Url "$Url/healthz" }
    Wait-Until 'The research worker' 90 { Test-Url "$Url/healthz/worker" }
    Write-Host "`nCulet is running in the background at $Url/login" -ForegroundColor Green
    if (-not $NoBrowser) { Start-Process "$Url/login" }
    exit 0
}

# 1. First run on this computer: install tools, create .env and the database.
if (-not (Test-Path .env) -or -not (Test-Path $Python)) {
    Step 'First run: setting up this computer'
    Write-Host '   This installs Git, uv and Docker Desktop if they are missing, and can take a while.'
    $email = Read-Host '   Email for the first admin account (press Enter to skip)'
    if ($email) { & (Join-Path $PSScriptRoot 'setup.ps1') -AdminEmail $email }
    else { & (Join-Path $PSScriptRoot 'setup.ps1') }
    if ($LASTEXITCODE -ne 0) { Fail 'Setup did not finish. Fix the message above, then run start.bat again.' }
    Update-Path
    & (Join-Path $PSScriptRoot 'shortcuts.ps1')  # "Culet" and "Stop Culet" on the desktop
}

# 2. Docker Desktop.
Step 'Docker'
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail 'Docker is not installed. Run setup.ps1 (it installs Docker Desktop), then start.bat again.'
}
$ErrorActionPreference = 'Continue'; docker info *> $null; $dockerUp = ($LASTEXITCODE -eq 0); $ErrorActionPreference = 'Stop'
if (-not $dockerUp) {
    $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $desktop)) { Fail 'Docker Desktop is not running and could not be found. Start it by hand, then run start.bat again.' }
    Write-Host '   Starting Docker Desktop (the first start can take a minute or two)...'
    Start-Process $desktop
    Wait-Until 'Docker Desktop' 180 {
        $ErrorActionPreference = 'Continue'; docker info *> $null; $LASTEXITCODE -eq 0
    }
}
Ok 'Docker is running'

# 3. Python packages, database, migrations.
Step 'Python packages'
Run 'uv sync' { uv sync --frozen --quiet }
Ok 'Up to date'

Step 'Database (Postgres in Docker)'
Run 'Starting Postgres' { docker compose up -d db }
$container = (docker compose ps -q db).Trim()
Wait-Until 'Postgres' 120 { (docker inspect -f '{{.State.Health.Status}}' $container) -eq 'healthy' }
# Tools run through "python -m": Smart App Control blocks uv's unsigned .exe launchers.
Run 'Database migrations' { & $Python -m alembic upgrade head }
Ok 'Database ready'

# What this computer's settings need (read from .env through the app's own settings).
$needsJson = & $Python -c @"
import json
from app.config import get_settings
s = get_settings()
models = [m.strip() for m in (s.llm_local_model, s.llm_pitch_model, s.llm_local_vision_model) if m and m.strip()]
print(json.dumps({
    'ollama_models': sorted({m.split('/', 1)[1] for m in models if m.startswith('ollama/')}),
    'ollama_url': s.ollama_url.rstrip('/'),
    'searxng': 'searxng' in (s.search_provider, s.search_fallback),
    'crawl4ai': s.crawler_backend == 'crawl4ai',
    'crawl4ai_url': getattr(s, 'crawl4ai_url', ''),
}))
"@
if ($LASTEXITCODE -ne 0) { Fail 'Could not read the settings in .env. Read the message above.' }
$needs = $needsJson | ConvertFrom-Json

# 4. Ollama, the local AI model that reads websites and checks facts.
if ($needs.ollama_models.Count -gt 0) {
    Step 'Local AI model (Ollama)'
    $tags = "$($needs.ollama_url)/api/tags"
    if (-not (Test-Url $tags)) {
        $ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
        if (-not $ollama) {
            $guess = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
            if (Test-Path $guess) { $ollama = $guess }
        }
        if (-not $ollama) {
            Write-Host '   Ollama is not installed; installing it...'
            Run 'winget install Ollama' { winget install --id Ollama.Ollama --exact --silent --accept-package-agreements --accept-source-agreements }
            Update-Path
            $ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
            if (-not $ollama) { $ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe' }
        }
        Start-Process $ollama -ArgumentList 'serve' -WindowStyle Hidden
        Wait-Until 'Ollama' 60 { Test-Url $tags }
    }
    $have = (Invoke-RestMethod -Uri $tags -TimeoutSec 10).models | ForEach-Object { $_.name }
    foreach ($model in $needs.ollama_models) {
        $tag = if ($model.Contains(':')) { $model } else { "${model}:latest" }
        if ($have -notcontains $tag) {
            Write-Host "   Downloading the AI model $model (one time, about 2 GB)..."
            $ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
            if (-not $ollama) { $ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe' }
            Run "ollama pull $model" { & $ollama pull $model }
        }
    }
    Ok "Ollama is running with $($needs.ollama_models -join ', ')"
}

# 5. SearXNG, the free web search, when the settings choose it.
if ($needs.searxng) {
    Step 'Web search (SearXNG)'
    # Compose passes SEARXNG_SECRET from .env to the container; the app itself never reads it.
    if (-not (Select-String -Path .env -Pattern '^\s*SEARXNG_SECRET\s*=\s*\S' -Quiet)) {
        Note 'SEARXNG_SECRET is empty in .env, so SearXNG cannot start. Website search will fail until it is set.'
    } else {
        Run 'Starting SearXNG' { docker compose --profile search up -d searxng }
        Ok 'SearXNG is running'
    }
}

# Crawl4AI is optional and not part of this project's containers; say so if it is chosen but down.
if ($needs.crawl4ai -and $needs.crawl4ai_url -and -not (Test-Url $needs.crawl4ai_url)) {
    Note "CRAWLER_BACKEND=crawl4ai but nothing answers at $($needs.crawl4ai_url). Start Crawl4AI, or set CRAWLER_BACKEND=http in .env."
}

# 6. The web app and the research worker, each in its own window (close a window to stop it).
Step 'Culet'
if (Test-Url "$Url/healthz") {
    Ok 'The web app is already running'
} else {
    $proc = Start-Process cmd -PassThru -WorkingDirectory $PSScriptRoot -WindowStyle Minimized -ArgumentList @(
        '/k', "title Culet web app && `"$Python`" -m uvicorn app.main:app --host 127.0.0.1 --port 8010")
    Add-Content -Path $PidFile -Value $proc.Id  # stop.bat closes this window and what runs in it
    Wait-Until 'The web app' 90 { Test-Url "$Url/healthz" }
    Ok 'Web app started (window "Culet web app")'
}
# Look for the process, not /healthz/worker: a worker stopped a moment ago still has a fresh
# heartbeat in the database for 90 seconds, which would hide that none is running.
function Get-WorkerCount {
    @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -match '-m app\.worker' }).Count
}
if ((Get-WorkerCount) -gt 0) {
    Ok 'The research worker is already running'
} else {
    $proc = Start-Process cmd -PassThru -WorkingDirectory $PSScriptRoot -WindowStyle Minimized -ArgumentList @(
        '/k', "title Culet research worker && `"$Python`" -m app.worker")
    Add-Content -Path $PidFile -Value $proc.Id
    Wait-Until 'The research worker' 90 { ((Get-WorkerCount) -gt 0) -and (Test-Url "$Url/healthz/worker") }
    Ok 'Research worker started (window "Culet research worker")'
}

# 7. Open the app.
Write-Host "`nCulet is running at $Url/login" -ForegroundColor Green
Write-Host 'To stop it, run stop.bat (or close the two Culet windows).'
if (-not $NoBrowser) { Start-Process "$Url/login" }
