from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import re
import sqlite3
import threading
import time
from typing import Optional

try:
    from pymongo import MongoClient, ReturnDocument
    from pymongo.errors import DuplicateKeyError
except ImportError:
    MongoClient = None
    ReturnDocument = None
    DuplicateKeyError = Exception

from postbot_lib.config import MONGO_DB_NAME, MONGO_URL, SQLITE_PATH

logger = logging.getLogger("PostBot")

DEFAULT_CATEGORY = "সাধারণ"

_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None
_PENDING_COLUMNS = {
    "link",
    "file_id",
    "media_type",
    "state",
    "selected_category",
    "schedule_channel_id",
    "schedule_category",
}

# ── Isolated MongoDB collections (never touches Shortener Bot or Approve Bot channels/data) ──
USING_MONGO = False
_mongo_client = None
_mongo_db = None
_settings_col = None
_categories_col = None
_channels_col = None
_pending_col = None
_channel_schedules_col = None
_scheduled_posts_col = None
_schedule_categories_col = None
_detected_channels_col = None
_counters_col = None
_daily_stats_col = None
_channel_stats_col = None
_mongo_initialized = False


def _norm_sched_cat(category: Optional[str]) -> str:
    return (category or "").strip() or DEFAULT_CATEGORY


def _schedule_key(channel_id: str, category: Optional[str] = None) -> str:
    """Keep legacy `_id = channel_id` for DEFAULT_CATEGORY so existing Mongo schedules migrate seamlessly."""
    cid = str(channel_id)
    cat = _norm_sched_cat(category)
    return cid if cat == DEFAULT_CATEGORY else f"{cid}::{cat}"


def _mongo_cat_filter(category: str) -> dict:
    cat = _norm_sched_cat(category)
    if cat == DEFAULT_CATEGORY:
        return {
            "$or": [
                {"category": DEFAULT_CATEGORY},
                {"category": ""},
                {"category": None},
                {"category": {"$exists": False}},
            ]
        }
    return {"category": cat}


def get_local_now(ts: Optional[float] = None) -> datetime:
    """Current datetime in Bangladesh timezone (Asia/Dhaka / UTC+6 by default)."""
    tz_name = (os.environ.get("BOT_TZ") or "Asia/Dhaka").strip() or "Asia/Dhaka"
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone(timedelta(hours=6))
    if ts is not None:
        return datetime.fromtimestamp(float(ts), tz=tz)
    return datetime.now(tz)


def get_today_date_key(ts: Optional[float] = None) -> str:
    return get_local_now(ts).strftime("%Y-%m-%d")


def _scrub_mongo_err(err) -> str:
    return re.sub(r"://([^:/@\s]+):([^\s/'\"]+)@", r"://\1:***@", str(err))


def init_db() -> None:
    """Initialize shared MongoDB connection with isolated `postbot_*` collections (SQLite fallback if no MONGO_URL)."""
    global USING_MONGO, _mongo_client, _mongo_db, _mongo_initialized
    global _settings_col, _categories_col, _channels_col, _pending_col
    global _channel_schedules_col, _scheduled_posts_col, _schedule_categories_col
    global _detected_channels_col, _counters_col
    global _daily_stats_col, _channel_stats_col

    with _lock:
        if _mongo_initialized:
            return
        _mongo_initialized = True

        mongo_url = (os.environ.get("MONGO_URL") or MONGO_URL or "").strip()
        valid_mongo = bool(
            MongoClient
            and mongo_url
            and mongo_url != "আপনার_MongoDB_URL"
            and mongo_url.startswith(("mongodb://", "mongodb+srv://"))
        )

        if valid_mongo:
            try:
                _mongo_client = MongoClient(
                    mongo_url,
                    serverSelectionTimeoutMS=8000,
                    connectTimeoutMS=8000,
                    socketTimeoutMS=15000,
                    connect=False,
                )
                _mongo_db = _mongo_client[MONGO_DB_NAME]

                # Dedicated postbot_* collections — completely isolated from other bots
                _settings_col = _mongo_db["postbot_settings"]
                _categories_col = _mongo_db["postbot_categories"]
                _channels_col = _mongo_db["postbot_channels"]
                _pending_col = _mongo_db["postbot_pending"]
                _channel_schedules_col = _mongo_db["postbot_channel_schedules"]
                _scheduled_posts_col = _mongo_db["postbot_scheduled_posts"]
                _schedule_categories_col = _mongo_db["postbot_schedule_categories"]
                _detected_channels_col = _mongo_db["postbot_detected_channels"]
                _counters_col = _mongo_db["postbot_counters"]
                _daily_stats_col = _mongo_db["postbot_daily_stats"]
                _channel_stats_col = _mongo_db["postbot_channel_stats"]

                USING_MONGO = True
                logger.info(
                    f"✅ Post Bot MongoDB ready (db={MONGO_DB_NAME}, prefix=postbot_* — channels isolated)."
                )
                # Best-effort index creation & non-destructive legacy migration to DEFAULT_CATEGORY
                try:
                    _categories_col.create_index("name", unique=True, background=True)
                    _categories_col.create_index("id", unique=True, background=True)
                    _channels_col.create_index("category", background=True)
                    _channels_col.create_index("added_at", background=True)
                    _scheduled_posts_col.create_index(
                        [("channel_id", 1), ("category", 1), ("status", 1), ("priority", -1), ("id", 1)],
                        background=True,
                    )
                    _scheduled_posts_col.create_index("id", unique=True, background=True)
                    _channel_schedules_col.create_index(
                        [("is_active", 1), ("next_run_at", 1)],
                        background=True,
                    )
                    _channel_schedules_col.create_index("channel_id", background=True)
                    _schedule_categories_col.create_index(
                        [("channel_id", 1), ("name", 1)],
                        unique=True,
                        background=True,
                    )
                    _schedule_categories_col.create_index("id", unique=True, background=True)
                    _scheduled_posts_col.update_many(
                        {"priority": {"$exists": False}},
                        {"$set": {"priority": 0}},
                    )
                    _scheduled_posts_col.update_many(
                        {"$or": [{"category": {"$exists": False}}, {"category": None}, {"category": ""}]},
                        {"$set": {"category": DEFAULT_CATEGORY}},
                    )
                    _channel_schedules_col.update_many(
                        {"$or": [{"category": {"$exists": False}}, {"category": None}, {"category": ""}]},
                        {"$set": {"category": DEFAULT_CATEGORY}},
                    )
                except Exception as idx_err:
                    logger.warning(f"⚠️ Post Bot MongoDB index/migration skipped: {_scrub_mongo_err(idx_err)}")
                return
            except Exception as err:
                logger.error(f"❌ Post Bot MongoDB init failed, falling back to SQLite: {_scrub_mongo_err(err)}")
                USING_MONGO = False

        # Fallback: local SQLite (for offline local dev without MONGO_URL)
        _get_conn()
        logger.info(f"ℹ️ Post Bot using local SQLite fallback: {SQLITE_PATH}")


def _ensure_ready() -> None:
    if not _mongo_initialized:
        init_db()


def _next_seq(name: str) -> int:
    doc = _counters_col.find_one_and_update(
        {"_id": name},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int(doc["seq"])


_SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    created_at REAL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS channels (
    chat_id TEXT PRIMARY KEY,
    title TEXT DEFAULT '',
    category TEXT DEFAULT '{DEFAULT_CATEGORY}',
    added_at REAL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS pending (
    chat_id TEXT PRIMARY KEY,
    link TEXT,
    file_id TEXT,
    media_type TEXT,
    state TEXT,
    selected_category TEXT,
    schedule_channel_id TEXT,
    schedule_category TEXT,
    updated_at REAL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS channel_schedules (
    channel_id TEXT PRIMARY KEY,
    interval_minutes INTEGER NOT NULL DEFAULT 60,
    is_active INTEGER NOT NULL DEFAULT 1,
    last_posted_at REAL,
    next_run_at REAL
);

CREATE TABLE IF NOT EXISTS channel_category_schedules (
    schedule_key TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '{DEFAULT_CATEGORY}',
    interval_minutes INTEGER NOT NULL DEFAULT 60,
    is_active INTEGER NOT NULL DEFAULT 1,
    last_posted_at REAL,
    next_run_at REAL
);

CREATE TABLE IF NOT EXISTS schedule_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at REAL DEFAULT (strftime('%s','now')),
    UNIQUE(channel_id, name)
);

CREATE TABLE IF NOT EXISTS scheduled_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '{DEFAULT_CATEGORY}',
    file_id TEXT,
    media_type TEXT,
    link TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    priority INTEGER NOT NULL DEFAULT 0,
    claimed_at REAL,
    created_at REAL DEFAULT (strftime('%s','now')),
    posted_at REAL
);

CREATE INDEX IF NOT EXISTS idx_scheduled_posts_channel_status
    ON scheduled_posts (channel_id, status, id);

CREATE TABLE IF NOT EXISTS detected_channels (
    chat_id TEXT PRIMARY KEY,
    title TEXT DEFAULT '',
    detected_at REAL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS daily_stats (
    date_key TEXT PRIMARY KEY,
    ok_count INTEGER NOT NULL DEFAULT 0,
    fail_count INTEGER NOT NULL DEFAULT 0,
    direct_ok INTEGER NOT NULL DEFAULT 0,
    scheduled_ok INTEGER NOT NULL DEFAULT 0,
    media_photo INTEGER NOT NULL DEFAULT 0,
    media_animation INTEGER NOT NULL DEFAULT 0,
    media_video INTEGER NOT NULL DEFAULT 0,
    media_text INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS channel_daily_stats (
    channel_id TEXT NOT NULL,
    date_key TEXT NOT NULL,
    ok_count INTEGER NOT NULL DEFAULT 0,
    fail_count INTEGER NOT NULL DEFAULT 0,
    last_posted_at REAL,
    PRIMARY KEY (channel_id, date_key)
);
"""


def _get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.executescript(_SCHEMA_SQL)
        # Ensure new columns & legacy schedule migration on older SQLite databases
        sp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(scheduled_posts)").fetchall()}
        if "priority" not in sp_cols:
            conn.execute("ALTER TABLE scheduled_posts ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")
        if "category" not in sp_cols:
            conn.execute(f"ALTER TABLE scheduled_posts ADD COLUMN category TEXT NOT NULL DEFAULT '{DEFAULT_CATEGORY}'")
        if "claimed_at" not in sp_cols:
            conn.execute("ALTER TABLE scheduled_posts ADD COLUMN claimed_at REAL")
        conn.execute(
            "UPDATE scheduled_posts SET category = ? WHERE category IS NULL OR category = ''",
            (DEFAULT_CATEGORY,),
        )
        p_cols = {r["name"] for r in conn.execute("PRAGMA table_info(pending)").fetchall()}
        if "schedule_category" not in p_cols:
            conn.execute("ALTER TABLE pending ADD COLUMN schedule_category TEXT")
        # Migrate legacy channel_schedules rows into channel_category_schedules under DEFAULT_CATEGORY
        conn.execute(
            """
            INSERT OR IGNORE INTO channel_category_schedules
                (schedule_key, channel_id, category, interval_minutes, is_active, last_posted_at, next_run_at)
            SELECT channel_id, channel_id, ?, interval_minutes, is_active, last_posted_at, next_run_at
            FROM channel_schedules
            """,
            (DEFAULT_CATEGORY,),
        )
        conn.commit()
        _conn = conn
    return _conn


def _clean_doc(doc: Optional[dict]) -> Optional[dict]:
    if not doc:
        return None
    out = dict(doc)
    out.pop("_id", None)
    return out


# ---------- settings (header / footer / order_mode / silent_mode) ----------

def get_settings() -> dict:
    _ensure_ready()
    if USING_MONGO:
        return {
            doc["key"]: doc["value"]
            for doc in _settings_col.find({})
            if doc.get("key") is not None and doc.get("value") is not None
        }
    with _lock:
        conn = _get_conn()
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows if r["value"] is not None}


def get_setting(key: str, default: str = "") -> str:
    _ensure_ready()
    if USING_MONGO:
        doc = _settings_col.find_one({"_id": key})
        return doc["value"] if doc and doc.get("value") is not None else default
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row and row["value"] is not None else default


def set_setting(key: str, value: str) -> None:
    _ensure_ready()
    if USING_MONGO:
        _settings_col.update_one(
            {"_id": key},
            {"$set": {"key": key, "value": value}},
            upsert=True,
        )
        return
    with _lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        conn.commit()


# ---------- categories ----------

def list_categories() -> list:
    _ensure_ready()
    if USING_MONGO:
        docs = _categories_col.find({}, {"_id": 0, "id": 1, "name": 1}).sort("id", 1)
        return [{"id": int(d["id"]), "name": d["name"]} for d in docs]
    with _lock:
        conn = _get_conn()
        rows = conn.execute("SELECT id, name FROM categories ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]


def get_category_by_id(cat_id: int) -> Optional[dict]:
    _ensure_ready()
    if USING_MONGO:
        doc = _categories_col.find_one({"id": int(cat_id)}, {"_id": 0, "id": 1, "name": 1})
        return {"id": int(doc["id"]), "name": doc["name"]} if doc else None
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT id, name FROM categories WHERE id = ?", (int(cat_id),)).fetchone()
        return dict(row) if row else None


def add_category(name: str) -> None:
    _ensure_ready()
    clean_name = (name or "").strip()
    if not clean_name:
        return
    if USING_MONGO:
        if _categories_col.find_one({"name": clean_name}, {"_id": 1}):
            return
        cat_id = _next_seq("category_id")
        try:
            _categories_col.insert_one(
                {
                    "_id": cat_id,
                    "id": cat_id,
                    "name": clean_name,
                    "created_at": time.time(),
                }
            )
        except DuplicateKeyError:
            pass
        return
    with _lock:
        conn = _get_conn()
        conn.execute(
            "INSERT OR IGNORE INTO categories (name) VALUES (?)",
            (clean_name,),
        )
        conn.commit()


def remove_category(cat_id: int) -> Optional[str]:
    """Delete a category by id and move any channels in it back to DEFAULT_CATEGORY."""
    _ensure_ready()
    if USING_MONGO:
        doc = _categories_col.find_one({"id": int(cat_id)})
        if not doc:
            return None
        name = doc["name"]
        _channels_col.update_many({"category": name}, {"$set": {"category": DEFAULT_CATEGORY}})
        _categories_col.delete_one({"id": int(cat_id)})
        return name
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT name FROM categories WHERE id = ?", (int(cat_id),)).fetchone()
        if not row:
            return None
        name = row["name"]
        conn.execute("UPDATE channels SET category = ? WHERE category = ?", (DEFAULT_CATEGORY, name))
        conn.execute("DELETE FROM categories WHERE id = ?", (int(cat_id),))
        conn.commit()
        return name


# ---------- channels ----------

def _norm_channel(doc: dict) -> dict:
    cat = (doc.get("category") or "").strip() or DEFAULT_CATEGORY
    return {
        "chat_id": str(doc["chat_id"]),
        "title": doc.get("title") or "",
        "category": cat,
    }


def list_channels(category: Optional[str] = None) -> list:
    _ensure_ready()
    if USING_MONGO:
        if category is None:
            query = {}
        elif category == DEFAULT_CATEGORY:
            query = {
                "$or": [
                    {"category": DEFAULT_CATEGORY},
                    {"category": ""},
                    {"category": None},
                    {"category": {"$exists": False}},
                ]
            }
        else:
            query = {"category": category}
        docs = _channels_col.find(query).sort([("added_at", 1), ("_id", 1)])
        return [_norm_channel(d) for d in docs]

    with _lock:
        conn = _get_conn()
        if category is not None:
            rows = conn.execute(
                """
                SELECT chat_id, title, COALESCE(NULLIF(category, ''), ?) AS category
                FROM channels
                WHERE COALESCE(NULLIF(category, ''), ?) = ?
                ORDER BY added_at ASC, rowid ASC
                """,
                (DEFAULT_CATEGORY, DEFAULT_CATEGORY, category),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT chat_id, title, COALESCE(NULLIF(category, ''), ?) AS category
                FROM channels
                ORDER BY added_at ASC, rowid ASC
                """,
                (DEFAULT_CATEGORY,),
            ).fetchall()
        return [dict(r) for r in rows]


def get_channel(chat_id: str) -> Optional[dict]:
    _ensure_ready()
    cid = str(chat_id)
    if USING_MONGO:
        doc = _channels_col.find_one({"_id": cid})
        return _norm_channel(doc) if doc else None
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT chat_id, title, COALESCE(NULLIF(category, ''), ?) AS category
            FROM channels
            WHERE chat_id = ?
            """,
            (DEFAULT_CATEGORY, cid),
        ).fetchone()
        return dict(row) if row else None


def update_channel_title(chat_id: str, title: str) -> None:
    if not title:
        return
    _ensure_ready()
    cid = str(chat_id)
    clean_title = title.strip()
    if USING_MONGO:
        _channels_col.update_one({"_id": cid}, {"$set": {"title": clean_title}})
        return
    with _lock:
        conn = _get_conn()
        conn.execute(
            "UPDATE channels SET title = ? WHERE chat_id = ?",
            (clean_title, cid),
        )
        conn.commit()


def add_channel(chat_id: str, title: str = "", category: str = DEFAULT_CATEGORY) -> None:
    _ensure_ready()
    cid = str(chat_id)
    cat = (category or DEFAULT_CATEGORY).strip() or DEFAULT_CATEGORY
    clean_title = (title or "").strip()
    if USING_MONGO:
        update_ops = {
            "$set": {"chat_id": cid, "category": cat},
            "$setOnInsert": {"added_at": time.time()},
        }
        if clean_title:
            update_ops["$set"]["title"] = clean_title
        else:
            update_ops["$setOnInsert"]["title"] = ""
        _channels_col.update_one({"_id": cid}, update_ops, upsert=True)
        return
    with _lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO channels (chat_id, title, category, added_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = COALESCE(NULLIF(excluded.title, ''), channels.title),
                category = excluded.category
            """,
            (cid, clean_title, cat, time.time()),
        )
        conn.commit()


def remove_channel(chat_id: str) -> None:
    _ensure_ready()
    cid = str(chat_id)
    if USING_MONGO:
        _channels_col.delete_one({"_id": cid})
        return
    with _lock:
        conn = _get_conn()
        conn.execute("DELETE FROM channels WHERE chat_id = ?", (cid,))
        conn.commit()


# ---------- auto-detected channels (when bot is made admin) ----------

def save_detected_channel(chat_id: str, title: str = "") -> None:
    _ensure_ready()
    cid = str(chat_id)
    if USING_MONGO:
        _detected_channels_col.update_one(
            {"_id": cid},
            {"$set": {"chat_id": cid, "title": title or "", "detected_at": time.time()}},
            upsert=True,
        )
        return
    with _lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO detected_channels (chat_id, title, detected_at)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = excluded.title,
                detected_at = excluded.detected_at
            """,
            (cid, title or "", time.time()),
        )
        conn.commit()


def get_detected_channel(chat_id: str) -> Optional[dict]:
    _ensure_ready()
    cid = str(chat_id)
    if USING_MONGO:
        doc = _detected_channels_col.find_one({"_id": cid}, {"_id": 0, "chat_id": 1, "title": 1})
        return {"chat_id": doc["chat_id"], "title": doc.get("title", "")} if doc else None
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT chat_id, title FROM detected_channels WHERE chat_id = ?",
            (cid,),
        ).fetchone()
        return dict(row) if row else None


def delete_detected_channel(chat_id: str) -> None:
    _ensure_ready()
    cid = str(chat_id)
    if USING_MONGO:
        _detected_channels_col.delete_one({"_id": cid})
        return
    with _lock:
        conn = _get_conn()
        conn.execute("DELETE FROM detected_channels WHERE chat_id = ?", (cid,))
        conn.commit()


# ---------- per-channel schedule categories (queue categories) ----------

def list_schedule_categories(channel_id: str) -> list:
    """Return custom schedule categories created for a specific channel (sorted by id ASC)."""
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        docs = _schedule_categories_col.find(
            {"channel_id": cid}, {"_id": 0, "id": 1, "channel_id": 1, "name": 1}
        ).sort("id", 1)
        return [{"id": int(d["id"]), "channel_id": str(d["channel_id"]), "name": d["name"]} for d in docs]
    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT id, channel_id, name FROM schedule_categories WHERE channel_id = ? ORDER BY id ASC",
            (cid,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_schedule_category_by_id(cat_id: int) -> Optional[dict]:
    _ensure_ready()
    pid = int(cat_id)
    if pid == 0:
        return None
    if USING_MONGO:
        doc = _schedule_categories_col.find_one(
            {"id": pid}, {"_id": 0, "id": 1, "channel_id": 1, "name": 1}
        )
        return {"id": int(doc["id"]), "channel_id": str(doc["channel_id"]), "name": doc["name"]} if doc else None
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT id, channel_id, name FROM schedule_categories WHERE id = ?",
            (pid,),
        ).fetchone()
        return dict(row) if row else None


def get_schedule_category_id(channel_id: str, category: Optional[str]) -> int:
    """Resolve (channel_id, category_name) to its integer ID (0 for DEFAULT_CATEGORY)."""
    cat = _norm_sched_cat(category)
    if cat == DEFAULT_CATEGORY:
        return 0
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        doc = _schedule_categories_col.find_one({"channel_id": cid, "name": cat}, {"_id": 0, "id": 1})
        return int(doc["id"]) if doc else 0
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT id FROM schedule_categories WHERE channel_id = ? AND name = ?",
            (cid, cat),
        ).fetchone()
        return int(row["id"]) if row else 0


def add_schedule_category(channel_id: str, name: str) -> Optional[dict]:
    """Create a custom schedule category for a channel. Returns dict with id, channel_id, name, existed."""
    _ensure_ready()
    cid = str(channel_id)
    clean_name = (name or "").strip()
    if not clean_name:
        return None
    if clean_name == DEFAULT_CATEGORY:
        return {"id": 0, "channel_id": cid, "name": DEFAULT_CATEGORY, "existed": True}

    if USING_MONGO:
        existing = _schedule_categories_col.find_one({"channel_id": cid, "name": clean_name})
        if existing:
            return {"id": int(existing["id"]), "channel_id": cid, "name": existing["name"], "existed": True}
        cat_id = _next_seq("schedule_category_id")
        try:
            _schedule_categories_col.insert_one(
                {
                    "_id": cat_id,
                    "id": cat_id,
                    "channel_id": cid,
                    "name": clean_name,
                    "created_at": time.time(),
                }
            )
            return {"id": cat_id, "channel_id": cid, "name": clean_name, "existed": False}
        except DuplicateKeyError:
            existing = _schedule_categories_col.find_one({"channel_id": cid, "name": clean_name})
            if existing:
                return {"id": int(existing["id"]), "channel_id": cid, "name": existing["name"], "existed": True}
            return None

    with _lock:
        conn = _get_conn()
        existing = conn.execute(
            "SELECT id, name FROM schedule_categories WHERE channel_id = ? AND name = ?",
            (cid, clean_name),
        ).fetchone()
        if existing:
            return {"id": int(existing["id"]), "channel_id": cid, "name": existing["name"], "existed": True}
        cur = conn.execute(
            "INSERT INTO schedule_categories (channel_id, name, created_at) VALUES (?, ?, ?)",
            (cid, clean_name, time.time()),
        )
        conn.commit()
        return {"id": int(cur.lastrowid), "channel_id": cid, "name": clean_name, "existed": False}


def remove_schedule_category(cat_id: int) -> Optional[dict]:
    """Delete a custom schedule category; safely move its pending posts to DEFAULT_CATEGORY."""
    _ensure_ready()
    pid = int(cat_id)
    if pid == 0:
        return None

    if USING_MONGO:
        doc = _schedule_categories_col.find_one({"id": pid})
        if not doc:
            return None
        cid = str(doc["channel_id"])
        name = doc["name"]
        moved_cnt = int(_scheduled_posts_col.count_documents({"channel_id": cid, "category": name, "status": "pending"}))
        _scheduled_posts_col.update_many(
            {"channel_id": cid, "category": name, "status": "pending"},
            {"$set": {"category": DEFAULT_CATEGORY}},
        )
        _channel_schedules_col.delete_one({"_id": _schedule_key(cid, name)})
        _schedule_categories_col.delete_one({"id": pid})
        return {"id": pid, "channel_id": cid, "name": name, "moved_posts": moved_cnt}

    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT id, channel_id, name FROM schedule_categories WHERE id = ?",
            (pid,),
        ).fetchone()
        if not row:
            return None
        cid = str(row["channel_id"])
        name = row["name"]
        cur = conn.execute(
            "UPDATE scheduled_posts SET category = ? WHERE channel_id = ? AND category = ? AND status = 'pending'",
            (DEFAULT_CATEGORY, cid, name),
        )
        moved_cnt = cur.rowcount
        conn.execute(
            "DELETE FROM channel_category_schedules WHERE schedule_key = ?",
            (_schedule_key(cid, name),),
        )
        conn.execute("DELETE FROM schedule_categories WHERE id = ?", (pid,))
        conn.commit()
        return {"id": pid, "channel_id": cid, "name": name, "moved_posts": moved_cnt}


# ---------- scheduled posts & channel-category schedules ----------

def _schedule_dict(row) -> dict:
    d = dict(row)
    d.pop("_id", None)
    d["is_active"] = bool(d.get("is_active"))
    d["category"] = _norm_sched_cat(d.get("category"))
    return d


def _norm_post_doc(doc: Optional[dict]) -> Optional[dict]:
    cleaned = _clean_doc(doc)
    if cleaned is None:
        return None
    cleaned["category"] = _norm_sched_cat(cleaned.get("category"))
    return cleaned


def _mongo_post_query(channel_id: str, category: Optional[str] = None, status: str = "pending") -> dict:
    q = {"channel_id": str(channel_id), "status": status}
    if category is not None:
        q.update(_mongo_cat_filter(category))
    return q


def get_channel_schedule(channel_id: str, category: Optional[str] = DEFAULT_CATEGORY) -> Optional[dict]:
    _ensure_ready()
    skey = _schedule_key(channel_id, category)
    if USING_MONGO:
        doc = _channel_schedules_col.find_one({"_id": skey})
        return _schedule_dict(doc) if doc else None
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT * FROM channel_category_schedules WHERE schedule_key = ?",
            (skey,),
        ).fetchone()
        return _schedule_dict(row) if row else None


def list_all_schedules(channel_id: Optional[str] = None) -> list:
    """Return list of all (channel_id, category) schedule dicts, optionally filtered to one channel."""
    _ensure_ready()
    if USING_MONGO:
        query = {"channel_id": str(channel_id)} if channel_id is not None else {}
        return [_schedule_dict(doc) for doc in _channel_schedules_col.find(query) if doc.get("channel_id")]
    with _lock:
        conn = _get_conn()
        if channel_id is not None:
            rows = conn.execute(
                "SELECT * FROM channel_category_schedules WHERE channel_id = ?",
                (str(channel_id),),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM channel_category_schedules").fetchall()
        return [_schedule_dict(r) for r in rows]


def get_channel_schedules_map(channel_id: str) -> dict:
    """Return {category_name: schedule_dict} for a specific channel."""
    return {s["category"]: s for s in list_all_schedules(channel_id=channel_id)}


def list_channel_schedules() -> dict:
    """Backwards-compatible map {channel_id: schedule_dict} preferring DEFAULT_CATEGORY or active schedule."""
    out: dict[str, dict] = {}
    for s in list_all_schedules():
        cid = s["channel_id"]
        if cid not in out or s["category"] == DEFAULT_CATEGORY or (s["is_active"] and not out[cid]["is_active"]):
            out[cid] = s
    return out


def set_channel_schedule_interval(
    channel_id: str,
    interval_minutes: int,
    activate: bool = True,
    category: Optional[str] = DEFAULT_CATEGORY,
) -> None:
    _ensure_ready()
    cid = str(channel_id)
    cat = _norm_sched_cat(category)
    skey = _schedule_key(cid, cat)
    mins = int(interval_minutes)
    next_run = time.time() + mins * 60
    if USING_MONGO:
        _channel_schedules_col.update_one(
            {"_id": skey},
            {
                "$set": {
                    "channel_id": cid,
                    "category": cat,
                    "interval_minutes": mins,
                    "is_active": bool(activate),
                    "next_run_at": next_run,
                },
                "$setOnInsert": {"last_posted_at": None},
            },
            upsert=True,
        )
        return
    with _lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO channel_category_schedules (schedule_key, channel_id, category, interval_minutes, is_active, next_run_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(schedule_key) DO UPDATE SET
                interval_minutes = excluded.interval_minutes,
                is_active = excluded.is_active,
                next_run_at = excluded.next_run_at
            """,
            (skey, cid, cat, mins, 1 if activate else 0, next_run),
        )
        conn.commit()


def toggle_channel_schedule(channel_id: str, category: Optional[str] = DEFAULT_CATEGORY) -> bool:
    """Toggle is_active for a (channel_id, category) schedule; creates default 60m schedule if missing."""
    _ensure_ready()
    cid = str(channel_id)
    cat = _norm_sched_cat(category)
    skey = _schedule_key(cid, cat)
    now = time.time()
    if USING_MONGO:
        doc = _channel_schedules_col.find_one({"_id": skey})
        if not doc:
            _channel_schedules_col.insert_one(
                {
                    "_id": skey,
                    "channel_id": cid,
                    "category": cat,
                    "interval_minutes": 60,
                    "is_active": True,
                    "last_posted_at": None,
                    "next_run_at": now + 3600,
                }
            )
            return True

        new_state = not bool(doc.get("is_active"))
        if new_state:
            existing_next = doc.get("next_run_at")
            mins = int(doc.get("interval_minutes") or 60)
            next_run = existing_next if (existing_next and existing_next > now) else (now + mins * 60)
            _channel_schedules_col.update_one(
                {"_id": skey},
                {"$set": {"is_active": True, "next_run_at": next_run, "category": cat}},
            )
        else:
            _channel_schedules_col.update_one(
                {"_id": skey},
                {"$set": {"is_active": False, "category": cat}},
            )
        return new_state

    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT is_active, interval_minutes, next_run_at FROM channel_category_schedules WHERE schedule_key = ?",
            (skey,),
        ).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO channel_category_schedules (schedule_key, channel_id, category, interval_minutes, is_active, next_run_at)
                VALUES (?, ?, ?, 60, 1, ?)
                """,
                (skey, cid, cat, now + 3600),
            )
            conn.commit()
            return True

        new_state = not bool(row["is_active"])
        if new_state:
            existing_next = row["next_run_at"]
            next_run = existing_next if (existing_next and existing_next > now) else (now + row["interval_minutes"] * 60)
            conn.execute(
                "UPDATE channel_category_schedules SET is_active = 1, next_run_at = ? WHERE schedule_key = ?",
                (next_run, skey),
            )
        else:
            conn.execute(
                "UPDATE channel_category_schedules SET is_active = 0 WHERE schedule_key = ?",
                (skey,),
            )
        conn.commit()
        return new_state


def add_scheduled_post(
    channel_id: str,
    file_id: Optional[str],
    media_type: str,
    link: str,
    category: Optional[str] = DEFAULT_CATEGORY,
) -> int:
    """Add a post to the (channel_id, category) queue and return its new pending count."""
    _ensure_ready()
    cid = str(channel_id)
    cat = _norm_sched_cat(category)
    if USING_MONGO:
        post_id = _next_seq("scheduled_post_id")
        _scheduled_posts_col.insert_one(
            {
                "_id": post_id,
                "id": post_id,
                "channel_id": cid,
                "category": cat,
                "file_id": file_id,
                "media_type": media_type,
                "link": link,
                "status": "pending",
                "priority": 0,
                "claimed_at": None,
                "created_at": time.time(),
                "posted_at": None,
            }
        )
        return int(_scheduled_posts_col.count_documents(_mongo_post_query(cid, cat, "pending")))

    with _lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO scheduled_posts (channel_id, category, file_id, media_type, link, status, priority, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', 0, ?)
            """,
            (cid, cat, file_id, media_type, link, time.time()),
        )
        count = conn.execute(
            """
            SELECT COUNT(*) FROM scheduled_posts
            WHERE channel_id = ? AND COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
            """,
            (cid, DEFAULT_CATEGORY, cat),
        ).fetchone()[0]
        conn.commit()
        return count


def count_pending_scheduled_posts(channel_id: Optional[str] = None, category: Optional[str] = None):
    _ensure_ready()
    if USING_MONGO:
        if channel_id is not None:
            q = _mongo_post_query(str(channel_id), category=category, status="pending")
            return int(_scheduled_posts_col.count_documents(q))
        pipeline = [
            {"$match": {"status": "pending"}},
            {"$group": {"_id": "$channel_id", "cnt": {"$sum": 1}}},
        ]
        return {row["_id"]: int(row["cnt"]) for row in _scheduled_posts_col.aggregate(pipeline)}

    with _lock:
        conn = _get_conn()
        if channel_id is not None:
            if category is not None:
                cat = _norm_sched_cat(category)
                return conn.execute(
                    """
                    SELECT COUNT(*) FROM scheduled_posts
                    WHERE channel_id = ? AND COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                    """,
                    (str(channel_id), DEFAULT_CATEGORY, cat),
                ).fetchone()[0]
            return conn.execute(
                "SELECT COUNT(*) FROM scheduled_posts WHERE channel_id = ? AND status = 'pending'",
                (str(channel_id),),
            ).fetchone()[0]
        rows = conn.execute(
            """
            SELECT channel_id, COUNT(*) AS cnt
            FROM scheduled_posts
            WHERE status = 'pending'
            GROUP BY channel_id
            """
        ).fetchall()
        return {r["channel_id"]: r["cnt"] for r in rows}


def count_pending_by_category(channel_id: str) -> dict:
    """Return {category_name: pending_count} for a specific channel."""
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        pipeline = [
            {"$match": {"channel_id": cid, "status": "pending"}},
            {"$group": {"_id": "$category", "cnt": {"$sum": 1}}},
        ]
        out: dict[str, int] = {}
        for row in _scheduled_posts_col.aggregate(pipeline):
            cat = _norm_sched_cat(row.get("_id"))
            out[cat] = out.get(cat, 0) + int(row["cnt"])
        return out

    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(category, ''), ?) AS cat, COUNT(*) AS cnt
            FROM scheduled_posts
            WHERE channel_id = ? AND status = 'pending'
            GROUP BY cat
            """,
            (DEFAULT_CATEGORY, cid),
        ).fetchall()
        return {str(r["cat"]): int(r["cnt"]) for r in rows}


def clear_scheduled_posts(channel_id: str, category: Optional[str] = None) -> int:
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        q = _mongo_post_query(cid, category=category, status="pending")
        res = _scheduled_posts_col.delete_many(q)
        return int(res.deleted_count)
    with _lock:
        conn = _get_conn()
        if category is not None:
            cat = _norm_sched_cat(category)
            cur = conn.execute(
                """
                DELETE FROM scheduled_posts
                WHERE channel_id = ? AND COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                """,
                (cid, DEFAULT_CATEGORY, cat),
            )
        else:
            cur = conn.execute(
                "DELETE FROM scheduled_posts WHERE channel_id = ? AND status = 'pending'",
                (cid,),
            )
        conn.commit()
        return cur.rowcount


def recover_stale_processing_posts(max_age_seconds: int = 600) -> int:
    """Reset posts stuck in 'processing' (e.g. due to Render restart mid-send) back to 'pending'."""
    _ensure_ready()
    cutoff = time.time() - int(max_age_seconds)
    if USING_MONGO:
        res = _scheduled_posts_col.update_many(
            {"status": "processing", "claimed_at": {"$lte": cutoff}},
            {"$set": {"status": "pending", "claimed_at": None}},
        )
        return int(getattr(res, "modified_count", 0) or 0)
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            "UPDATE scheduled_posts SET status = 'pending', claimed_at = NULL WHERE status = 'processing' AND claimed_at IS NOT NULL AND claimed_at <= ?",
            (cutoff,),
        )
        conn.commit()
        return cur.rowcount


def get_due_schedules() -> list:
    """Return active (channel_id, category) schedules whose next_run_at has arrived and have >=1 pending post."""
    _ensure_ready()
    now = time.time()
    if USING_MONGO:
        candidates = list(
            _channel_schedules_col.find(
                {
                    "is_active": True,
                    "$or": [{"next_run_at": None}, {"next_run_at": {"$lte": now}}],
                }
            )
        )
        due = []
        for sched in candidates:
            cid = sched.get("channel_id")
            cat = _norm_sched_cat(sched.get("category"))
            if cid and _scheduled_posts_col.find_one(_mongo_post_query(cid, cat, "pending"), {"_id": 1}):
                due.append(_schedule_dict(sched))
        return due

    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            """
            SELECT cs.*
            FROM channel_category_schedules cs
            WHERE cs.is_active = 1
              AND (cs.next_run_at IS NULL OR cs.next_run_at <= ?)
              AND EXISTS (
                  SELECT 1 FROM scheduled_posts sp
                  WHERE sp.channel_id = cs.channel_id
                    AND COALESCE(NULLIF(sp.category, ''), ?) = COALESCE(NULLIF(cs.category, ''), ?)
                    AND sp.status = 'pending'
              )
            """,
            (now, DEFAULT_CATEGORY, DEFAULT_CATEGORY),
        ).fetchall()
        return [_schedule_dict(r) for r in rows]


def get_next_scheduled_post(channel_id: str, category: Optional[str] = None) -> Optional[dict]:
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one(
            _mongo_post_query(cid, category=category, status="pending"),
            sort=[("priority", -1), ("id", 1)],
        )
        return _norm_post_doc(doc)
    with _lock:
        conn = _get_conn()
        if category is not None:
            cat = _norm_sched_cat(category)
            row = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE channel_id = ? AND COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT 1
                """,
                (cid, DEFAULT_CATEGORY, cat),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE channel_id = ? AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT 1
                """,
                (cid,),
            ).fetchone()
        return _norm_post_doc(dict(row)) if row else None


def claim_next_scheduled_post(channel_id: str, category: Optional[str] = None) -> Optional[dict]:
    """Atomically claim the highest-priority / oldest pending post for a (channel_id, category)."""
    _ensure_ready()
    cid = str(channel_id)
    now = time.time()
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one_and_update(
            _mongo_post_query(cid, category=category, status="pending"),
            {"$set": {"status": "processing", "claimed_at": now}},
            sort=[("priority", -1), ("id", 1)],
            return_document=ReturnDocument.AFTER,
        )
        return _norm_post_doc(doc)

    with _lock:
        conn = _get_conn()
        if category is not None:
            cat = _norm_sched_cat(category)
            row = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE channel_id = ? AND COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT 1
                """,
                (cid, DEFAULT_CATEGORY, cat),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE channel_id = ? AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT 1
                """,
                (cid,),
            ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE scheduled_posts SET status = 'processing', claimed_at = ? WHERE id = ?",
            (now, row["id"]),
        )
        conn.commit()
        return _norm_post_doc(dict(row))


def count_total_pending_scheduled_posts() -> int:
    _ensure_ready()
    if USING_MONGO:
        return int(_scheduled_posts_col.count_documents({"status": "pending"}))
    with _lock:
        conn = _get_conn()
        return int(conn.execute("SELECT COUNT(*) FROM scheduled_posts WHERE status = 'pending'").fetchone()[0])


def list_pending_scheduled_posts(
    channel_id: str,
    limit: int = 5,
    offset: int = 0,
    category: Optional[str] = None,
) -> list:
    _ensure_ready()
    cid = str(channel_id)
    lim = max(1, int(limit))
    off = max(0, int(offset))
    if USING_MONGO:
        docs = list(
            _scheduled_posts_col.find(_mongo_post_query(cid, category=category, status="pending"))
            .sort([("priority", -1), ("id", 1)])
        )
        return [_norm_post_doc(d) for d in docs[off : off + lim]]
    with _lock:
        conn = _get_conn()
        if category is not None:
            cat = _norm_sched_cat(category)
            rows = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE channel_id = ? AND COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT ? OFFSET ?
                """,
                (cid, DEFAULT_CATEGORY, cat, lim, off),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE channel_id = ? AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT ? OFFSET ?
                """,
                (cid, lim, off),
            ).fetchall()
        return [_norm_post_doc(dict(r)) for r in rows]


def get_scheduled_post_by_id(post_id: int) -> Optional[dict]:
    _ensure_ready()
    pid = int(post_id)
    if USING_MONGO:
        return _norm_post_doc(_scheduled_posts_col.find_one({"id": pid}))
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM scheduled_posts WHERE id = ?", (pid,)).fetchone()
        return _norm_post_doc(dict(row)) if row else None


def claim_scheduled_post_by_id(post_id: int) -> Optional[dict]:
    """Atomically claim a specific pending post by ID so it cannot be double-posted."""
    _ensure_ready()
    pid = int(post_id)
    now = time.time()
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one_and_update(
            {"id": pid, "status": "pending"},
            {"$set": {"status": "processing", "claimed_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return _norm_post_doc(doc)
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT * FROM scheduled_posts WHERE id = ? AND status = 'pending'",
            (pid,),
        ).fetchone()
        if not row:
            return None
        conn.execute("UPDATE scheduled_posts SET status = 'processing', claimed_at = ? WHERE id = ?", (now, pid))
        conn.commit()
        return _norm_post_doc(dict(row))


def delete_scheduled_post_by_id(post_id: int) -> Optional[dict]:
    """Delete a single pending post by ID and return the deleted post record."""
    _ensure_ready()
    pid = int(post_id)
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one({"id": pid, "status": "pending"})
        if not doc:
            return None
        _scheduled_posts_col.delete_one({"id": pid, "status": "pending"})
        return _norm_post_doc(doc)
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT * FROM scheduled_posts WHERE id = ? AND status = 'pending'",
            (pid,),
        ).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM scheduled_posts WHERE id = ? AND status = 'pending'", (pid,))
        conn.commit()
        return _norm_post_doc(dict(row))


def move_scheduled_post_to_top(post_id: int) -> Optional[dict]:
    """Bump a pending queued post to the front of its (channel_id, category) queue."""
    _ensure_ready()
    pid = int(post_id)
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one({"id": pid, "status": "pending"})
        if not doc:
            return None
        cid = doc["channel_id"]
        cat = _norm_sched_cat(doc.get("category"))
        top_doc = _scheduled_posts_col.find_one(
            _mongo_post_query(cid, category=cat, status="pending"),
            sort=[("priority", -1), ("id", 1)],
        )
        max_prio = int((top_doc or {}).get("priority") or 0)
        new_prio = max_prio + 1
        _scheduled_posts_col.update_one({"id": pid, "status": "pending"}, {"$set": {"priority": new_prio}})
        doc["priority"] = new_prio
        return _norm_post_doc(doc)
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT * FROM scheduled_posts WHERE id = ? AND status = 'pending'",
            (pid,),
        ).fetchone()
        if not row:
            return None
        cid = row["channel_id"]
        cat = _norm_sched_cat(row["category"])
        max_prio = conn.execute(
            """
            SELECT COALESCE(MAX(priority), 0) FROM scheduled_posts
            WHERE channel_id = ? AND COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
            """,
            (cid, DEFAULT_CATEGORY, cat),
        ).fetchone()[0]
        new_prio = int(max_prio or 0) + 1
        conn.execute(
            "UPDATE scheduled_posts SET priority = ? WHERE id = ? AND status = 'pending'",
            (new_prio, pid),
        )
        conn.commit()
        out = dict(row)
        out["priority"] = new_prio
        return _norm_post_doc(out)


def set_all_schedules_active(active: bool, channel_id: Optional[str] = None) -> int:
    """Pause or resume all schedules (globally, or for a single channel). Returns count updated."""
    _ensure_ready()
    now = time.time()
    if USING_MONGO:
        query = {"channel_id": str(channel_id)} if channel_id is not None else {}
        scheds = list(_channel_schedules_col.find(query))
        changed = 0
        for s in scheds:
            skey = s.get("_id")
            if not skey:
                continue
            if active:
                existing_next = s.get("next_run_at")
                mins = int(s.get("interval_minutes") or 60)
                next_run = existing_next if (existing_next and existing_next > now) else (now + mins * 60)
                _channel_schedules_col.update_one(
                    {"_id": skey},
                    {"$set": {"is_active": True, "next_run_at": next_run}},
                )
            else:
                _channel_schedules_col.update_one(
                    {"_id": skey},
                    {"$set": {"is_active": False}},
                )
            changed += 1
        return changed
    with _lock:
        conn = _get_conn()
        if channel_id is not None:
            rows = conn.execute(
                "SELECT schedule_key, interval_minutes, next_run_at FROM channel_category_schedules WHERE channel_id = ?",
                (str(channel_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT schedule_key, interval_minutes, next_run_at FROM channel_category_schedules"
            ).fetchall()
        changed = 0
        for r in rows:
            skey = r["schedule_key"]
            if active:
                existing_next = r["next_run_at"]
                mins = int(r["interval_minutes"] or 60)
                next_run = existing_next if (existing_next and existing_next > now) else (now + mins * 60)
                conn.execute(
                    "UPDATE channel_category_schedules SET is_active = 1, next_run_at = ? WHERE schedule_key = ?",
                    (next_run, skey),
                )
            else:
                conn.execute(
                    "UPDATE channel_category_schedules SET is_active = 0 WHERE schedule_key = ?",
                    (skey,),
                )
            changed += 1
        conn.commit()
        return changed


def mark_scheduled_post_done(
    post_id: int,
    channel_id: str,
    ok: bool,
    category: Optional[str] = None,
    is_manual: bool = False,
) -> None:
    """Mark a queued post sent/failed and advance that (channel_id, category) schedule's next_run_at."""
    _ensure_ready()
    cid = str(channel_id)
    status = "sent" if ok else "failed"
    now = time.time()

    if category is None:
        post_doc = get_scheduled_post_by_id(int(post_id))
        cat = _norm_sched_cat((post_doc or {}).get("category"))
    else:
        cat = _norm_sched_cat(category)
    skey = _schedule_key(cid, cat)

    def _calc_next_run(prev_next, mins: int) -> float:
        step = int(mins or 60) * 60
        if not is_manual and prev_next is not None and 0 <= (now - float(prev_next)) < 300:
            return float(prev_next) + step
        return now + step

    if USING_MONGO:
        _scheduled_posts_col.update_one(
            {"id": int(post_id)},
            {"$set": {"status": status, "posted_at": now, "claimed_at": None}},
        )
        sched = _channel_schedules_col.find_one({"_id": skey})
        if sched:
            mins = int(sched.get("interval_minutes") or 60)
            next_run = _calc_next_run(sched.get("next_run_at"), mins)
            _channel_schedules_col.update_one(
                {"_id": skey},
                {"$set": {"last_posted_at": now, "next_run_at": next_run}},
            )
        return

    with _lock:
        conn = _get_conn()
        conn.execute(
            "UPDATE scheduled_posts SET status = ?, posted_at = ?, claimed_at = NULL WHERE id = ?",
            (status, now, int(post_id)),
        )
        row = conn.execute(
            "SELECT interval_minutes, next_run_at FROM channel_category_schedules WHERE schedule_key = ?",
            (skey,),
        ).fetchone()
        if row:
            next_run = _calc_next_run(row["next_run_at"], row["interval_minutes"])
            conn.execute(
                """
                UPDATE channel_category_schedules
                SET last_posted_at = ?, next_run_at = ?
                WHERE schedule_key = ?
                """,
                (now, next_run, skey),
            )
        conn.commit()


# ---------- pending record (link, media, and menu "waiting for text" state) ----------

def get_pending(admin_chat_id: int) -> Optional[dict]:
    _ensure_ready()
    cid = str(admin_chat_id)
    if USING_MONGO:
        return _clean_doc(_pending_col.find_one({"_id": cid}))
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT * FROM pending WHERE chat_id = ?",
            (cid,),
        ).fetchone()
        return dict(row) if row else None


def set_pending(admin_chat_id: int, **fields) -> None:
    """Upsert only the given fields; existing columns not passed are left untouched."""
    invalid = set(fields) - _PENDING_COLUMNS
    if invalid:
        raise ValueError(f"Invalid pending columns: {sorted(invalid)}")

    _ensure_ready()
    cid = str(admin_chat_id)
    now = time.time()
    if USING_MONGO:
        if not fields:
            _pending_col.update_one(
                {"_id": cid},
                {"$setOnInsert": {"chat_id": cid, "updated_at": now}},
                upsert=True,
            )
        else:
            update_data = {"chat_id": cid, "updated_at": now}
            update_data.update(fields)
            _pending_col.update_one(
                {"_id": cid},
                {"$set": update_data},
                upsert=True,
            )
        return

    with _lock:
        conn = _get_conn()
        if not fields:
            conn.execute(
                """
                INSERT OR IGNORE INTO pending (chat_id, updated_at)
                VALUES (?, ?)
                """,
                (cid, now),
            )
        else:
            cols = list(fields.keys())
            vals = [fields[c] for c in cols]
            col_list = ", ".join(["chat_id", *cols, "updated_at"])
            placeholders = ", ".join(["?"] * (2 + len(cols)))
            updates = ", ".join(
                [f"{c} = excluded.{c}" for c in cols] + ["updated_at = excluded.updated_at"]
            )
            conn.execute(
                f"""
                INSERT INTO pending ({col_list})
                VALUES ({placeholders})
                ON CONFLICT(chat_id) DO UPDATE SET {updates}
                """,
                [cid, *vals, now],
            )
        conn.commit()


def clear_pending(admin_chat_id: int) -> None:
    _ensure_ready()
    cid = str(admin_chat_id)
    if USING_MONGO:
        _pending_col.delete_one({"_id": cid})
        return
    with _lock:
        conn = _get_conn()
        conn.execute("DELETE FROM pending WHERE chat_id = ?", (cid,))
        conn.commit()


# ---------- post analytics (all-time / today / yesterday / 7d / 30d / per-channel) ----------

def record_post_event(
    channel_id: str,
    source: str = "direct",
    media_type: str = "photo",
    ok: bool = True,
    ts: Optional[float] = None,
) -> None:
    """Record a direct or scheduled post attempt into isolated daily & per-channel analytics."""
    try:
        _ensure_ready()
        cid = str(channel_id)
        now_ts = float(ts) if ts is not None else time.time()
        date_key = get_today_date_key(now_ts)
        src = "scheduled" if source == "scheduled" else "direct"
        mtype = media_type if media_type in ("photo", "animation", "video", "text") else "text"

        ok_i = 1 if ok else 0
        fail_i = 0 if ok else 1
        direct_ok_i = 1 if (ok and src == "direct") else 0
        sched_ok_i = 1 if (ok and src == "scheduled") else 0
        m_photo = 1 if (ok and mtype == "photo") else 0
        m_anim = 1 if (ok and mtype == "animation") else 0
        m_video = 1 if (ok and mtype == "video") else 0
        m_text = 1 if (ok and mtype == "text") else 0

        if USING_MONGO:
            inc_daily = {
                "ok_count": ok_i,
                "fail_count": fail_i,
                "direct_ok": direct_ok_i,
                "scheduled_ok": sched_ok_i,
                "media_photo": m_photo,
                "media_animation": m_anim,
                "media_video": m_video,
                "media_text": m_text,
            }
            for target_id in (date_key, "__total__"):
                _daily_stats_col.update_one(
                    {"_id": target_id},
                    {"$set": {"date_key": target_id}, "$inc": inc_daily},
                    upsert=True,
                )

            ch_inc = {"ok_count": ok_i, "fail_count": fail_i}
            if ok:
                ch_inc[f"days.{date_key}"] = 1
            _channel_stats_col.update_one(
                {"_id": cid},
                {
                    "$set": {"channel_id": cid, "last_posted_at": now_ts},
                    "$inc": ch_inc,
                },
                upsert=True,
            )
            return

        with _lock:
            conn = _get_conn()
            for target_id in (date_key, "__total__"):
                conn.execute(
                    """
                    INSERT INTO daily_stats (
                        date_key, ok_count, fail_count, direct_ok, scheduled_ok,
                        media_photo, media_animation, media_video, media_text
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(date_key) DO UPDATE SET
                        ok_count = ok_count + excluded.ok_count,
                        fail_count = fail_count + excluded.fail_count,
                        direct_ok = direct_ok + excluded.direct_ok,
                        scheduled_ok = scheduled_ok + excluded.scheduled_ok,
                        media_photo = media_photo + excluded.media_photo,
                        media_animation = media_animation + excluded.media_animation,
                        media_video = media_video + excluded.media_video,
                        media_text = media_text + excluded.media_text
                    """,
                    (target_id, ok_i, fail_i, direct_ok_i, sched_ok_i, m_photo, m_anim, m_video, m_text),
                )
            conn.execute(
                """
                INSERT INTO channel_daily_stats (channel_id, date_key, ok_count, fail_count, last_posted_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(channel_id, date_key) DO UPDATE SET
                    ok_count = ok_count + excluded.ok_count,
                    fail_count = fail_count + excluded.fail_count,
                    last_posted_at = excluded.last_posted_at
                """,
                (cid, date_key, ok_i, fail_i, now_ts),
            )
            conn.commit()
    except Exception as e:
        logger.warning(f"⚠️ PostBot analytics record error: {e}")


def get_analytics_summary() -> dict:
    """Return all-time, today, yesterday, last 7 days, last 30 days, and 7-day breakdown stats."""
    _ensure_ready()
    today_date = get_local_now().date()
    keys_30 = [(today_date - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(30)]
    today_key = keys_30[0]
    yesterday_key = keys_30[1]
    keys_7 = keys_30[:7]

    by_key: dict[str, dict] = {}
    if USING_MONGO:
        docs = _daily_stats_col.find({"_id": {"$in": ["__total__", *keys_30]}})
        for d in docs:
            dk = d.get("date_key") or d.get("_id")
            if dk:
                by_key[str(dk)] = dict(d)
    else:
        with _lock:
            conn = _get_conn()
            all_keys = ["__total__", *keys_30]
            placeholders = ",".join("?" * len(all_keys))
            rows = conn.execute(
                f"SELECT * FROM daily_stats WHERE date_key IN ({placeholders})",
                all_keys,
            ).fetchall()
            for r in rows:
                by_key[str(r["date_key"])] = dict(r)

    def _g(key: str, field: str) -> int:
        return int((by_key.get(key) or {}).get(field) or 0)

    daily_7d = []
    for k in keys_7:
        daily_7d.append(
            {
                "date_key": k,
                "ok": _g(k, "ok_count"),
                "fail": _g(k, "fail_count"),
                "direct_ok": _g(k, "direct_ok"),
                "scheduled_ok": _g(k, "scheduled_ok"),
            }
        )

    return {
        "today_key": today_key,
        "yesterday_key": yesterday_key,
        "total_ok": _g("__total__", "ok_count"),
        "total_fail": _g("__total__", "fail_count"),
        "total_direct_ok": _g("__total__", "direct_ok"),
        "total_scheduled_ok": _g("__total__", "scheduled_ok"),
        "media": {
            "photo": _g("__total__", "media_photo"),
            "animation": _g("__total__", "media_animation"),
            "video": _g("__total__", "media_video"),
            "text": _g("__total__", "media_text"),
        },
        "today_ok": _g(today_key, "ok_count"),
        "today_fail": _g(today_key, "fail_count"),
        "today_direct_ok": _g(today_key, "direct_ok"),
        "today_scheduled_ok": _g(today_key, "scheduled_ok"),
        "yesterday_ok": _g(yesterday_key, "ok_count"),
        "yesterday_direct_ok": _g(yesterday_key, "direct_ok"),
        "yesterday_scheduled_ok": _g(yesterday_key, "scheduled_ok"),
        "last_7d_ok": sum(_g(k, "ok_count") for k in keys_7),
        "last_7d_direct_ok": sum(_g(k, "direct_ok") for k in keys_7),
        "last_7d_scheduled_ok": sum(_g(k, "scheduled_ok") for k in keys_7),
        "last_30d_ok": sum(_g(k, "ok_count") for k in keys_30),
        "last_30d_direct_ok": sum(_g(k, "direct_ok") for k in keys_30),
        "last_30d_scheduled_ok": sum(_g(k, "scheduled_ok") for k in keys_30),
        "daily_7d": daily_7d,
    }


def get_channel_analytics() -> list:
    """Return per-channel analytics sorted by total successful posts descending."""
    _ensure_ready()
    today_date = get_local_now().date()
    today_key = today_date.strftime("%Y-%m-%d")
    keys_7 = {(today_date - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)}

    results: list[dict] = []
    if USING_MONGO:
        for d in _channel_stats_col.find({}):
            cid = str(d.get("channel_id") or d.get("_id") or "")
            if not cid:
                continue
            days_map = d.get("days") if isinstance(d.get("days"), dict) else {}
            today_ok = int(days_map.get(today_key) or 0)
            last_7d_ok = sum(int(days_map.get(k) or 0) for k in keys_7)
            results.append(
                {
                    "channel_id": cid,
                    "total_ok": int(d.get("ok_count") or 0),
                    "total_fail": int(d.get("fail_count") or 0),
                    "today_ok": today_ok,
                    "last_7d_ok": last_7d_ok,
                    "last_posted_at": d.get("last_posted_at"),
                }
            )
    else:
        with _lock:
            conn = _get_conn()
            rows = conn.execute(
                "SELECT channel_id, date_key, ok_count, fail_count, last_posted_at FROM channel_daily_stats"
            ).fetchall()
            agg: dict[str, dict] = {}
            for r in rows:
                cid = str(r["channel_id"])
                dk = str(r["date_key"])
                entry = agg.setdefault(
                    cid,
                    {
                        "channel_id": cid,
                        "total_ok": 0,
                        "total_fail": 0,
                        "today_ok": 0,
                        "last_7d_ok": 0,
                        "last_posted_at": None,
                    },
                )
                ok_v = int(r["ok_count"] or 0)
                fail_v = int(r["fail_count"] or 0)
                entry["total_ok"] += ok_v
                entry["total_fail"] += fail_v
                if dk == today_key:
                    entry["today_ok"] += ok_v
                if dk in keys_7:
                    entry["last_7d_ok"] += ok_v
                lp = r["last_posted_at"]
                if lp is not None and (entry["last_posted_at"] is None or lp > entry["last_posted_at"]):
                    entry["last_posted_at"] = lp
            results = list(agg.values())

    results.sort(key=lambda x: (-x["total_ok"], -x["today_ok"], x["channel_id"]))
    return results
