#!/data/data/com.termux/files/usr/bin/bash
# ---------------------------------------------------------------------------
# start_termux.sh - keeps the bot alive on the phone.
#
# The wake lock stops Android from freezing the process. The loop restarts the
# bot after a network drop or a crash; it only gives up when the settings are
# genuinely wrong (exit code 1), so a broken config stops instead of spinning.
# ---------------------------------------------------------------------------
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

termux-wake-lock 2>/dev/null || true

while true; do
    echo
    echo "[*] starting bot...  (Ctrl+C to stop)"
    python -u bot.py
    code=$?

    if [[ $code -eq 1 ]]; then
        echo
        echo "[!] the bot refused to start - fix bot_config.json, then run again."
        break
    fi

    if [[ $code -eq 130 ]]; then
        echo
        echo "[+] stopped."
        break
    fi

    echo
    echo "[!] bot exited ($code). restarting in 5 seconds..."
    sleep 5
done

termux-wake-unlock 2>/dev/null || true
