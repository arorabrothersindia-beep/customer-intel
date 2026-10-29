<#
.SYNOPSIS
  Ship the committed code to the VPS over SSH (Windows' built-in OpenSSH client).

.EXAMPLE
  # First time: set up the server, then deploy.
  .\deploy\deploy.ps1 -Server root@203.0.113.10 -Install -Domain intel.example.com -AcmeEmail ops@example.com

.EXAMPLE
  # Every release after that.
  .\deploy\deploy.ps1 -Server root@203.0.113.10

.NOTES
  Deploys HEAD exactly as committed (git archive); uncommitted changes are refused.
#>
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [switch]$Install,
    [string]$Domain,
    [string]$AcmeEmail
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

function Invoke-Checked([string]$What, [scriptblock]$Command) {
    # Native tools write progress to stderr; in PowerShell 5.1 that is an error under
    # "Stop", so judge them by exit code only.
    $ErrorActionPreference = 'Continue'
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit $LASTEXITCODE)" }
}

if ($Install -and (-not $Domain -or -not $AcmeEmail)) {
    throw '-Install needs -Domain and -AcmeEmail'
}
# Untracked files are never shipped (git archive takes HEAD only), so only tracked changes block.
$dirty = git status --porcelain --untracked-files=no
if ($dirty) { throw "Commit or stash your changes first:`n$dirty" }

$sha = (git rev-parse --short=12 HEAD).Trim()
$name = "customer-intel-$sha.tar.gz"
$tarball = Join-Path $env:TEMP $name
Invoke-Checked 'git archive' { git archive --format=tar.gz -o $tarball HEAD }
Write-Host "Uploading $name to $Server ..."
Invoke-Checked 'upload' { scp -q $tarball "${Server}:/tmp/$name" }
Remove-Item $tarball

$unpack = "rm -rf /tmp/ci-$sha && mkdir -p /tmp/ci-$sha && tar -xzf /tmp/$name -C /tmp/ci-$sha"
if ($Install) {
    Invoke-Checked 'server setup' { ssh $Server "$unpack && bash /tmp/ci-$sha/deploy/install-vps.sh '$Domain' '$AcmeEmail'" }
    Write-Host ''
    Write-Host 'Server prepared. Save the vault secrets and set RESTIC_REPOSITORY (see the message above),'
    Write-Host 'then run this script again without -Install to deploy.'
    exit 0
}
Invoke-Checked 'deploy' { ssh $Server "$unpack && bash /tmp/ci-$sha/deploy/deploy.sh /tmp/$name && rm -rf /tmp/ci-$sha /tmp/$name" }
