#!/data/data/com.termux/files/usr/bin/bash
# ---------------------------------------------------------------------------
# termux_setup.sh - run the FAISAL SP bot on an Android phone.
#
#   pkg install -y bash   (usually already there)
#   bash termux_setup.sh
#
# Termux is a real Linux userland. The bot is pure Python, so it needs nothing
# from Windows: no keygen.exe, no compiler, no root.
# ---------------------------------------------------------------------------
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

say() { printf '\033[1;33m[+] %s\033[0m\n' "$*"; }
die() { printf '\033[1;31m[!] %s\033[0m\n' "$*" >&2; exit 1; }

command -v pkg >/dev/null 2>&1 || die "this is for Termux on Android, not a desktop shell"
[[ -f bot.py ]] || die "bot.py is missing - run this from the bot folder"

# --- packages --------------------------------------------------------------
say "updating packages"
pkg update -y -o Dpkg::Options::="--force-confnew" >/dev/null 2>&1 || true

say "installing python"
pkg install -y python >/dev/null

say "installing python requirements"
python -m pip install --quiet --disable-pip-version-check -r requirements.txt

# --- configuration guards --------------------------------------------------
[[ -f bot_config.json ]] || die "bot_config.json is missing (copy it from your PC)"
[[ -f license_priv.bin ]] || die "license_priv.bin is missing (needed for mint mode)"
grep -q '"bot_token": *""' bot_config.json && die "bot_config.json still has an empty bot_token"

# --- Android wants to kill background work; take a wake lock --------------
say "holding a wake lock so Android does not freeze the bot"
termux-wake-lock || say "wake lock unavailable - install Termux from F-Droid, not Play Store"

chmod +x start_termux.sh 2>/dev/null || true

say "checking the key before going live"
python - <<'PY'
import sys
sys.path.insert(0, ".")
import bot
cfg = bot.load_config()
ok, days, note = bot.verify_key(bot.mint_key(cfg, int(cfg["key_days"])))
print(f"    mint/verify: {ok} ({days} day(s), {note})")
print(f"    key days   : {cfg['key_days']}")
print(f"    youtube    : {cfg.get('youtube_url') or '(off)'}")
print(f"    admins     : {cfg.get('admin_ids') or '(none - send /claim)'}")
PY

cat <<'DONE'

[+] ready.

    start the bot:   bash start_termux.sh
    stop it:         press Ctrl+C, or swipe the Termux notification away

    To survive a reboot, install Termux:Boot (same source as Termux) and open
    it once. Then copy this file into ~/.termux/boot/ :

      ~/.termux/boot/start-bot.sh
      #!/data/data/com.termux/files/usr/bin/bash
      termux-wake-lock
      cd ~/faisalsp-bot && bash start_termux.sh

    Also: Android Settings -> Apps -> Termux -> Battery -> Unrestricted.
DONE
