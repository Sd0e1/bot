#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# bot.py — FAISAL SP activation-key bot.
#
# What it does
#   A user opens the bot, presses a button, the bot checks whether they are
#   subscribed to the channel, and if they are it mints an activation key with
#   tools/keygen.exe and sends it to them. The key is what the desktop app
#   verifies offline.
#
# Why keys instead of an OAuth check
#   YouTube has no "is this account subscribed" endpoint that works without a
#   Google sign-in, and the OAuth route caps an unverified app at 100 users.
#   A signed key has neither problem: the bot decides who gets one, the app
#   only verifies the signature.
#
# Membership check
#   getChatMember works only when the bot is an administrator of the channel.
#   If it is not, set STRICT to false and the bot falls back to an honour
#   check: it shows the channel, the user confirms, the key is issued. That is
#   the only honest option — Telegram will not tell you about a subscription
#   the bot cannot see.
#
# Config
#   Copy bot_config.example.json to bot_config.json and fill it in, or set the
#   FSP_* environment variables. Values in the JSON win.
#
# Run
#   python tools/telegram_bot/bot.py
# ---------------------------------------------------------------------------

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import requests

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
KEYGEN = ROOT / "build" / "keygen.exe"
STATE_FILE = HERE / "users.json"
CONFIG_FILE = HERE / "bot_config.json"

# ---------------------------------------------------------------------------
# Defaults — overridden by bot_config.json / environment
# ---------------------------------------------------------------------------
DEFAULTS: dict[str, Any] = {
    "bot_token": "",
    "channel_id": "",          # "@mychannel" or "-1001234567890"
    "channel_url": "",         # what the button opens
    "youtube_url": "",         # optional second link
    "key_days": 30,            # lifetime of a freshly issued key
    "shared_key": "",          # one fixed key handed to everyone (overrides minting)
    "key_mode": "mint",        # "mint" = sign on demand, "pool" = hand out pre-made keys
    "youtube_gate": False,     # show the YouTube subscribe step before handing a key
    "pool_file": "keys_pool.txt",
    "pool_low_warn": 5,        # ping admins when the pool drops below this
    "private_key": "",         # path to license_priv.bin (default: beside bot.py)
    "admin_ids": [],
    "require_membership": True,
    "strict": True,            # if the membership call fails, deny instead of allow
    "keygen_path": "",
}

API = "https://api.telegram.org/bot{token}/{method}"


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULTS)

    if CONFIG_FILE.exists():
        try:
            with CONFIG_FILE.open("r", encoding="utf-8") as fh:
                user_cfg = json.load(fh)
            for key, value in user_cfg.items():
                if key in cfg:
                    cfg[key] = value
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[!] could not read {CONFIG_FILE.name}: {exc}", file=sys.stderr)

    env_map = {
        "FSP_BOT_TOKEN": ("bot_token", str),
        "FSP_CHANNEL_ID": ("channel_id", str),
        "FSP_CHANNEL_URL": ("channel_url", str),
        "FSP_YOUTUBE_URL": ("youtube_url", str),
        "FSP_KEY_DAYS": ("key_days", int),
        "FSP_KEYGEN": ("keygen_path", str),
        "FSP_SHARED_KEY": ("shared_key", str),
        "FSP_KEY_MODE": ("key_mode", str),
        "FSP_PRIVATE_KEY": ("private_key", str),
    }
    for env_name, (field, caster) in env_map.items():
        raw = os.environ.get(env_name)
        if raw:
            try:
                cfg[field] = caster(raw)
            except ValueError:
                print(f"[!] bad value in {env_name}: {raw!r}", file=sys.stderr)

    raw_admins = os.environ.get("FSP_ADMIN_IDS", "")
    if raw_admins:
        cfg["admin_ids"] = [int(x) for x in re.findall(r"\d+", raw_admins)]

    if os.environ.get("FSP_REQUIRE_MEMBERSHIP"):
        cfg["require_membership"] = os.environ["FSP_REQUIRE_MEMBERSHIP"].lower() in ("1", "true", "yes")
    if os.environ.get("FSP_STRICT"):
        cfg["strict"] = os.environ["FSP_STRICT"].lower() in ("1", "true", "yes")

    cfg["admin_ids"] = [int(x) for x in cfg.get("admin_ids", []) if str(x).isdigit()]
    cfg["key_days"] = max(1, int(cfg.get("key_days", 30)))

    global KEYGEN
    if cfg.get("keygen_path"):
        KEYGEN = Path(str(cfg["keygen_path"])).expanduser().resolve()
    else:
        # Portability first: the bot folder, then a bin/ beside it, then the
        # build tree this file lives in during development.
        for candidate in (HERE / "keygen.exe", HERE / "bin" / "keygen.exe",
                          ROOT / "build" / "keygen.exe"):
            if candidate.exists():
                KEYGEN = candidate
                break

    return cfg


# ---------------------------------------------------------------------------
# Telegram transport
# ---------------------------------------------------------------------------
class Telegram:
    def __init__(self, token: str) -> None:
        self.token = token
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "FaisalSP-Bot/1.0"
        self.conflicts = 0

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        """One API call. Retries on network errors and Telegram 429s."""
        url = API.format(token=self.token, method=method)
        delay = 1.0
        for attempt in range(5):
            try:
                resp = self.session.post(url, json=params, timeout=35)
            except requests.RequestException as exc:
                if attempt == 4:
                    raise
                print(f"[!] {method}: {exc} — retry in {delay:.0f}s", file=sys.stderr)
                time.sleep(delay)
                delay = min(delay * 2, 30)
                continue

            if resp.status_code == 429:
                retry_after = 1
                try:
                    retry_after = int(resp.json().get("parameters", {}).get("retry_after", 1))
                except (ValueError, AttributeError):
                    pass
                time.sleep(min(retry_after, 60))
                continue

            try:
                payload = resp.json()
            except ValueError:
                raise RuntimeError(f"{method}: non-JSON reply (HTTP {resp.status_code})")

            if not payload.get("ok"):
                raise TelegramError(
                    method,
                    int(payload.get("error_code", resp.status_code)),
                    str(payload.get("description", "unknown error")),
                )
            return payload.get("result", {})
        raise RuntimeError(f"{method}: gave up after retries")

    def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]:
        try:
            result = self.call(
                "getUpdates",
                offset=offset,
                timeout=timeout,
                allowed_updates=["message", "callback_query"],
            )
            self.conflicts = 0
            return result if isinstance(result, list) else []
        except TelegramError as exc:
            if exc.code == 409:
                # Another poller already owns the token. A single 409 is not
                # proof of that: it also appears for a second or two when the
                # previous run is being torn down. Only stand down after the
                # conflict persists, and then exit 0 so the queue's next
                # attempt takes over the instant the active poller stops.
                self.conflicts += 1
                if self.conflicts >= 3:
                    print("[=] token is polled elsewhere (3x 409) - standing down", file=sys.stderr)
                    raise SystemExit(0)
                print(f"[=] getUpdates conflict {self.conflicts}/3 - retrying", file=sys.stderr)
                time.sleep(3)
                return []
            print(f"[!] getUpdates: {exc}", file=sys.stderr)
            time.sleep(3)
            return []
        except (RuntimeError, requests.RequestException) as exc:
            print(f"[!] getUpdates: {exc}", file=sys.stderr)
            time.sleep(3)
            return []


class TelegramError(Exception):
    def __init__(self, method: str, code: int, description: str) -> None:
        super().__init__(f"{method}: {code} {description}")
        self.method = method
        self.code = code
        self.description = description


# ---------------------------------------------------------------------------
# Key authority wrapper
# ---------------------------------------------------------------------------
KEY_RE = re.compile(r"FSP1(?:-[A-Z2-7]{1,}){2,}")

# ---------------------------------------------------------------------------
# Offline signature check, pure Python.
#
# The same ECDSA P-256 verification the client performs, minus BCrypt. This is
# what makes the bot portable: it can run on any machine with Python and
# requests, without keygen.exe and without the private key.
#
# The public key below is a mirror of src/license_keys.hpp. If you regenerate
# the key pair, update both files or verification silently fails.
# ---------------------------------------------------------------------------
PUBLIC_KEY_HEX = (
    "94c4666d2f90156c6f002a8c9c76c0c3"
    "88d7b389436404f5ce381e131cfc9768"
    "a795cb0ee09d9182fcbd9a0f0e25df3f"
    "3668452aee3ef9b5a8f779cf34f3e872"
)

_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_G = (_GX, _GY)


def _point_add(p1: tuple[int, int] | None, p2: tuple[int, int] | None):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % _P == 0:
        return None
    if p1 == p2:
        lam = (3 * x1 * x1 + _A) * pow(2 * y1, _P - 2, _P) % _P
    else:
        lam = (y2 - y1) * pow((x2 - x1) % _P, _P - 2, _P) % _P
    x3 = (lam * lam - x1 - x2) % _P
    return (x3, (lam * (x1 - x3) - y1) % _P)


def _point_mul(k: int, point: tuple[int, int]):
    result = None
    while k > 0:
        if k & 1:
            result = _point_add(result, point)
        point = _point_add(point, point)
        k >>= 1
    return result


def _ecdsa_verify(digest: bytes, signature: bytes, pub_xy: bytes) -> bool:
    if len(signature) != 64 or len(pub_xy) != 64:
        return False
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    e = int.from_bytes(digest, "big") % _N
    w = pow(s, _N - 2, _N)
    q = (int.from_bytes(pub_xy[:32], "big"), int.from_bytes(pub_xy[32:], "big"))
    point = _point_add(_point_mul(e * w % _N, _G), _point_mul(r * w % _N, q))
    return point is not None and point[0] % _N == r


def _base32_decode(text: str) -> bytes:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    buffer = 0
    bits = 0
    out = bytearray()
    for raw in text:
        if raw in "- \t\r\n":
            continue
        ch = raw.upper()
        idx = alphabet.find(ch)
        if idx < 0:
            raise ValueError(f"bad base32 character {raw!r}")
        buffer = (buffer << 5) | idx
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((buffer >> bits) & 0xFF)
    return bytes(out)


def _run_keygen(*args: str) -> subprocess.CompletedProcess[str]:
    if not KEYGEN.exists():
        raise RuntimeError(f"keygen not found: {KEYGEN} — run tools\\build_keygen.bat first")
    # license_priv.bin is resolved relative to the process cwd, so keygen must
    # run from its own directory no matter where the bot was started.
    return subprocess.run(
        [str(KEYGEN), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        cwd=str(KEYGEN.parent),
    )


def issue_keys(days: int, count: int = 1) -> list[str]:
    proc = _run_keygen("issue", str(days), str(count))
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "keygen failed").strip())
    keys = KEY_RE.findall(proc.stdout)
    if not keys:
        raise RuntimeError("keygen produced no key")
    return keys


# ---------------------------------------------------------------------------
# Minting in pure Python.
#
# Same payload, same signature layout as tools/keygen.cpp, but no Windows
# binary and no subprocess — so the bot runs unchanged on Linux, in Docker, or
# on a host where keygen.exe cannot execute.
# ---------------------------------------------------------------------------
PRIVATE_BLOB_MAGIC = 0x32534345  # BCRYPT_ECDSA_PRIVATE_P256_MAGIC


def private_key_path(cfg: dict[str, Any]) -> Path:
    raw = str(cfg.get("private_key") or "").strip()
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else HERE / p
    for candidate in (HERE / "license_priv.bin",
                      KEYGEN.parent / "license_priv.bin",
                      ROOT / "build" / "license_priv.bin"):
        if candidate.exists():
            return candidate
    return HERE / "license_priv.bin"


def _load_private_scalar(cfg: dict[str, Any]) -> int:
    """Pulls the private scalar out of a BCrypt ECC private blob (104 bytes)."""
    path = private_key_path(cfg)
    blob = path.read_bytes()
    if len(blob) != 104:
        raise RuntimeError(f"unexpected private key size {len(blob)} in {path.name}")
    if int.from_bytes(blob[:4], "little") != PRIVATE_BLOB_MAGIC:
        raise RuntimeError(f"{path.name} is not a P-256 private blob")
    d = int.from_bytes(blob[72:104], "big")
    if not (1 <= d < _N):
        raise RuntimeError(f"private scalar out of range in {path.name}")
    return d


def _base32_encode(data: bytes) -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    buffer = 0
    bits = 0
    out = []
    for byte in data:
        buffer = (buffer << 8) | byte
        bits += 8
        while bits >= 5:
            bits -= 5
            out.append(alphabet[(buffer >> bits) & 31])
    if bits:
        out.append(alphabet[(buffer << (5 - bits)) & 31])
    return "".join(out)


def _ecdsa_sign(d: int, digest: bytes) -> bytes:
    e = int.from_bytes(digest, "big") % _N
    while True:
        k = secrets.randbelow(_N - 1) + 1
        point = _point_mul(k, _G)
        if point is None:
            continue
        r = point[0] % _N
        if r == 0:
            continue
        s = pow(k, _N - 2, _N) * (e + r * d) % _N
        if s == 0:
            continue
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def mint_key(cfg: dict[str, Any], days: int) -> str:
    d = _load_private_scalar(cfg)
    expiry = (int(time.time() - 1577836800) // 86400) + max(1, days)
    payload = bytes([1]) + expiry.to_bytes(4, "little") + secrets.token_bytes(8)
    signature = _ecdsa_sign(d, hashlib.sha256(payload).digest())
    body = _base32_encode(payload + signature)

    grouped = "-".join(body[i:i + 8] for i in range(0, len(body), 8))
    key = f"FSP1-{grouped}"

    ok, left, note = verify_key(key)
    if not ok:
        raise RuntimeError(f"self-check failed right after signing: {note}")
    return key


def verify_key(key: str) -> tuple[bool, int, str]:
    """Returns (valid, days_left, message). Mirrors what the client checks.

    Pure Python on purpose — no keygen.exe, no private key, so this bot can run
    on any machine. Same public key, same signature, same expiry field.
    """
    text = (key or "").strip()
    if not text:
        return False, 0, "empty"
    if text.upper().startswith("FSP1-"):
        text = text[5:]
    try:
        body = _base32_decode(text)
    except ValueError as exc:
        return False, 0, str(exc)
    if len(body) != 77:
        return False, 0, f"wrong length ({len(body)}, expected 77)"
    if body[0] != 1:
        return False, 0, f"unknown version {body[0]}"

    payload, signature = body[:13], body[13:]
    digest = hashlib.sha256(payload).digest()
    if not _ecdsa_verify(digest, signature, bytes.fromhex(PUBLIC_KEY_HEX)):
        return False, 0, "bad signature"

    expiry = int.from_bytes(payload[1:5], "little")
    today = int(time.time() - 1577836800) // 86400
    left = expiry - today
    if left < 0:
        return False, 0, f"expired {-left} day(s) ago"
    return True, int(left), "valid"


# ---------------------------------------------------------------------------
# Key pool — pre-signed keys handed out one per user.
#
# Why this exists: minting needs the private key on the machine running the
# bot. A pool needs nothing but the keys themselves, so the server that faces
# the internet never holds anything that can forge a licence.
# ---------------------------------------------------------------------------
def pool_path(cfg: dict[str, Any]) -> Path:
    raw = str(cfg.get("pool_file") or "keys_pool.txt")
    p = Path(raw)
    return p if p.is_absolute() else HERE / p


def load_pool(cfg: dict[str, Any]) -> list[str]:
    path = pool_path(cfg)
    if not path.exists():
        return []
    keys: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keys.append(line)
    return keys


def save_pool(cfg: dict[str, Any], keys: list[str]) -> None:
    path = pool_path(cfg)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(keys) + ("\n" if keys else ""), encoding="utf-8")
    tmp.replace(path)


def take_from_pool(cfg: dict[str, Any]) -> tuple[str | None, str]:
    """Pops one valid key. Expired entries are dropped as they are found."""
    keys = load_pool(cfg)
    while keys:
        candidate = keys.pop(0)
        valid, days_left, note = verify_key(candidate)
        if valid:
            save_pool(cfg, keys)
            return candidate, "valid"
        print(f"[!] dropping dead pool key ({note})", file=sys.stderr)
    save_pool(cfg, [])
    return None, "pool empty"


def obtain_key(cfg: dict[str, Any], user_id: int) -> tuple[str | None, str]:
    """The one place that decides where a user's key comes from."""
    shared = str(cfg.get("shared_key") or "").strip()
    if shared:
        valid, _, note = verify_key(shared)
        return (shared, "shared") if valid else (None, f"shared key invalid: {note}")

    if str(cfg.get("key_mode", "mint")).lower() == "pool":
        key, note = take_from_pool(cfg)
        return key, note

    try:
        return mint_key(cfg, int(cfg["key_days"])), "minted"
    except (RuntimeError, OSError) as exc:
        print(f"[!] mint failed for {user_id}: {exc}", file=sys.stderr)
        return None, str(exc)


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------
def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {"users": {}}
    try:
        with STATE_FILE.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data.get("users"), dict):
            data["users"] = {}
        return data
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[!] {STATE_FILE.name} unreadable ({exc}); starting fresh", file=sys.stderr)
        return {"users": {}}


def save_state(state: dict[str, Any]) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    tmp.replace(STATE_FILE)


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------
WELCOME = (
    "🇹🇷 <b>FAISAL SP</b>\n\n"
    "هذا البوت يمنحك <b>مفتاح تفعيل</b> للبرنامج.\n\n"
    "الخطوات:\n"
    "1️⃣ اشترك في القناة\n"
    "2️⃣ اضغط زر <b>استلام المفتاح</b>\n"
    "3️⃣ انسخ المفتاح والصقه في البرنامج\n\n"
    "المفتاح يخصّك، لا تشاركه مع أحد."
)

WELCOME_YT = (
    "🔒 <b>FAISAL SP — التفعيل عبر يوتيوب</b>\n\n"
    "عشان يفتح معك البوت، لازم تكون مشترك في القناة:\n\n"
    "▶️ <a href=\"{url}\">{url}</a>\n\n"
    "1️⃣ اضغط زر <b>اشترك في يوتيوب</b>\n"
    "2️⃣ ارجع هنا واضغط <b>اشتركت — استلم المفتاح</b>\n\n"
    "⏱ المفتاح صالح <b>يوم واحد</b>."
)

NEED_SUB = (
    "🔒 <b>ما زلت غير مشترك</b>\n\n"
    "اشترك في القناة أولاً، ثم اضغط <b>تحقّق مرة أخرى</b>."
)

NEED_YT = (
    "🔒 <b>الاشتراك مطلوب</b>\n\n"
    "اشترك في القناة على يوتيوب أولاً، ثم ارجع واضغط "
    "<b>اشتركت — استلم المفتاح</b>."
)

MEMBER_OK = (
    "✅ <b>تم التحقق من الاشتراك</b>\n\n"
    "هذا مفتاحك — يعمل على جهاز واحد ويُخزَّن مشفّراً:\n\n"
    "<code>{key}</code>\n\n"
    "📅 صالح لمدة <b>{days}</b> يوم.\n\n"
    "الصقه في شاشة التفعيل داخل البرنامج."
)

ALREADY = (
    "ℹ️ <b>لديك مفتاح فعّال</b>\n\n"
    "<code>{key}</code>\n\n"
    "📅 متبقٍ <b>{days}</b> يوم.\n\n"
    "إذا أردت مفتاحاً جديداً بعد انتهاء هذا، ارجع لهذه الرسالة لاحقاً."
)

EXPIRED = (
    "⌛️ <b>انتهت صلاحية مفتاحك السابق</b>\n\n"
    "اضغط <b>استلام مفتاح جديد</b> بعد التأكد من اشتراكك."
)

OUT_OF_KEYS = (
    "⚠️ <b>المفاتيح نفدت مؤقتاً</b>\n\n"
    "تم إبلاغ الإدارة. حاول بعد قليل."
)


def main_keyboard(cfg: dict[str, Any]) -> dict[str, Any]:
    rows: list[list[dict[str, str]]] = []
    links: list[dict[str, str]] = []
    if cfg.get("youtube_url"):
        links.append({"text": "▶️ اشترك في يوتيوب", "url": str(cfg["youtube_url"])})
    if cfg.get("channel_url"):
        links.append({"text": "📢 القناة", "url": str(cfg["channel_url"])})
    if links:
        rows.append(links)
    label = ("✅ اشتركت — استلم المفتاح"
             if cfg.get("youtube_gate") else "🔑 استلام المفتاح")
    rows.append([{"text": label, "callback_data": "getkey"}])
    return {"inline_keyboard": rows}


def welcome_text(cfg: dict[str, Any]) -> str:
    url = str(cfg.get("youtube_url") or "").strip()
    if cfg.get("youtube_gate") and url:
        return WELCOME_YT.format(url=url)
    return WELCOME


# ---------------------------------------------------------------------------
# Membership
# ---------------------------------------------------------------------------
def check_membership(tg: Telegram, cfg: dict[str, Any], user_id: int) -> tuple[bool, str]:
    """(allowed, reason). Never raises — a broken check must not lock everyone out."""
    if not cfg.get("require_membership"):
        return True, "membership check disabled"
    channel = str(cfg.get("channel_id") or "").strip()
    if not channel:
        return True, "no channel configured"

    try:
        member = tg.call("getChatMember", chat_id=channel, user_id=user_id)
    except TelegramError as exc:
        desc = exc.description.lower()
        if "user not found" in desc or "participant" in desc:
            return False, "not a member"
        # Bot is not an admin in the channel, or the channel id is wrong.
        if cfg.get("strict"):
            return False, f"membership check unavailable: {exc.description}"
        print(f"[!] membership check unavailable ({exc.description}); honour mode", file=sys.stderr)
        return True, "honour mode"
    except (RuntimeError, requests.RequestException) as exc:
        if cfg.get("strict"):
            return False, f"membership check failed: {exc}"
        print(f"[!] membership check failed ({exc}); honour mode", file=sys.stderr)
        return True, "honour mode"

    status = str(member.get("status", ""))
    if status in ("creator", "administrator", "member"):
        return True, status
    if status == "restricted" and member.get("is_member"):
        return True, "restricted-member"
    return False, status or "unknown"


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------
def send(tg: Telegram, chat_id: int, text: str, keyboard: dict[str, Any] | None = None) -> None:
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if keyboard:
        payload["reply_markup"] = keyboard
    try:
        tg.call("sendMessage", **payload)
    except TelegramError as exc:
        print(f"[!] sendMessage to {chat_id}: {exc.description}", file=sys.stderr)


def handle_start(tg: Telegram, cfg: dict[str, Any], msg: dict[str, Any]) -> None:
    chat_id = msg["chat"]["id"]
    send(tg, chat_id, welcome_text(cfg), main_keyboard(cfg))


def handle_getkey(tg: Telegram, cfg: dict[str, Any], state: dict[str, Any],
                  user_id: int, chat_id: int) -> None:
    users: dict[str, Any] = state["users"]
    record = users.get(str(user_id))

    # Re-hand the stored key if it still verifies — no reason to burn a new one.
    if record and record.get("key"):
        valid, days_left, _ = verify_key(str(record["key"]))
        if valid:
            send(tg, chat_id, ALREADY.format(key=record["key"], days=days_left))
            return

    allowed, reason = check_membership(tg, cfg, user_id)
    if not allowed:
        send(tg, chat_id, NEED_YT if cfg.get("youtube_gate") else NEED_SUB,
             main_keyboard(cfg))
        print(f"[-] {user_id}: denied ({reason})", file=sys.stderr)
        return

    # One fixed key for everybody: no minting, no per-user state.
    shared = str(cfg.get("shared_key") or "").strip()
    if shared:
        valid, days_left, note = verify_key(shared)
        if not valid:
            send(tg, chat_id, EXPIRED, main_keyboard(cfg))
            print(f"[!] shared_key is no longer valid: {note}", file=sys.stderr)
            return
        send(tg, chat_id, MEMBER_OK.format(key=shared, days=days_left))
        print(f"[+] {user_id}: handed the shared key", file=sys.stderr)
        return

    key, source = obtain_key(cfg, user_id)
    if not key:
        print(f"[!] no key for {user_id}: {source}", file=sys.stderr)
        send(tg, chat_id, OUT_OF_KEYS)
        notify_admins(tg, cfg, f"⚠️ نفدت المفاتيح.\n<code>{source}</code>")
        return

    verified, days_left, note = verify_key(key)
    if not verified:
        print(f"[!] issued key failed verification ({note}): {key}", file=sys.stderr)
        send(tg, chat_id, "⚠️ خطأ داخلي في توليد المفتاح. راسل الإدارة.")
        notify_admins(tg, cfg, f"⚠️ مفتاح غير صالح خرج للمستخدم {user_id}:\n"
                               f"<code>{key}</code>\n{note}")
        return

    record = record or {}
    record.update({
        "key": key,
        "days": days_left,
        "issued_at": int(time.time()),
        "username": (msg_username(tg, chat_id) or record.get("username") or ""),
    })
    users[str(user_id)] = record
    save_state(state)

    send(tg, chat_id, MEMBER_OK.format(key=key, days=days_left))
    print(f"[+] {user_id}: issued key ({source}), {days_left} day(s)", file=sys.stderr)

    # Pool bookkeeping: warn before it runs dry, not after.
    if str(cfg.get("key_mode", "mint")).lower() == "pool":
        left = len(load_pool(cfg))
        warn_at = int(cfg.get("pool_low_warn", 5))
        if left <= warn_at:
            notify_admins(tg, cfg,
                          f"⚠️ المفاتيح على وشك النفاد — باقي <b>{left}</b>.\n"
                          f"أرسل <code>/addkeys</code> مع المفاتيح الجديدة.")


def notify_admins(tg: Telegram, cfg: dict[str, Any], text: str) -> None:
    for admin in cfg.get("admin_ids", []):
        send(tg, int(admin), text)


def save_config(cfg: dict[str, Any]) -> bool:
    try:
        tmp = CONFIG_FILE.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
        tmp.replace(CONFIG_FILE)
        return True
    except OSError as exc:
        print(f"[!] cannot write {CONFIG_FILE.name}: {exc}", file=sys.stderr)
        return False


def handle_claim(tg: Telegram, cfg: dict[str, Any], user_id: int, chat_id: int) -> None:
    """First admin, claimed once. Disabled the moment admin_ids is non-empty."""
    if cfg.get("admin_ids"):
        send(tg, chat_id, "ℹ️ الأدمن مضبوط مسبقاً.")
        return
    cfg["admin_ids"] = [user_id]
    ok = save_config(cfg)
    send(tg, chat_id,
         f"👑 صرت الأدمن.\n<code>{user_id}</code>\n\n"
         + ("محفوظ في الإعدادات." if ok else "⚠️ تعذّر الحفظ — أضفه يدوياً."),
         )


def msg_username(tg: Telegram, chat_id: int) -> str:
    try:
        chat = tg.call("getChat", chat_id=chat_id)
        name = chat.get("username") or chat.get("first_name") or ""
        return str(name)
    except (TelegramError, RuntimeError, requests.RequestException):
        return ""


def handle_mykey(tg: Telegram, cfg: dict[str, Any], state: dict[str, Any],
                 user_id: int, chat_id: int) -> None:
    record = state["users"].get(str(user_id))
    if not record or not record.get("key"):
        send(tg, chat_id, "ما عندك مفتاح بعد. اضغط الزر لاستلام واحد.", main_keyboard(cfg))
        return
    valid, days_left, text = verify_key(str(record["key"]))
    if valid:
        send(tg, chat_id, ALREADY.format(key=record["key"], days=days_left))
    else:
        send(tg, chat_id, EXPIRED, main_keyboard(cfg))
        print(f"[-] {user_id}: stored key no longer valid ({text})", file=sys.stderr)


def handle_admin(tg: Telegram, cfg: dict[str, Any], state: dict[str, Any],
                 msg: dict[str, Any], text: str) -> None:
    chat_id = msg["chat"]["id"]
    parts = text.split()
    cmd = parts[0].lower()

    if cmd == "/gen":
        days = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else int(cfg["key_days"])
        count = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        count = max(1, min(count, 100))
        try:
            keys = [mint_key(cfg, days) for _ in range(count)]
        except (RuntimeError, OSError) as exc:
            send(tg, chat_id, f"⚠️ <code>{exc}</code>")
            return
        body = "\n".join(f"<code>{k}</code>" for k in keys)
        send(tg, chat_id, f"🔑 <b>{len(keys)}</b> مفتاح / <b>{days}</b> يوم:\n\n{body}")
        return

    if cmd == "/stats":
        users = state["users"]
        live = 0
        for rec in users.values():
            if rec.get("key") and verify_key(str(rec["key"]))[0]:
                live += 1
        mode = "توليد" if str(cfg.get("key_mode", "mint")).lower() == "mint" else "مخزون"
        pool_line = ""
        if mode == "مخزون":
            pool_line = f"\n📦 المخزون: <b>{len(load_pool(cfg))}</b>"
        send(tg, chat_id,
             f"👥 مستخدمون: <b>{len(users)}</b>\n"
             f"✅ مفاتيح فعّالة: <b>{live}</b>\n"
             f"⌛️ منتهية: <b>{len(users) - live}</b>\n"
             f"⚙️ الوضع: <b>{mode}</b>{pool_line}")
        return

    if cmd == "/pool":
        keys = load_pool(cfg)
        valid = sum(1 for k in keys if verify_key(k)[0])
        send(tg, chat_id, f"📦 المخزون: <b>{len(keys)}</b>\n"
                          f"✅ صالح منها: <b>{valid}</b>")
        return

    if cmd == "/addkeys":
        # Everything after the command that looks like a key gets validated and
        # appended. Telegram splits long messages, so a batch can arrive in
        # several updates — each one adds what it carries.
        found = KEY_RE.findall(text)
        if not found:
            send(tg, chat_id,
                 "أرسل المفاتيح بعد الأمر، واحد في كل سطر:\n"
                 "<code>/addkeys\nFSP1-...\nFSP1-...</code>")
            return
        pool = load_pool(cfg)
        known = set(pool)
        added = 0
        rejected = 0
        for key in found:
            ok, _, note = verify_key(key)
            if not ok:
                rejected += 1
                print(f"[!] /addkeys rejected {key[:16]}... ({note})", file=sys.stderr)
                continue
            if key in known:
                continue
            pool.append(key)
            known.add(key)
            added += 1
        save_pool(cfg, pool)
        send(tg, chat_id, f"✅ أُضيف <b>{added}</b> مفتاح.\n"
                          f"📦 المخزون الآن: <b>{len(pool)}</b>"
                          + (f"\n⚠️ مرفوض: <b>{rejected}</b>" if rejected else ""))
        return

    if cmd == "/revoke":
        if len(parts) < 2:
            send(tg, chat_id, "الاستخدام: <code>/revoke &lt;user_id&gt;</code>")
            return
        target = parts[1]
        if state["users"].pop(target, None) is None:
            send(tg, chat_id, "ما فيه سجل لهذا المستخدم.")
            return
        save_state(state)
        send(tg, chat_id, f"تم حذف سجل <code>{target}</code>.\n"
                          f"ملاحظة: المفتاح نفسه يبقى صالحاً حتى انتهاء مدته — "
                          f"التحقق أوفلاين.")
        return

    if cmd == "/whois":
        if len(parts) < 2:
            send(tg, chat_id, "الاستخدام: <code>/whois &lt;user_id&gt;</code>")
            return
        rec = state["users"].get(parts[1])
        if not rec:
            send(tg, chat_id, "غير موجود.")
            return
        valid, days_left, note = verify_key(str(rec.get("key", "")))
        send(tg, chat_id,
             f"👤 <code>{parts[1]}</code>\n"
             f"الاسم: {rec.get('username') or '—'}\n"
             f"المفتاح: <code>{rec.get('key', '')}</code>\n"
             f"الحالة: {'فعّال، متبقٍ ' + str(days_left) + ' يوم' if valid else note}")
        return

    send(tg, chat_id,
         "<b>أوامر الأدمن</b>\n\n"
         "<code>/gen [days] [count]</code> — توليد مفاتيح\n"
         "<code>/addkeys</code> — إضافة مفاتيح للمخزون\n"
         "<code>/pool</code> — حالة المخزون\n"
         "<code>/stats</code> — إحصاء\n"
         "<code>/revoke &lt;id&gt;</code> — حذف سجل\n"
         "<code>/whois &lt;id&gt;</code> — تفاصيل مستخدم")


# ---------------------------------------------------------------------------
# Loop
# ---------------------------------------------------------------------------
def _ask(prompt: str) -> str:
    """input() that never kills the process — EOF and Ctrl+C both end setup."""
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print("", file=sys.stderr)
        raise SystemExit(1)


def _interactive_stdin() -> bool:
    """True only for a real console.

    Windows reports NUL and other character devices as a tty, so isatty() alone
    lets a redirected run fall into the wizard and die on EOF. GetConsoleMode
    is the honest check.
    """
    try:
        if os.name == "nt":
            import ctypes
            handle = ctypes.windll.kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
            mode = ctypes.c_uint32()
            return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
        return bool(sys.stdin) and sys.stdin.isatty()
    except (ValueError, OSError, AttributeError):
        return False


def wizard() -> bool:
    """First-run setup. Asks for the three values nothing can guess."""
    if not _interactive_stdin():
        return False

    print("\n=== FAISAL SP bot — first run setup ===\n"
          "Leave a value empty to skip; you can edit bot_config.json later.\n",
          file=sys.stderr)
    cfg = load_config()

    token = _ask("bot token  (@BotFather): ")
    if token:
        cfg["bot_token"] = token

    channel = _ask("channel    (@name or -100...): ")
    if channel:
        cfg["channel_id"] = channel
        cfg["channel_url"] = (f"https://t.me/{channel.lstrip('@')}"
                              if not channel.startswith("-100") else "")
        cfg.setdefault("youtube_url", "")

    admin = _ask("your telegram id (@userinfobot): ")
    if admin.isdigit():
        cfg["admin_ids"] = [int(admin)]

    days = _ask(f"key days   [{cfg['key_days']}]: ")
    if days.isdigit():
        cfg["key_days"] = max(1, int(days))

    with CONFIG_FILE.open("w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    print(f"\n[+] saved to {CONFIG_FILE.name}\n", file=sys.stderr)
    return True


def main() -> int:
    cfg = load_config()

    token = str(cfg.get("bot_token") or "").strip()
    if not token:
        if wizard():
            cfg = load_config()
            token = str(cfg.get("bot_token") or "").strip()
    if not token:
        print("[!] bot_token is empty.\n"
              "    Put it in bot_config.json, or run this from a terminal for the wizard.",
              file=sys.stderr)
        return 1

    # Verification is pure Python, so keygen is only needed to *mint* keys.
    # A bot that only hands out a fixed shared_key runs anywhere.
    shared = str(cfg.get("shared_key") or "").strip()
    mode = str(cfg.get("key_mode", "mint")).lower()
    if shared:
        ok, left, note = verify_key(shared)
        if not ok:
            print(f"[!] shared_key rejects verification: {note}\n"
                  f"    The bot will start, but it refuses to hand out a bad key.",
                  file=sys.stderr)
        if not KEYGEN.exists():
            print("[i] keygen.exe not found - fine, shared_key mode does not mint.",
                  file=sys.stderr)
    elif mode == "pool":
        keys = load_pool(cfg)
        print(f"[i] pool mode: {len(keys)} key(s) in {pool_path(cfg)}", file=sys.stderr)
        if not keys:
            print("[!] the pool is empty - users will get 'out of keys' until you\n"
                  "    add some with /addkeys or /gen.", file=sys.stderr)
    elif not private_key_path(cfg).exists():
        print(f"[!] private key missing at {private_key_path(cfg)}\n"
              f"    Minting needs license_priv.bin. Put it beside bot.py,\n"
              f"    or switch to key_mode=\"pool\" for a key-free host.", file=sys.stderr)
        return 1

    tg = Telegram(token)
    state = load_state()

    try:
        me = tg.call("getMe")
        print(f"[+] bot online: @{me.get('username')} (id {me.get('id')})", file=sys.stderr)
    except (TelegramError, RuntimeError, requests.RequestException) as exc:
        print(f"[!] getMe failed — bad token? {exc}", file=sys.stderr)
        return 1

    print(f"[+] channel   : {cfg.get('channel_id') or '(none — membership not checked)'}",
          file=sys.stderr)
    print(f"[+] key days  : {cfg['key_days']}", file=sys.stderr)
    m = str(cfg.get("key_mode", "mint")).lower()
    if m == "pool":
        print(f"[+] key mode  : pool ({len(load_pool(cfg))} in stock)", file=sys.stderr)
    else:
        print("[+] key mode  : mint (python, no keygen needed)", file=sys.stderr)
    if str(cfg.get("shared_key") or "").strip():
        ok, left, note = verify_key(str(cfg["shared_key"]).strip())
        state_txt = f"valid, {left} day(s) left" if ok else f"INVALID ({note})"
        print(f"[+] shared key: {state_txt}", file=sys.stderr)
    print(f"[+] admins    : {cfg['admin_ids'] or '(none)'}", file=sys.stderr)
    print(f"[+] state     : {STATE_FILE}", file=sys.stderr)

    offset = 0
    while True:
        try:
            updates = tg.get_updates(offset)
        except KeyboardInterrupt:
            print("\n[+] stopped", file=sys.stderr)
            return 0

        for upd in updates:
            offset = max(offset, int(upd.get("update_id", 0)) + 1)
            # One bad update must never take the poller down. A user who
            # blocks the bot, a stale callback or a malformed message used to
            # raise straight out of main() and kill the process for hours.
            try:
                handle_update(tg, cfg, state, upd)
            except SystemExit:
                raise
            except Exception:
                print(f"[!] update {upd.get('update_id')} failed:", file=sys.stderr)
                traceback.print_exc()
                time.sleep(1)


def handle_update(tg, cfg, state, upd: dict[str, Any]) -> None:

    if "callback_query" in upd:
        cb = upd["callback_query"]
        user_id = int(cb["from"]["id"])
        chat_id = int(cb["message"]["chat"]["id"]) if cb.get("message") else user_id
        try:
            tg.call("answerCallbackQuery", callback_query_id=cb["id"])
        except (TelegramError, RuntimeError, requests.RequestException):
            pass
        if cb.get("data") == "getkey":
            handle_getkey(tg, cfg, state, user_id, chat_id)
        return

    msg = upd.get("message")
    if not msg or "chat" not in msg:
        return
    user_id = int(msg["from"]["id"]) if msg.get("from") else 0
    chat_id = int(msg["chat"]["id"])
    text = str(msg.get("text") or "").strip()
    if not text.startswith("/"):
        return

    # Telegram sends "/cmd@BotName" inside groups.
    cmd = text.split()[0].split("@")[0].lower()

    if cmd == "/start":
        handle_start(tg, cfg, msg)
    elif cmd == "/key":
        handle_getkey(tg, cfg, state, user_id, chat_id)
    elif cmd == "/mykey":
        handle_mykey(tg, cfg, state, user_id, chat_id)
    elif cmd == "/claim":
        handle_claim(tg, cfg, user_id, chat_id)
    elif cmd in ("/gen", "/stats", "/revoke", "/whois", "/addkeys", "/pool"):
        if user_id in cfg["admin_ids"]:
            handle_admin(tg, cfg, state, msg, text)
        else:
            send(tg, chat_id, "⛔️ هذا الأمر للإدارة فقط.")
    else:
        send(tg, chat_id, welcome_text(cfg), main_keyboard(cfg))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
