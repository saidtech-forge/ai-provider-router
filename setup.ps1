# aiswap one-command local setup (Windows PowerShell).
# Installs deps, builds the dashboard, registers the global `aiswap` command.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

Write-Host "== aiswap setup ==" -ForegroundColor Cyan

# 1) Python deps
Write-Host "[1/4] uv sync (python deps)..." -ForegroundColor DarkCyan
uv sync
if ($LASTEXITCODE -ne 0) { Write-Error "uv sync failed"; exit 1 }

# 2) Dashboard build (skipped if Node is missing or a build already exists)
Write-Host "[2/4] dashboard build..." -ForegroundColor DarkCyan
$node = Get-Command node -ErrorAction SilentlyContinue
$staticBuilt = Test-Path "src\aiswap\static\index.html"
if ($node -and -not $staticBuilt) {
    Push-Location dashboard
    npm install
    if ($LASTEXITCODE -ne 0) { Pop-Location; Write-Error "npm install failed"; exit 1 }
    npm run build
    if ($LASTEXITCODE -ne 0) { Pop-Location; Write-Error "dashboard build failed"; exit 1 }
    Pop-Location
}
elseif ($staticBuilt) {
    Write-Host "      dashboard already built (src\aiswap\static present)"
}
else {
    Write-Warning "Node not found and no dashboard build present - CLI/proxy will work, dashboard won't. Install Node 20+ and re-run."
}

# 3) Global command
Write-Host "[3/4] installing global 'aiswap' command (uv tool)..." -ForegroundColor DarkCyan
uv tool install . --force --quiet
if ($LASTEXITCODE -ne 0) { Write-Error "uv tool install failed"; exit 1 }

# 4) PATH check
Write-Host "[4/4] verifying..." -ForegroundColor DarkCyan
$binPath = Join-Path $env:USERPROFILE ".local\bin"
if ($env:Path -notlike "*$binPath*") {
    Write-Warning "Add to PATH (once):  [Environment]::SetEnvironmentVariable('Path', $env:Path + ';$binPath', 'User')"
}

Write-Host ""
Write-Host "== done ==" -ForegroundColor Green
Write-Host "Next steps:"
Write-Host "  1.  aiswap init        # wizard: language, proxy token, first account + pool"
Write-Host "  2.  aiswap serve       # gateway + dashboard on http://127.0.0.1:8787"
Write-Host "  3.  aiswap clients     # copy-paste configs for every tool"
Write-Host "  4.  aiswap service install   # optional: auto-start with Windows + tray"
Write-Host ""
Write-Host "Full guide: docs\GUIDE.md (English + Arabic)"
