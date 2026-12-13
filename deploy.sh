#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# deploy.sh — one-shot install for a fresh Ubuntu/Debian box.
#
#   scp -r "bot key" user@server:~/
#   ssh user@server 'cd ~/bot\ key && bash deploy.sh'
#
# Two modes:
#   bash deploy.sh            Docker Compose (recommended, self-restarting)
#   bash deploy.sh --systemd  plain python3 + systemd unit (no Docker)
# ---------------------------------------------------------------------------
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="/opt/faisalsp-bot"
MODE="${1:-docker}"

say() { printf '\033[1;33m[+] %s\033[0m\n' "$*"; }
die() { printf '\033[1;31m[!] %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root (sudo bash deploy.sh)"

[[ -f "$HERE/bot_config.json" ]] || die "bot_config.json is missing. Fill it in first."
if grep -q '"bot_token": *""' "$HERE/bot_config.json"; then
    die "bot_config.json still has an empty bot_token."
fi

install -d -m 750 "$DEST"
say "installing into $DEST"

if [[ "$MODE" == "--systemd" ]]; then
    command -v python3 >/dev/null || { apt-get update -qq; apt-get install -y -qq python3 python3-pip; }
    python3 -m pip install --quiet --break-system-packages -r "$HERE/requirements.txt" 2>/dev/null \
        || python3 -m pip install --quiet -r "$HERE/requirements.txt"

    id faisalsp >/dev/null 2>&1 || useradd --system --home "$DEST" --shell /usr/sbin/nologin faisalsp

    cp "$HERE"/bot.py "$HERE"/requirements.txt "$DEST/"
    for f in bot_config.json license_priv.bin; do
        [[ -f "$HERE/$f" ]] && cp "$HERE/$f" "$DEST/"
    done
    [[ -f "$HERE/keys_pool.txt" ]] && cp "$HERE/keys_pool.txt" "$DEST/" || : > "$DEST/keys_pool.txt"
    [[ -f "$HERE/users.json" ]] && cp "$HERE/users.json" "$DEST/" || echo '{"users": {}}' > "$DEST/users.json"

    chown -R faisalsp:faisalsp "$DEST"
    chmod 600 "$DEST/bot_config.json" "$DEST/license_priv.bin" 2>/dev/null || true

    install -m 644 "$HERE/faisalsp-bot.service" /etc/systemd/system/faisalsp-bot.service
    systemctl daemon-reload
    systemctl enable --now faisalsp-bot
    say "running. logs: journalctl -u faisalsp-bot -f"
    exit 0
fi

# --- Docker path -----------------------------------------------------------
if ! command -v docker >/dev/null; then
    say "installing docker"
    apt-get update -qq
    apt-get install -y -qq ca-certificates curl
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
        > /etc/apt/sources.list.d/docker.list
    apt-get update -qq
    apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi

cp "$HERE"/bot.py "$HERE"/requirements.txt "$HERE"/Dockerfile \
   "$HERE"/docker-compose.yml "$HERE"/bot_config.json "$DEST/"
[[ -f "$HERE/license_priv.bin" ]] && cp "$HERE/license_priv.bin" "$DEST/"
if [[ -f "$HERE/keys_pool.txt" ]]; then cp "$HERE/keys_pool.txt" "$DEST/"; else : > "$DEST/keys_pool.txt"; fi
if [[ -f "$HERE/users.json" ]]; then cp "$HERE/users.json" "$DEST/"; else echo '{"users": {}}' > "$DEST/users.json"; fi

chmod 600 "$DEST/bot_config.json" "$DEST/license_priv.bin" 2>/dev/null || true

cd "$DEST"
docker compose up -d --build
say "running. logs: docker compose -f $DEST/docker-compose.yml logs -f"
