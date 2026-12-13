"""Builds bot_config.json and license_priv.bin from repository secrets.

Runs only inside GitHub Actions. Nothing sensitive is written to the repo:
both files are created in the workspace, used, and thrown away with the runner.
"""
from __future__ import annotations

import base64
import json
import os
import sys

SECRETS = {
    "BOT_TOKEN": os.environ.get("BOT_TOKEN", "").strip(),
    "PRIVATE_KEY_B64": "".join(os.environ.get("PRIVATE_KEY_B64", "").split()),
    "ADMIN_IDS": os.environ.get("ADMIN_IDS", ""),
    "CHANNEL_ID": os.environ.get("CHANNEL_ID", "").strip(),
}

missing = [name for name in ("BOT_TOKEN", "PRIVATE_KEY_B64") if not SECRETS[name]]
if missing:
    print(f"[!] missing secrets: {', '.join(missing)}", file=sys.stderr)
    print("    Settings -> Secrets and variables -> Actions -> New repository secret",
          file=sys.stderr)
    raise SystemExit(1)

admins = [int(x) for x in
          SECRETS["ADMIN_IDS"].replace(",", " ").replace(";", " ").split()
          if x.isdigit()]

channel = SECRETS["CHANNEL_ID"]
channel_url = (f"https://t.me/{channel.lstrip('@')}"
               if channel and not channel.startswith("-100") else "")

cfg = {
    "bot_token": SECRETS["BOT_TOKEN"],
    "channel_id": channel,
    "channel_url": channel_url,
    "youtube_url": "https://www.youtube.com/@faslasb",
    "youtube_gate": True,
    "key_days": 1,
    "key_mode": "mint",
    "shared_key": "",
    "pool_file": "keys_pool.txt",
    "pool_low_warn": 5,
    "admin_ids": admins,
    "require_membership": True,
    "strict": False,
    "private_key": "license_priv.bin",
    "keygen_path": "",
}

with open("bot_config.json", "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, ensure_ascii=False, indent=2)

blob = base64.b64decode(SECRETS["PRIVATE_KEY_B64"], validate=True)
if len(blob) != 104:
    print(f"[!] private key decodes to {len(blob)} bytes, expected 104", file=sys.stderr)
    raise SystemExit(1)
with open("license_priv.bin", "wb") as fh:
    fh.write(blob)

print("[+] bot_config.json written")
print(f"[+] license_priv.bin written ({len(blob)} bytes)")
print(f"[+] admins: {admins or '(none — send /claim in the bot)'}")
print(f"[+] channel: {channel or '(none — YouTube honor gate only)'}")
