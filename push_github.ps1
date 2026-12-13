# ---------------------------------------------------------------------------
# push_github.ps1 - turns this folder into a GitHub repo and pushes it.
#
#   1. Create an empty repo on github.com (no README, no .gitignore).
#   2. Run:
#        .\push_github.ps1 -Repo https://github.com/<you>/<repo>.git
#
# Secrets are NOT pushed. license_priv.bin and bot_config.json are ignored,
# and the bot rebuilds them inside the runner from GitHub Secrets.
# ---------------------------------------------------------------------------
param(
    [Parameter(Mandatory = $true)][string]$Repo,
    [string]$Branch = "main"
)

$ErrorActionPreference = "Stop"
$here = (Get-Location).Path

function Say($m) { Write-Host "[+] $m" -ForegroundColor Yellow }
function Die($m) { Write-Host "[!] $m" -ForegroundColor Red; exit 1 }

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Die "git is not installed: https://git-scm.com/download/win"
}
if (-not (Test-Path (Join-Path $here "bot.py"))) {
    Die "run this from the 'bot key' folder"
}

# A fresh repo or an existing one - both end up on the same branch.
if (-not (Test-Path (Join-Path $here ".git"))) {
    Say "initialising git"
    & git init -q
}
& git checkout -q -B $Branch 2>$null

# Commits need an identity; set it only for this repo.
$name = (& git config user.name)
if (-not $name) { & git config user.name "faisalsp" }
$email = (& git config user.email)
if (-not $email) { & git config user.email "faisalsp@users.noreply.github.com" }

Say "staging"
& git add -A
if ($LASTEXITCODE -ne 0) { Die "git add failed" }

# Refuse to commit a secret even if .gitignore was edited.
$tracked = & git diff --cached --name-only
foreach ($bad in @("license_priv.bin", "bot_config.json", "users.json")) {
    if ($tracked -contains $bad) { Die "$bad is staged - it must never be published" }
}

& git commit -q -m "faisalsp bot" 2>$null
if ($LASTEXITCODE -ne 0) { Say "nothing new to commit" }

if (& git remote | Select-String -SimpleMatch "origin" -Quiet) {
    & git remote set-url origin $Repo
} else {
    & git remote add origin $Repo
}

Say "pushing to $Repo"
& git push -u origin $Branch
if ($LASTEXITCODE -ne 0) {
    Die "push failed - check the URL, or that the repo is empty"
}

Say "done"
Write-Host ""
Write-Host "Now add these under: Settings -> Secrets and variables -> Actions" -ForegroundColor Cyan
Write-Host "  BOT_TOKEN        token from BotFather"
Write-Host "  PRIVATE_KEY_B64  base64 of license_priv.bin (see README)"
Write-Host "  ADMIN_IDS        your telegram id (optional - or send /claim in the bot)"
Write-Host "  CHANNEL_ID       @channel or -100... (optional)"
Write-Host ""
Write-Host "Then: Actions tab -> faisalsp-bot -> Run workflow" -ForegroundColor Cyan
