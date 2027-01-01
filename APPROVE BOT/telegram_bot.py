#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════╗
║        Telegram Auto-Accept Request Bot — Multi-Channel         ║
║                     Single-File Version                         ║
╚══════════════════════════════════════════════════════════════════╝

Architecture:
  - python-telegram-bot (v20+, async)
  - SQLite for persistent storage
  - Inline keyboard UI for all admin controls
  - APScheduler for delayed accepts & auto-backup
  - Per-channel: delay, welcome message, photo, stats
"""

# ─── IMPORTS ────────────────────────────────────────────────────────────────
import asyncio
import time
import csv
import html
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import traceback
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Optional
try:
    from pymongo import MongoClient
except ImportError:
    MongoClient = None

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)
try:
    import shared_channels
except Exception:
    shared_channels = None

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import (
    Bot,
    Chat,
    ChatJoinRequest,
    ChatMember,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Conflict, Forbidden, InvalidToken, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ─── CONFIG ─────────────────────────────────────────────────────────────────
# টোকেন প্রাইভেসি: শুধুমাত্র APPROVE_BOT_TOKEN চেক করবে যাতে শর্টনার বটের সাথে কনফ্লিক্ট না হয়
BOT_TOKEN = os.getenv("APPROVE_BOT_TOKEN")

# সুপার-অ্যাডমিন: env SUPER_ADMIN_IDS (কমা দিয়ে আলাদা), না থাকলে আগের ডিফল্ট
# শুধু সুপার-অ্যাডমিনরা অ্যাডমিন যোগ/বাদ, ব্যাকআপ ডাউনলোড ও রিস্টোর করতে পারবে
ADMIN_IDS = []
for _x in (os.getenv("SUPER_ADMIN_IDS") or "").split(","):
    _x = _x.strip()
    if _x.isdigit():
        ADMIN_IDS.append(int(_x))
if not ADMIN_IDS:
    ADMIN_IDS = [7756038841]  # ← ডিফল্ট super-admin (SUPER_ADMIN_IDS দিলে এটি বাদ যাবে)
# মেইন অ্যাডমিন আইডি এনভায়রনমেন্ট ভেরিয়েবল থেকে রিড করে ডাইনামিকালি অ্যাড করা হচ্ছে যাতে /start কাজ করে
main_admin_env = os.getenv("MAIN_ADMIN_ID")
if main_admin_env:
    try:
        if int(main_admin_env) not in ADMIN_IDS:
            ADMIN_IDS.append(int(main_admin_env))
    except ValueError:
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "bot_data.db")
BACKUP_DIR = os.path.join(BASE_DIR, "backups")
LOG_FILE = os.path.join(BASE_DIR, "bot.log")
DEFAULT_DELAY_SECONDS = 0  # 0 = instant accept
AUTO_BACKUP_HOURS = 24  # প্রতি ২৪ ঘণ্টায় auto-backup

# ─── LOGGING ────────────────────────────────────────────────────────────────
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
logger = logging.getLogger("AutoAcceptBot")

# httpx/httpcore প্রতিটি Bot API URL (টোকেনসহ) INFO লেভেলে লগ করে — তাই WARNING-এ নামানো
for _n in ("httpx", "httpcore"):
    logging.getLogger(_n).setLevel(logging.WARNING)

_TOKEN_RE = re.compile(r"(bot)?\d{6,}(?::|%3[Aa])[A-Za-z0-9_-]{30,}")


def redact(text) -> str:
    """যেকোনো টেক্সট থেকে বট টোকেন মুছে ফেলে।"""
    return _TOKEN_RE.sub("<token-redacted>", str(text))


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact(record.getMessage())
            record.args = ()
        except Exception:
            pass
        return True


# দ্বিতীয় স্তরের সুরক্ষা: কোনো লগ হ্যান্ডলারে টোকেন গেলেও মুছে যাবে
for _h in logging.getLogger().handlers:
    _h.addFilter(_RedactFilter())


class _ConflictQuietFilter(logging.Filter):
    """Updater-এর Conflict ট্রেসব্যাক (বিশাল লগ) কমিয়ে এক লাইনে আনে; পুনরায় চেষ্টা নিজে থেকেই হয়।"""
    def filter(self, record: logging.LogRecord) -> bool:
        ei = record.exc_info
        if ei and ei[0] is not None and issubclass(ei[0], Conflict):
            record.exc_info = None
            record.exc_text = None
            record.msg = "Conflict: একই টোকেনে আরেকটি ইনস্ট্যান্স polling করছে (স্বয়ংক্রিয়ভাবে আবার চেষ্টা হবে)"
            record.args = ()
        return True


logging.getLogger("telegram.ext.Updater").addFilter(_ConflictQuietFilter())


def esc(value) -> str:
    """Telegram HTML parse_mode-এর জন্য ইউজার/চ্যানেল ডেটা escape।"""
    return html.escape("" if value is None else str(value), quote=False)


def is_super_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

# ─── DATABASE ────────────────────────────────────────────────────────────────
MONGO_URL = os.getenv("MONGO_URL")
USING_MONGO = False

# MongoDB Initialization
try:
    if MongoClient and MONGO_URL and MONGO_URL != "আপনার_MongoDB_URL":
        mongo_client = MongoClient(MONGO_URL, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, socketTimeoutMS=10000)
        db = mongo_client['telegram_bot_db']
        
        # Collections
        admins_col = db['approve_admins']
        channels_col = db['approve_channels']
        requests_col = db['approve_join_requests']
        queue_col = db['approve_queue']
        settings_col = db['approve_settings']
        users_col = db['approve_users']
        
        # Create indexes
        channels_col.create_index("channel_id", unique=True, background=True)
        requests_col.create_index("channel_id", background=True)
        requests_col.create_index("user_id", background=True)
        requests_col.create_index("status", background=True)
        queue_col.create_index("accept_after", background=True)
        admins_col.create_index("user_id", unique=True, background=True)
        users_col.create_index("user_id", unique=True, background=True)
        users_col.create_index("reachable", background=True)
        
        # Insert initial super admins
        for uid in ADMIN_IDS:
            admins_col.update_one(
                {"user_id": uid},
                {"$set": {"user_id": uid, "username": "super_admin", "added_by": uid, "added_at": datetime.utcnow().isoformat()}},
                upsert=True
            )
        logger.info("MongoDB Initialized successfully for Approve Bot ✓")
        USING_MONGO = True
except Exception as e:
    logger.error(f"❌ Failed to connect to MongoDB: {e}")
    USING_MONGO = False


class _AutoCloseConnection(sqlite3.Connection):
    """with get_db() as conn: ব্লক শেষে commit/rollback করার পর কানেকশনও বন্ধ করে।"""
    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False, factory=_AutoCloseConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db():
    """সব SQLite টেবিল তৈরি করো (ফলব্যাক হিসেবে)।"""
    try:
        with get_db() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS admins (
                user_id     INTEGER PRIMARY KEY,
                username    TEXT,
                added_by    INTEGER,
                added_at    TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS channels (
                channel_id      INTEGER PRIMARY KEY,
                title           TEXT,
                username        TEXT,
                invite_link     TEXT,
                auto_accept     INTEGER DEFAULT 1,
                delay_seconds   INTEGER DEFAULT 0,
                silent_mode     INTEGER DEFAULT 0,
                welcome_msg     TEXT,
                welcome_photo   TEXT,
                welcome_buttons TEXT, -- JSON array
                request_msg_enabled INTEGER DEFAULT 0,
                request_msg     TEXT,
                request_photo   TEXT,
                request_buttons TEXT, -- JSON array
                category        TEXT DEFAULT 'Uncategorized',
                added_by        INTEGER,
                added_at        TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS join_requests (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id      INTEGER,
                user_id         INTEGER,
                username        TEXT,
                full_name       TEXT,
                requested_at    TEXT DEFAULT (datetime('now')),
                accept_at       TEXT,
                accepted_at     TEXT,
                status          TEXT DEFAULT 'pending',
                UNIQUE(channel_id, user_id, requested_at)
            );

            CREATE TABLE IF NOT EXISTS pending_queue (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id      INTEGER,
                user_id         INTEGER,
                username        TEXT,
                full_name       TEXT,
                queued_at       TEXT DEFAULT (datetime('now')),
                accept_after    TEXT,
                UNIQUE(channel_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS bot_settings (
                key     TEXT PRIMARY KEY,
                value   TEXT
            );

            CREATE TABLE IF NOT EXISTS bot_users (
                user_id     INTEGER PRIMARY KEY,
                reachable   INTEGER DEFAULT 1,
                fail_reason TEXT DEFAULT '',
                updated_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_requests_channel ON join_requests(channel_id);
            CREATE INDEX IF NOT EXISTS idx_requests_status  ON join_requests(status);
            CREATE INDEX IF NOT EXISTS idx_requests_user    ON join_requests(user_id);
            CREATE INDEX IF NOT EXISTS idx_requests_req_at  ON join_requests(requested_at);
            CREATE INDEX IF NOT EXISTS idx_queue_accept     ON pending_queue(accept_after);
            CREATE INDEX IF NOT EXISTS idx_bot_users_reach  ON bot_users(reachable);
            """)

            # Table dynamic schema update (SQLite ALTER TABLE for existing DBs / old backups)
            for _col_ddl in (
                "welcome_buttons TEXT",
                "request_msg_enabled INTEGER DEFAULT 0",
                "request_msg TEXT",
                "request_photo TEXT",
                "request_buttons TEXT",
                "category TEXT DEFAULT 'Uncategorized'",
            ):
                try:
                    conn.execute(f"ALTER TABLE channels ADD COLUMN {_col_ddl}")
                except sqlite3.OperationalError:
                    pass

            # প্রথম super-admin insert
            for uid in ADMIN_IDS:
                conn.execute(
                    "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                    (uid, uid),
                )
        logger.info("SQLite Database initialized ✓")
    except Exception as e:
        logger.error(f"init_db sqlite error: {e}")


# ─── HELPERS ─────────────────────────────────────────────────────────────────
def is_admin(user_id: int) -> bool:
    if user_id in ADMIN_IDS:
        return True
    if USING_MONGO:
        try:
            return admins_col.find_one({"user_id": user_id}) is not None
        except Exception as e:
            logger.error(f"is_admin mongo error: {e}")
    # SQLite fallback
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT 1 FROM admins WHERE user_id=?", (user_id,)
            ).fetchone()
            return row is not None
    except Exception as e:
        logger.error(f"is_admin sqlite error: {e}")
        return False


def get_admins() -> list[dict]:
    if USING_MONGO:
        try:
            return list(admins_col.find({}, {"_id": 0}))
        except Exception as e:
            logger.error(f"get_admins mongo error: {e}")
    try:
        with get_db() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM admins ORDER BY added_at").fetchall()]
    except Exception as e:
        logger.error(f"get_admins sqlite error: {e}")
        return []


def add_admin(user_id: int, username: str, added_by: int) -> bool:
    if USING_MONGO:
        try:
            admins_col.update_one(
                {"user_id": user_id},
                {"$set": {
                    "user_id": user_id,
                    "username": username,
                    "added_by": added_by,
                    "added_at": datetime.utcnow().isoformat()
                }},
                upsert=True
            )
            return True
        except Exception as e:
            logger.error(f"add_admin mongo error: {e}")
            return False
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, username, added_by) VALUES (?,?,?)",
                (user_id, username, added_by),
            )
        return True
    except Exception as e:
        logger.error(f"add_admin error: {e}")
        return False


def remove_admin(user_id: int) -> bool:
    if user_id in ADMIN_IDS:
        return False  # super-admin সরানো যাবে না
    if USING_MONGO:
        try:
            admins_col.delete_one({"user_id": user_id})
            return True
        except Exception as e:
            logger.error(f"remove_admin mongo error: {e}")
            return False
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM admins WHERE user_id=?", (user_id,))
        return True
    except Exception as e:
        logger.error(f"remove_admin error: {e}")
        return False


def get_channels() -> list[dict]:
    if USING_MONGO:
        try:
            return list(channels_col.find({}, {"_id": 0}).sort("added_at", 1))
        except Exception as e:
            logger.error(f"get_channels mongo error: {e}")
    try:
        with get_db() as conn:
            rows = conn.execute("SELECT * FROM channels ORDER BY added_at").fetchall()
            res = []
            for r in rows:
                d = dict(r)
                for key in ["welcome_buttons", "request_buttons"]:
                    if d.get(key):
                        try:
                            d[key] = json.loads(d[key])
                        except Exception:
                            d[key] = []
                    else:
                        d[key] = []
                res.append(d)
            return res
    except Exception as e:
        logger.error(f"get_channels sqlite error: {e}")
        return []


def get_channel(channel_id: int) -> Optional[dict]:
    if USING_MONGO:
        try:
            return channels_col.find_one({"channel_id": channel_id}, {"_id": 0})
        except Exception as e:
            logger.error(f"get_channel mongo error: {e}")
    try:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM channels WHERE channel_id=?", (channel_id,)).fetchone()
            if row:
                d = dict(row)
                for key in ["welcome_buttons", "request_buttons"]:
                    if d.get(key):
                        try:
                            d[key] = json.loads(d[key])
                        except Exception:
                            d[key] = []
                    else:
                        d[key] = []
                return d
            return None
    except Exception as e:
        logger.error(f"get_channel sqlite error: {e}")
        return None


def upsert_channel(channel_id: int, title: str, username: str, invite_link: str, added_by: int, category: Optional[str] = None):
    clean_cat = str(category).strip() if category and str(category).strip() else None
    if USING_MONGO:
        try:
            set_fields = {
                "channel_id": channel_id,
                "title": title,
                "username": username,
                "invite_link": invite_link,
                "added_by": added_by,
            }
            set_on_insert = {
                "auto_accept": 1,
                "delay_seconds": 0,
                "silent_mode": 0,
                "welcome_msg": None,
                "welcome_photo": None,
                "welcome_buttons": [],
                "request_msg_enabled": 0,
                "request_msg": None,
                "request_photo": None,
                "request_buttons": [],
                "added_at": datetime.utcnow().isoformat(),
            }
            if clean_cat:
                set_fields["category"] = clean_cat
            else:
                set_on_insert["category"] = "Uncategorized"
            channels_col.update_one(
                {"channel_id": channel_id},
                {"$set": set_fields, "$setOnInsert": set_on_insert},
                upsert=True,
            )
            eff_cat = clean_cat or ((channels_col.find_one({"channel_id": channel_id}, {"category": 1}) or {}).get("category") or "")
            _wc_publish_approve(channel_id, title=title, username=username, invite_link=invite_link, category=eff_cat, clear_dismiss=True)
            return
        except Exception as e:
            logger.error(f"upsert_channel mongo error: {e}")
    try:
        with get_db() as conn:
            if clean_cat:
                conn.execute("""
                    INSERT INTO channels (channel_id, title, username, invite_link, category, added_by)
                    VALUES (?,?,?,?,?,?)
                    ON CONFLICT(channel_id) DO UPDATE SET title=excluded.title,
                        username=excluded.username, invite_link=excluded.invite_link,
                        category=excluded.category
                """, (channel_id, title, username, invite_link, clean_cat, added_by))
            else:
                conn.execute("""
                    INSERT INTO channels (channel_id, title, username, invite_link, added_by)
                    VALUES (?,?,?,?,?)
                    ON CONFLICT(channel_id) DO UPDATE SET title=excluded.title,
                        username=excluded.username, invite_link=excluded.invite_link
                """, (channel_id, title, username, invite_link, added_by))
        eff_cat = clean_cat or ((get_channel(channel_id) or {}).get("category") or "")
        _wc_publish_approve(channel_id, title=title, username=username, invite_link=invite_link, category=eff_cat, clear_dismiss=True)
    except Exception as e:
        logger.error(f"upsert_channel sqlite error: {e}")


def update_channel_setting(channel_id: int, key: str, value):
    allowed = {
        "auto_accept", "delay_seconds", "silent_mode",
        "welcome_msg", "welcome_photo", "invite_link",
        "welcome_buttons", "request_msg_enabled", "request_msg",
        "request_photo", "request_buttons", "category"
    }
    if key not in allowed:
        return
    if USING_MONGO:
        try:
            channels_col.update_one(
                {"channel_id": channel_id},
                {"$set": {key: value}}
            )
            if key == "category":
                ch = get_channel(channel_id) or {}
                _wc_publish_approve(
                    channel_id,
                    title=ch.get("title") or "",
                    username=ch.get("username") or "",
                    invite_link=ch.get("invite_link") or "",
                    category=str(value or ""),
                    clear_dismiss=True,
                )
            return
        except Exception as e:
            logger.error(f"update_channel_setting mongo error: {e}")
    try:
        val_to_save = json.dumps(value) if isinstance(value, (list, dict)) else value
        with get_db() as conn:
            conn.execute(f"UPDATE channels SET {key}=? WHERE channel_id=?", (val_to_save, channel_id))
        if key == "category":
            ch = get_channel(channel_id) or {}
            _wc_publish_approve(
                channel_id,
                title=ch.get("title") or "",
                username=ch.get("username") or "",
                invite_link=ch.get("invite_link") or "",
                category=str(value or ""),
                clear_dismiss=True,
            )
    except Exception as e:
        logger.error(f"update_channel_setting sqlite error: {e}")


# ─── SHARED WAITING CHANNEL HUB & AUTO-DETECT HELPERS ───────────────────────
_WC_BOOTSTRAPPED = False
_DC_RECENT_NOTIFY: dict[int, float] = {}


def _wc_publish_approve(channel_id, title: str = "", username: str = "", invite_link: str = "",
                        category: str = "", clear_dismiss: bool = False):
    if not shared_channels:
        return None
    try:
        return shared_channels.publish_channel(
            channel_id=str(channel_id),
            title=title,
            username=username,
            invite_link=invite_link,
            category=category,
            source_bot="approve_bot",
            clear_dismiss_for="approve_bot" if clear_dismiss else None,
        )
    except Exception as e:
        logger.warning(f"ApproveBot WaitingChannel publish error: {e}")
        return None


def _wc_ensure_bootstrapped():
    global _WC_BOOTSTRAPPED
    if _WC_BOOTSTRAPPED or not shared_channels:
        return
    try:
        shared_channels.sync_existing_mongo_channels()
        _WC_BOOTSTRAPPED = True
    except Exception as e:
        logger.debug(f"ApproveBot WaitingChannel bootstrap skipped: {e}")


def _wc_existing_sets() -> tuple[set[str], set[str]]:
    ids, unames = set(), set()
    for ch in get_channels():
        cid = str(ch.get("channel_id") or "").strip()
        if cid:
            ids.add(cid)
        un = str(ch.get("username") or "").strip().lstrip("@").lower()
        if un:
            unames.add(un)
    return ids, unames


def _wc_list(include_dismissed: bool = False) -> list[dict]:
    if not shared_channels:
        return []
    _wc_ensure_bootstrapped()
    ids, unames = _wc_existing_sets()
    try:
        return shared_channels.list_waiting_for(
            "approve_bot",
            existing_channel_ids=ids,
            existing_usernames=unames,
            include_dismissed=include_dismissed,
        )
    except Exception as e:
        logger.warning(f"ApproveBot _wc_list error: {e}")
        return []


def _wc_count() -> int:
    try:
        return len(_wc_list())
    except Exception:
        return 0


def _all_known_categories() -> list[str]:
    seen = {}
    for ch in get_channels():
        c = shared_channels.clean_category(ch.get("category")) if shared_channels else str(ch.get("category") or "").strip()
        if c and c.lower() != "uncategorized" and c.lower() not in seen:
            seen[c.lower()] = c
    if shared_channels:
        for d in _wc_list(include_dismissed=True):
            c = shared_channels.clean_category(d.get("category"))
            if c and c.lower() not in seen:
                seen[c.lower()] = c
    return sorted(seen.values(), key=str.lower)


async def _wc_import_channel(bot: Bot, item: dict, added_by: int, category_override: Optional[str] = None) -> tuple[bool, str, Optional[int]]:
    """ওয়েটিং চ্যানেল থেকে ১-ক্লিকে Approve Bot-এ চ্যানেল (ও ক্যাটাগরি) যোগ করে।"""
    raw_cid = str(item.get("channel_id") or "").strip()
    if not raw_cid:
        return False, "চ্যানেল আইডি খালি।", None
    target = shared_channels.to_int_channel_id(raw_cid) if shared_channels else None
    chat_ref = target if target is not None else raw_cid
    try:
        chat: Chat = await bot.get_chat(chat_ref)
    except Exception as e:
        return False, f"চ্যানেল খুঁজে পাওয়া যায়নি ({redact(e)[:80]})। আগে Approve Bot-কে চ্যানেলে Admin বানান।", None
    try:
        me = await bot.get_me()
        mem = await bot.get_chat_member(chat.id, me.id)
        if mem.status not in (ChatMember.ADMINISTRATOR, ChatMember.OWNER):
            return False, "Approve Bot এখনো এই চ্যানেলে Admin নয়! আগে Admin বানান।", None
    except Exception as e:
        return False, f"অ্যাডমিন যাচাই ব্যর্থ ({redact(e)[:80]})।", None

    invite = await make_invite_link(bot, chat.id, chat.username or "")
    cat_val = category_override if category_override is not None else (item.get("category") or "")
    clean_cat = (shared_channels.clean_category(cat_val) if shared_channels else str(cat_val or "").strip()) or "Uncategorized"
    title = chat.title or item.get("title") or str(chat.id)
    upsert_channel(chat.id, title, chat.username or "", invite, added_by, category=clean_cat)
    cat_note = f" · 📂 <b>{esc(clean_cat)}</b>" if clean_cat != "Uncategorized" else ""
    return True, f"✅ <b>{esc(title)}</b> সফলভাবে যোগ হয়েছে!{cat_note}", chat.id


def _kb_waiting_list(page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    items = _wc_list()
    per_page = 6
    total = len(items)
    max_page = max(0, (total - 1) // per_page)
    page = max(0, min(page, max_page))
    chunk = items[page * per_page : (page + 1) * per_page]
    ids, unames = _wc_existing_sets()
    dismissed_cnt = shared_channels.count_dismissed_for("approve_bot", ids, unames) if shared_channels else 0

    rows = []
    if not chunk:
        txt = (
            "⏳ <b>ওয়েটিং চ্যানেল</b>\n"
            f"{'─'*26}\n"
            "✅ এখন কোনো ওয়েটিং চ্যানেল নেই!\n\n"
            "💡 <i>অন্য কোনো কানেক্টেড বটে (যেমন Shortener Bot) নতুন চ্যানেল অ্যাড করলে বা এই বট অ্যাডমিন হলে তা এখানে স্বয়ংক্রিয়ভাবে দেখাবে।</i>"
        )
    else:
        lines = [
            f"⏳ <b>ওয়েটিং চ্যানেল ({total}টি)</b>",
            "─" * 26,
            "অন্য বটে অ্যাড করা বা অটো-ডিটেক্ট হওয়া চ্যানেলগুলো এক ক্লিকে ক্যাটাগরিসহ যোগ করুন:\n",
        ]
        for it in chunk:
            ttl = it.get("title") or it.get("channel_id") or "?"
            cat_nm = it.get("category") or ""
            src = it.get("source_label") or "Bot"
            cat_badge = f" · 📂 {cat_nm}" if cat_nm else ""
            lines.append(
                f"• <b>{esc(ttl)}</b> (<code>{esc(it.get('channel_id'))}</code>)\n"
                f"   🏷 {esc(src)}{esc(cat_badge)}"
            )
            btn_lbl = f"➕ {str(ttl)[:20]}" + (f" [📂 {cat_nm[:12]}]" if cat_nm else "")
            rows.append([
                InlineKeyboardButton(btn_lbl, callback_data=f"wc:add:{it['wc_id']}"),
                InlineKeyboardButton("⚙️", callback_data=f"wc:view:{it['wc_id']}"),
                InlineKeyboardButton("✖", callback_data=f"wc:dis:{it['wc_id']}"),
            ])
        txt = "\n".join(lines)
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("◀️", callback_data=f"wc:list:{page - 1}"))
        if total > per_page:
            nav.append(InlineKeyboardButton(f"{page + 1}/{max_page + 1}", callback_data="noop"))
        if (page + 1) * per_page < total:
            nav.append(InlineKeyboardButton("▶️", callback_data=f"wc:list:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton(f"⚡ সবগুলো এক ক্লিকে যোগ ({total}টি)", callback_data="wc:all")])

    if dismissed_cnt > 0:
        rows.append([InlineKeyboardButton(f"🔄 বাদ দেওয়া ফিরিয়ে আনুন ({dismissed_cnt}টি)", callback_data="wc:rst")])
    rows.append([
        InlineKeyboardButton("🔄 রিফ্রেশ", callback_data=f"wc:list:{page}"),
        InlineKeyboardButton("🔙 মেনু", callback_data="menu:main"),
    ])
    return txt, InlineKeyboardMarkup(rows)


def _kb_waiting_detail(item: dict) -> tuple[str, InlineKeyboardMarkup]:
    wc_id = item["wc_id"]
    ttl = item.get("title") or item.get("channel_id") or "?"
    cat_nm = item.get("category") or ""
    src = item.get("source_label") or "Bot"
    uname = f"@{item['username']}" if item.get("username") else "🔒 প্রাইভেট"
    txt = (
        f"⏳ <b>ওয়েটিং চ্যানেল ডিটেইলস</b>\n"
        f"{'─'*26}\n"
        f"📡 <b>{esc(ttl)}</b>\n"
        f"🆔 <code>{esc(item.get('channel_id'))}</code> | {uname}\n"
        f"🏷 সোর্স: <b>{esc(src)}</b>\n"
        f"📂 ক্যাটাগরি: <b>{esc(cat_nm) if cat_nm else 'Uncategorized'}</b>\n\n"
        f"এক ক্লিকে যোগ করুন অথবা অন্য ক্যাটাগরি বেছে নিন:"
    )
    add_lbl = f"✅ ১-ক্লিকে যোগ (📂 {cat_nm[:16]})" if cat_nm else "✅ ১-ক্লিকে যোগ (Uncategorized)"
    rows = [
        [InlineKeyboardButton(add_lbl, callback_data=f"wc:add:{wc_id}")],
        [InlineKeyboardButton("📂 অন্য ক্যাটাগরি বেছে যোগ করুন", callback_data=f"wc:cats:{wc_id}")],
        [
            InlineKeyboardButton("❌ বাদ দিন", callback_data=f"wc:dis:{wc_id}"),
            InlineKeyboardButton("🔙 ব্যাক", callback_data="wc:list:0"),
        ],
    ]
    return txt, InlineKeyboardMarkup(rows)


async def handle_my_chat_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """বটকে কোনো চ্যানেল/সুপারগ্রুপে Admin বানালে স্বয়ংক্রিয়ভাবে অ্যাডমিনদের মেসেজ দেয় ও ওয়েটিং হাবে পাঠায়।"""
    mcm = update.my_chat_member
    if not mcm or not mcm.chat:
        return
    chat = mcm.chat
    if chat.type not in (Chat.CHANNEL, Chat.SUPERGROUP):
        return
    old_status = mcm.old_chat_member.status if mcm.old_chat_member else ChatMember.LEFT
    new_status = mcm.new_chat_member.status if mcm.new_chat_member else ChatMember.LEFT
    actor_id = mcm.from_user.id if mcm.from_user else None
    actor_name = esc(mcm.from_user.first_name) if mcm.from_user and mcm.from_user.first_name else "অজানা"
    adder = f"{actor_name} (<code>{actor_id}</code>)" if actor_id else "অজানা"
    ch_id = chat.id
    title = chat.title or str(ch_id)
    uname = chat.username or ""

    # নোটিফিকেশন প্রাপক: যিনি অ্যাড করেছেন (অ্যাডমিন হলে) + সব সুপার অ্যাডমিন
    recipients = []
    if actor_id and is_admin(actor_id):
        recipients.append(actor_id)
    for aid in ADMIN_IDS:
        if aid not in recipients:
            recipients.append(aid)

    # ✅ বট অ্যাডমিন হয়েছে (বা আগে থেকে অ্যাডমিন থাকলেও এখনো বটে সেভ না থাকলে)
    already = get_channel(ch_id)
    if new_status == ChatMember.ADMINISTRATOR and (old_status != ChatMember.ADMINISTRATOR or already is None):
        now_ts = time.time()
        if old_status == ChatMember.ADMINISTRATOR and (now_ts - _DC_RECENT_NOTIFY.get(ch_id, 0) < 30):
            return
        _DC_RECENT_NOTIFY[ch_id] = now_ts

        shared_doc = _wc_publish_approve(ch_id, title=title, username=uname, clear_dismiss=True)
        known_cat = (shared_doc or {}).get("category") or ""
        wc_id = (shared_doc or {}).get("wc_id") or ""
        can_invite = bool(getattr(mcm.new_chat_member, "can_invite_users", False))
        perm_warn = "" if can_invite else "\n⚠️ <b>বটের 'Invite Users' পারমিশন নেই!</b> জয়েন রিকুয়েস্ট একসেপ্ট করতে এটি চালু করুন।\n"
        cat_line = f"📂 প্রস্তাবিত ক্যাটাগরি: <b>{esc(known_cat)}</b>\n" if known_cat else ""
        saved_note = "\nℹ️ <i>এই চ্যানেলটি আগে থেকেই Approve Bot-এ সেভ আছে।</i>" if already else ""

        rows = []
        if not already:
            if wc_id:
                save_lbl = f"✅ ১-ক্লিকে সেভ (📂 {known_cat[:16]})" if known_cat else "✅ ১-ক্লিকে সেভ করুন"
                rows.append([InlineKeyboardButton(save_lbl, callback_data=f"wc:add:{wc_id}")])
                rows.append([InlineKeyboardButton("📂 অন্য ক্যাটাগরি বেছে সেভ", callback_data=f"wc:cats:{wc_id}")])
                rows.append([InlineKeyboardButton("❌ সেভ করবো না", callback_data=f"wc:dis:{wc_id}")])
            else:
                rows.append([InlineKeyboardButton("✅ ১-ক্লিকে সেভ করুন", callback_data=f"dc:save:{ch_id}")])

        txt = (
            f"🎉 <b>নতুন চ্যানেলে Approve Bot-কে Admin বানানো হয়েছে!</b>\n\n"
            f"📡 <b>{esc(title)}</b>\n"
            f"🆔 <code>{ch_id}</code>" + (f" | @{esc(uname)}" if uname else " | 🔒 প্রাইভেট") + "\n"
            f"👤 অ্যাড করেছেন: {adder}\n"
            f"{cat_line}{perm_warn}{saved_note}"
        )
        if not already:
            txt += "\n❓ <b>চ্যানেলটি Approve Bot-এ সেভ করবেন?</b> 👇"

        kb = InlineKeyboardMarkup(rows) if rows else None
        for rid in recipients:
            try:
                await ctx.bot.send_message(rid, txt, parse_mode=ParseMode.HTML, reply_markup=kb)
            except Exception as e:
                logger.warning(f"ApproveBot my_chat_member notify {rid} failed: {redact(e)}")
        return

    # ⚠️ বটকে অ্যাডমিন থেকে সরানো হয়েছে
    if old_status == ChatMember.ADMINISTRATOR and new_status != ChatMember.ADMINISTRATOR and already:
        txt = (
            f"⚠️ <b>Approve Bot-কে একটি চ্যানেল থেকে সরানো হয়েছে!</b>\n\n"
            f"📡 <b>{esc(title)}</b>\n🆔 <code>{ch_id}</code>\n"
            f"👤 সরিয়েছেন: {adder}\n\n"
            f"চ্যানেলটি তালিকা থেকে সরিয়ে দিতে চান?"
        )
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("🗑️ তালিকা থেকে মুছুন", callback_data=f"ch:remove:{ch_id}"),
            InlineKeyboardButton("📌 রেখে দিন", callback_data="menu:main"),
        ]])
        for rid in recipients:
            try:
                await ctx.bot.send_message(rid, txt, parse_mode=ParseMode.HTML, reply_markup=kb)
            except Exception as e:
                logger.warning(f"ApproveBot removal notify {rid} failed: {redact(e)}")


def remove_channel(channel_id: int):
    if USING_MONGO:
        try:
            channels_col.delete_one({"channel_id": channel_id})
            queue_col.delete_many({"channel_id": channel_id})
            return
        except Exception as e:
            logger.error(f"remove_channel mongo error: {e}")
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM channels WHERE channel_id=?", (channel_id,))
            conn.execute("DELETE FROM pending_queue WHERE channel_id=?", (channel_id,))
    except Exception as e:
        logger.error(f"remove_channel sqlite error: {e}")


def log_request(channel_id, user_id, username, full_name, accept_after_dt=None):
    accept_at = accept_after_dt.isoformat() if accept_after_dt else None
    if USING_MONGO:
        try:
            now_iso = datetime.utcnow().isoformat()
            requests_col.update_one(
                {"channel_id": channel_id, "user_id": user_id, "requested_at": now_iso},
                {
                    "$setOnInsert": {
                        "channel_id": channel_id,
                        "user_id": user_id,
                        "username": username,
                        "full_name": full_name,
                        "requested_at": now_iso,
                        "accept_at": accept_at,
                        "accepted_at": None if accept_at else now_iso,
                        "status": "pending" if accept_at else "accepted"
                    }
                },
                upsert=True
            )
            return
        except Exception as e:
            logger.error(f"log_request mongo error: {e}")
    try:
        with get_db() as conn:
            conn.execute("""
                INSERT OR IGNORE INTO join_requests
                    (channel_id, user_id, username, full_name, accept_at, accepted_at, status)
                VALUES (?,?,?,?,?,CASE WHEN ? IS NULL THEN datetime('now') ELSE NULL END,?)
            """, (channel_id, user_id, username, full_name, accept_at, accept_at,
                  "pending" if accept_at else "accepted"))
    except Exception as e:
        logger.warning(f"log_request sqlite error: {e}")


def mark_accepted(channel_id, user_id):
    if USING_MONGO:
        try:
            requests_col.update_one(
                {"channel_id": channel_id, "user_id": user_id, "status": "pending"},
                {"$set": {"status": "accepted", "accepted_at": datetime.utcnow().isoformat()}}
            )
            return
        except Exception as e:
            logger.error(f"mark_accepted mongo error: {e}")
    try:
        with get_db() as conn:
            conn.execute("""
                UPDATE join_requests
                SET status='accepted', accepted_at=datetime('now')
                WHERE channel_id=? AND user_id=? AND status='pending'
            """, (channel_id, user_id))
    except Exception as e:
        logger.error(f"mark_accepted sqlite error: {e}")


def enqueue(channel_id, user_id, username, full_name, accept_after: datetime):
    if USING_MONGO:
        try:
            queue_col.update_one(
                {"channel_id": channel_id, "user_id": user_id},
                {
                    "$set": {
                        "channel_id": channel_id,
                        "user_id": user_id,
                        "username": username,
                        "full_name": full_name,
                        "queued_at": datetime.utcnow().isoformat(),
                        "accept_after": accept_after.isoformat()
                    }
                },
                upsert=True
            )
            return
        except Exception as e:
            logger.error(f"enqueue mongo error: {e}")
    try:
        with get_db() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO pending_queue
                    (channel_id, user_id, username, full_name, accept_after)
                VALUES (?,?,?,?,?)
            """, (channel_id, user_id, username, full_name, accept_after.isoformat()))
    except Exception as e:
        logger.error(f"enqueue sqlite error: {e}")


def dequeue(channel_id, user_id):
    if USING_MONGO:
        try:
            queue_col.delete_one({"channel_id": channel_id, "user_id": user_id})
            return
        except Exception as e:
            logger.error(f"dequeue mongo error: {e}")
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM pending_queue WHERE channel_id=? AND user_id=?",
                (channel_id, user_id),
            )
    except Exception as e:
        logger.error(f"dequeue sqlite error: {e}")


def get_due_queue() -> list[dict]:
    now = datetime.utcnow().isoformat()
    if USING_MONGO:
        try:
            return list(queue_col.find({"accept_after": {"$lte": now}}, {"_id": 0}))
        except Exception as e:
            logger.error(f"get_due_queue mongo error: {e}")
    try:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_queue WHERE accept_after <= ?", (now,)
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"get_due_queue sqlite error: {e}")
        return []


def get_pending_queue(channel_id: int = None) -> list[dict]:
    if USING_MONGO:
        try:
            q = {"channel_id": channel_id} if channel_id else {}
            return list(queue_col.find(q, {"_id": 0}).sort("accept_after", 1))
        except Exception as e:
            logger.error(f"get_pending_queue mongo error: {e}")
    try:
        with get_db() as conn:
            if channel_id:
                rows = conn.execute(
                    "SELECT * FROM pending_queue WHERE channel_id=? ORDER BY accept_after",
                    (channel_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM pending_queue ORDER BY accept_after"
                ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"get_pending_queue sqlite error: {e}")
        return []


def set_user_reachable(user_id: int, reachable: bool, fail_reason: str = ""):
    """ইউজারকে ব্রডকাস্ট পাঠানো যাবে কি না তা ডাটাবেসে সেভ করে।"""
    if not user_id:
        return
    now_iso = datetime.utcnow().isoformat()
    if USING_MONGO:
        try:
            users_col.update_one(
                {"user_id": int(user_id)},
                {
                    "$set": {
                        "user_id": int(user_id),
                        "reachable": bool(reachable),
                        "fail_reason": "" if reachable else str(fail_reason or "")[:120],
                        "updated_at": now_iso,
                    }
                },
                upsert=True,
            )
            return
        except Exception as e:
            logger.debug(f"set_user_reachable mongo error: {e}")
    try:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO bot_users (user_id, reachable, fail_reason, updated_at)
                VALUES (?, ?, ?, datetime('now'))
                ON CONFLICT(user_id) DO UPDATE SET
                    reachable=excluded.reachable,
                    fail_reason=excluded.fail_reason,
                    updated_at=excluded.updated_at
                """,
                (int(user_id), 1 if reachable else 0, "" if reachable else str(fail_reason or "")[:120]),
            )
    except Exception as e:
        logger.debug(f"set_user_reachable sqlite error: {e}")


def get_all_users() -> list[int]:
    if USING_MONGO:
        try:
            try:
                req_ids = set(requests_col.distinct("user_id"))
            except Exception:
                # 16MB BSON distinct() সীমা ছাড়ালে aggregation fallback
                req_ids = {
                    doc["_id"]
                    for doc in requests_col.aggregate(
                        [{"$group": {"_id": "$user_id"}}],
                        allowDiskUse=True,
                    )
                    if doc.get("_id") is not None
                }
            blocked_ids = {
                doc["user_id"]
                for doc in users_col.find({"reachable": False}, {"user_id": 1, "_id": 0})
                if doc.get("user_id") is not None
            }
            reachable_ids = {
                doc["user_id"]
                for doc in users_col.find({"reachable": True}, {"user_id": 1, "_id": 0})
                if doc.get("user_id") is not None
            }
            return list((req_ids - blocked_ids) | reachable_ids)
        except Exception as e:
            logger.error(f"get_all_users mongo error: {e}")
            return []
    try:
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT user_id FROM join_requests
                WHERE user_id NOT IN (SELECT user_id FROM bot_users WHERE reachable = 0)
                UNION
                SELECT user_id FROM bot_users WHERE reachable = 1
                """
            ).fetchall()
            return [r["user_id"] for r in rows]
    except Exception as e:
        logger.error(f"get_all_users sqlite error: {e}")
        return []


def get_stats(channel_id: int = None) -> dict:
    # Timezone offset: UTC+6 (Bangladesh standard time)
    tz_offset = timedelta(hours=6)
    now_utc = datetime.utcnow()
    now_local = now_utc + tz_offset
    
    # Start of local today in local time, then convert to UTC
    today_start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_utc = today_start_local - tz_offset
    
    yesterday_start_utc = today_start_utc - timedelta(days=1)
    seven_days_start_utc = today_start_utc - timedelta(days=6)  # 7 days including today
    six_months_start_utc = today_start_utc - timedelta(days=180)  # ~6 months
    
    today_start_iso = today_start_utc.isoformat()
    yesterday_start_iso = yesterday_start_utc.isoformat()
    seven_days_start_iso = seven_days_start_utc.isoformat()
    six_months_start_iso = six_months_start_utc.isoformat()

    today_start_str = today_start_utc.strftime("%Y-%m-%d %H:%M:%S")
    yesterday_start_str = yesterday_start_utc.strftime("%Y-%m-%d %H:%M:%S")
    seven_days_start_str = seven_days_start_utc.strftime("%Y-%m-%d %H:%M:%S")
    six_months_start_str = six_months_start_utc.strftime("%Y-%m-%d %H:%M:%S")

    if USING_MONGO:
        try:
            q = {"channel_id": channel_id} if channel_id else {}
            total = requests_col.count_documents(q)
            
            q_acc = q.copy()
            q_acc["status"] = "accepted"
            accepted = requests_col.count_documents(q_acc)
            
            q_pend = q.copy()
            q_pend["status"] = "pending"
            pending = requests_col.count_documents(q_pend)
            
            def count_mongo(start_str, end_str=None, accepted_only=False):
                query = q.copy()
                cond = {"$gte": start_str}
                if end_str:
                    cond["$lt"] = end_str
                query["requested_at"] = cond
                if accepted_only:
                    query["status"] = "accepted"
                return requests_col.count_documents(query)
                
            def count_new_users_mongo(start_str, end_str=None):
                pipeline = [
                    {"$sort": {"requested_at": 1}},
                    {"$group": {
                        "_id": "$user_id",
                        "first_request": {"$first": "$requested_at"},
                        "first_channel": {"$first": "$channel_id"}
                    }}
                ]
                match_cond = {"first_request": {"$gte": start_str}}
                if end_str:
                    match_cond["first_request"]["$lt"] = end_str
                if channel_id:
                    match_cond["first_channel"] = channel_id
                    
                pipeline.append({"$match": match_cond})
                pipeline.append({"$count": "count"})
                
                result = list(requests_col.aggregate(pipeline))
                return result[0]["count"] if result else 0
                
            return {
                "total": total,
                "accepted": accepted,
                "pending": pending,
                "today_acc": count_mongo(today_start_iso, accepted_only=True),
                "today_tot": count_mongo(today_start_iso, accepted_only=False),
                "today_uni": count_new_users_mongo(today_start_iso),
                
                "yesterday_acc": count_mongo(yesterday_start_iso, today_start_iso, accepted_only=True),
                "yesterday_tot": count_mongo(yesterday_start_iso, today_start_iso, accepted_only=False),
                "yesterday_uni": count_new_users_mongo(yesterday_start_iso, today_start_iso),
                
                "weekly_acc": count_mongo(seven_days_start_iso, accepted_only=True),
                "weekly_tot": count_mongo(seven_days_start_iso, accepted_only=False),
                "weekly_uni": count_new_users_mongo(seven_days_start_iso),
                
                "six_months_acc": count_mongo(six_months_start_iso, accepted_only=True),
                "six_months_tot": count_mongo(six_months_start_iso, accepted_only=False),
                "six_months_uni": count_new_users_mongo(six_months_start_iso),
            }
        except Exception as e:
            logger.error(f"get_stats mongo error: {e}")
            
    try:
        with get_db() as conn:
            base = "WHERE channel_id=?" if channel_id else ""
            params = (channel_id,) if channel_id else ()

            total = conn.execute(
                f"SELECT COUNT(*) FROM join_requests {base}", params
            ).fetchone()[0]
            
            acc_where = f"{base} {'AND' if base else 'WHERE'} status='accepted'"
            accepted = conn.execute(
                f"SELECT COUNT(*) FROM join_requests {acc_where}", params
            ).fetchone()[0]
            
            pend_where = f"{base} {'AND' if base else 'WHERE'} status='pending'"
            pending = conn.execute(
                f"SELECT COUNT(*) FROM join_requests {pend_where}", params
            ).fetchone()[0]

            def count_sqlite(start_str, end_str=None, accepted_only=False):
                q_parts = []
                if base:
                    q_parts.append("channel_id=?")
                if accepted_only:
                    q_parts.append("status='accepted'")
                q_parts.append("requested_at >= ?")
                if end_str:
                    q_parts.append("requested_at < ?")
                    
                where_clause = "WHERE " + " AND ".join(q_parts)
                sql = f"SELECT COUNT(*) FROM join_requests {where_clause}"
                
                query_params = list(params)
                query_params.append(start_str)
                if end_str:
                    query_params.append(end_str)
                    
                return conn.execute(sql, query_params).fetchone()[0]

            def count_new_users_sqlite(start_str, end_str=None):
                q_parts = []
                if channel_id:
                    q_parts.append("j1.channel_id = ?")
                q_parts.append("j1.requested_at >= ?")
                if end_str:
                    q_parts.append("j1.requested_at < ?")
                q_parts.append("NOT EXISTS (SELECT 1 FROM join_requests j2 WHERE j2.user_id = j1.user_id AND j2.requested_at < j1.requested_at)")
                
                where_clause = "WHERE " + " AND ".join(q_parts)
                sql = f"SELECT COUNT(DISTINCT j1.user_id) FROM join_requests j1 {where_clause}"
                
                query_params = []
                if channel_id:
                    query_params.append(channel_id)
                query_params.append(start_str)
                if end_str:
                    query_params.append(end_str)
                    
                return conn.execute(sql, query_params).fetchone()[0]

            return {
                "total": total,
                "accepted": accepted,
                "pending": pending,
                "today_acc": count_sqlite(today_start_str, accepted_only=True),
                "today_tot": count_sqlite(today_start_str, accepted_only=False),
                "today_uni": count_new_users_sqlite(today_start_str),
                
                "yesterday_acc": count_sqlite(yesterday_start_str, today_start_str, accepted_only=True),
                "yesterday_tot": count_sqlite(yesterday_start_str, today_start_str, accepted_only=False),
                "yesterday_uni": count_new_users_sqlite(yesterday_start_str, today_start_str),
                
                "weekly_acc": count_sqlite(seven_days_start_str, accepted_only=True),
                "weekly_tot": count_sqlite(seven_days_start_str, accepted_only=False),
                "weekly_uni": count_new_users_sqlite(seven_days_start_str),
                
                "six_months_acc": count_sqlite(six_months_start_str, accepted_only=True),
                "six_months_tot": count_sqlite(six_months_start_str, accepted_only=False),
                "six_months_uni": count_new_users_sqlite(six_months_start_str),
            }
    except Exception as e:
        logger.error(f"get_stats sqlite error: {e}")
        return {
            "total": 0, "accepted": 0, "pending": 0,
            "today_acc": 0, "today_tot": 0, "today_uni": 0,
            "yesterday_acc": 0, "yesterday_tot": 0, "yesterday_uni": 0,
            "weekly_acc": 0, "weekly_tot": 0, "weekly_uni": 0,
            "six_months_acc": 0, "six_months_tot": 0, "six_months_uni": 0,
        }


BACKUP_KEEP = 7  # সর্বশেষ কয়টি ব্যাকআপ রাখা হবে
MAX_RESTORE_BYTES = 20 * 1024 * 1024
_REQUIRED_TABLES = {"admins", "channels", "join_requests", "pending_queue", "bot_settings"}


def _rotate_backups():
    try:
        files = sorted(Path(BACKUP_DIR).glob("backup_*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[BACKUP_KEEP:]:
            old.unlink(missing_ok=True)
    except Exception as e:
        logger.warning(f"backup rotate error: {e}")


def make_backup() -> str:
    """DB backup তৈরি করো (MongoDB বা SQLite), path return করো।"""
    Path(BACKUP_DIR).mkdir(exist_ok=True)
    try:
        os.chmod(BACKUP_DIR, 0o700)  # ব্যাকআপে ইউজারের তথ্য থাকে
    except Exception:
        pass
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    if os.path.exists(f"{BACKUP_DIR}/backup_{ts}.json") or os.path.exists(f"{BACKUP_DIR}/backup_{ts}.db"):
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    if USING_MONGO:
        try:
            backup_data = {
                "admins": list(admins_col.find({}, {"_id": 0})),
                "channels": list(channels_col.find({}, {"_id": 0})),
                "requests": list(requests_col.find({}, {"_id": 0})),
                "queue": list(queue_col.find({}, {"_id": 0})),
                "settings": list(settings_col.find({}, {"_id": 0})),
                "users": list(users_col.find({}, {"_id": 0})),
            }
            dest = f"{BACKUP_DIR}/backup_{ts}.json"
            with open(dest, "w", encoding="utf-8") as f:
                json.dump(backup_data, f, ensure_ascii=False, indent=2, default=str)
            try:
                os.chmod(dest, 0o600)
            except Exception:
                pass
            logger.info(f"MongoDB Backup created: {dest}")
            _rotate_backups()
            return dest
        except Exception as e:
            logger.error(f"make_backup mongo error: {e}")

    dest = f"{BACKUP_DIR}/backup_{ts}.db"
    # SQLite backup API: WAL-মোডেও সম্পূর্ণ ও সামঞ্জস্যপূর্ণ কপি (shutil.copy2 নয়)
    src = sqlite3.connect(DB_PATH, timeout=30)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    try:
        os.chmod(dest, 0o600)
    except Exception:
        pass
    logger.info(f"SQLite Backup created: {dest}")
    _rotate_backups()
    return dest


def _validate_sqlite_backup(file_path: str) -> bool:
    """রিস্টোরের আগে .db ফাইল যাচাই: অক্ষত, প্রয়োজনীয় টেবিল আছে, ট্রিগার/ভিউ নেই।"""
    if os.path.getsize(file_path) > MAX_RESTORE_BYTES:
        return False
    ro_uri = Path(file_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(ro_uri, uri=True)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return False
        objs = conn.execute("SELECT type, name FROM sqlite_master").fetchall()
        if any(t in ("trigger", "view") for t, _ in objs):
            return False
        tables = {n for t, n in objs if t == "table"}
        return _REQUIRED_TABLES.issubset(tables)
    finally:
        conn.close()


def _validate_mongo_backup(data) -> bool:
    if not isinstance(data, dict) or not set(data).issubset({"admins", "channels", "requests", "queue", "settings"}):
        return False
    for key, docs in data.items():
        if not isinstance(docs, list) or len(docs) > 200000:
            return False
        for d in docs:
            if not isinstance(d, dict):
                return False
            d.pop("_id", None)
            if any(str(k).startswith("$") or "." in str(k) for k in d):
                return False
    for d in data.get("channels", []):
        if not isinstance(d.get("channel_id"), int):
            return False
    for d in data.get("admins", []):
        if not isinstance(d.get("user_id"), int):
            return False
    return True


def restore_from_file(file_path: str) -> bool:
    """সুরক্ষিত রিস্টোর: আগে যাচাই, আগে সেফটি-ব্যাকআপ, ব্যর্থ হলে রোলব্যাক।"""
    try:
        if file_path.endswith(".json") and USING_MONGO:
            with open(file_path, "r", encoding="utf-8") as f:
                if os.path.getsize(file_path) > MAX_RESTORE_BYTES:
                    return False
                data = json.load(f)
            if not _validate_mongo_backup(data):
                logger.error("restore: invalid json backup structure")
                return False

            cols = {
                "admins": admins_col,
                "channels": channels_col,
                "requests": requests_col,
                "queue": queue_col,
                "settings": settings_col,
            }
            snapshot = {k: list(c.find({})) for k, c in cols.items()}   # রোলব্যাকের জন্য
            try:
                for key, col in cols.items():
                    if key not in data:
                        continue
                    col.delete_many({})
                    if data[key]:
                        col.insert_many(data[key])
                # সুপার-অ্যাডমিনরা সবসময় থাকবে (ফাইলে না থাকলেও লকআউট হবে না)
                for uid in ADMIN_IDS:
                    admins_col.update_one({"user_id": uid},
                                          {"$set": {"user_id": uid, "username": "super_admin", "added_by": uid}},
                                          upsert=True)
            except Exception as e:
                logger.error(f"restore failed, rolling back: {e}")
                for key, col in cols.items():
                    col.delete_many({})
                    if snapshot[key]:
                        col.insert_many(snapshot[key])
                return False
            logger.info("MongoDB restore successful!")
            return True

        elif file_path.endswith(".db") and not USING_MONGO:
            if not _validate_sqlite_backup(file_path):
                logger.error("restore: invalid sqlite backup")
                return False
            try:
                make_backup()   # রিস্টোরের আগে সেফটি-ব্যাকআপ
            except Exception as e:
                logger.warning(f"pre-restore backup failed: {e}")
            # SQLite backup API: লাইভ ডেটাবেসে নিরাপদ ও অ্যাটমিক ওভাররাইট (WAL/-shm ঠিক থাকে)
            ro_uri = Path(file_path).resolve().as_uri() + "?mode=ro"
            src = sqlite3.connect(ro_uri, uri=True)
            try:
                dst = sqlite3.connect(DB_PATH, timeout=30)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
            init_db()   # সুপার-অ্যাডমিন নিশ্চিত + মাইগ্রেশন
            logger.info("SQLite restore successful!")
            return True

        return False
    except Exception as e:
        logger.error(f"restore error: {e}")
        return False


# ─── DECORATORS ──────────────────────────────────────────────────────────────
def admin_only(func):
    @wraps(func)
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user or (update.callback_query.from_user if update.callback_query else None)
        if (
            user
            and update.effective_chat
            and update.effective_chat.type == "private"
            and update.message
            and update.message.text
            and update.message.text.lstrip().startswith("/start")
        ):
            set_user_reachable(user.id, True)
        if not user or not is_admin(user.id):
            if update.message:
                await update.message.reply_text("⛔ আপনার এই কমান্ড ব্যবহারের অনুমতি নেই।")
            elif update.callback_query:
                await update.callback_query.answer("⛔ Admin only!", show_alert=True)
            return
        return await func(update, ctx)
    return wrapper


# ─── KEYBOARD BUILDERS ───────────────────────────────────────────────────────
def kb_main_menu() -> InlineKeyboardMarkup:
    held = len(get_pending_queue())
    wc_cnt = _wc_count()
    wc_txt = f"⏳ ওয়েটিং চ্যানেল ({wc_cnt})" if wc_cnt else "⏳ ওয়েটিং চ্যানেল"
    hold_txt = "🛑 হোল্ড মোড: চালু ✅ (বন্ধ করুন)" if hold_enabled() else "🟢 হোল্ড মোড: বন্ধ (চালু করুন)"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(hold_txt, callback_data="hold:toggle")],
        [InlineKeyboardButton(f"✅ সব পেন্ডিং একসেপ্ট করুন ({held})", callback_data="hold:bulk_ask")],
        [InlineKeyboardButton("📡 চ্যানেল ম্যানেজমেন্ট", callback_data="menu:channels"),
         InlineKeyboardButton(wc_txt, callback_data="wc:list:0")],
        [InlineKeyboardButton("📢 ব্রডকাস্ট পোস্ট", callback_data="menu:broadcast")],
        [InlineKeyboardButton("📊 স্ট্যাটিস্টিক্স",       callback_data="menu:stats"),
         InlineKeyboardButton("⏳ পেন্ডিং কিউ",           callback_data="menu:queue")],
        [InlineKeyboardButton("👮 অ্যাডমিন ম্যানেজমেন্ট", callback_data="menu:admins")],
        [InlineKeyboardButton("⚙️ সেটিংস",                callback_data="menu:settings"),
         InlineKeyboardButton("💾 ব্যাকআপ / রিস্টোর",    callback_data="menu:backup")],
        [InlineKeyboardButton("🏥 হেলথ চেক",              callback_data="menu:health")],
    ])


def kb_channels_list(page=0) -> InlineKeyboardMarkup:
    channels = get_channels()
    per_page = 5
    start = page * per_page
    chunk = channels[start: start + per_page]
    rows = []
    for ch in chunk:
        icon = "✅" if ch.get("auto_accept", 1) else "⏸️"
        title = ch.get("title") or str(ch["channel_id"])
        rows.append([InlineKeyboardButton(
            f"{icon} {title[:28]}",
            callback_data=f"ch:manage:{ch['channel_id']}"
        )])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"ch:list:{page-1}"))
    nav.append(InlineKeyboardButton(f"{page+1}/{max(1,(len(channels)-1)//per_page+1)}", callback_data="noop"))
    if start + per_page < len(channels):
        nav.append(InlineKeyboardButton("▶️", callback_data=f"ch:list:{page+1}"))
    if nav:
        rows.append(nav)
    wc_cnt = _wc_count()
    wc_txt = f"⏳ ওয়েটিং চ্যানেল ({wc_cnt})" if wc_cnt else "⏳ ওয়েটিং চ্যানেল"
    rows.append([InlineKeyboardButton(wc_txt, callback_data="wc:list:0")])
    rows.append([InlineKeyboardButton("➕ নতুন চ্যানেল যোগ করুন", callback_data="ch:add_guide")])
    rows.append([InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


def kb_channel_manage(channel_id: int) -> InlineKeyboardMarkup:
    ch = get_channel(channel_id)
    if not ch:
        return kb_main_menu()
    category = ch.get("category") or "Uncategorized"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⚡ অটো-একসেপ্ট সেটিংস", callback_data=f"ch:menu_aa:{channel_id}")],
        [InlineKeyboardButton("💬 তাৎক্ষণিক মেসেজ (Msg 1) সেটিংস", callback_data=f"ch:menu_msg1:{channel_id}")],
        [InlineKeyboardButton("🎉 অনুমোদন মেসেজ (Msg 2) সেটিংস", callback_data=f"ch:menu_msg2:{channel_id}")],
        [InlineKeyboardButton(f"📂 ক্যাটাগরি: {category}", callback_data=f"ch:set_cat:{channel_id}")],
        [InlineKeyboardButton("📊 স্ট্যাটস", callback_data=f"stats:channel:{channel_id}"),
         InlineKeyboardButton("⏳ পেন্ডিং কিউ", callback_data=f"queue:channel:{channel_id}")],
        [InlineKeyboardButton("🔄 ইনভাইট লিংক নতুন করুন", callback_data=f"ch:newlink:{channel_id}")],
        [InlineKeyboardButton("🗑️ চ্যানেল সরিয়ে দিন", callback_data=f"ch:remove:{channel_id}")],
        [InlineKeyboardButton("🔙 চ্যানেল লিস্ট", callback_data="ch:list:0")],
    ])


def kb_channel_aa(channel_id: int) -> InlineKeyboardMarkup:
    ch = get_channel(channel_id)
    if not ch:
        return kb_main_menu()
    aa_txt = "⏸️ অটো-একসেপ্ট বন্ধ করুন" if ch.get("auto_accept", 1) else "▶️ অটো-একসেপ্ট চালু করুন"
    sl_txt = "🔔 সাইলেন্ট মোড বন্ধ করুন" if ch.get("silent_mode", 0) else "🔇 সাইলেন্ট মোড চালু করুন"
    delay_m = ch.get("delay_seconds", 0) // 60
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(aa_txt, callback_data=f"ch:toggle_aa:{channel_id}")],
        [InlineKeyboardButton(f"⏱️ ডিলে: {delay_m} মিনিট → পরিবর্তন", callback_data=f"ch:set_delay:{channel_id}")],
        [InlineKeyboardButton(sl_txt, callback_data=f"ch:toggle_silent:{channel_id}")],
        [InlineKeyboardButton("🔙 ব্যাক", callback_data=f"ch:manage:{channel_id}")]
    ])


def kb_channel_msg1(channel_id: int) -> InlineKeyboardMarkup:
    ch = get_channel(channel_id)
    if not ch:
        return kb_main_menu()
    m1_toggle_txt = "⏸️ তাৎক্ষণিক মেসেজ বন্ধ করুন" if ch.get("request_msg_enabled", 0) else "▶️ তাৎক্ষণিক মেসেজ চালু করুন"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(m1_toggle_txt, callback_data=f"ch:toggle_msg1:{channel_id}")],
        [InlineKeyboardButton("💬 মেসেজ টেক্সট সেট করুন", callback_data=f"ch:set_msg1_text:{channel_id}")],
        [InlineKeyboardButton("🖼️ মেসেজ ফটো সেট করুন", callback_data=f"ch:set_msg1_photo:{channel_id}")],
        [InlineKeyboardButton("➕ কাস্টম বাটন যোগ করুন", callback_data=f"ch:add_msg1_btn:{channel_id}")],
        [InlineKeyboardButton("🗑️ সব কাস্টম বাটন মুছুন", callback_data=f"ch:clear_msg1_btn:{channel_id}")],
        [InlineKeyboardButton("🔙 ব্যাক", callback_data=f"ch:manage:{channel_id}")]
    ])


def kb_channel_msg2(channel_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💬 স্বাগতম মেসেজ সেট করুন", callback_data=f"ch:set_msg2_text:{channel_id}")],
        [InlineKeyboardButton("🖼️ স্বাগতম ফটো সেট করুন", callback_data=f"ch:set_msg2_photo:{channel_id}")],
        [InlineKeyboardButton("🔄 ইনভাইট লিংক নতুন করুন (অটো)", callback_data=f"ch:newlink:{channel_id}")],
        [InlineKeyboardButton("🔗 ইনভাইট লিংক সেট করুন", callback_data=f"ch:set_link:{channel_id}")],
        [InlineKeyboardButton("➕ কাস্টম বাটন যোগ করুন", callback_data=f"ch:add_msg2_btn:{channel_id}")],
        [InlineKeyboardButton("🗑️ সব কাস্টম বাটন মুছুন", callback_data=f"ch:clear_msg2_btn:{channel_id}")],
        [InlineKeyboardButton("🔙 ব্যাক", callback_data=f"ch:manage:{channel_id}")]
    ])


def kb_broadcast_main() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📝 নতুন টেক্সট/মিডিয়া পোস্ট", callback_data="bc:type_post")],
        [InlineKeyboardButton("📊 নতুন পোল/ভোট পোস্ট", callback_data="bc:type_poll")],
        [InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")],
    ])


def kb_broadcast_targets(action_type: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 সব চ্যানেলে পাঠান", callback_data=f"bc:target_all:{action_type}")],
        [InlineKeyboardButton("📂 ক্যাটাগরি অনুযায়ী পাঠান", callback_data=f"bc:target_cat:{action_type}")],
        [InlineKeyboardButton("👤 সব ইউজারদের পাঠান", callback_data=f"bc:target_users:{action_type}")],
        [InlineKeyboardButton("🔙 ব্যাক", callback_data="menu:broadcast")],
    ])


def kb_broadcast_categories(action_type: str) -> InlineKeyboardMarkup:
    channels = get_channels()
    categories = set()
    for ch in channels:
        cat = ch.get("category")
        if cat:
            categories.add(cat)
    if not categories:
        categories.add("Uncategorized")
    
    rows = []
    for cat in sorted(categories):
        rows.append([InlineKeyboardButton(f"📂 {cat}", callback_data=f"bc:choose_cat:{action_type}:{cat}")])
    rows.append([InlineKeyboardButton("🔙 ব্যাক", callback_data="menu:broadcast")])
    return InlineKeyboardMarkup(rows)


def kb_broadcast_confirm(action_type: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ পোস্ট পাঠান", callback_data=f"bc:send:{action_type}")],
        [InlineKeyboardButton("❌ বাতিল", callback_data="menu:broadcast")],
    ])


def kb_stats(channel_id=None) -> InlineKeyboardMarkup:
    rows = []
    if channel_id:
        rows.append([InlineKeyboardButton("🔄 রিফ্রেশ", callback_data=f"stats:channel:{channel_id}")])
        rows.append([InlineKeyboardButton("📤 এক্সপোর্ট CSV", callback_data=f"stats:export:{channel_id}")])
        rows.append([InlineKeyboardButton("🔙 চ্যানেল সেটিংস", callback_data=f"ch:manage:{channel_id}")])
    else:
        rows.append([InlineKeyboardButton("🔄 রিফ্রেশ", callback_data="menu:stats")])
        channels = get_channels()
        for ch in channels[:5]:
            title = ch.get("title") or str(ch["channel_id"])
            rows.append([InlineKeyboardButton(
                f"📡 {title[:30]}",
                callback_data=f"stats:channel:{ch['channel_id']}"
            )])
        rows.append([InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


def kb_admins_list() -> InlineKeyboardMarkup:
    admins = get_admins()
    rows = []
    for a in admins:
        name = a.get("username") or str(a["user_id"])
        lock = "🔒" if a["user_id"] in ADMIN_IDS else "👤"
        rows.append([
            InlineKeyboardButton(f"{lock} {name}", callback_data="noop"),
            InlineKeyboardButton("❌ সরান", callback_data=f"admin:remove:{a['user_id']}"),
        ])
    rows.append([InlineKeyboardButton("➕ নতুন অ্যাডমিন যোগ করুন", callback_data="admin:add_guide")])
    rows.append([InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


def kb_backup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💾 ব্যাকআপ ডাউনলোড করুন", callback_data="backup:download")],
        [InlineKeyboardButton("📥 ব্যাকআপ রিস্টোর করুন",  callback_data="backup:restore_guide")],
        [InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")],
    ])


def kb_confirm(action: str, channel_id: int = None) -> InlineKeyboardMarkup:
    yes_data = f"confirm:{action}:{channel_id or 0}"
    back = f"ch:manage:{channel_id}" if channel_id else "menu:main"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ হ্যাঁ, নিশ্চিত", callback_data=yes_data),
         InlineKeyboardButton("❌ বাতিল", callback_data=back)],
    ])


def kb_back_main() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")]])


# ─── WELCOME MESSAGE FORMATTER ────────────────────────────────────────────────
DEFAULT_WELCOME = (
    "✅ <b>আপনার রিকুয়েস্ট একসেপ্ট করা হয়েছে!</b>\n\n"
    "🎉 আপনাকে স্বাগতম! চ্যানেলটি ঘুরে দেখুন এবং উপভোগ করুন।"
)

DEFAULT_REQUEST_MSG = (
    "⏳ <b>আপনার রিকুয়েস্টটি গ্রহণ করা হয়েছে!</b>\n\n"
    "অনুগ্রহ করে অপেক্ষা করুন, অ্যাডমিন খুব শীঘ্রই আপনার রিকুয়েস্টটি অনুমোদন করবেন।"
)


def _normalize_btn_url(url: str) -> str:
    url = (url or "").strip()
    if url.startswith("t.me/"):
        return f"https://{url}"
    return url


async def send_request_received_message(bot: Bot, channel: dict, user_id: int):
    """নতুন রিকোয়েস্ট আসার পর তাৎক্ষণিক মেসেজ (Message 1) পাঠান।"""
    msg = channel.get("request_msg") or DEFAULT_REQUEST_MSG
    photo = channel.get("request_photo")
    
    buttons = []
    custom_buttons = channel.get("request_buttons") or []
    if isinstance(custom_buttons, str):
        try:
            custom_buttons = json.loads(custom_buttons)
        except Exception:
            custom_buttons = []
            
    for btn in custom_buttons:
        if isinstance(btn, dict) and btn.get("text") and btn.get("url"):
            buttons.append([InlineKeyboardButton(btn["text"], url=_normalize_btn_url(btn["url"]))])
    kb = InlineKeyboardMarkup(buttons) if buttons else None
    
    try:
        if photo:
            await bot.send_photo(
                chat_id=user_id,
                photo=photo,
                caption=msg,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        else:
            await bot.send_message(
                chat_id=user_id,
                text=msg,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        set_user_reachable(user_id, True)
    except Exception as e:
        logger.warning(f"Cannot send request received message to {user_id}: {e}")


async def make_invite_link(bot: Bot, channel_id: int, username: str = "") -> str:
    """এই বটের নিজের তৈরি join-request ইনভাইট লিংক বানায় (চ্যানেল ডিলিট/নতুন বট হলে পুরনো লিংক অচল হয়ে যায়)।"""
    if username:
        return f"https://t.me/{username.lstrip('@')}"
    try:
        lk = await bot.create_chat_invite_link(chat_id=channel_id, name="Approve Bot", creates_join_request=True)
        return lk.invite_link
    except Exception as e:
        logger.warning(f"create_chat_invite_link failed [{channel_id}]: {redact(str(e))}")
    try:
        return (await bot.export_chat_invite_link(channel_id)) or ""
    except Exception as e:
        logger.warning(f"export_chat_invite_link failed [{channel_id}]: {redact(str(e))}")
        return ""


async def relink_channel(bot: Bot, ch: dict):
    """(ok, message) — চ্যানেলের লিংক নতুন করে সেভ করে।"""
    cid = ch["channel_id"]
    try:
        chat = await bot.get_chat(cid)
    except Exception as e:
        return False, f"চ্যানেল পাওয়া যায়নি / বট অ্যাডমিন নয় ({redact(str(e))[:80]})"
    link = await make_invite_link(bot, cid, chat.username or "")
    if not link:
        return False, "লিংক তৈরি হয়নি — বটকে 'Invite users via link' অনুমতি দিন"
    upsert_channel(cid, chat.title or ch.get("title") or str(cid), chat.username or "", link, ch.get("added_by") or 0)
    return True, link


async def send_welcome(bot: Bot, channel: dict, user_id: int):
    """ইউজার অনুমোদন পাওয়ার পর স্বাগতম মেসেজ (Message 2) পাঠান।"""
    if channel.get("silent_mode"):
        return
    msg = channel.get("welcome_msg") or DEFAULT_WELCOME
    photo = channel.get("welcome_photo")

    buttons = []
    # ১. ডিফল্ট চ্যানেল লিংক বাটন
    link = channel.get("invite_link") or channel.get("username")
    if link:
        if not link.startswith("http"):
            link = f"https://t.me/{link.lstrip('@')}"
        buttons.append([InlineKeyboardButton("📡 চ্যানেলে যান", url=link)])
        
    # ২. কাস্টম বাটনসমূহ
    custom_buttons = channel.get("welcome_buttons") or []
    if isinstance(custom_buttons, str):
        try:
            custom_buttons = json.loads(custom_buttons)
        except Exception:
            custom_buttons = []
            
    for btn in custom_buttons:
        if isinstance(btn, dict) and btn.get("text") and btn.get("url"):
            buttons.append([InlineKeyboardButton(btn["text"], url=_normalize_btn_url(btn["url"]))])
        
    kb = InlineKeyboardMarkup(buttons) if buttons else None

    try:
        if photo:
            await bot.send_photo(
                chat_id=user_id,
                photo=photo,
                caption=msg,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        else:
            await bot.send_message(
                chat_id=user_id,
                text=msg,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        set_user_reachable(user_id, True)
    except Exception as e:
        logger.warning(f"Cannot send welcome to {user_id}: {e}")


# ─── AUTO-ACCEPT CORE ─────────────────────────────────────────────────────────
_WELCOMED: set = set()          # (channel_id, user_id): ওয়েলকাম একবারই যাবে
_ACCEPT_FAILS: dict = {}        # (channel_id, user_id): ব্যর্থ চেষ্টার সংখ্যা
MAX_ACCEPT_RETRIES = 5


# ─── HOLD MODE (এক ক্লিকে সব রিকুয়েস্ট ধরে রাখা, পরে বাল্ক একসেপ্ট) ─────────────
HOLD_AFTER = datetime(9999, 12, 31)       # কিউতে "কখনো অটো নয়" চিহ্ন
_HOLD_MARK = "9999-12-31"
_BULK_RUNNING = False


def get_global(key: str, default=None):
    if USING_MONGO:
        try:
            d = settings_col.find_one({"key": key})
            return d["value"] if d else default
        except Exception as e:
            logger.error(f"get_global mongo error: {e}")
    try:
        with get_db() as conn:
            r = conn.execute("SELECT value FROM bot_settings WHERE key=?", (key,)).fetchone()
            return r["value"] if r else default
    except Exception as e:
        logger.error(f"get_global sqlite error: {e}")
        return default


def set_global(key: str, value):
    if USING_MONGO:
        try:
            settings_col.update_one({"key": key}, {"$set": {"key": key, "value": value}}, upsert=True)
            return
        except Exception as e:
            logger.error(f"set_global mongo error: {e}")
    try:
        with get_db() as conn:
            conn.execute("INSERT OR REPLACE INTO bot_settings(key,value) VALUES (?,?)", (key, str(value)))
    except Exception as e:
        logger.error(f"set_global sqlite error: {e}")


def hold_enabled() -> bool:
    return str(get_global("hold_all", "0")) in ("1", "True", "true")


def is_held(item: dict) -> bool:
    return str(item.get("accept_after", "")).startswith(_HOLD_MARK)


async def bulk_accept(bot: Bot, admin_chat: int, channel_id: int = None):
    """কিউর সব পেন্ডিং (বা একটি চ্যানেলের) রিকুয়েস্ট একসেপ্ট করে — রেট-লিমিট মেনে, প্রগ্রেসসহ।"""
    global _BULK_RUNNING
    if _BULK_RUNNING:
        await bot.send_message(admin_chat, "⏳ একটি বাল্ক একসেপ্ট আগে থেকেই চলছে। শেষ হলে আবার চেষ্টা করুন।")
        return
    _BULK_RUNNING = True
    try:
        items = get_pending_queue(channel_id)
        total = len(items)
        if not total:
            await bot.send_message(admin_chat, "✅ কোনো পেন্ডিং রিকুয়েস্ট নেই।", reply_markup=kb_back_main()); return
        msg = await bot.send_message(admin_chat, f"⏳ <b>বাল্ক একসেপ্ট শুরু</b>\n📊 মোট: <b>{total}</b>", parse_mode=ParseMode.HTML)
        done = 0
        last = time.time()
        for item in items:
            if not get_channel(item["channel_id"]):
                dequeue(item["channel_id"], item["user_id"]); continue
            await do_accept(bot, item["channel_id"], item["user_id"], item.get("full_name") or "", item.get("username") or "")
            done += 1
            await asyncio.sleep(0.15)
            if time.time() - last > 3:
                last = time.time()
                try:
                    await msg.edit_text(f"⏳ <b>একসেপ্ট হচ্ছে...</b>\n📊 {done}/{total}", parse_mode=ParseMode.HTML)
                except Exception:
                    pass
        left = len(get_pending_queue(channel_id))
        await bot.send_message(
            admin_chat,
            f"✅ <b>বাল্ক একসেপ্ট সম্পন্ন!</b>\n📊 প্রসেস: <b>{done}/{total}</b>"
            + (f"\n⚠️ এখনো কিউতে আছে: <b>{left}</b> (আবার চেষ্টা করুন)" if left else ""),
            parse_mode=ParseMode.HTML, reply_markup=kb_back_main())
    except Exception as e:
        logger.error(f"bulk_accept error: {e}")
    finally:
        _BULK_RUNNING = False


async def do_accept(bot: Bot, channel_id: int, user_id: int, full_name: str, username: str):
    """একটি join request accept করো।"""
    key = (channel_id, user_id)

    # ১. প্রথমে welcome message পাঠান (রিকোয়েস্ট পেন্ডিং থাকা অবস্থায়, যাতে চ্যাট ইনিশিয়েট করার পারমিশন পাওয়া যায়)
    #    রিট্রাই হলে একই ইউজার বারবার ওয়েলকাম পাবে না।
    ch = get_channel(channel_id)
    if ch and key not in _WELCOMED:
        _WELCOMED.add(key)
        try:
            await send_welcome(bot, ch, user_id)
        except Exception as e:
            logger.warning(f"Failed to send welcome message before approval: {e}")

    def _finish():
        _WELCOMED.discard(key)
        _ACCEPT_FAILS.pop(key, None)

    # ২. তারপর রিকোয়েস্ট অনুমোদন করুন
    try:
        await bot.approve_chat_join_request(chat_id=channel_id, user_id=user_id)
        mark_accepted(channel_id, user_id)
        dequeue(channel_id, user_id)
        _finish()
        logger.info(f"Accepted: user={user_id} ({username}) → channel={channel_id}")
    except BadRequest as e:
        err_msg = str(e).lower()
        if "user_already_participant" in err_msg or "hide_requester_missing" in err_msg or "request has expired" in err_msg:
            mark_accepted(channel_id, user_id)
        else:
            logger.error(f"do_accept BadRequest: {e}")
        dequeue(channel_id, user_id)
        _finish()
    except RetryAfter as e:
        ra = e.retry_after
        ra = ra.total_seconds() if hasattr(ra, "total_seconds") else ra
        logger.warning(f"do_accept flood-wait {ra}s")
        _ACCEPT_FAILS[key] = _ACCEPT_FAILS.get(key, 0) + 1
        if _ACCEPT_FAILS[key] >= MAX_ACCEPT_RETRIES:
            dequeue(channel_id, user_id)
            _finish()
        else:
            enqueue(channel_id, user_id, username, full_name, datetime.utcnow() + timedelta(seconds=max(5.0, float(ra))))
            await asyncio.sleep(min(float(ra), 30))
    except TelegramError as e:
        logger.error(f"do_accept TelegramError: {e}")
        _ACCEPT_FAILS[key] = _ACCEPT_FAILS.get(key, 0) + 1
        if _ACCEPT_FAILS[key] >= MAX_ACCEPT_RETRIES:
            logger.error(f"do_accept giving up after {MAX_ACCEPT_RETRIES} tries: user={user_id} channel={channel_id}")
            dequeue(channel_id, user_id)
            _finish()
        else:
            enqueue(channel_id, user_id, username, full_name, datetime.utcnow() + timedelta(seconds=30))


async def process_due_queue(app: Application):
    """Scheduler দিয়ে due হওয়া pending request গুলো accept করো।"""
    due = get_due_queue()
    if not due:
        return
    logger.info(f"Processing {len(due)} due requests from queue")
    for item in due:
        ch = get_channel(item["channel_id"])
        if not ch:
            # চ্যানেল সরানো হয়েছে → কিউ থেকে বাদ, অ্যাপ্রুভ নয়
            dequeue(item["channel_id"], item["user_id"])
            continue
        if not ch.get("auto_accept", 1):
            # অটো-অ্যাকসেপ্ট পজ করা → কিউতেই থাকবে, রিজিউম করলে প্রসেস হবে
            continue
        await do_accept(
            app.bot, item["channel_id"], item["user_id"],
            item["full_name"], item["username"] or ""
        )


# ─── HANDLERS ─────────────────────────────────────────────────────────────────
async def handle_join_request(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """নতুন join request এলে এই handler কাজ করবে।"""
    req: ChatJoinRequest = update.chat_join_request
    channel_id = req.chat.id
    user_id = req.from_user.id
    username = req.from_user.username or ""
    full_name = req.from_user.full_name

    ch = get_channel(channel_id)
    if not ch:
        # চ্যানেল registered না (বা সরানো হয়েছে) → অ্যাপ্রুভ করা হবে না
        logger.warning(f"Unregistered channel {channel_id}, ignoring join request")
        return

    # জয়েন রিকোয়েস্ট পাঠানোর সাথে সাথেই যদি প্রথম তাৎক্ষণিক মেসেজ (Message 1) এনাবল থাকে, তবে তা পাঠান
    if ch.get("request_msg_enabled"):
        await send_request_received_message(ctx.bot, ch, user_id)

    if hold_enabled() or not ch.get("auto_accept", 1):
        # হোল্ড: রিকুয়েস্ট কিউতে জমা থাকবে, অ্যাডমিন বাল্ক একসেপ্ট না করা পর্যন্ত একসেপ্ট হবে না
        enqueue(channel_id, user_id, username, full_name, HOLD_AFTER)
        log_request(channel_id, user_id, username, full_name, HOLD_AFTER)
        logger.info(f"Held request: user={user_id} channel={channel_id}")
        return

    delay = ch.get("delay_seconds", 0) or 0

    if delay > 0:
        accept_after = datetime.utcnow() + timedelta(seconds=delay)
        enqueue(channel_id, user_id, username, full_name, accept_after)
        log_request(channel_id, user_id, username, full_name, accept_after)
        logger.info(f"Queued user {user_id} for channel {channel_id}, delay={delay}s")
    else:
        log_request(channel_id, user_id, username, full_name)
        await do_accept(ctx.bot, channel_id, user_id, full_name, username)


def _db_size_label() -> str:
    if USING_MONGO:
        return "MongoDB"
    try:
        return f"{Path(DB_PATH).stat().st_size // 1024} KB" if Path(DB_PATH).exists() else "0 KB"
    except Exception:
        return "0 KB"


# ─── COMMAND HANDLERS ─────────────────────────────────────────────────────────
@admin_only
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg:
        return
    if update.effective_user:
        USER_STATES.pop(update.effective_user.id, None)
    await msg.reply_text(
        "🤖 <b>Auto-Accept Bot — কন্ট্রোল প্যানেল</b>\n\n"
        "নিচের মেনু ব্যবহার করে সব কিছু পরিচালনা করুন।",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_main_menu(),
    )


@admin_only
async def cmd_panel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await cmd_start(update, ctx)


@admin_only
async def cmd_relink(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """সব চ্যানেলের ইনভাইট লিংক নতুন করে তৈরি করে (শুধু অ্যাডমিন)।"""
    msg = update.effective_message
    if not msg or not update.effective_user or not is_admin(update.effective_user.id):
        return
    chans = get_channels()
    if not chans:
        await msg.reply_text("কোনো চ্যানেল নেই।"); return
    lines = []
    for ch in chans:
        ok, res = await relink_channel(ctx.bot, ch)
        lines.append(f"{'✅' if ok else '❌'} <b>{esc(ch.get('title') or ch['channel_id'])}</b>\n   {esc(res)}")
        await asyncio.sleep(0.3)
    await msg.reply_text("🔄 <b>ইনভাইট লিংক রিফ্রেশ</b>\n\n" + "\n".join(lines),
                         parse_mode=ParseMode.HTML, disable_web_page_preview=True)


@admin_only
async def cmd_health(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg:
        return
    channels = get_channels()
    queue = get_pending_queue()
    admins = get_admins()
    stats = get_stats()
    text = (
        "🏥 <b>হেলথ রিপোর্ট</b>\n\n"
        f"📡 চ্যানেল: <b>{len(channels)}</b>\n"
        f"👮 অ্যাডমিন: <b>{len(admins)}</b>\n"
        f"⏳ পেন্ডিং কিউ: <b>{len(queue)}</b>\n"
        f"📊 মোট রিকুয়েস্ট: <b>{stats['total']}</b>\n"
        f"✅ একসেপ্টেড: <b>{stats['accepted']}</b>\n"
        f"🗓️ আজ: <b>{stats['today_acc']}</b>\n"
        f"📅 এই সপ্তাহ: <b>{stats['weekly_acc']}</b>\n"
        f"🗃️ DB আকার: <b>{_db_size_label()}</b>"
    )
    await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_back_main())


# ─── CALLBACK QUERY HANDLER ───────────────────────────────────────────────────

# State management for multi-step input (in-memory, per-user)
USER_STATES: dict[int, dict] = {}


def format_stats_text(title: str, s: dict) -> str:
    return (
        f"📊 <b>{esc(title)}</b>\n\n"
        f"📩 মোট রিকুয়েস্ট: <b>{s['total']}</b>\n"
        f"✅ একসেপ্টেড: <b>{s['accepted']}</b>\n"
        f"⏳ পেন্ডিং: <b>{s['pending']}</b>\n"
        f"─────────────────\n"
        f"🗓️ আজ নতুন মেম্বার: <b>{s['today_acc']}</b> (মোট রিকুয়েস্ট: {s['today_tot']}) [ইউনিক ট্রাফিক: {s['today_uni']}]\n"
        f"📅 গতকাল: <b>{s['yesterday_acc']}</b> (মোট রিকুয়েস্ট: {s['yesterday_tot']}) [ইউনিক ট্রাফিক: {s['yesterday_uni']}]\n"
        f"📅 গত ৭ দিন: <b>{s['weekly_acc']}</b> (মোট রিকুয়েস্ট: {s['weekly_tot']}) [ইউনিক ট্রাফিক: {s['weekly_uni']}]\n"
        f"📆 গত ৬ মাস: <b>{s['six_months_acc']}</b> (মোট রিকুয়েস্ট: {s['six_months_tot']}) [ইউনিক ট্রাফিক: {s['six_months_uni']}]"
    )


async def _send_broadcast_detailed(
    bot: Bot, chat_id: int, state: dict, action_type: str, kb, _depth: int = 0
) -> tuple[bool, str]:
    try:
        if action_type == "post":
            if state.get("media_type") == "photo":
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=state["media_id"],
                    caption=state["text"],
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
            else:
                await bot.send_message(
                    chat_id=chat_id,
                    text=state["text"],
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
        elif action_type == "poll":
            await bot.send_poll(
                chat_id=chat_id,
                question=state.get("question"),
                options=state.get("options") or [],
                is_anonymous=True,
            )
        return True, "ok"
    except Forbidden as e:
        logger.warning(f"Broadcast blocked/forbidden by user/channel {chat_id}: {e}")
        return False, "forbidden"
    except RetryAfter as e:
        ra = e.retry_after
        seconds = float(ra.total_seconds() if hasattr(ra, "total_seconds") else ra)
        logger.warning(f"Rate limited. Sleeping for {seconds} seconds...")
        await asyncio.sleep(min(seconds + 1.0, 120.0))
        if _depth >= 3:
            return False, "rate_limit"
        return await _send_broadcast_detailed(bot, chat_id, state, action_type, kb, _depth + 1)
    except BadRequest as e:
        err_l = str(e).lower()
        logger.error(f"Broadcast BadRequest for {chat_id}: {e}")
        if "chat not found" in err_l or "user_id_invalid" in err_l or "bot can't initiate" in err_l:
            return False, "not_found"
        return False, "bad_request"
    except TelegramError as e:
        if "retry after" in str(e).lower():
            seconds = 5
            match = re.search(r"retry after (\d+)", str(e).lower())
            if match:
                seconds = int(match.group(1))
            logger.warning(f"Rate limited. Sleeping for {seconds} seconds...")
            await asyncio.sleep(min(seconds + 1.0, 120.0))
            if _depth >= 3:
                return False, "rate_limit"
            return await _send_broadcast_detailed(bot, chat_id, state, action_type, kb, _depth + 1)
        logger.error(f"Broadcast TelegramError for {chat_id}: {e}")
        return False, "error"
    except Exception as e:
        logger.error(f"Broadcast unexpected error for {chat_id}: {e}")
        return False, "error"


async def send_broadcast_message(bot: Bot, chat_id: int, state: dict, action_type: str, kb, _depth: int = 0) -> bool:
    ok, _ = await _send_broadcast_detailed(bot, chat_id, state, action_type, kb, _depth)
    return ok


async def broadcast_to_users_task(bot: Bot, admin_id: int, users: list[int], state: dict, action_type: str):
    success = 0
    blocked = 0
    other_failed = 0
    total = len(users)
    
    # Build keyboard markup
    btns = state.get("buttons") or []
    kb_list = []
    for btn in btns:
        kb_list.append([InlineKeyboardButton(btn["text"], url=_normalize_btn_url(btn["url"]))])
    kb = InlineKeyboardMarkup(kb_list) if kb_list else None
    
    # Send progress update helper
    status_msg = None
    try:
        status_msg = await bot.send_message(
            chat_id=admin_id,
            text=f"⏳ <b>ইউজার ব্রডকাস্ট প্রোগ্রেস:</b>\n\n"
                 f"📊 পাঠানো হচ্ছে: 0/{total}\n"
                 f"✅ সফল: 0\n"
                 f"🚫 ব্লক/DM অনুমোদন নেই: 0\n"
                 f"❌ অন্যান্য ত্রুটি: 0",
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        logger.warning(f"Could not send initial broadcast progress message: {e}")
    
    last_update_time = time.monotonic()
    
    for idx, user_id in enumerate(users):
        ok, reason = await _send_broadcast_detailed(bot, user_id, state, action_type, kb)
        if ok:
            success += 1
            set_user_reachable(user_id, True)
        elif reason in ("forbidden", "not_found"):
            blocked += 1
            set_user_reachable(user_id, False, reason)
        else:
            other_failed += 1
        
        # Sleep briefly to respect rate limits (<=20 msgs/sec for users)
        await asyncio.sleep(0.05)
        
        now_time = time.monotonic()
        if status_msg and (now_time - last_update_time >= 5.0 or idx == total - 1):
            is_done = (idx == total - 1)
            header = "📢 <b>ইউজার ব্রডকাস্ট সম্পন্ন!</b>" if is_done else "⏳ <b>ইউজার ব্রডকাস্ট প্রোগ্রেস:</b>"
            try:
                await status_msg.edit_text(
                    f"{header}\n\n"
                    f"📊 প্রসেস: {idx + 1}/{total}\n"
                    f"✅ সফল: {success}\n"
                    f"🚫 ব্লক/DM অনুমোদন নেই: {blocked}\n"
                    f"❌ অন্যান্য ত্রুটি: {other_failed}",
                    parse_mode=ParseMode.HTML,
                )
                last_update_time = now_time
            except Exception:
                pass

    note = (
        "\n\nℹ️ <i>ব্লক/DM-বন্ধ ইউজারদের স্বয়ংক্রিয়ভাবে তালিকা থেকে বাদ দেওয়া হয়েছে, যাতে পরবর্তী ব্রডকাস্টে অযথা সময় নষ্ট না হয়।</i>"
        if blocked > 0 else ""
    )
    # Final completion message
    try:
        await bot.send_message(
            chat_id=admin_id,
            text=f"📢 <b>ইউজার ব্রডকাস্ট সম্পন্ন হয়েছে!</b>\n\n"
                 f"📊 মোট ইউজার: {total}\n"
                 f"✅ সফল: {success}\n"
                 f"🚫 ব্লক/DM অনুমোদন নেই: {blocked}\n"
                 f"❌ অন্যান্য ত্রুটি: {other_failed}{note}",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_back_main()
        )
    except Exception as e:
        logger.warning(f"Could not send final broadcast summary: {e}")


async def _safe_edit_preview(q, header_html: str, preview_html: str, reply_markup):
    try:
        await q.edit_message_text(header_html + preview_html, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    except BadRequest as e:
        low = str(e).lower()
        if "message is not modified" in low:
            return
        if "can't parse entities" in low:
            await q.edit_message_text(
                header_html + esc(preview_html) + "\n\n⚠️ <i>(HTML ট্যাগ ত্রুটি আছে — মেসেজটি পুনরায় সেট করুন)</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
            return
        raise


@admin_only
async def handle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not q or not q.from_user:
        return
    answered = False

    async def _ans(text: str = None, show_alert: bool = False):
        nonlocal answered
        if answered:
            return
        answered = True
        try:
            await q.answer(text=text, show_alert=show_alert)
        except BadRequest as e:
            if "query is too old" not in str(e).lower() and "query id is invalid" not in str(e).lower():
                raise

    try:
        await _dispatch_callback(q, q.from_user.id, q.data or "", ctx, _ans)
    except BadRequest as e:
        if "message is not modified" not in str(e).lower():
            raise
    finally:
        if not answered:
            await _ans()


async def _dispatch_callback(q, uid: int, data: str, ctx: ContextTypes.DEFAULT_TYPE, _ans):

    # ── NOOP ──
    if data == "noop":
        return

    # ── WAITING CHANNELS & AUTO-DETECT ──
    if data.startswith("wc:list:"):
        USER_STATES.pop(uid, None)
        try: page = int(data.split(":")[-1])
        except ValueError: page = 0
        txt, kb = _kb_waiting_list(page)
        await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data.startswith("wc:view:"):
        wc_id = data.split(":", 2)[2]
        item = shared_channels.get_by_wc_id(wc_id) if shared_channels else None
        if not item:
            await _ans("⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True)
            txt, kb = _kb_waiting_list(0)
            await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
        txt, kb = _kb_waiting_detail(item)
        await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data.startswith("wc:add:"):
        wc_id = data.split(":", 2)[2]
        item = shared_channels.get_by_wc_id(wc_id) if shared_channels else None
        if not item:
            await _ans("⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True)
            return
        ok, msg_txt, new_cid = await _wc_import_channel(ctx.bot, item, uid)
        await _ans("✅ চ্যানেল যোগ হয়েছে!" if ok else msg_txt[:180], show_alert=not ok)
        if ok:
            try:
                await ctx.bot.send_message(
                    q.message.chat_id,
                    msg_txt,
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("⚙️ চ্যানেল সেটিংস", callback_data=f"ch:manage:{new_cid}"),
                        InlineKeyboardButton("⏳ ওয়েটিং চ্যানেল", callback_data="wc:list:0"),
                    ]]),
                )
            except Exception:
                pass
            txt, kb = _kb_waiting_list(0)
            await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data.startswith("wc:cats:"):
        wc_id = data.split(":", 2)[2]
        item = shared_channels.get_by_wc_id(wc_id) if shared_channels else None
        if not item:
            await _ans("⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True); return
        cats = _all_known_categories()
        USER_STATES[uid] = {"action": "wc_pick_cat_cache", "wc_id": wc_id, "cats": cats}
        rows = []
        for idx, cname in enumerate(cats[:20]):
            rows.append([InlineKeyboardButton(f"📂 {cname}", callback_data=f"wc:pcat:{wc_id}:{idx}")])
        rows.append([InlineKeyboardButton("📁 Uncategorized (ক্যাটাগরি ছাড়া)", callback_data=f"wc:pcat:{wc_id}:none")])
        rows.append([InlineKeyboardButton("✏️ নতুন ক্যাটাগরি লিখে যোগ", callback_data=f"wc:newcat:{wc_id}")])
        rows.append([InlineKeyboardButton("🔙 ব্যাক", callback_data=f"wc:view:{wc_id}")])
        await q.edit_message_text(
            f"📂 <b>{esc(item.get('title') or item.get('channel_id'))}</b> কোন ক্যাটাগরিতে যোগ করবেন?",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    if data.startswith("wc:pcat:"):
        parts = data.split(":")
        if len(parts) < 4:
            return
        wc_id, idx_raw = parts[2], parts[3]
        item = shared_channels.get_by_wc_id(wc_id) if shared_channels else None
        if not item:
            await _ans("⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True); return
        if idx_raw == "none":
            chosen_cat = "Uncategorized"
        else:
            st = USER_STATES.get(uid) or {}
            cats = st.get("cats") if (st.get("action") == "wc_pick_cat_cache" and st.get("wc_id") == wc_id) else _all_known_categories()
            try:
                chosen_cat = cats[int(idx_raw)]
            except Exception:
                chosen_cat = "Uncategorized"
        USER_STATES.pop(uid, None)
        ok, msg_txt, new_cid = await _wc_import_channel(ctx.bot, item, uid, category_override=chosen_cat)
        await _ans("✅ চ্যানেল যোগ হয়েছে!" if ok else msg_txt[:180], show_alert=not ok)
        if ok:
            try:
                await ctx.bot.send_message(
                    q.message.chat_id,
                    msg_txt,
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("⚙️ চ্যানেল সেটিংস", callback_data=f"ch:manage:{new_cid}"),
                        InlineKeyboardButton("⏳ ওয়েটিং চ্যানেল", callback_data="wc:list:0"),
                    ]]),
                )
            except Exception:
                pass
            txt, kb = _kb_waiting_list(0)
            await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data.startswith("wc:newcat:"):
        wc_id = data.split(":", 2)[2]
        item = shared_channels.get_by_wc_id(wc_id) if shared_channels else None
        if not item:
            await _ans("⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True); return
        USER_STATES[uid] = {"action": "wc_new_cat", "wc_id": wc_id}
        await q.edit_message_text(
            f"✏️ <b>{esc(item.get('title') or item.get('channel_id'))}</b>-এর জন্য নতুন ক্যাটাগরির নাম লিখে পাঠান:\n"
            f"(সর্বোচ্চ ৪০ বাইট / ~১৩ বাংলা অক্ষর)",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"wc:view:{wc_id}")]]),
        )
        return

    if data.startswith("wc:dis:"):
        wc_id = data.split(":", 2)[2]
        if shared_channels:
            shared_channels.dismiss_for(wc_id, "approve_bot")
        await _ans("❌ ওয়েটিং লিস্ট থেকে বাদ দেওয়া হয়েছে")
        txt, kb = _kb_waiting_list(0)
        await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data == "wc:rst":
        n = shared_channels.restore_dismissed_for("approve_bot") if shared_channels else 0
        await _ans(f"🔄 {n}টি চ্যানেল ফিরিয়ে আনা হয়েছে!", show_alert=True)
        txt, kb = _kb_waiting_list(0)
        await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data == "wc:all":
        items = _wc_list()
        if not items:
            await _ans("কোনো ওয়েটিং চ্যানেল নেই!", show_alert=True); return
        await _ans(f"⏳ {len(items)}টি চ্যানেল যাচাই করে যোগ করা হচ্ছে...")
        added, skipped = [], []
        for it in items:
            ok, msg_txt, _ = await _wc_import_channel(ctx.bot, it, uid)
            if ok:
                added.append(it.get("title") or it.get("channel_id"))
            else:
                skipped.append(f"{it.get('title') or it.get('channel_id')}: {msg_txt}")
            await asyncio.sleep(0.15)
        lines = [
            "⚡ <b>বাল্ক ওয়েটিং চ্যানেল যোগ সম্পন্ন!</b>",
            f"✅ যোগ হয়েছে: <b>{len(added)}</b>টি",
        ]
        if skipped:
            lines.append(f"⚠️ বাদ পড়েছে (বট Admin নয়/ত্রুটি): <b>{len(skipped)}</b>টি\n" + "\n".join(f"• {esc(s)}" for s in skipped[:10]))
        try:
            await ctx.bot.send_message(q.message.chat_id, "\n".join(lines), parse_mode=ParseMode.HTML)
        except Exception:
            pass
        txt, kb = _kb_waiting_list(0)
        await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data.startswith("dc:save:"):
        cid = int(data.split(":")[-1])
        ok, msg_txt, new_cid = await _wc_import_channel(ctx.bot, {"channel_id": str(cid)}, uid)
        await _ans("✅ সেভ হয়েছে!" if ok else msg_txt[:180], show_alert=not ok)
        if ok:
            await q.edit_message_text(
                msg_txt,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ চ্যানেল সেটিংস", callback_data=f"ch:manage:{new_cid}")]]),
            )
        return

    # ── HOLD MODE / BULK ACCEPT ──
    if data == "hold:toggle":
        new = not hold_enabled()
        set_global("hold_all", "1" if new else "0")
        n = len(get_pending_queue())
        note = ("🛑 <b>হোল্ড মোড চালু!</b>\nএখন থেকে সব চ্যানেলের নতুন রিকুয়েস্ট জমা থাকবে — নিজে থেকে একসেপ্ট হবে না।\n"
                "যখন চাইবেন <b>✅ সব পেন্ডিং একসেপ্ট করুন</b> চাপুন।") if new else (
                f"🟢 <b>হোল্ড মোড বন্ধ।</b>\nনতুন রিকুয়েস্ট আবার আগের নিয়মে (অটো/ডিলে) একসেপ্ট হবে।\n"
                f"⏳ জমে থাকা <b>{n}</b>টি রিকুয়েস্ট কিউতেই আছে — বাল্ক একসেপ্ট বাটনে একসেপ্ট করুন।")
        await q.edit_message_text(note, parse_mode=ParseMode.HTML, reply_markup=kb_main_menu())
        return

    if data == "hold:bulk_ask":
        n = len(get_pending_queue())
        if not n:
            await _ans("কোনো পেন্ডিং রিকুয়েস্ট নেই", show_alert=True); return
        await q.edit_message_text(
            f"⚠️ <b>সব চ্যানেলের {n}টি পেন্ডিং রিকুয়েস্ট একসেপ্ট করবেন?</b>\n(ওয়েলকাম মেসেজও যাবে, কিছুটা সময় লাগতে পারে)",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ হ্যাঁ, সবাইকে একসেপ্ট", callback_data="hold:bulk_go")],
                [InlineKeyboardButton("❌ না", callback_data="menu:main")]]))
        return

    if data == "hold:bulk_go":
        await q.edit_message_text("⏳ বাল্ক একসেপ্ট শুরু হচ্ছে...", reply_markup=None)
        ctx.application.create_task(bulk_accept(ctx.bot, q.message.chat_id))
        return

    if data.startswith("hold:bulk_ch:"):
        cid = int(data.split(":")[-1])
        await q.edit_message_text("⏳ এই চ্যানেলের বাল্ক একসেপ্ট শুরু হচ্ছে...", reply_markup=None)
        ctx.application.create_task(bulk_accept(ctx.bot, q.message.chat_id, cid))
        return

    # ── MAIN MENU ──
    if data == "menu:main":
        USER_STATES.pop(uid, None)
        await q.edit_message_text(
            "🤖 <b>Auto-Accept Bot — কন্ট্রোল প্যানেল</b>\n\nমেনু থেকে অপশন বেছে নিন:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_main_menu(),
        )
        return

    # ── BROADCAST ──
    if data == "menu:broadcast":
        USER_STATES.pop(uid, None)
        await q.edit_message_text(
            "📢 <b>ব্রডকাস্ট সেন্টার</b>\n\n"
            "এখানে আপনি সমস্ত চ্যানেলে অথবা ক্যাটাগরি অনুযায়ী পোস্ট ও পোল ব্রডকাস্ট করতে পারবেন।\n"
            "একটি পোস্টের ধরন সিলেক্ট করুন:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_broadcast_main(),
        )
        return

    if data.startswith("bc:type_"):
        action_type = data.split("_")[-1]  # "post" or "poll"
        await q.edit_message_text(
            "🎯 <b>টার্গেট চ্যানেল সিলেক্ট করুন</b>\n\n"
            "আপনি কোথায় ব্রডকাস্ট করতে চান?",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_broadcast_targets(action_type)
        )
        return

    if data.startswith("bc:target_"):
        parts = data.split(":")
        target_mode = parts[1].split("_")[-1]  # "all", "cat", or "users"
        action_type = parts[2]  # "post" or "poll"
        
        if target_mode == "all" or target_mode == "users":
            USER_STATES[uid] = {"action": f"{action_type}_wait_content" if action_type == "post" else "poll_wait_question", "target_type": target_mode}
            prompt = (
                "📝 <b>পোস্টের কনটেন্ট পাঠান</b>\n\nআপনি একটি টেক্সট মেসেজ বা ছবি (ক্যাপশন সহ) পাঠাতে পারেন।"
                if action_type == "post" else
                "📊 <b>পোলের প্রশ্নটি পাঠান</b>\n\nযেমন: <code>আজকের খেলা কেমন লাগলো?</code>"
            )
            await q.edit_message_text(
                prompt,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="menu:broadcast")]])
            )
        else:
            await q.edit_message_text(
                "📂 <b>একটি ক্যাটাগরি নির্বাচন করুন</b>\n\nকোন ক্যাটাগরির চ্যানেলে ব্রডকাস্ট করতে চান:",
                parse_mode=ParseMode.HTML,
                reply_markup=kb_broadcast_categories(action_type)
            )
        return

    if data.startswith("bc:choose_cat:"):
        parts = data.split(":", 3)
        if len(parts) < 4:
            return
        action_type = parts[2]
        cat_name = parts[3]
        USER_STATES[uid] = {
            "action": f"{action_type}_wait_content" if action_type == "post" else "poll_wait_question",
            "target_type": "cat",
            "target_cat": cat_name
        }
        prompt = (
            f"📝 <b>পোস্টের কনটেন্ট পাঠান (ক্যাটাগরি: {esc(cat_name)})</b>\n\nআপনি একটি টেক্সট মেসেজ বা ছবি (ক্যাপশন সহ) পাঠাতে পারেন।"
            if action_type == "post" else
            f"📊 <b>পোলের প্রশ্নটি পাঠান (ক্যাটাগরি: {esc(cat_name)})</b>\n\nযেমন: <code>আজকের খেলা কেমন লাগলো?</code>"
        )
        await q.edit_message_text(
            prompt,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="menu:broadcast")]])
        )
        return

    if data.startswith("bc:send:"):
        action_type = data.split(":")[-1]
        state = USER_STATES.get(uid)
        if not state:
            await q.edit_message_text("❌ কোনো ব্রডকাস্ট প্রসেস চলমান নেই।", reply_markup=kb_back_main())
            return
            
        target_type = state.get("target_type")
        target_cat = state.get("target_cat")
        
        if target_type == "users":
            users = get_all_users()
            if not users:
                await q.edit_message_text("❌ কোনো ইউজার খুঁজে পাওয়া যায়নি।", reply_markup=kb_back_main())
                USER_STATES.pop(uid, None)
                return
            await q.edit_message_text(f"⏳ ইউজার ব্রডকাস্ট শুরু হচ্ছে... (মোট টার্গেট: {len(users)})", reply_markup=None)
            _bc_task = ctx.application.create_task(broadcast_to_users_task(ctx.bot, uid, users, state, action_type))
            _bc_task.add_done_callback(
                lambda t: logger.error(f"broadcast_to_users_task failed: {t.exception()}") if not t.cancelled() and t.exception() else None
            )
            USER_STATES.pop(uid, None)
            return
            
        # Get target channels
        all_ch = get_channels()
        targets = []
        if target_type == "all":
            targets = all_ch
        elif target_type == "cat":
            targets = [c for c in all_ch if c.get("category") == target_cat]
            
        if not targets:
            await q.edit_message_text("❌ কোনো টার্গেট চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            USER_STATES.pop(uid, None)
            return
            
        await q.edit_message_text(f"⏳ ব্রডকাস্ট পাঠানো হচ্ছে... (টার্গেট: {len(targets)} টি চ্যানেল)", reply_markup=None)
        
        success = 0
        failed = 0
        
        if action_type == "post":
            # Build keyboard markup
            btns = state.get("buttons") or []
            kb_list = []
            for btn in btns:
                kb_list.append([InlineKeyboardButton(btn["text"], url=_normalize_btn_url(btn["url"]))])
            kb = InlineKeyboardMarkup(kb_list) if kb_list else None
            
            for ch in targets:
                if await send_broadcast_message(ctx.bot, ch["channel_id"], state, "post", kb):
                    success += 1
                else:
                    failed += 1
                    
        elif action_type == "poll":
            for ch in targets:
                if await send_broadcast_message(ctx.bot, ch["channel_id"], state, "poll", None):
                    success += 1
                else:
                    failed += 1
                    
        USER_STATES.pop(uid, None)
        await ctx.bot.send_message(
            chat_id=uid,
            text=f"📢 <b>ব্রডকাস্ট সম্পন্ন হয়েছে!</b>\n\n✅ সফল: {success} টি চ্যানেল\n❌ ব্যর্থ: {failed} টি চ্যানেল",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_back_main()
        )
        return

    if data.startswith("ch:set_cat:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        curr_cat = ch.get("category") or "Uncategorized"
        USER_STATES[uid] = {"action": "set_category", "channel_id": cid}
        await q.edit_message_text(
            f"📂 <b>চ্যানেলের ক্যাটাগরি সেট করুন</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"📂 বর্তমান ক্যাটাগরি: <code>{esc(curr_cat)}</code>\n\n"
            f"এই চ্যানেলের জন্য একটি নতুন ক্যাটাগরির নাম লিখে পাঠান। (যেমন: Movies, Sports, News)\n"
            f"ডিফল্ট করতে: <code>Uncategorized</code> লিখে পাঠান।",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:manage:{cid}")]])
        )
        return

    # ── CHANNELS ──
    if data.startswith("ch:list:"):
        USER_STATES.pop(uid, None)
        page = int(data.split(":")[-1])
        await q.edit_message_text(
            "📡 <b>চ্যানেল ম্যানেজমেন্ট</b>\n\nআপনার চ্যানেলগুলো:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_channels_list(page),
        )
        return

    if data == "menu:channels":
        USER_STATES.pop(uid, None)
        await q.edit_message_text(
            "📡 <b>চ্যানেল ম্যানেজমেন্ট</b>\n\nআপনার চ্যানেলগুলো:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_channels_list(0),
        )
        return

    if data.startswith("ch:manage:"):
        USER_STATES.pop(uid, None)
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        text = (
            f"📡 <b>{esc(ch['title'])}</b>\n\n"
            f"🆔 ID: <code>{cid}</code>\n"
            f"⚡ এখানে আপনার চ্যানেলের সমস্ত অটো-একসেপ্ট এবং স্বাগতম বার্তা বাটন সেটিংস নিয়ন্ত্রণ করুন।"
        )
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_channel_manage(cid))
        return

    if data.startswith("ch:menu_aa:"):
        USER_STATES.pop(uid, None)
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        status = "✅ চালু" if ch.get("auto_accept", 1) else "⏸️ বন্ধ"
        delay_m = ch.get("delay_seconds", 0) // 60
        silent_status = "🔇 হ্যাঁ" if ch.get("silent_mode", 0) else "🔔 না"
        text = (
            f"⚡ <b>অটো-একসেপ্ট সেটিংস</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"⚡ অটো-একসেপ্ট: {status}\n"
            f"⏱️ ডিলে: {delay_m} মিনিট\n"
            f"🔇 সাইলেন্ট মোড: {silent_status}\n"
        )
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_channel_aa(cid))
        return

    if data.startswith("ch:menu_msg1:"):
        USER_STATES.pop(uid, None)
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        status = "🟢 সচল" if ch.get("request_msg_enabled", 0) else "🔴 অচল"
        msg_text = ch.get("request_msg") or DEFAULT_REQUEST_MSG
        photo_status = "🖼️ ফটো সেট করা আছে" if ch.get("request_photo") else "❌ ফটো সেট করা নেই"
        
        btns = ch.get("request_buttons") or []
        if isinstance(btns, str):
            try:
                btns = json.loads(btns)
            except Exception:
                btns = []
        btn_count = len(btns)
        
        header = (
            f"💬 <b>তাৎক্ষণিক মেসেজ (Message 1) সেটিংস</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"📊 অবস্থা: {status}\n"
            f"📷 মিডিয়া: {photo_status}\n"
            f"🔗 কাস্টম বাটন সংখ্যা: {btn_count} টি\n\n"
            f"💬 <b>মেসেজ প্রিভিউ:</b>\n"
        )
        await _safe_edit_preview(q, header, msg_text, kb_channel_msg1(cid))
        return

    if data.startswith("ch:menu_msg2:"):
        USER_STATES.pop(uid, None)
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        msg_text = ch.get("welcome_msg") or DEFAULT_WELCOME
        photo_status = "🖼️ ফটো সেট করা আছে" if ch.get("welcome_photo") else "❌ ফটো সেট করা নেই"
        link = ch.get("invite_link") or "সেট করা নেই"
        
        btns = ch.get("welcome_buttons") or []
        if isinstance(btns, str):
            try:
                btns = json.loads(btns)
            except Exception:
                btns = []
        btn_count = len(btns)
        
        header = (
            f"🎉 <b>অনুমোদন মেসেজ (Message 2) সেটিংস</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"🔗 ইনভাইট লিংক: {esc(link)}\n"
            f"📷 মিডিয়া: {photo_status}\n"
            f"🔗 কাস্টম বাটন সংখ্যা: {btn_count} টি\n\n"
            f"💬 <b>মেসেজ প্রিভিউ:</b>\n"
        )
        await _safe_edit_preview(q, header, msg_text, kb_channel_msg2(cid))
        return

    if data == "ch:add_guide":
        USER_STATES[uid] = {"action": "add_channel"}
        await q.edit_message_text(
            "➕ <b>নতুন চ্যানেল যোগ করুন</b>\n\n"
            "Bot-কে আপনার চ্যানেল/গ্রুপের <b>admin</b> করুন, তারপর এই চ্যানেলের ID পাঠান।\n\n"
            "উদাহরণ: <code>-1001234567890</code>\n\n"
            "📌 <i>চ্যানেল ID পেতে @userinfobot ব্যবহার করুন।</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="menu:channels")]]),
        )
        return

    if data.startswith("ch:toggle_aa:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        new_val = 0 if ch.get("auto_accept", 1) else 1
        update_channel_setting(cid, "auto_accept", new_val)
        status = "✅ চালু করা হয়েছে" if new_val else "⏸️ বন্ধ করা হয়েছে"
        await _ans(f"অটো-একসেপ্ট {status}", show_alert=True)
        
        # Render sub-menu directly
        ch = get_channel(cid) or ch
        status = "✅ চালু" if ch.get("auto_accept", 1) else "⏸️ বন্ধ"
        delay_m = ch.get("delay_seconds", 0) // 60
        silent_status = "🔇 হ্যাঁ" if ch.get("silent_mode", 0) else "🔔 না"
        text = (
            f"⚡ <b>অটো-একসেপ্ট সেটিংস</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"⚡ অটো-একসেপ্ট: {status}\n"
            f"⏱️ ডিলে: {delay_m} মিনিট\n"
            f"🔇 সাইলেন্ট মোড: {silent_status}\n"
        )
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_channel_aa(cid))
        return

    if data.startswith("ch:toggle_silent:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        new_val = 0 if ch.get("silent_mode", 0) else 1
        update_channel_setting(cid, "silent_mode", new_val)
        status = "🔇 চালু" if new_val else "🔔 বন্ধ"
        await _ans(f"সাইলেন্ট মোড {status}", show_alert=True)
            
        # Render sub-menu directly
        ch = get_channel(cid) or ch
        status = "✅ চালু" if ch.get("auto_accept", 1) else "⏸️ বন্ধ"
        delay_m = ch.get("delay_seconds", 0) // 60
        silent_status = "🔇 হ্যাঁ" if ch.get("silent_mode", 0) else "🔔 না"
        text = (
            f"⚡ <b>অটো-একসেপ্ট সেটিংস</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"⚡ অটো-একসেপ্ট: {status}\n"
            f"⏱️ ডিলে: {delay_m} মিনিট\n"
            f"🔇 সাইলেন্ট মোড: {silent_status}\n"
        )
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_channel_aa(cid))
        return

    if data.startswith("ch:toggle_msg1:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        new_val = 0 if ch.get("request_msg_enabled", 0) else 1
        update_channel_setting(cid, "request_msg_enabled", new_val)
        status = "🟢 চালু করা হয়েছে" if new_val else "🔴 বন্ধ করা হয়েছে"
        await _ans(f"তাৎক্ষণিক মেসেজ ১ {status}", show_alert=True)
            
        # Render sub-menu directly
        ch = get_channel(cid) or ch
        status = "🟢 সচল" if ch.get("request_msg_enabled", 0) else "🔴 অচল"
        msg_text = ch.get("request_msg") or DEFAULT_REQUEST_MSG
        photo_status = "🖼️ ফটো সেট করা আছে" if ch.get("request_photo") else "❌ ফটো সেট করা নেই"
        
        btns = ch.get("request_buttons") or []
        if isinstance(btns, str):
            try:
                btns = json.loads(btns)
            except Exception:
                btns = []
        btn_count = len(btns)
        
        header = (
            f"💬 <b>তাৎক্ষণিক মেসেজ (Message 1) সেটিংস</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"📊 অবস্থা: {status}\n"
            f"📷 মিডিয়া: {photo_status}\n"
            f"🔗 কাস্টম বাটন সংখ্যা: {btn_count} টি\n\n"
            f"💬 <b>মেসেজ প্রিভিউ:</b>\n"
        )
        await _safe_edit_preview(q, header, msg_text, kb_channel_msg1(cid))
        return

    if data.startswith("ch:set_delay:"):
        cid = int(data.split(":")[-1])
        USER_STATES[uid] = {"action": "set_delay", "channel_id": cid}
        await q.edit_message_text(
            "⏱️ <b>ডিলে সেট করুন</b>\n\n"
            "মিনিটে সংখ্যা পাঠান (0 = তাৎক্ষণিক একসেপ্ট)\n"
            "উদাহরণ: <code>5</code> (৫ মিনিট পরে একসেপ্ট হবে)",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_aa:{cid}")]])
        )
        return

    if data.startswith("ch:set_msg1_text:"):
        cid = int(data.split(":")[-1])
        USER_STATES[uid] = {"action": "set_msg1_text", "channel_id": cid}
        await q.edit_message_text(
            "💬 <b>তাৎক্ষণিক মেসেজ ১ সেট করুন</b>\n\n"
            "HTML formatting সাপোর্টেড (<b>bold</b>, <i>italic</i>, <code>code</code>)\n\n"
            "ডিফল্টে ফিরতে: <code>reset</code> পাঠান",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg1:{cid}")]])
        )
        return

    if data.startswith("ch:set_msg1_photo:"):
        cid = int(data.split(":")[-1])
        USER_STATES[uid] = {"action": "set_msg1_photo", "channel_id": cid}
        await q.edit_message_text(
            "🖼️ <b>তাৎক্ষণিক মেসেজ ১ এর ফটো সেট করুন</b>\n\n"
            "একটি ছবি পাঠান। এই ছবিটি তাৎক্ষণিক মেসেজের সাথে দেখাবে।\n\n"
            "ফটো সরাতে: <code>remove</code> পাঠান",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg1:{cid}")]])
        )
        return

    if data.startswith("ch:add_msg1_btn:"):
        cid = int(data.split(":")[-1])
        USER_STATES[uid] = {"action": "add_msg1_btn_text", "channel_id": cid}
        await q.edit_message_text(
            "💬 <b>তাৎক্ষণিক মেসেজ ১ এ কাস্টম বাটন যোগ করুন</b>\n\n"
            "বাটনটিতে যে লেখা দেখাতে চান তা লিখে পাঠান।\n\n"
            "উদাহরণ: <code>📡 জয়েন করুন</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg1:{cid}")]])
        )
        return

    if data.startswith("ch:clear_msg1_btn:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        update_channel_setting(cid, "request_buttons", [])
        await _ans("🗑️ তাৎক্ষণিক মেসেজ ১ এর সব কাস্টম বাটন মুছে ফেলা হয়েছে", show_alert=True)
        
        # Render sub-menu directly
        ch = get_channel(cid) or ch
        status = "🟢 সচল" if ch.get("request_msg_enabled", 0) else "🔴 অচল"
        msg_text = ch.get("request_msg") or DEFAULT_REQUEST_MSG
        photo_status = "🖼️ ফটো সেট করা আছে" if ch.get("request_photo") else "❌ ফটো সেট করা নেই"
        
        btns = ch.get("request_buttons") or []
        if isinstance(btns, str):
            try:
                btns = json.loads(btns)
            except Exception:
                btns = []
        btn_count = len(btns)
        
        header = (
            f"💬 <b>তাৎক্ষণিক মেসেজ (Message 1) সেটিংস</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"📊 অবস্থা: {status}\n"
            f"📷 মিডিয়া: {photo_status}\n"
            f"🔗 কাস্টম বাটন সংখ্যা: {btn_count} টি\n\n"
            f"💬 <b>মেসেজ প্রিভিউ:</b>\n"
        )
        await _safe_edit_preview(q, header, msg_text, kb_channel_msg1(cid))
        return

    if data.startswith("ch:set_msg2_text:"):
        cid = int(data.split(":")[-1])
        USER_STATES[uid] = {"action": "set_msg2_text", "channel_id": cid}
        await q.edit_message_text(
            "💬 <b>স্বাগতম মেসেজ ২ সেট করুন</b>\n\n"
            "HTML formatting সাপোর্টেড (<b>bold</b>, <i>italic</i>, <code>code</code>)\n\n"
            "ডিফল্টে ফিরতে: <code>reset</code> পাঠান",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg2:{cid}")]])
        )
        return

    if data.startswith("ch:set_msg2_photo:"):
        cid = int(data.split(":")[-1])
        USER_STATES[uid] = {"action": "set_msg2_photo", "channel_id": cid}
        await q.edit_message_text(
            "🖼️ <b>স্বাগতম মেসেজ ২ এর ফটো সেট করুন</b>\n\n"
            "একটি ছবি পাঠান। এই ছবিটি স্বাগতম মেসেজের সাথে দেখাবে।\n\n"
            "ফটো সরাতে: <code>remove</code> পাঠান",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg2:{cid}")]])
        )
        return

    if data.startswith("ch:add_msg2_btn:"):
        cid = int(data.split(":")[-1])
        USER_STATES[uid] = {"action": "add_msg2_btn_text", "channel_id": cid}
        await q.edit_message_text(
            "💬 <b>স্বাগতম মেসেজ ২ এ কাস্টম বাটন যোগ করুন</b>\n\n"
            "বাটনটিতে যে লেখা দেখাতে চান তা লিখে পাঠান।\n\n"
            "উদাহরণ: <code>📡 সাপোর্ট গ্রুপ</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg2:{cid}")]])
        )
        return

    if data.startswith("ch:clear_msg2_btn:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await q.edit_message_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        update_channel_setting(cid, "welcome_buttons", [])
        await _ans("🗑️ স্বাগতম মেসেজ ২ এর সব কাস্টম বাটন মুছে ফেলা হয়েছে", show_alert=True)
        
        # Render sub-menu directly
        ch = get_channel(cid) or ch
        msg_text = ch.get("welcome_msg") or DEFAULT_WELCOME
        photo_status = "🖼️ ফটো সেট করা আছে" if ch.get("welcome_photo") else "❌ ফটো সেট করা নেই"
        link = ch.get("invite_link") or "সেট করা নেই"
        
        btns = ch.get("welcome_buttons") or []
        if isinstance(btns, str):
            try:
                btns = json.loads(btns)
            except Exception:
                btns = []
        btn_count = len(btns)
        
        header = (
            f"🎉 <b>অনুমোদন মেসেজ (Message 2) সেটিংস</b>\n\n"
            f"📡 চ্যানেল: <b>{esc(ch['title'])}</b>\n"
            f"🔗 ইনভাইট লিংক: {esc(link)}\n"
            f"📷 মিডিয়া: {photo_status}\n"
            f"🔗 কাস্টম বাটন সংখ্যা: {btn_count} টি\n\n"
            f"💬 <b>মেসেজ প্রিভিউ:</b>\n"
        )
        await _safe_edit_preview(q, header, msg_text, kb_channel_msg2(cid))
        return

    if data.startswith("ch:newlink:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        if not ch:
            await _ans("চ্যানেল পাওয়া যায়নি", show_alert=True); return
        ok, res = await relink_channel(ctx.bot, ch)
        await _ans("✅ নতুন লিংক তৈরি হয়েছে" if ok else "❌ ব্যর্থ", show_alert=not ok)
        if ok:
            await q.edit_message_text(f"✅ <b>নতুন ইনভাইট লিংক:</b>\n{esc(res)}\n\n📌 ইউজারদের এই লিংক দিন।",
                                      parse_mode=ParseMode.HTML, reply_markup=kb_channel_manage(cid))
        else:
            await q.edit_message_text(f"❌ {esc(res)}", parse_mode=ParseMode.HTML, reply_markup=kb_channel_manage(cid))
        return

    if data.startswith("ch:set_link:"):
        cid = int(data.split(":")[-1])
        USER_STATES[uid] = {"action": "set_link", "channel_id": cid}
        await q.edit_message_text(
            "🔗 <b>ইনভাইট লিংক সেট করুন</b>\n\n"
            "লিংক পাঠান (যেমন: <code>https://t.me/+xxxxx</code> বা <code>@username</code>)",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg2:{cid}")]])
        )
        return

    if data.startswith("ch:remove:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        title = ch["title"] if ch else str(cid)
        await q.edit_message_text(
            f"⚠️ আপনি কি নিশ্চিতভাবে <b>{esc(title)}</b> চ্যানেলটি সরাতে চান?\n\n"
            "এই চ্যানেলের সব পেন্ডিং কিউও মুছে যাবে।",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_confirm("remove_channel", cid),
        )
        return

    if data.startswith("confirm:remove_channel:"):
        cid = int(data.split(":")[-1])
        remove_channel(cid)
        await q.edit_message_text(
            "✅ চ্যানেল সফলভাবে সরানো হয়েছে।",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 চ্যানেল লিস্ট", callback_data="ch:list:0")]]),
        )
        return

    # ── STATS ──
    if data == "menu:stats":
        s = get_stats()
        text = format_stats_text("সামগ্রিক স্ট্যাটিস্টিক্স", s) + "\n\nনিচে নির্দিষ্ট চ্যানেলের স্ট্যাটস দেখুন:"
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_stats())
        return

    if data.startswith("stats:channel:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        s = get_stats(cid)
        title = ((ch.get("title") if ch else None) or str(cid)) + " — স্ট্যাটস"
        text = format_stats_text(title, s)
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_stats(cid))
        return

    if data.startswith("stats:export:"):
        cid = int(data.split(":")[-1])
        rows = None
        if USING_MONGO:
            try:
                rows = list(requests_col.find({"channel_id": cid}, {"_id": 0}).sort("requested_at", -1))
            except Exception as e:
                logger.error(f"stats:export mongo error: {e}")
        if rows is None:
            with get_db() as conn:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM join_requests WHERE channel_id=? ORDER BY requested_at DESC",
                    (cid,),
                ).fetchall()]
        def _cell(v):
            # Excel/Sheets ফর্মুলা ইনজেকশন ঠেকাতে = + - @ দিয়ে শুরু হলে ' বসানো
            v = "" if v is None else str(v)
            return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v
        sio = io.StringIO()
        w = csv.writer(sio)
        w.writerow(["user_id", "username", "full_name", "requested_at", "accepted_at", "status"])
        for r in rows:
            w.writerow([_cell(r.get("user_id")), _cell(r.get("username")), _cell(r.get("full_name")),
                        _cell(r.get("requested_at")), _cell(r.get("accepted_at")), _cell(r.get("status"))])
        csv_data = sio.getvalue().encode("utf-8-sig")
        bio = io.BytesIO(csv_data)
        bio.name = f"stats_{cid}.csv"
        await ctx.bot.send_document(chat_id=uid, document=bio, caption=f"📤 চ্যানেল {cid} এর স্ট্যাটস এক্সপোর্ট")
        await _ans("✅ CSV পাঠানো হয়েছে")
        return

    # ── QUEUE ──
    if data == "menu:queue":
        queue = get_pending_queue()
        if not queue:
            text = "⏳ <b>পেন্ডিং কিউ</b>\n\nকোনো পেন্ডিং রিকুয়েস্ট নেই।"
        else:
            lines = [f"⏳ <b>পেন্ডিং কিউ ({len(queue)}টি)</b>\n"]
            for item in queue[:20]:
                dt = "✋ হোল্ডে" if is_held(item) else (item.get("accept_after") or "").replace("T", " ")[:16]
                name = esc(item.get("full_name") or item.get("username") or str(item.get("user_id", "")))
                lines.append(f"• {name} → ⏰ {dt}")
            if len(queue) > 20:
                lines.append(f"\n...এবং আরো {len(queue)-20}টি")
            text = "\n".join(lines)
        rows = []
        for ch in get_channels()[:5]:
            title = ch.get("title") or str(ch["channel_id"])
            rows.append([InlineKeyboardButton(
                f"📡 {title[:30]}",
                callback_data=f"queue:channel:{ch['channel_id']}"
            )])
        rows.append([InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")])
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith("queue:channel:"):
        cid = int(data.split(":")[-1])
        ch = get_channel(cid)
        queue = get_pending_queue(cid)
        title = ch["title"] if ch else str(cid)
        if not queue:
            text = f"⏳ <b>{esc(title)}</b>\n\nকোনো পেন্ডিং কিউ নেই।"
        else:
            lines = [f"⏳ <b>{esc(title)}</b> — পেন্ডিং ({len(queue)}টি)\n"]
            for item in queue[:20]:
                dt = "✋ হোল্ডে" if is_held(item) else (item.get("accept_after") or "").replace("T", " ")[:16]
                name = esc(item.get("full_name") or item.get("username") or str(item.get("user_id", "")))
                lines.append(f"• {name} → {dt}")
            text = "\n".join(lines)
        rows_q = []
        if queue:
            rows_q.append([InlineKeyboardButton(f"✅ এই চ্যানেলের সব একসেপ্ট ({len(queue)})", callback_data=f"hold:bulk_ch:{cid}")])
        rows_q.append([InlineKeyboardButton("🔙 কিউ", callback_data="menu:queue")])
        kb = InlineKeyboardMarkup(rows_q)
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    # ── ADMINS ──
    if data == "menu:admins":
        USER_STATES.pop(uid, None)
        await q.edit_message_text(
            "👮 <b>অ্যাডমিন ম্যানেজমেন্ট</b>\n\nবর্তমান অ্যাডমিনগুলো:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_admins_list(),
        )
        return

    if data == "admin:add_guide":
        if not is_super_admin(uid):
            await _ans("⛔ শুধু সুপার-অ্যাডমিন এটি করতে পারবেন", show_alert=True)
            return
        USER_STATES[uid] = {"action": "add_admin"}
        await q.edit_message_text(
            "➕ <b>নতুন অ্যাডমিন যোগ করুন</b>\n\n"
            "নতুন অ্যাডমিনের Telegram User ID পাঠান।\n"
            "উদাহরণ: <code>123456789</code>\n\n"
            "ID পেতে ওই ব্যক্তিকে @userinfobot তে message করতে বলুন।",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="menu:admins")]]),
        )
        return

    if data.startswith("admin:remove:"):
        if not is_super_admin(uid):
            await _ans("⛔ শুধু সুপার-অ্যাডমিন এটি করতে পারবেন", show_alert=True)
            return
        target_id = int(data.split(":")[-1])
        if target_id in ADMIN_IDS:
            await _ans("⛔ super-admin সরানো যাবে না!", show_alert=True)
            return
        remove_admin(target_id)
        await _ans("✅ অ্যাডমিন সরানো হয়েছে", show_alert=True)
        await q.edit_message_text(
            "👮 <b>অ্যাডমিন ম্যানেজমেন্ট</b>\n\nবর্তমান অ্যাডমিনগুলো:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_admins_list(),
        )
        return

    # ── SETTINGS ──
    if data == "menu:settings":
        await q.edit_message_text(
            "⚙️ <b>সেটিংস</b>\n\nনির্দিষ্ট চ্যানেল সেটিংসের জন্য চ্যানেল ম্যানেজমেন্টে যান।",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📡 চ্যানেল সেটিংস", callback_data="menu:channels")],
                [InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")],
            ]),
        )
        return

    # ── BACKUP ──
    if data == "menu:backup":
        if not is_super_admin(uid):
            await _ans("⛔ শুধু সুপার-অ্যাডমিন এটি করতে পারবেন", show_alert=True)
            return
        USER_STATES.pop(uid, None)
        await q.edit_message_text(
            "💾 <b>ব্যাকআপ ও রিস্টোর</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_backup(),
        )
        return

    if data == "backup:download":
        if not is_super_admin(uid):
            await _ans("⛔ শুধু সুপার-অ্যাডমিন এটি করতে পারবেন", show_alert=True)
            return
        await _ans("⏳ ব্যাকআপ তৈরি হচ্ছে...")
        path = make_backup()
        with open(path, "rb") as f:
            await ctx.bot.send_document(
                chat_id=uid,
                document=f,
                filename=os.path.basename(path),
                caption=f"💾 ব্যাকআপ তৈরি হয়েছে\n🕐 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            )
        return

    if data == "backup:restore_guide":
        if not is_super_admin(uid):
            await _ans("⛔ শুধু সুপার-অ্যাডমিন এটি করতে পারবেন", show_alert=True)
            return
        USER_STATES[uid] = {"action": "restore_backup"}
        ext_hint = ".json" if USING_MONGO else ".db"
        await q.edit_message_text(
            "📥 <b>ব্যাকআপ রিস্টোর</b>\n\n"
            "⚠️ <b>সতর্কতা:</b> এটি বর্তমান সব ডেটা মুছে নতুন ডেটা দিয়ে প্রতিস্থাপন করবে!\n\n"
            f"রিস্টোর করতে {ext_hint} ব্যাকআপ ফাইলটি পাঠান।",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="menu:backup")]]),
        )
        return

    # ── HEALTH ──
    if data == "menu:health":
        channels = get_channels()
        queue = get_pending_queue()
        admins = get_admins()
        s = get_stats()
        text = (
            "🏥 <b>হেলথ রিপোর্ট</b>\n\n"
            f"📡 রেজিস্টার্ড চ্যানেল: <b>{len(channels)}</b>\n"
            f"👮 অ্যাডমিন সংখ্যা: <b>{len(admins)}</b>\n"
            f"⏳ পেন্ডিং কিউ: <b>{len(queue)}</b>\n"
            f"📊 মোট রিকুয়েস্ট: <b>{s['total']}</b>\n"
            f"✅ একসেপ্টেড: <b>{s['accepted']}</b>\n"
            f"🗃️ DB আকার: <b>{_db_size_label()}</b>\n"
            f"🕐 সময়: <b>{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</b>"
        )
        await q.edit_message_text(
            text, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 রিফ্রেশ", callback_data="menu:health"),
                                               InlineKeyboardButton("🔙 মেনু", callback_data="menu:main")]]),
        )
        return


# ─── TEXT/DOCUMENT MESSAGE HANDLER (for multi-step state) ────────────────────
async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg: Message = update.message
    if not msg or not msg.from_user:
        return
    uid = msg.from_user.id
    if not is_admin(uid):
        return

    state = USER_STATES.get(uid)
    if not state:
        return

    action = state.get("action")

    # ── Set category ──
    if action == "set_category":
        cid = state.get("channel_id")
        text = msg.text.strip() if msg.text else ""
        if not text:
            await msg.reply_text("❌ সঠিক ক্যাটাগরি নাম দিন।")
            return
        if len(text.encode("utf-8")) > 40:
            await msg.reply_text("❌ ক্যাটাগরির নাম অনেক বড় (সর্বোচ্চ ৪০ বাইট / ~১৩ বাংলা অক্ষর)। ছোট নাম দিন।")
            return
        update_channel_setting(cid, "category", text)
        USER_STATES.pop(uid, None)
        await msg.reply_text(
            f"✅ ক্যাটাগরি সফলভাবে সেট করা হয়েছে: <b>{esc(text)}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ চ্যানেল সেটিংস", callback_data=f"ch:manage:{cid}")]])
        )
        return

    # ── Waiting channel custom category ──
    if action == "wc_new_cat":
        wc_id = state.get("wc_id")
        text = msg.text.strip() if msg.text else ""
        if not text:
            await msg.reply_text("❌ সঠিক ক্যাটাগরি নাম দিন।")
            return
        if len(text.encode("utf-8")) > 40:
            await msg.reply_text("❌ ক্যাটাগরির নাম অনেক বড় (সর্বোচ্চ ৪০ বাইট / ~১৩ বাংলা অক্ষর)। ছোট নাম দিন।")
            return
        item = shared_channels.get_by_wc_id(wc_id) if shared_channels else None
        USER_STATES.pop(uid, None)
        if not item:
            await msg.reply_text("⚠️ ওয়েটিং চ্যানেলটি আর পাওয়া যায়নি।", reply_markup=kb_main_menu())
            return
        ok, msg_txt, new_cid = await _wc_import_channel(ctx.bot, item, uid, category_override=text)
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("⚙️ চ্যানেল সেটিংস", callback_data=f"ch:manage:{new_cid}"),
            InlineKeyboardButton("⏳ ওয়েটিং চ্যানেল", callback_data="wc:list:0"),
        ]]) if ok else InlineKeyboardMarkup([[InlineKeyboardButton("⏳ ওয়েটিং চ্যানেল", callback_data="wc:list:0")]])
        await msg.reply_text(msg_txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    # ── Post Broadcast Wait Content ──
    if action == "post_wait_content":
        media_id = None
        media_type = None
        text = ""
        
        if msg.photo:
            media_id = msg.photo[-1].file_id
            media_type = "photo"
            text = msg.caption or ""
        elif msg.text:
            text = msg.text
        else:
            await msg.reply_text("❌ দয়া করে শুধুমাত্র টেক্সট অথবা একটি ইমেজ পাঠান।")
            return
            
        state["media_id"] = media_id
        state["media_type"] = media_type
        state["text"] = text
        state["action"] = "post_wait_buttons"
        
        await msg.reply_text(
            "🔗 <b>বাটনসমূহ যোগ করুন (ঐচ্ছিক)</b>\n\n"
            "বাটন যোগ করতে নিচের ফরম্যাটে পাঠান (প্রতি লাইনে একটি বাটন):\n"
            "<code>বাটনের নাম | লিঙ্ক</code>\n\n"
            "যেমন:\n"
            "<code>📡 জয়েন চ্যানেল | https://t.me/mychannel\n"
            "💬 সাপোর্ট গ্রুপ | https://t.me/support</code>\n\n"
            "বাটন ছাড়া পোস্ট করতে <code>skip</code> লিখে পাঠান।",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="menu:broadcast")]])
        )
        return

    # ── Post Broadcast Wait Buttons ──
    if action == "post_wait_buttons":
        text_input = msg.text.strip() if msg.text else ""
        btns = []
        
        if text_input.lower() != "skip":
            lines = text_input.split("\n")
            for line in lines:
                if "|" in line:
                    parts = line.split("|", 1)
                    btn_text = parts[0].strip()
                    btn_url = parts[1].strip()
                    if btn_text and (btn_url.startswith("http://") or btn_url.startswith("https://") or btn_url.startswith("t.me/")):
                        btns.append({"text": btn_text, "url": _normalize_btn_url(btn_url)})
            
            if not btns and text_input.lower() != "skip":
                await msg.reply_text(
                    "❌ কোনো বাটন পার্স করা যায়নি বা লিঙ্কের ফরম্যাট ভুল ছিল।\n"
                    "আবার সঠিক ফরম্যাটে বাটন পাঠান অথবা <code>skip</code> লিখুন।",
                    parse_mode=ParseMode.HTML
                )
                return
                
        state["buttons"] = btns
        state["action"] = "post_confirm"
        
        # Build preview inline markup
        preview_btns = []
        for btn in btns:
            preview_btns.append([InlineKeyboardButton(btn["text"], url=btn["url"])])
        kb = InlineKeyboardMarkup(preview_btns) if preview_btns else None
        
        # Show post preview
        try:
            if state.get("media_type") == "photo":
                await msg.reply_photo(
                    photo=state["media_id"],
                    caption=f"📝 <b>পোস্টের প্রিভিউ:</b>\n\n{state['text']}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb
                )
            else:
                await msg.reply_text(
                    text=f"📝 <b>পোস্টের প্রিভিউ:</b>\n\n{state['text']}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb
                )
        except BadRequest as e:
            state["action"] = "post_wait_content"
            await msg.reply_text(
                f"❌ HTML ফরম্যাটিং বা বাটন ত্রুটি: <code>{esc(redact(e))}</code>\n\n"
                "দয়া করে পোস্টের কনটেন্ট আবার পাঠান।",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="menu:broadcast")]]),
            )
            return
            
        t_type = state.get("target_type")
        if t_type == "all":
            target_info = "সব চ্যানেল"
        elif t_type == "users":
            target_info = "সব ইউজার"
        else:
            target_info = f"ক্যাটাগরি: {state.get('target_cat')}"
            
        await msg.reply_text(
            f"⚠️ <b>টার্গেট: {esc(target_info)}</b>\n\nআপনি কি নিশ্চিতভাবে এই ব্রডকাস্ট পোস্টটি পাঠাতে চান?",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_broadcast_confirm("post")
        )
        return

    # ── Poll Broadcast Wait Question ──
    if action == "poll_wait_question":
        question = msg.text.strip() if msg.text else ""
        if not question:
            await msg.reply_text("❌ পোলের প্রশ্নটি অবশ্যই সঠিক টেক্সট হতে হবে। আবার পাঠান।")
            return
            
        state["question"] = question
        state["action"] = "poll_wait_options"
        
        await msg.reply_text(
            "📝 <b>পোলের অপশনগুলো পাঠান</b>\n\n"
            "প্রতি লাইনে একটি করে অপশন লিখুন। সর্বনিম্ন ২টি এবং সর্বোচ্চ ১০টি অপশন দেওয়া যাবে।\n\n"
            "যেমন:\n"
            "<code>অসাধারণ\n"
            "ভালো\n"
            "মোটামুটি\n"
            "খারাপ</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="menu:broadcast")]])
        )
        return

    # ── Poll Broadcast Wait Options ──
    if action == "poll_wait_options":
        text_input = msg.text.strip() if msg.text else ""
        options = [line.strip() for line in text_input.split("\n") if line.strip()]
        
        if len(options) < 2 or len(options) > 10:
            await msg.reply_text("❌ অপশন সংখ্যা অবশ্যই ২ থেকে ১০ এর মধ্যে হতে হবে। দয়া করে আবার পাঠান।")
            return
            
        state["options"] = options
        state["action"] = "poll_confirm"
        
        opt_text = "\n".join([f"🔹 {esc(opt)}" for opt in options])
        t_type = state.get("target_type")
        if t_type == "all":
            target_info = "সব চ্যানেল"
        elif t_type == "users":
            target_info = "সব ইউজার"
        else:
            target_info = f"ক্যাটাগরি: {state.get('target_cat')}"
            
        await msg.reply_text(
            f"📊 <b>পোলের প্রিভিউ:</b>\n\n"
            f"❓ প্রশ্ন: <b>{esc(state['question'])}</b>\n\n"
            f"📝 অপশনসমূহ:\n{opt_text}\n\n"
            f"🎯 টার্গেট: <b>{esc(target_info)}</b>",
            parse_mode=ParseMode.HTML
        )
        await msg.reply_text(
            "⚠️ আপনি কি নিশ্চিতভাবে এই পোল পোস্টটি পাঠাতে চান?",
            reply_markup=kb_broadcast_confirm("poll")
        )
        return

    # ── Add channel ──
    if action == "add_channel":
        text = msg.text.strip() if msg.text else ""
        try:
            cid = int(text)
            chat: Chat = await ctx.bot.get_chat(cid)
            invite = await make_invite_link(ctx.bot, cid, chat.username or "")
            upsert_channel(cid, chat.title or str(cid), chat.username or "", invite, uid)
            USER_STATES.pop(uid, None)
            await msg.reply_text(
                f"✅ <b>{esc(chat.title)}</b> চ্যানেল সফলভাবে যোগ করা হয়েছে!",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⚙️ সেটিংস দেখুন", callback_data=f"ch:manage:{cid}"),
                    InlineKeyboardButton("📡 চ্যানেল লিস্ট", callback_data="ch:list:0"),
                ]]),
            )
        except ValueError:
            await msg.reply_text("❌ সঠিক Channel ID দিন। উদাহরণ: <code>-1001234567890</code>",
                                 parse_mode=ParseMode.HTML)
        except Exception as e:
            await msg.reply_text(f"❌ ত্রুটি: {redact(e)}\n\nBot-কে চ্যানেলের admin করুন।")
        return

    # ── Set delay ──
    if action == "set_delay":
        cid = state.get("channel_id")
        try:
            minutes = int(msg.text.strip())
            if minutes < 0:
                raise ValueError
            update_channel_setting(cid, "delay_seconds", minutes * 60)
            USER_STATES.pop(uid, None)
            await msg.reply_text(
                f"✅ ডিলে সেট হয়েছে: <b>{minutes} মিনিট</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ অটো-একসেপ্ট সেটিংস", callback_data=f"ch:menu_aa:{cid}")]]),
            )
        except (ValueError, TypeError):
            await msg.reply_text("❌ সঠিক সংখ্যা দিন (মিনিটে)। উদাহরণ: <code>5</code>", parse_mode=ParseMode.HTML)
        return

    # ── Set Message 1 text ──
    if action == "set_msg1_text":
        cid = state.get("channel_id")
        text = msg.text.strip() if msg.text else ""
        if text.lower() == "reset":
            update_channel_setting(cid, "request_msg", None)
            resp = "✅ তাৎক্ষণিক মেসেজ ১ ডিফল্টে রিসেট করা হয়েছে।"
        else:
            update_channel_setting(cid, "request_msg", text)
            resp = "✅ তাৎক্ষণিক মেসেজ ১ আপডেট হয়েছে!"
        USER_STATES.pop(uid, None)
        await msg.reply_text(
            resp,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ তাৎক্ষণিক মেসেজ সেটিংস", callback_data=f"ch:menu_msg1:{cid}")]])
        )
        return

    # ── Set Message 1 photo ──
    if action == "set_msg1_photo":
        cid = state.get("channel_id")
        if msg.text and msg.text.strip().lower() == "remove":
            update_channel_setting(cid, "request_photo", None)
            USER_STATES.pop(uid, None)
            await msg.reply_text(
                "✅ তাৎক্ষণিক মেসেজ ১ এর ফটো সরানো হয়েছে।",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️  তাৎক্ষণিক মেসেজ সেটিংস", callback_data=f"ch:menu_msg1:{cid}")]])
            )
        elif msg.photo:
            file_id = msg.photo[-1].file_id
            update_channel_setting(cid, "request_photo", file_id)
            USER_STATES.pop(uid, None)
            await msg.reply_text(
                "✅ তাৎক্ষণিক মেসেজ ১ এর ফটো সেট হয়েছে!",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️  তাৎক্ষণিক মেসেজ সেটিংস", callback_data=f"ch:menu_msg1:{cid}")]])
            )
        else:
            await msg.reply_text("📷 একটি ছবি পাঠান অথবা 'remove' লিখুন।")
        return

    # ── Add Message 1 Button Text ──
    if action == "add_msg1_btn_text":
        cid = state.get("channel_id")
        text = msg.text.strip() if msg.text else ""
        if not text:
            await msg.reply_text("❌ বাটনের নাম সঠিক নয়। দয়া করে আবার পাঠান।")
            return
        state["btn_text"] = text
        state["action"] = "add_msg1_btn_url"
        await msg.reply_text(
            f"🔗 বাটনের নাম: <b>{esc(text)}</b>\n\nএবার বাটনটির লিংক (URL) পাঠান।\n"
            "উদাহরণ: <code>https://t.me/example</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg1:{cid}")]])
        )
        return

    # ── Add Message 1 Button URL ──
    if action == "add_msg1_btn_url":
        cid = state.get("channel_id")
        url = msg.text.strip() if msg.text else ""
        if not (url.startswith("http://") or url.startswith("https://") or url.startswith("t.me/")):
            await msg.reply_text("❌ লিংকটি অবশ্যই http://, https:// অথবা t.me/ দিয়ে শুরু হতে হবে। আবার পাঠান।")
            return
        url = _normalize_btn_url(url)
        
        ch = get_channel(cid)
        if not ch:
            USER_STATES.pop(uid, None)
            await msg.reply_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        btns = ch.get("request_buttons") or []
        if isinstance(btns, str):
            try:
                btns = json.loads(btns)
            except Exception:
                btns = []
        btns.append({"text": state["btn_text"], "url": url})
        
        update_channel_setting(cid, "request_buttons", btns)
        USER_STATES.pop(uid, None)
        await msg.reply_text(
            "✅ তাৎক্ষণিক মেসেজের কাস্টম বাটন যোগ করা হয়েছে!",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️  তাৎক্ষণিক মেসেজ সেটিংস", callback_data=f"ch:menu_msg1:{cid}")]])
        )
        return

    # ── Set Message 2 text ──
    if action == "set_msg2_text":
        cid = state.get("channel_id")
        text = msg.text.strip() if msg.text else ""
        if text.lower() == "reset":
            update_channel_setting(cid, "welcome_msg", None)
            resp = "✅ স্বাগতম মেসেজ ২ ডিফল্টে রিসেট করা হয়েছে।"
        else:
            update_channel_setting(cid, "welcome_msg", text)
            resp = "✅ স্বাগতম মেসেজ ২ আপডেট হয়েছে!"
        USER_STATES.pop(uid, None)
        await msg.reply_text(
            resp,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ স্বাগতম মেসেজ সেটিংস", callback_data=f"ch:menu_msg2:{cid}")]])
        )
        return

    # ── Set Message 2 photo ──
    if action == "set_msg2_photo":
        cid = state.get("channel_id")
        if msg.text and msg.text.strip().lower() == "remove":
            update_channel_setting(cid, "welcome_photo", None)
            USER_STATES.pop(uid, None)
            await msg.reply_text(
                "✅ স্বাগতম মেসেজ ২ এর ফটো সরানো হয়েছে।",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ স্বাগতম মেসেজ সেটিংস", callback_data=f"ch:menu_msg2:{cid}")]])
            )
        elif msg.photo:
            file_id = msg.photo[-1].file_id
            update_channel_setting(cid, "welcome_photo", file_id)
            USER_STATES.pop(uid, None)
            await msg.reply_text(
                "✅ স্বাগতম মেসেজ ২ এর ফটো সেট হয়েছে!",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ স্বাগতম মেসেজ সেটিংস", callback_data=f"ch:menu_msg2:{cid}")]])
            )
        else:
            await msg.reply_text("📷 একটি ছবি পাঠান অথবা 'remove' লিখুন।")
        return

    # ── Add Message 2 Button Text ──
    if action == "add_msg2_btn_text":
        cid = state.get("channel_id")
        text = msg.text.strip() if msg.text else ""
        if not text:
            await msg.reply_text("❌ বাটনের নাম সঠিক নয়। দয়া করে আবার পাঠান।")
            return
        state["btn_text"] = text
        state["action"] = "add_msg2_btn_url"
        await msg.reply_text(
            f"🔗 বাটনের নাম: <b>{esc(text)}</b>\n\nএবার বাটনটির লিংক (URL) পাঠান।\n"
            "উদাহরণ: <code>https://t.me/example</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data=f"ch:menu_msg2:{cid}")]])
        )
        return

    # ── Add Message 2 Button URL ──
    if action == "add_msg2_btn_url":
        cid = state.get("channel_id")
        url = msg.text.strip() if msg.text else ""
        if not (url.startswith("http://") or url.startswith("https://") or url.startswith("t.me/")):
            await msg.reply_text("❌ লিংকটি অবশ্যই http://, https:// অথবা t.me/ দিয়ে শুরু হতে হবে। আবার পাঠান।")
            return
        url = _normalize_btn_url(url)
        
        ch = get_channel(cid)
        if not ch:
            USER_STATES.pop(uid, None)
            await msg.reply_text("❌ চ্যানেল পাওয়া যায়নি।", reply_markup=kb_back_main())
            return
        btns = ch.get("welcome_buttons") or []
        if isinstance(btns, str):
            try:
                btns = json.loads(btns)
            except Exception:
                btns = []
        btns.append({"text": state["btn_text"], "url": url})
        
        update_channel_setting(cid, "welcome_buttons", btns)
        USER_STATES.pop(uid, None)
        await msg.reply_text(
            "✅ স্বাগতম মেসেজের কাস্টম বাটন যোগ করা হয়েছে!",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ স্বাগতম মেসেজ সেটিংস", callback_data=f"ch:menu_msg2:{cid}")]])
        )
        return

    # ── Set invite link ──
    if action == "set_link":
        cid = state.get("channel_id")
        link = msg.text.strip() if msg.text else ""
        update_channel_setting(cid, "invite_link", link)
        USER_STATES.pop(uid, None)
        await msg.reply_text(
            f"✅ লিংক সেট হয়েছে: {link}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ স্বাগতম মেসেজ সেটিংস", callback_data=f"ch:menu_msg2:{cid}")]]),
        )
        return

    # ── Add admin ──
    if action == "add_admin":
        if not is_super_admin(uid):
            USER_STATES.pop(uid, None)
            return
        try:
            target_id = int(msg.text.strip())
            try:
                user = await ctx.bot.get_chat(target_id)
                uname = user.username or user.first_name or str(target_id)
            except Exception:
                uname = str(target_id)
            add_admin(target_id, uname, uid)
            USER_STATES.pop(uid, None)
            await msg.reply_text(
                f"✅ <b>{esc(uname)}</b> (<code>{target_id}</code>) কে অ্যাডমিন করা হয়েছে!",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👮 অ্যাডমিন লিস্ট", callback_data="menu:admins")]]),
            )
        except ValueError:
            await msg.reply_text("❌ সঠিক User ID দিন (শুধু সংখ্যা)।")
        return

    # ── Restore backup ──
    if action == "restore_backup":
        if not is_super_admin(uid):
            USER_STATES.pop(uid, None)
            return
        fname = (msg.document.file_name or "") if msg.document else ""
        expected_ext = ".json" if USING_MONGO else ".db"
        if msg.document and (msg.document.file_size or 0) > MAX_RESTORE_BYTES:
            await msg.reply_text("❌ ফাইল অনেক বড় (সর্বোচ্চ ২০ MB)।")
        elif msg.document and fname.endswith(expected_ext):
            await msg.reply_text(
                "⚠️ আপনি কি নিশ্চিতভাবে রিস্টোর করতে চান? বর্তমান ডেটা মুছে যাবে!",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ হ্যাঁ, রিস্টোর করুন", callback_data="confirm:restore:0"),
                     InlineKeyboardButton("❌ বাতিল", callback_data="menu:backup")],
                ]),
            )
            USER_STATES[uid] = {"action": "restore_confirm", "file_id": msg.document.file_id, "file_name": fname}
        else:
            await msg.reply_text(f"❌ বর্তমান ডাটাবেসের জন্য {expected_ext} ব্যাকআপ ফাইল পাঠান।")
        return

    if action == "restore_confirm":
        # এটা callback থেকে handle হবে
        pass


# ─── CONFIRM RESTORE CALLBACK ─────────────────────────────────────────────────
async def handle_restore_confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not q or not q.from_user:
        return
    uid = q.from_user.id
    if not is_super_admin(uid):
        await q.answer("⛔ শুধু সুপার-অ্যাডমিন এটি করতে পারবেন", show_alert=True)
        return
    await q.answer()
    state = USER_STATES.get(uid, {})
    file_id = state.get("file_id")
    if not file_id:
        await q.edit_message_text("❌ কোনো ফাইল পাওয়া যায়নি। আবার চেষ্টা করুন।", reply_markup=kb_back_main())
        return
    tmp = None
    try:
        file_obj = await ctx.bot.get_file(file_id)
        ext = ".json" if (state.get("file_name") or "").endswith(".json") else ".db"
        fd, tmp = tempfile.mkstemp(suffix=ext, prefix="restore_")   # একসাথে দুজন রিস্টোর করলেও সংঘর্ষ নেই
        os.close(fd)
        await file_obj.download_to_drive(tmp)
        if restore_from_file(tmp):
            USER_STATES.pop(uid, None)
            await q.edit_message_text(
                "✅ <b>রিস্টোর সফল হয়েছে!</b>\n\nপরিবর্তনগুলো কার্যকর হয়েছে।",
                parse_mode=ParseMode.HTML,
                reply_markup=kb_back_main(),
            )
        else:
            await q.edit_message_text("❌ রিস্টোর ব্যর্থ হয়েছে। ফাইলটি বৈধ কিনা পরীক্ষা করুন (আগের ডেটা অক্ষত আছে)।",
                                      reply_markup=kb_back_main())
    except Exception as e:
        logger.error(f"restore error: {redact(e)}")
        await q.edit_message_text("❌ রিস্টোরে ত্রুটি হয়েছে। লগ দেখুন।", reply_markup=kb_back_main())
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except Exception:
                pass


# ─── ERROR HANDLER ────────────────────────────────────────────────────────────
_LAST_CONFLICT = 0.0


async def error_handler(update: object, ctx: ContextTypes.DEFAULT_TYPE):
    global _LAST_CONFLICT
    if isinstance(ctx.error, Conflict):
        # একই টোকেনে দুটি ইনস্ট্যান্স চলছে (যেমন Render ডিপ্লয় ওভারল্যাপ)। অ্যাডমিনকে স্প্যাম না করে ঘণ্টায় একবার জানাই।
        logger.warning("Conflict: একই বট টোকেনে আরেকটি ইনস্ট্যান্স polling করছে — পুরনো ইনস্ট্যান্স বন্ধ করুন।")
        now = time.time()
        if now - _LAST_CONFLICT > 3600:
            _LAST_CONFLICT = now
            for admin_id in ADMIN_IDS:
                try:
                    await ctx.bot.send_message(admin_id, "⚠️ <b>Conflict:</b> এই বটের টোকেন দিয়ে আরেকটি ইনস্ট্যান্স চলছে। "
                                               "Render-এ শুধু ১টি সার্ভিস/ইনস্ট্যান্স রাখুন, পুরনো ডিপ্লয়/লোকাল রান বন্ধ করুন।", parse_mode=ParseMode.HTML)
                except Exception:
                    pass
        return
    logger.error("Exception:", exc_info=ctx.error)
    tb = "".join(traceback.format_exception(type(ctx.error), ctx.error, ctx.error.__traceback__))
    if len(tb) > 3000:
        tb = tb[-3000:]
    for admin_id in ADMIN_IDS:
        try:
            await ctx.bot.send_message(
                admin_id,
                f"⚠️ <b>Bot Error:</b>\n<pre>{esc(redact(tb))}</pre>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass


# ─── AUTO-BACKUP JOB ──────────────────────────────────────────────────────────
async def heal_missing_links(bot: Bot):
    """স্টার্টআপে: যেসব চ্যানেলের ইনভাইট লিংক নেই, নতুন তৈরি করে।"""
    for ch in get_channels():
        if not (ch.get("invite_link") or ch.get("username")):
            ok, res = await relink_channel(bot, ch)
            logger.info(f"heal link [{ch['channel_id']}]: {'ok' if ok else res}")
            await asyncio.sleep(0.5)


async def auto_backup_job(bot: Bot):
    """প্রতিদিন স্বয়ংক্রিয় ব্যাকআপ।"""
    try:
        path = make_backup()
        for admin_id in ADMIN_IDS:
            try:
                with open(path, "rb") as f:
                    await bot.send_document(
                        chat_id=admin_id,
                        document=f,
                        filename=os.path.basename(path),
                        caption=f"🔄 <b>স্বয়ংক্রিয় ব্যাকআপ</b>\n🕐 {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                        parse_mode=ParseMode.HTML,
                    )
            except Exception as send_err:
                logger.warning(f"auto_backup_job send failed [{admin_id}]: {redact(send_err)}")
    except Exception as e:
        logger.error(f"auto_backup_job: {redact(e)}")


def _ensure_event_loop() -> asyncio.AbstractEventLoop:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        pass
    try:
        loop = asyncio.get_event_loop_policy().get_event_loop()
        if not loop.is_closed():
            return loop
    except RuntimeError:
        pass
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    return loop


# ─── MAIN ─────────────────────────────────────────────────────────────────────
def main():
    token = BOT_TOKEN or os.getenv("APPROVE_BOT_TOKEN")
    if not token:
        logger.error("❌ APPROVE_BOT_TOKEN is not set in environment variables! Approve Bot cannot start.")
        return False
    _ensure_event_loop()
    Path(BACKUP_DIR).mkdir(exist_ok=True)
    init_db()

    scheduler: Optional[AsyncIOScheduler] = None

    async def _post_init(application: Application):
        nonlocal scheduler
        scheduler = AsyncIOScheduler(event_loop=asyncio.get_running_loop(), timezone="UTC")
        scheduler.add_job(
            process_due_queue,
            "interval",
            seconds=30,
            args=[application],
            id="process_queue",
        )
        scheduler.add_job(
            auto_backup_job,
            "interval",
            hours=AUTO_BACKUP_HOURS,
            args=[application.bot],
            id="auto_backup",
        )
        scheduler.add_job(
            heal_missing_links,
            "date",
            run_date=datetime.utcnow() + timedelta(seconds=15),
            args=[application.bot],
            id="heal_links",
        )
        scheduler.start()
        logger.info("Scheduler started ✓")

    async def _post_stop(application: Application):
        nonlocal scheduler
        if scheduler and scheduler.running:
            scheduler.shutdown(wait=False)

    app = (
        Application.builder()
        .token(token)
        .post_init(_post_init)
        .post_stop(_post_stop)
        .build()
    )

    # Handlers
    app.add_handler(CommandHandler("start",  cmd_start))
    app.add_handler(CommandHandler("panel",  cmd_panel))
    app.add_handler(CommandHandler("health", cmd_health))
    app.add_handler(CommandHandler("relink", cmd_relink))

    app.add_handler(ChatJoinRequestHandler(handle_join_request))
    app.add_handler(ChatMemberHandler(handle_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))

    # callback: restore confirm আলাদা (state-based)
    app.add_handler(CallbackQueryHandler(handle_restore_confirm, pattern="^confirm:restore:"))
    app.add_handler(CallbackQueryHandler(handle_callback))

    # Text + photo + document messages
    app.add_handler(MessageHandler(
        filters.TEXT | filters.PHOTO | filters.Document.ALL,
        handle_message,
    ))

    app.add_error_handler(error_handler)

    logger.info("Bot starting... 🚀")
    try:
        app.run_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=False,
            close_loop=False,
            stop_signals=None,
        )
    finally:
        if scheduler and scheduler.running:
            scheduler.shutdown(wait=False)
    return True


def run_bot():
    while True:
        try:
            if main() is False:
                return
            return
        except (KeyboardInterrupt, SystemExit):
            raise
        except InvalidToken as e:
            logger.error(f"❌ Invalid APPROVE_BOT_TOKEN: {redact(e)}")
            return
        except Exception as e:
            logger.error(f"❌ Approve Bot polling error, retrying in 10s: {redact(e)}")
            time.sleep(10)


if __name__ == "__main__":
    run_bot()
