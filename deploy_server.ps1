# ---------------------------------------------------------------------------
# deploy_server.ps1 — push the bot to a Linux server and start it.
#
#   .\deploy_server.ps1 -Server 152.67.14.22 -User ubuntu -Key C:\keys\oracle.pem
#
# Uploads dist\faisalsp-bot.tar.gz, runs deploy.sh there, and prints the bot
# log so you can see "[+] bot online" without logging in by hand.
# ---------------------------------------------------------------------------
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [string]$User = "ubuntu",
    [Parameter(Mandatory = $true)][string]$Key,
    [string]$Mode = "docker"
)

$ErrorActionPreference = "Stop"
$here = (Get-Location).Path
if (-not (Test-Path (Join-Path $here "dist\faisalsp-bot.tar.gz"))) {
    $here = Split-Path -Parent $MyInvocation.MyCommand.Path
}
$tarball = Join-Path $here "dist\faisalsp-bot.tar.gz"
if (-not (Test-Path $tarball)) { throw "missing dist\faisalsp-bot.tar.gz" }
if (-not (Test-Path $Key)) { throw "key file not found: $Key" }

function Say($m) { Write-Host "[+] $m" -ForegroundColor Yellow }

# OpenSSH refuses keys that other users can read.
& icacls.exe $Key /inheritance:r /grant:r "$($env:USERNAME):(R)" | Out-Null

$target = "$User@$Server"
$opts = @("-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=20")

# --- remote installer, written to a file so quoting never bites us ---------
$remote = @'
set -e
cd ~
rm -rf faisalsp-bot
mkdir -p faisalsp-bot
tar xzf faisalsp-bot.tar.gz -C faisalsp-bot --strip-components=1
cd faisalsp-bot
if command -v sudo >/dev/null 2>&1; then SUDO="sudo"; else SUDO=""; fi
$SUDO bash deploy.sh MODE_ARG
echo "===== bot log ====="
sleep 6
if command -v docker >/dev/null 2>&1 && [ -f docker-compose.yml ]; then
    $SUDO docker compose logs --tail 20
else
    $SUDO journalctl -u faisalsp-bot -n 20 --no-pager
fi
'@ -replace 'MODE_ARG', $(if ($Mode -eq "systemd") { "--systemd" } else { "" })

$tmp = Join-Path $env:TEMP "faisalsp_install.sh"
[IO.File]::WriteAllText($tmp, ($remote -replace "`r`n", "`n"), (New-Object Text.UTF8Encoding($false)))

Say "uploading"
& scp.exe @opts -i $Key $tarball "${target}:/tmp/faisalsp-bot.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "scp (tarball) failed" }
& scp.exe @opts -i $Key $tmp "${target}:/tmp/faisalsp_install.sh"
if ($LASTEXITCODE -ne 0) { throw "scp (installer) failed" }

Say "installing on $Server"
& ssh.exe @opts -i $Key $target "cd /tmp && mv faisalsp-bot.tar.gz ~/ && bash /tmp/faisalsp_install.sh"
if ($LASTEXITCODE -ne 0) { throw "remote install failed" }

Say "finished - look for '[+] bot online' above"
