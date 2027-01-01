import os
import io
import json
import base64
import random
import secrets
import smtplib
import sqlite3
import time
import asyncio
import urllib.parse
import urllib.request
from datetime import timedelta
from email.mime.text import MIMEText
from functools import wraps

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

try:
    from PIL import Image, ImageDraw
    HAS_PIL = True
except Exception:
    HAS_PIL = False

from flask import Flask, Response, request, session, redirect, url_for, render_template_string, flash, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from pyrogram import Client
from pyrogram.errors import SessionPasswordNeeded

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "topfollowfaster_super_secret_key_2026")
app.permanent_session_lifetime = timedelta(days=10)


@app.before_request
def make_session_permanent():
    session.permanent = True


def _parse_int_env(name, default=0):
    raw = str(os.environ.get(name) or "")
    digits = "".join(ch for ch in raw if ch.isdigit())
    return int(digits) if digits else default


def _parse_str_env(name, default=""):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return "".join(str(raw).split())


def row_val(row, key, default=""):
    if not row:
        return default
    try:
        val = row[key]
        return default if val is None else val
    except (IndexError, KeyError):
        return default


RECEIPT_UPLOAD_DIR = os.path.join("static", "receipts")
ALLOWED_RECEIPT_EXTS = {"png", "jpg", "jpeg", "webp", "pdf"}
os.makedirs(RECEIPT_UPLOAD_DIR, exist_ok=True)

CONFIG = {
    "SITE_NAME": "TopFollowFaster",
    "ADVERTISER_PRICE": 70,
    "WORKER_REWARD": 50,
    "REFERRAL_BONUS": 500,
    "MIN_DEPOSIT": 1000,
    "MIN_WITHDRAW": 20000,
    "CARD_NUMBER": "9860 1701 1301 9658",
    "CARD_HOLDER": "ADMIN KARTASI",
    "ADMIN_USER": "admin",
    "ADMIN_PASS": "admin123",
    "ADMIN_EMAIL": "maripjonovbahromjon@gmail.com",
    "SMTP_EMAIL": os.environ.get("SMTP_EMAIL", "maripjonovbahromjon@gmail.com"),
    "SMTP_APP_PASSWORD": os.environ.get("SMTP_APP_PASSWORD", ""),
    "BREVO_API_KEY": os.environ.get("BREVO_API_KEY", ""),
    "RESEND_API_KEY": os.environ.get("RESEND_API_KEY", ""),
    "GOOGLE_CLIENT_ID": os.environ.get("GOOGLE_CLIENT_ID", ""),
    "GOOGLE_CLIENT_SECRET": os.environ.get("GOOGLE_CLIENT_SECRET", ""),
    "TG_API_ID": _parse_int_env("TG_API_ID", 0),
    "TG_API_HASH": _parse_str_env("TG_API_HASH", ""),
    "DB_NAME": "topfollowfaster.db",
}

PLATFORMS = [
    ("instagram", "Instagram (Obuna)"),
    ("youtube", "YouTube (Obuna)"),
    ("telegram_channel", "Telegram Kanal (Obuna)"),
    ("telegram_group", "Telegram Guruh (Qo'shilish)"),
]
PLATFORM_DICT = dict(PLATFORMS)

_TG_LOOP = asyncio.new_event_loop()
_PENDING_TG = {}


def run_tg(coro):
    return _TG_LOOP.run_until_complete(coro)


def _cleanup_pending_tg(max_age=600):
    now = time.time()
    expired = [k for k, v in _PENDING_TG.items() if now - v.get("created_at", now) > max_age]
    for k in expired:
        item = _PENDING_TG.pop(k, None)
        client = item.get("client") if item else None
        if client and client.is_connected:
            try:
                run_tg(client.disconnect())
            except Exception:
                pass


def get_db():
    conn = sqlite3.connect(CONFIG["DB_NAME"])
    conn.row_factory = sqlite3.Row
    return conn


def generate_quick_token():
    return secrets.token_urlsafe(12)


def ensure_user_columns(c):
    existing_cols = {row[1] for row in c.execute("PRAGMA table_info(users)").fetchall()}
    needed_cols = {
        "email": "TEXT",
        "google_id": "TEXT DEFAULT ''",
        "quick_token": "TEXT DEFAULT ''",
        "referrer_id": "INTEGER DEFAULT NULL",
        "ref_bonus_paid": "INTEGER DEFAULT 0",
        "ig_nick": "TEXT DEFAULT ''",
        "ig_link": "TEXT DEFAULT ''",
        "yt_nick": "TEXT DEFAULT ''",
        "tg_nick": "TEXT DEFAULT ''",
        "tg_phone": "TEXT DEFAULT ''",
        "tg_session_string": "TEXT DEFAULT ''",
        "reset_code": "TEXT DEFAULT ''",
        "reset_expires": "INTEGER DEFAULT 0",
        "work_balance": "INTEGER DEFAULT 0",
        "ad_balance": "INTEGER DEFAULT 0",
        "is_admin": "INTEGER DEFAULT 0",
        "is_banned": "INTEGER DEFAULT 0",
    }
    for col, col_def in needed_cols.items():
        if col not in existing_cols:
            c.execute(f"ALTER TABLE users ADD COLUMN {col} {col_def}")


def seed_initial_tasks(c, admin_id):
    existing = c.execute("SELECT COUNT(*) FROM tasks WHERE status = 'active'").fetchone()[0]
    if existing > 0:
        return
    sample_tasks = [
        (admin_id, "instagram", "Instagram rasmiy sahifaga obuna bo'ling", "https://www.instagram.com/instagram/", 500),
        (admin_id, "instagram", "Bahromjon Instagram sahifasiga obuna bo'ling", "https://www.instagram.com/bahromjonmaripjonov/", 500),
        (admin_id, "youtube", "YouTube kanalga obuna bo'ling", "https://www.youtube.com/", 500),
        (admin_id, "telegram_channel", "Telegram yangiliklar kanaliga a'zo bo'ling", "https://t.me/telegram", 500),
        (admin_id, "telegram_group", "Telegram muhokama guruhiga qo'shiling", "https://t.me/telegram", 500),
    ]
    for owner_id, platform, title, link, target_count in sample_tasks:
        c.execute(
            """
            INSERT INTO tasks (owner_id, platform, title, link, target_count, price_per_action, reward_per_action, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active')
            """,
            (owner_id, platform, title, link, target_count, CONFIG["ADVERTISER_PRICE"], CONFIG["WORKER_REWARD"]),
        )


def init_db():
    conn = get_db()
    c = conn.cursor()

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE,
            google_id TEXT DEFAULT '',
            quick_token TEXT DEFAULT '',
            password_hash TEXT NOT NULL,
            referrer_id INTEGER DEFAULT NULL,
            ref_bonus_paid INTEGER DEFAULT 0,
            ig_nick TEXT DEFAULT '',
            ig_link TEXT DEFAULT '',
            yt_nick TEXT DEFAULT '',
            tg_nick TEXT DEFAULT '',
            tg_phone TEXT DEFAULT '',
            tg_session_string TEXT DEFAULT '',
            reset_code TEXT DEFAULT '',
            reset_expires INTEGER DEFAULT 0,
            work_balance INTEGER DEFAULT 0,
            ad_balance INTEGER DEFAULT 0,
            is_admin INTEGER DEFAULT 0,
            is_banned INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    ensure_user_columns(c)

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            platform TEXT NOT NULL,
            title TEXT NOT NULL,
            link TEXT NOT NULL,
            target_count INTEGER NOT NULL,
            completed_count INTEGER DEFAULT 0,
            price_per_action INTEGER NOT NULL,
            reward_per_action INTEGER NOT NULL,
            status TEXT DEFAULT 'active',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS completions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            task_id INTEGER NOT NULL,
            reward INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, task_id)
        )
        """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            tx_type TEXT NOT NULL,
            amount INTEGER NOT NULL,
            details TEXT NOT NULL,
            receipt_file TEXT DEFAULT '',
            admin_receipt TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message TEXT NOT NULL,
            task_id INTEGER DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    admin = c.execute("SELECT id FROM users WHERE username = ?", (CONFIG["ADMIN_USER"],)).fetchone()
    if not admin:
        cur = c.execute(
            """
            INSERT INTO users (username, email, password_hash, quick_token, ad_balance, is_admin)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (CONFIG["ADMIN_USER"], CONFIG["ADMIN_EMAIL"], generate_password_hash(CONFIG["ADMIN_PASS"]), generate_quick_token(), 10000),
        )
        admin_id = cur.lastrowid
    else:
        admin_id = admin["id"]
        c.execute("UPDATE users SET email = ?, is_admin = 1 WHERE username = ?", (CONFIG["ADMIN_EMAIL"], CONFIG["ADMIN_USER"]))

    seed_initial_tasks(c, admin_id)
    conn.commit()
    conn.close()


def is_user_admin(user):
    if not user:
        return False
    email = str(row_val(user, "email", "")).strip().lower()
    if CONFIG["ADMIN_EMAIL"] and email == CONFIG["ADMIN_EMAIL"].lower():
        return True
    return bool(row_val(user, "is_admin", 0)) and row_val(user, "username", "") == CONFIG["ADMIN_USER"]


def allowed_receipt(filename):
    if not filename or "." not in filename:
        return False
    return filename.rsplit(".", 1)[1].lower() in ALLOWED_RECEIPT_EXTS


def parse_ig_link_or_nick(raw_value):
    val = (raw_value or "").strip()
    if not val:
        return "", ""
    if val.startswith("http://") or val.startswith("https://"):
        parsed = urllib.parse.urlparse(val)
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[0].lower() not in ("p", "reel", "reels", "stories", "explore"):
            nick = parts[0].lstrip("@").strip().lower()
            return nick, f"https://www.instagram.com/{nick}/"
        return "", val
    nick = val.lstrip("@").strip().lower()
    return nick, f"https://www.instagram.com/{nick}/"


def extract_tg_chat(link):
    val = (link or "").strip()
    if not val:
        return ""
    if val.startswith("@"):
        return val.lstrip("@").strip()
    if val.startswith("http://") or val.startswith("https://"):
        parsed = urllib.parse.urlparse(val)
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            if parts[0] == "joinchat" and len(parts) > 1:
                return f"https://t.me/joinchat/{parts[1]}"
            if parts[0].startswith("+"):
                return f"https://t.me/{parts[0]}"
            return parts[0].lstrip("@").strip()
    return val.lstrip("@").strip()


async def _start_tg_auth_session(phone):
    client = Client(
        name=":memory:",
        api_id=int(CONFIG["TG_API_ID"]),
        api_hash=str(CONFIG["TG_API_HASH"]),
        in_memory=True,
    )
    await client.connect()
    try:
        sent = await client.send_code(phone)
        auth_id = secrets.token_urlsafe(16)
        _PENDING_TG[auth_id] = {
            "client": client,
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash,
            "created_at": time.time(),
        }
        return auth_id
    except Exception:
        if client.is_connected:
            await client.disconnect()
        raise


async def _finish_tg_login(client, me):
    try:
        session_str = await client.export_session_string()
    except Exception:
        session_str = f"connected:{me.id}"
    username_display = f"@{me.username}" if me.username else (me.first_name or str(me.id))
    if client.is_connected:
        await client.disconnect()
    return username_display, session_str


async def _submit_tg_code(auth_id, code):
    entry = _PENDING_TG.get(auth_id)
    if not entry:
        return "expired", "Sessiya topilmadi yoki vaqti tugagan. Qayta kod yuboring!", ""
    client = entry["client"]
    phone = entry["phone"]
    phone_code_hash = entry["phone_code_hash"]
    if not client.is_connected:
        await client.connect()
    try:
        await client.sign_in(phone, phone_code_hash, code)
        me = await client.get_me()
        _PENDING_TG.pop(auth_id, None)
        display, sess = await _finish_tg_login(client, me)
        return "ok", display, sess
    except SessionPasswordNeeded:
        return "2fa_needed", "2FA parol talab qilinadi.", ""
    except Exception:
        _PENDING_TG.pop(auth_id, None)
        if client.is_connected:
            try:
                await client.disconnect()
            except Exception:
                pass
        raise


async def _submit_tg_2fa(auth_id, password):
    entry = _PENDING_TG.get(auth_id)
    if not entry:
        return "expired", "Sessiya topilmadi yoki vaqti tugagan. Qayta kod yuboring!", ""
    client = entry["client"]
    if not client.is_connected:
        await client.connect()
    try:
        await client.check_password(password)
        me = await client.get_me()
        _PENDING_TG.pop(auth_id, None)
        display, sess = await _finish_tg_login(client, me)
        return "ok", display, sess
    except Exception:
        _PENDING_TG.pop(auth_id, None)
        if client.is_connected:
            try:
                await client.disconnect()
            except Exception:
                pass
        raise


async def _tg_check_membership_async(session_string, chat_target):
    if not session_string or session_string.startswith("connected:"):
        return False
    client = Client(
        name=":memory:",
        api_id=int(CONFIG["TG_API_ID"]),
        api_hash=str(CONFIG["TG_API_HASH"]),
        session_string=session_string,
        in_memory=True,
    )
    async with client:
        me = await client.get_me()
        chat = await client.get_chat(chat_target)
        try:
            member = await client.get_chat_member(chat.id, me.id)
            if member is not None:
                return True
        except Exception:
            pass
        try:
            async for m in client.get_chat_members(chat.id):
                if m.user and m.user.id == me.id:
                    return True
        except Exception:
            return False
    return False


def verify_telegram_membership(session_string, task_link):
    if not session_string or not CONFIG["TG_API_ID"] or not CONFIG["TG_API_HASH"]:
        return False
    chat_target = extract_tg_chat(task_link)
    if not chat_target:
        return False
    try:
        return run_tg(_tg_check_membership_async(session_string, chat_target))
    except Exception:
        return False


def to_web_url(raw_url):
    u = (raw_url or "").strip()
    if not u:
        return "#"
    if u.startswith("http://") or u.startswith("https://"):
        return u
    return "https://" + u.lstrip("/")


def normalize_task_link(platform, raw_url):
    val = (raw_url or "").strip()
    if not val:
        return "#"
    if platform == "instagram":
        nick, full_link = parse_ig_link_or_nick(val)
        return full_link if nick else to_web_url(val)
    if platform in ("telegram_channel", "telegram_group"):
        if val.startswith("@"):
            return f"https://t.me/{val.lstrip('@')}"
        if "t.me/" in val or "telegram.me/" in val:
            return to_web_url(val)
        chat = extract_tg_chat(val)
        if chat:
            return chat if chat.startswith("http") else f"https://t.me/{chat}"
        return to_web_url(val)
    if platform == "youtube" and val.startswith("@"):
        return f"https://www.youtube.com/{val}"
    return to_web_url(val)


def verify_account_exists(platform, account_handle, user=None, task_link=""):
    if platform in ("telegram_group", "telegram_channel"):
        session_str = row_val(user, "tg_session_string", "")
        return verify_telegram_membership(session_str, task_link)
    clean = (account_handle or "").lstrip("@").strip().lower()
    if not clean:
        return False
    if platform == "instagram":
        try:
            url = f"https://www.instagram.com/{urllib.parse.quote(clean)}/"
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.status == 200
        except Exception:
            return True
    return True


def send_reset_email(to_email, code):
