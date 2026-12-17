from __future__ import annotations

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
_detected_channels_col = None
_counters_col = None
_mongo_initialized = False


def _scrub_mongo_err(err) -> str:
    return re.sub(r"://([^:/@\s]+):([^\s/'\"]+)@", r"://\1:***@", str(err))


def init_db() -> None:
    """Initialize shared MongoDB connection with isolated `postbot_*` collections (SQLite fallback if no MONGO_URL)."""
    global USING_MONGO, _mongo_client, _mongo_db, _mongo_initialized
    global _settings_col, _categories_col, _channels_col, _pending_col
    global _channel_schedules_col, _scheduled_posts_col, _detected_channels_col, _counters_col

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
                _detected_channels_col = _mongo_db["postbot_detected_channels"]
                _counters_col = _mongo_db["postbot_counters"]

                USING_MONGO = True
                logger.info(
                    f"✅ Post Bot MongoDB ready (db={MONGO_DB_NAME}, prefix=postbot_* — channels isolated)."
                )
                # Best-effort index creation (non-fatal if Atlas is temporarily slow at boot)
                try:
                    _categories_col.create_index("name", unique=True, background=True)
                    _categories_col.create_index("id", unique=True, background=True)
                    _channels_col.create_index("category", background=True)
                    _channels_col.create_index("added_at", background=True)
                    _scheduled_posts_col.create_index(
                        [("channel_id", 1), ("status", 1), ("id", 1)],
                        background=True,
                    )
                    _scheduled_posts_col.create_index("id", unique=True, background=True)
                    _channel_schedules_col.create_index(
                        [("is_active", 1), ("next_run_at", 1)],
                        background=True,
                    )
                except Exception as idx_err:
                    logger.warning(f"⚠️ Post Bot MongoDB index creation skipped: {_scrub_mongo_err(idx_err)}")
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
    updated_at REAL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS channel_schedules (
    channel_id TEXT PRIMARY KEY,
    interval_minutes INTEGER NOT NULL DEFAULT 60,
    is_active INTEGER NOT NULL DEFAULT 1,
    last_posted_at REAL,
    next_run_at REAL
);

CREATE TABLE IF NOT EXISTS scheduled_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id TEXT NOT NULL,
    file_id TEXT,
    media_type TEXT,
    link TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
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
"""


def _get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.executescript(_SCHEMA_SQL)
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


# ---------- scheduled posts & channel schedules ----------

def _schedule_dict(row) -> dict:
    d = dict(row)
    d.pop("_id", None)
    d["is_active"] = bool(d.get("is_active"))
    return d


def get_channel_schedule(channel_id: str) -> Optional[dict]:
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        doc = _channel_schedules_col.find_one({"_id": cid})
        return _schedule_dict(doc) if doc else None
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT * FROM channel_schedules WHERE channel_id = ?",
            (cid,),
        ).fetchone()
        return _schedule_dict(row) if row else None


def list_channel_schedules() -> dict:
    """Return {channel_id: schedule_dict}."""
    _ensure_ready()
    if USING_MONGO:
        return {
            doc["channel_id"]: _schedule_dict(doc)
            for doc in _channel_schedules_col.find({})
            if doc.get("channel_id")
        }
    with _lock:
        conn = _get_conn()
        rows = conn.execute("SELECT * FROM channel_schedules").fetchall()
        return {r["channel_id"]: _schedule_dict(r) for r in rows}


def set_channel_schedule_interval(channel_id: str, interval_minutes: int, activate: bool = True) -> None:
    _ensure_ready()
    cid = str(channel_id)
    mins = int(interval_minutes)
    next_run = time.time() + mins * 60
    if USING_MONGO:
        _channel_schedules_col.update_one(
            {"_id": cid},
            {
                "$set": {
                    "channel_id": cid,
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
            INSERT INTO channel_schedules (channel_id, interval_minutes, is_active, next_run_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET
                interval_minutes = excluded.interval_minutes,
                is_active = excluded.is_active,
                next_run_at = excluded.next_run_at
            """,
            (cid, mins, 1 if activate else 0, next_run),
        )
        conn.commit()


def toggle_channel_schedule(channel_id: str) -> bool:
    """Toggle is_active for a channel schedule; creates default 60m schedule if missing. Returns new is_active."""
    _ensure_ready()
    cid = str(channel_id)
    now = time.time()
    if USING_MONGO:
        doc = _channel_schedules_col.find_one({"_id": cid})
        if not doc:
            _channel_schedules_col.insert_one(
                {
                    "_id": cid,
                    "channel_id": cid,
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
                {"_id": cid},
                {"$set": {"is_active": True, "next_run_at": next_run}},
            )
        else:
            _channel_schedules_col.update_one(
                {"_id": cid},
                {"$set": {"is_active": False}},
            )
        return new_state

    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT is_active, interval_minutes, next_run_at FROM channel_schedules WHERE channel_id = ?",
            (cid,),
        ).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO channel_schedules (channel_id, interval_minutes, is_active, next_run_at)
                VALUES (?, 60, 1, ?)
                """,
                (cid, now + 3600),
            )
            conn.commit()
            return True

        new_state = not bool(row["is_active"])
        if new_state:
            existing_next = row["next_run_at"]
            next_run = existing_next if (existing_next and existing_next > now) else (now + row["interval_minutes"] * 60)
            conn.execute(
                "UPDATE channel_schedules SET is_active = 1, next_run_at = ? WHERE channel_id = ?",
                (next_run, cid),
            )
        else:
            conn.execute(
                "UPDATE channel_schedules SET is_active = 0 WHERE channel_id = ?",
                (cid,),
            )
        conn.commit()
        return new_state


def add_scheduled_post(channel_id: str, file_id: Optional[str], media_type: str, link: str) -> int:
    """Add a post to the channel's queue and return the new pending count for that channel."""
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        post_id = _next_seq("scheduled_post_id")
        _scheduled_posts_col.insert_one(
            {
                "_id": post_id,
                "id": post_id,
                "channel_id": cid,
                "file_id": file_id,
                "media_type": media_type,
                "link": link,
                "status": "pending",
                "created_at": time.time(),
                "posted_at": None,
            }
        )
        return int(_scheduled_posts_col.count_documents({"channel_id": cid, "status": "pending"}))

    with _lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO scheduled_posts (channel_id, file_id, media_type, link, status, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?)
            """,
            (cid, file_id, media_type, link, time.time()),
        )
        count = conn.execute(
            "SELECT COUNT(*) FROM scheduled_posts WHERE channel_id = ? AND status = 'pending'",
            (cid,),
        ).fetchone()[0]
        conn.commit()
        return count


def count_pending_scheduled_posts(channel_id: Optional[str] = None):
    _ensure_ready()
    if USING_MONGO:
        if channel_id is not None:
            return int(_scheduled_posts_col.count_documents({"channel_id": str(channel_id), "status": "pending"}))
        pipeline = [
            {"$match": {"status": "pending"}},
            {"$group": {"_id": "$channel_id", "cnt": {"$sum": 1}}},
        ]
        return {row["_id"]: int(row["cnt"]) for row in _scheduled_posts_col.aggregate(pipeline)}

    with _lock:
        conn = _get_conn()
        if channel_id is not None:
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


def clear_scheduled_posts(channel_id: str) -> int:
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        res = _scheduled_posts_col.delete_many({"channel_id": cid, "status": "pending"})
        return int(res.deleted_count)
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            "DELETE FROM scheduled_posts WHERE channel_id = ? AND status = 'pending'",
            (cid,),
        )
        conn.commit()
        return cur.rowcount


def get_due_schedules() -> list:
    """Return active channel schedules whose next_run_at has arrived and have at least 1 pending post."""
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
            if cid and _scheduled_posts_col.find_one({"channel_id": cid, "status": "pending"}, {"_id": 1}):
                due.append(_schedule_dict(sched))
        return due

    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            """
            SELECT cs.*
            FROM channel_schedules cs
            WHERE cs.is_active = 1
              AND (cs.next_run_at IS NULL OR cs.next_run_at <= ?)
              AND EXISTS (
                  SELECT 1 FROM scheduled_posts sp
                  WHERE sp.channel_id = cs.channel_id AND sp.status = 'pending'
              )
            """,
            (now,),
        ).fetchall()
        return [_schedule_dict(r) for r in rows]


def get_next_scheduled_post(channel_id: str) -> Optional[dict]:
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one(
            {"channel_id": cid, "status": "pending"},
            sort=[("id", 1)],
        )
        return _clean_doc(doc)
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT * FROM scheduled_posts
            WHERE channel_id = ? AND status = 'pending'
            ORDER BY id ASC
            LIMIT 1
            """,
            (cid,),
        ).fetchone()
        return dict(row) if row else None


def claim_next_scheduled_post(channel_id: str) -> Optional[dict]:
    """Atomically claim the oldest pending post for a channel so concurrent runs never double-post."""
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one_and_update(
            {"channel_id": cid, "status": "pending"},
            {"$set": {"status": "processing"}},
            sort=[("id", 1)],
            return_document=ReturnDocument.AFTER,
        )
        return _clean_doc(doc)

    with _lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT * FROM scheduled_posts
            WHERE channel_id = ? AND status = 'pending'
            ORDER BY id ASC
            LIMIT 1
            """,
            (cid,),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE scheduled_posts SET status = 'processing' WHERE id = ?",
            (row["id"],),
        )
        conn.commit()
        return dict(row)


def mark_scheduled_post_done(post_id: int, channel_id: str, ok: bool) -> None:
    """Mark a queued post sent/failed and advance the channel schedule's next_run_at."""
    _ensure_ready()
    cid = str(channel_id)
    status = "sent" if ok else "failed"
    now = time.time()
    if USING_MONGO:
        _scheduled_posts_col.update_one(
            {"id": int(post_id)},
            {"$set": {"status": status, "posted_at": now}},
        )
        sched = _channel_schedules_col.find_one({"_id": cid})
        if sched:
            mins = int(sched.get("interval_minutes") or 60)
            _channel_schedules_col.update_one(
                {"_id": cid},
                {"$set": {"last_posted_at": now, "next_run_at": now + mins * 60}},
            )
        return

    with _lock:
        conn = _get_conn()
        conn.execute(
            "UPDATE scheduled_posts SET status = ?, posted_at = ? WHERE id = ?",
            (status, now, int(post_id)),
        )
        row = conn.execute(
            "SELECT interval_minutes FROM channel_schedules WHERE channel_id = ?",
            (cid,),
        ).fetchone()
        if row:
            next_run = now + row["interval_minutes"] * 60
            conn.execute(
                """
                UPDATE channel_schedules
                SET last_posted_at = ?, next_run_at = ?
                WHERE channel_id = ?
                """,
                (now, next_run, cid),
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
