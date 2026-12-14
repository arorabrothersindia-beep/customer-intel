<#
.SYNOPSIS
  Set up a development machine (Windows 10/11, PowerShell 5.1+) from a clean checkout.

.DESCRIPTION
  Installs missing tools with winget (Git, uv, Docker Desktop), creates .env with fresh
  vault keys, installs Python dependencies, starts Postgres in Docker, migrates the
  database and, with -AdminEmail, creates the first tenant and admin. Safe to re-run:
  an existing .env is never changed.

.EXAMPLE
  .\setup.ps1
.EXAMPLE
  .\setup.ps1 -AdminEmail you@example.com -Tenant "LGD USA LLC" -RunTests
#>
param(
    [string]$AdminEmail,
    [string]$Tenant = 'LGD USA LLC',
    [switch]$RunTests
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Step([string]$Text) { Write-Host "`n== $Text" -ForegroundColor Cyan }

function Invoke-Checked([string]$What, [scriptblock]$Command) {
    # Native tools write progress to stderr; in PowerShell 5.1 that is an error under
    # "Stop", so judge them by exit code only.
    $ErrorActionPreference = 'Continue'
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit $LASTEXITCODE)" }
}

function Update-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
}

function Install-IfMissing([string]$Command, [string]$WingetId) {
    if (Get-Command $Command -ErrorAction SilentlyContinue) {
        Write-Host "$Command found"
        return
    }
    Write-Host "Installing $WingetId ..."
    Invoke-Checked "winget install $WingetId" {
        winget install --id $WingetId --exact --silent --accept-package-agreements --accept-source-agreements
    }
    Update-Path
}

function New-VaultKey {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_')
}

Step 'Tools'
Install-IfMissing git 'Git.Git'
Install-IfMissing uv 'astral-sh.uv'
Install-IfMissing docker 'Docker.DockerDesktop'
$ErrorActionPreference = 'Continue'
docker info *> $null
$ErrorActionPreference = 'Stop'
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Docker is installed but not running. Start Docker Desktop (first start may need a'
    Write-Host 'reboot and WSL 2: run "wsl --install" as admin), wait for "Engine running", then re-run.'
    exit 1
}

Step 'Configuration (.env)'
if (Test-Path .env) {
    Write-Host '.env exists; left unchanged'
} else {
    $text = Get-Content .env.example -Raw -Encoding UTF8
    $text = $text -replace '(?m)^PII_ENCRYPTION_KEY=.*$', "PII_ENCRYPTION_KEY=$(New-VaultKey)"
    $text = $text -replace '(?m)^PII_INDEX_KEY=.*$', "PII_INDEX_KEY=$(New-VaultKey)"
    # UTF-8 without BOM: Set-Content in PowerShell 5.1 would write ANSI or add a BOM.
    [IO.File]::WriteAllText((Join-Path $PSScriptRoot '.env'), $text, (New-Object Text.UTF8Encoding $false))
    Write-Host 'Created .env with new vault keys (dev only; production keys come from install-vps.sh)'
}

Step 'Python dependencies'
Invoke-Checked 'uv sync' { uv sync }

Step 'Database (Postgres in Docker on 127.0.0.1:5433)'
Invoke-Checked 'docker compose up' { docker compose up -d db }
$container = (docker compose ps -q db).Trim()
$deadline = (Get-Date).AddMinutes(2)
while ((docker inspect -f '{{.State.Health.Status}}' $container) -ne 'healthy') {
    if ((Get-Date) -gt $deadline) { throw 'Postgres did not become healthy in 2 minutes' }
    Start-Sleep -Seconds 2
}
# Tools run through "python -m": Smart App Control blocks uv's unsigned .exe launchers.
Invoke-Checked 'migrations' { uv run python -m alembic upgrade head }

if ($AdminEmail) {
    Step "First tenant and admin ($AdminEmail)"
    $ErrorActionPreference = 'Continue'
    uv run python -m app.cli bootstrap --tenant $Tenant --email $AdminEmail
    $ErrorActionPreference = 'Stop'
    if ($LASTEXITCODE -ne 0) { Write-Host 'Bootstrap skipped (see message above).' -ForegroundColor Yellow }
}

if ($RunTests) {
    Step 'Checks'
    Invoke-Checked 'ruff' { uv run ruff check . }
    Invoke-Checked 'pyright' { uv run python -m pyright }
    $env:REQUIRE_DB = '1'
    Invoke-Checked 'pytest' { uv run python -m pytest -q }
}

Step 'Ready'
Write-Host 'Web app:  uv run python -m uvicorn app.main:app --reload --port 8010   -> http://127.0.0.1:8010/login'
Write-Host 'Worker:   uv run python -m app.worker'
