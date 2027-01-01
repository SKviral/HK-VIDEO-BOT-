from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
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
QUALITY_HIGH = "high"
QUALITY_MEDIUM = "medium"
QUALITY_LOW = "low"
QUALITIES = (QUALITY_HIGH, QUALITY_MEDIUM, QUALITY_LOW)
DEFAULT_QUALITY = QUALITY_MEDIUM

_MIGRATION_V2_KEY = "__migrated_cat_quality_v2"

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
    "schedule_quality",
    "filter_channel_id",
    "filter_temp_old",
}

# ── Isolated MongoDB collections (never touches Shortener Bot or Approve Bot channels/data) ──
USING_MONGO = False
_mongo_client = None
_mongo_db = None
_settings_col = None
_categories_col = None
_channels_col = None
_pending_col = None
_channel_schedules_col = None      # legacy backup (read-only during one-time migration)
_category_schedules_col = None     # active (category, quality) schedules
_scheduled_posts_col = None
_detected_channels_col = None
_channel_filters_col = None
_counters_col = None
_daily_stats_col = None
_channel_stats_col = None
_mongo_initialized = False


def norm_category(category: Optional[str]) -> str:
    return (category or "").strip() or DEFAULT_CATEGORY


def norm_quality(quality: Optional[str]) -> str:
    raw = (quality or "").strip().lower()
    if raw in ("high", "h"):
        return QUALITY_HIGH
    if raw in ("low", "l"):
        return QUALITY_LOW
    if raw in ("medium", "med", "m"):
        return QUALITY_MEDIUM
    return DEFAULT_QUALITY


def _cat_schedule_key(category: Optional[str], quality: Optional[str] = DEFAULT_QUALITY) -> str:
    return f"{norm_category(category)}::{norm_quality(quality)}"


def _mongo_cat_filter(category: str) -> dict:
    cat = norm_category(category)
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


def _mongo_quality_filter(quality: str) -> dict:
    q = norm_quality(quality)
    if q == DEFAULT_QUALITY:
        return {
            "$or": [
                {"quality": DEFAULT_QUALITY},
                {"quality": ""},
                {"quality": None},
                {"quality": {"$exists": False}},
            ]
        }
    return {"quality": q}


def _mongo_post_query(
    category: Optional[str] = None,
    quality: Optional[str] = None,
    status: str = "pending",
) -> dict:
    clauses: list[dict] = [{"status": status}]
    if category is not None:
        clauses.append(_mongo_cat_filter(category))
    if quality is not None:
        clauses.append(_mongo_quality_filter(quality))
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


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


def _migrate_v2_mongo() -> None:
    """
    One-time non-destructive migration from old per-channel queues/schedules into
    Category x Quality (Medium) queues/schedules.
    - All existing pending/processing scheduled posts keep their exact id/media/link/priority
      and move to their channel's Category under quality='medium'.
    - Existing active/paused schedules from `postbot_channel_schedules` are copied into
      `postbot_category_schedules` under `(category, 'medium')`; the old collection is preserved untouched.
    """
    try:
        flag = _settings_col.find_one({"_id": _MIGRATION_V2_KEY})
        if flag and flag.get("value") == "1":
            return

        ch_to_cat: dict[str, str] = {}
        for ch in _channels_col.find({}):
            cid = str(ch.get("chat_id") or ch.get("_id") or "")
            if cid:
                ch_to_cat[cid] = norm_category(ch.get("category"))

        known_cats = {DEFAULT_CATEGORY}
        for c in _categories_col.find({}):
            if c.get("name"):
                known_cats.add(str(c["name"]))

        # 1. Migrate pending/processing queued posts -> (channel's category, quality='medium')
        migrated_posts = 0
        for post in list(_scheduled_posts_col.find({"status": {"$in": ["pending", "processing"]}})):
            if post.get("migrated_v2"):
                continue
            cid = str(post.get("channel_id") or "")
            raw_cat = (post.get("category") or "").strip()
            if cid and cid in ch_to_cat:
                target_cat = ch_to_cat[cid]
            elif raw_cat in known_cats:
                target_cat = raw_cat
            else:
                target_cat = DEFAULT_CATEGORY
            target_q = norm_quality(post.get("quality"))
            _scheduled_posts_col.update_one(
                {"_id": post["_id"]},
                {"$set": {"category": target_cat, "quality": target_q, "migrated_v2": True}},
            )
            migrated_posts += 1

        # 2. Migrate legacy schedules -> (category, 'medium') in postbot_category_schedules
        best_by_cat: dict[str, dict] = {}
        for sc in list(_channel_schedules_col.find({})):
            cid = str(sc.get("channel_id") or sc.get("_id") or "")
            if not cid:
                continue
            target_cat = ch_to_cat.get(cid, DEFAULT_CATEGORY)
            cand = {
                "category": target_cat,
                "quality": QUALITY_MEDIUM,
                "interval_minutes": int(sc.get("interval_minutes") or 60),
                "is_active": bool(sc.get("is_active")),
                "last_posted_at": sc.get("last_posted_at"),
                "next_run_at": sc.get("next_run_at"),
            }
            prev = best_by_cat.get(target_cat)
            if prev is None:
                best_by_cat[target_cat] = cand
            elif cand["is_active"] and not prev["is_active"]:
                best_by_cat[target_cat] = cand
            elif cand["is_active"] == prev["is_active"]:
                p_next = prev.get("next_run_at") or float("inf")
                c_next = cand.get("next_run_at") or float("inf")
                if c_next < p_next:
                    best_by_cat[target_cat] = cand

        migrated_scheds = 0
        for cat_name, sc in best_by_cat.items():
            skey = _cat_schedule_key(cat_name, QUALITY_MEDIUM)
            if not _category_schedules_col.find_one({"_id": skey}):
                _category_schedules_col.insert_one({"_id": skey, **sc})
                migrated_scheds += 1

        _settings_col.update_one(
            {"_id": _MIGRATION_V2_KEY},
            {"$set": {"key": _MIGRATION_V2_KEY, "value": "1"}},
            upsert=True,
        )
        if migrated_posts or migrated_scheds:
            logger.info(
                f"✅ Post Bot v2 migration completed (MongoDB): {migrated_posts} posts & {migrated_scheds} schedules -> Category/Medium."
            )
    except Exception as err:
        logger.warning(f"⚠️ Post Bot MongoDB v2 migration skipped/deferred: {_scrub_mongo_err(err)}")


def init_db() -> None:
    """Initialize shared MongoDB connection with isolated `postbot_*` collections (SQLite fallback if no MONGO_URL)."""
    global USING_MONGO, _mongo_client, _mongo_db, _mongo_initialized
    global _settings_col, _categories_col, _channels_col, _pending_col
    global _channel_schedules_col, _category_schedules_col, _scheduled_posts_col
    global _detected_channels_col, _channel_filters_col, _counters_col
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
                _category_schedules_col = _mongo_db["postbot_category_schedules"]
                _scheduled_posts_col = _mongo_db["postbot_scheduled_posts"]
                _detected_channels_col = _mongo_db["postbot_detected_channels"]
                _channel_filters_col = _mongo_db["postbot_channel_filters"]
                _counters_col = _mongo_db["postbot_counters"]
                _daily_stats_col = _mongo_db["postbot_daily_stats"]
                _channel_stats_col = _mongo_db["postbot_channel_stats"]

                USING_MONGO = True
                logger.info(
                    f"✅ Post Bot MongoDB ready (db={MONGO_DB_NAME}, prefix=postbot_* — channels isolated)."
                )
                # Best-effort index creation + safe v2 migration
                try:
                    _categories_col.create_index("name", unique=True, background=True)
                    _categories_col.create_index("id", unique=True, background=True)
                    _channels_col.create_index("category", background=True)
                    _channels_col.create_index("added_at", background=True)
                    _scheduled_posts_col.create_index(
                        [("category", 1), ("quality", 1), ("status", 1), ("priority", -1), ("id", 1)],
                        background=True,
                    )
                    _scheduled_posts_col.create_index("id", unique=True, background=True)
                    _category_schedules_col.create_index(
                        [("is_active", 1), ("next_run_at", 1)],
                        background=True,
                    )
                    _category_schedules_col.create_index("category", background=True)
                    _scheduled_posts_col.update_many(
                        {"priority": {"$exists": False}},
                        {"$set": {"priority": 0}},
                    )
                except Exception as idx_err:
                    logger.warning(f"⚠️ Post Bot MongoDB index creation skipped: {_scrub_mongo_err(idx_err)}")
                _migrate_v2_mongo()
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
    schedule_quality TEXT,
    filter_channel_id TEXT,
    filter_temp_old TEXT,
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

CREATE TABLE IF NOT EXISTS category_schedules (
    schedule_key TEXT PRIMARY KEY,
    category TEXT NOT NULL DEFAULT '{DEFAULT_CATEGORY}',
    quality TEXT NOT NULL DEFAULT '{DEFAULT_QUALITY}',
    interval_minutes INTEGER NOT NULL DEFAULT 60,
    is_active INTEGER NOT NULL DEFAULT 1,
    last_posted_at REAL,
    next_run_at REAL
);

CREATE TABLE IF NOT EXISTS scheduled_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '{DEFAULT_CATEGORY}',
    quality TEXT NOT NULL DEFAULT '{DEFAULT_QUALITY}',
    file_id TEXT,
    media_type TEXT,
    link TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    priority INTEGER NOT NULL DEFAULT 0,
    claimed_at REAL,
    created_at REAL DEFAULT (strftime('%s','now')),
    posted_at REAL
);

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

CREATE TABLE IF NOT EXISTS channel_filters (
    channel_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    old_header TEXT DEFAULT '',
    new_header TEXT DEFAULT '',
    old_footer TEXT DEFAULT '',
    new_footer TEXT DEFAULT '',
    replace_rules_json TEXT DEFAULT '[]',
    updated_at REAL DEFAULT (strftime('%s','now'))
);
"""


def _migrate_v2_sqlite(conn: sqlite3.Connection) -> None:
    flag = conn.execute("SELECT value FROM settings WHERE key = ?", (_MIGRATION_V2_KEY,)).fetchone()
    if flag and flag["value"] == "1":
        return

    ch_to_cat = {
        str(r["chat_id"]): norm_category(r["category"])
        for r in conn.execute("SELECT chat_id, category FROM channels").fetchall()
    }
    known_cats = {DEFAULT_CATEGORY} | {
        str(r["name"]) for r in conn.execute("SELECT name FROM categories").fetchall() if r["name"]
    }

    # 1. Migrate pending/processing scheduled_posts to channel's Category + quality='medium'
    rows = conn.execute(
        "SELECT id, channel_id, category, quality FROM scheduled_posts WHERE status IN ('pending', 'processing')"
    ).fetchall()
    for r in rows:
        cid = str(r["channel_id"] or "")
        raw_cat = (r["category"] or "").strip()
        if cid and cid in ch_to_cat:
            target_cat = ch_to_cat[cid]
        elif raw_cat in known_cats:
            target_cat = raw_cat
        else:
            target_cat = DEFAULT_CATEGORY
        target_q = norm_quality(r["quality"])
        conn.execute(
            "UPDATE scheduled_posts SET category = ?, quality = ? WHERE id = ?",
            (target_cat, target_q, r["id"]),
        )

    # 2. Migrate legacy schedules from channel_category_schedules + channel_schedules -> category_schedules (Medium)
    legacy_scheds = []
    for r in conn.execute("SELECT channel_id, interval_minutes, is_active, last_posted_at, next_run_at FROM channel_category_schedules").fetchall():
        legacy_scheds.append(dict(r))
    for r in conn.execute("SELECT channel_id, interval_minutes, is_active, last_posted_at, next_run_at FROM channel_schedules").fetchall():
        legacy_scheds.append(dict(r))

    best_by_cat: dict[str, dict] = {}
    for sc in legacy_scheds:
        cid = str(sc.get("channel_id") or "")
        if not cid:
            continue
        target_cat = ch_to_cat.get(cid, DEFAULT_CATEGORY)
        cand = {
            "category": target_cat,
            "quality": QUALITY_MEDIUM,
            "interval_minutes": int(sc.get("interval_minutes") or 60),
            "is_active": 1 if sc.get("is_active") else 0,
            "last_posted_at": sc.get("last_posted_at"),
            "next_run_at": sc.get("next_run_at"),
        }
        prev = best_by_cat.get(target_cat)
        if prev is None or (cand["is_active"] and not prev["is_active"]):
            best_by_cat[target_cat] = cand
        elif cand["is_active"] == prev["is_active"]:
            if (cand.get("next_run_at") or float("inf")) < (prev.get("next_run_at") or float("inf")):
                best_by_cat[target_cat] = cand

    for cat_name, sc in best_by_cat.items():
        skey = _cat_schedule_key(cat_name, QUALITY_MEDIUM)
        conn.execute(
            """
            INSERT OR IGNORE INTO category_schedules
                (schedule_key, category, quality, interval_minutes, is_active, last_posted_at, next_run_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                skey,
                sc["category"],
                sc["quality"],
                sc["interval_minutes"],
                sc["is_active"],
                sc["last_posted_at"],
                sc["next_run_at"],
            ),
        )

    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, '1') ON CONFLICT(key) DO UPDATE SET value = '1'",
        (_MIGRATION_V2_KEY,),
    )


def _get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.executescript(_SCHEMA_SQL)
        sp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(scheduled_posts)").fetchall()}
        if "priority" not in sp_cols:
            conn.execute("ALTER TABLE scheduled_posts ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")
        if "category" not in sp_cols:
            conn.execute(f"ALTER TABLE scheduled_posts ADD COLUMN category TEXT NOT NULL DEFAULT '{DEFAULT_CATEGORY}'")
        if "quality" not in sp_cols:
            conn.execute(f"ALTER TABLE scheduled_posts ADD COLUMN quality TEXT NOT NULL DEFAULT '{DEFAULT_QUALITY}'")
        if "claimed_at" not in sp_cols:
            conn.execute("ALTER TABLE scheduled_posts ADD COLUMN claimed_at REAL")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_scheduled_posts_cat_qual_status ON scheduled_posts (category, quality, status, priority, id)"
        )
        p_cols = {r["name"] for r in conn.execute("PRAGMA table_info(pending)").fetchall()}
        if "schedule_category" not in p_cols:
            conn.execute("ALTER TABLE pending ADD COLUMN schedule_category TEXT")
        if "schedule_quality" not in p_cols:
            conn.execute("ALTER TABLE pending ADD COLUMN schedule_quality TEXT")
        if "filter_channel_id" not in p_cols:
            conn.execute("ALTER TABLE pending ADD COLUMN filter_channel_id TEXT")
        if "filter_temp_old" not in p_cols:
            conn.execute("ALTER TABLE pending ADD COLUMN filter_temp_old TEXT")
        _migrate_v2_sqlite(conn)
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
            if doc.get("key") is not None
            and not str(doc["key"]).startswith("__")
            and doc.get("value") is not None
        }
    with _lock:
        conn = _get_conn()
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {
            r["key"]: r["value"]
            for r in rows
            if r["value"] is not None and not str(r["key"]).startswith("__")
        }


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


# ---------- categories (unified for direct posting, channels & scheduled queues) ----------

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
    cid = int(cat_id)
    if cid == 0:
        return {"id": 0, "name": DEFAULT_CATEGORY}
    if USING_MONGO:
        doc = _categories_col.find_one({"id": cid}, {"_id": 0, "id": 1, "name": 1})
        return {"id": int(doc["id"]), "name": doc["name"]} if doc else None
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT id, name FROM categories WHERE id = ?", (cid,)).fetchone()
        return dict(row) if row else None


def get_category_id(category_name: Optional[str]) -> int:
    """Resolve category name to its integer ID (0 for DEFAULT_CATEGORY)."""
    cat = norm_category(category_name)
    if cat == DEFAULT_CATEGORY:
        return 0
    _ensure_ready()
    if USING_MONGO:
        doc = _categories_col.find_one({"name": cat}, {"_id": 0, "id": 1})
        return int(doc["id"]) if doc else 0
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT id FROM categories WHERE name = ?", (cat,)).fetchone()
        return int(row["id"]) if row else 0


def add_category(name: str) -> Optional[dict]:
    """Create a category (or return existing). Returns {'id': int, 'name': str, 'existed': bool}."""
    _ensure_ready()
    clean_name = (name or "").strip()
    if not clean_name:
        return None
    if clean_name == DEFAULT_CATEGORY:
        return {"id": 0, "name": DEFAULT_CATEGORY, "existed": True}
    if USING_MONGO:
        existing = _categories_col.find_one({"name": clean_name})
        if existing:
            return {"id": int(existing["id"]), "name": existing["name"], "existed": True}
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
            return {"id": cat_id, "name": clean_name, "existed": False}
        except DuplicateKeyError:
            existing = _categories_col.find_one({"name": clean_name})
            if existing:
                return {"id": int(existing["id"]), "name": existing["name"], "existed": True}
            return None
    with _lock:
        conn = _get_conn()
        existing = conn.execute("SELECT id, name FROM categories WHERE name = ?", (clean_name,)).fetchone()
        if existing:
            return {"id": int(existing["id"]), "name": existing["name"], "existed": True}
        cur = conn.execute("INSERT INTO categories (name) VALUES (?)", (clean_name,))
        conn.commit()
        return {"id": int(cur.lastrowid), "name": clean_name, "existed": False}


def remove_category(cat_id: int) -> Optional[dict]:
    """Delete a category by id; safely move its channels & pending posts back to DEFAULT_CATEGORY."""
    _ensure_ready()
    cid = int(cat_id)
    if cid == 0:
        return None
    if USING_MONGO:
        doc = _categories_col.find_one({"id": cid})
        if not doc:
            return None
        name = doc["name"]
        moved_ch = int(_channels_col.count_documents({"category": name}))
        moved_posts = int(_scheduled_posts_col.count_documents({"category": name, "status": "pending"}))
        _channels_col.update_many({"category": name}, {"$set": {"category": DEFAULT_CATEGORY}})
        _scheduled_posts_col.update_many(
            {"category": name, "status": "pending"},
            {"$set": {"category": DEFAULT_CATEGORY}},
        )
        _category_schedules_col.delete_many({"category": name})
        _categories_col.delete_one({"id": cid})
        return {"name": name, "moved_channels": moved_ch, "moved_posts": moved_posts}
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT name FROM categories WHERE id = ?", (cid,)).fetchone()
        if not row:
            return None
        name = row["name"]
        c1 = conn.execute("UPDATE channels SET category = ? WHERE category = ?", (DEFAULT_CATEGORY, name))
        c2 = conn.execute(
            "UPDATE scheduled_posts SET category = ? WHERE category = ? AND status = 'pending'",
            (DEFAULT_CATEGORY, name),
        )
        conn.execute("DELETE FROM category_schedules WHERE category = ?", (name,))
        conn.execute("DELETE FROM categories WHERE id = ?", (cid,))
        conn.commit()
        return {"name": name, "moved_channels": c1.rowcount, "moved_posts": c2.rowcount}


# ---------- channels (each channel belongs to strictly ONE category) ----------

def _norm_channel(doc: dict) -> dict:
    return {
        "chat_id": str(doc["chat_id"]),
        "title": doc.get("title") or "",
        "category": norm_category(doc.get("category")),
    }


def list_channels(category: Optional[str] = None) -> list:
    _ensure_ready()
    if USING_MONGO:
        if category is None:
            query = {}
        else:
            query = _mongo_cat_filter(category)
        docs = _channels_col.find(query).sort([("added_at", 1), ("_id", 1)])
        return [_norm_channel(d) for d in docs]

    with _lock:
        conn = _get_conn()
        if category is not None:
            cat = norm_category(category)
            rows = conn.execute(
                """
                SELECT chat_id, title, COALESCE(NULLIF(category, ''), ?) AS category
                FROM channels
                WHERE COALESCE(NULLIF(category, ''), ?) = ?
                ORDER BY added_at ASC, rowid ASC
                """,
                (DEFAULT_CATEGORY, DEFAULT_CATEGORY, cat),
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


def set_channel_category(chat_id: str, category: str) -> None:
    """Move a saved channel into a single target category."""
    _ensure_ready()
    cid = str(chat_id)
    cat = norm_category(category)
    if USING_MONGO:
        _channels_col.update_one({"_id": cid}, {"$set": {"category": cat}})
        return
    with _lock:
        conn = _get_conn()
        conn.execute("UPDATE channels SET category = ? WHERE chat_id = ?", (cat, cid))
        conn.commit()


def add_channel(chat_id: str, title: str = "", category: str = DEFAULT_CATEGORY) -> None:
    _ensure_ready()
    cid = str(chat_id)
    cat = norm_category(category)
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


# ---------- category x quality schedules & queues ----------

def _schedule_dict(row) -> dict:
    d = dict(row)
    d.pop("_id", None)
    d["is_active"] = bool(d.get("is_active"))
    d["category"] = norm_category(d.get("category"))
    d["quality"] = norm_quality(d.get("quality"))
    return d


def _norm_post_doc(doc: Optional[dict]) -> Optional[dict]:
    cleaned = _clean_doc(doc)
    if cleaned is None:
        return None
    cleaned["category"] = norm_category(cleaned.get("category"))
    cleaned["quality"] = norm_quality(cleaned.get("quality"))
    return cleaned


def get_category_schedule(category: str, quality: str = DEFAULT_QUALITY) -> Optional[dict]:
    _ensure_ready()
    skey = _cat_schedule_key(category, quality)
    if USING_MONGO:
        doc = _category_schedules_col.find_one({"_id": skey})
        return _schedule_dict(doc) if doc else None
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT * FROM category_schedules WHERE schedule_key = ?",
            (skey,),
        ).fetchone()
        return _schedule_dict(row) if row else None


def list_all_category_schedules(category: Optional[str] = None) -> list:
    """Return list of all (category, quality) schedule dicts, optionally filtered to one category."""
    _ensure_ready()
    if USING_MONGO:
        query = _mongo_cat_filter(category) if category is not None else {}
        return [_schedule_dict(doc) for doc in _category_schedules_col.find(query)]
    with _lock:
        conn = _get_conn()
        if category is not None:
            cat = norm_category(category)
            rows = conn.execute(
                "SELECT * FROM category_schedules WHERE COALESCE(NULLIF(category, ''), ?) = ?",
                (DEFAULT_CATEGORY, cat),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM category_schedules").fetchall()
        return [_schedule_dict(r) for r in rows]


def get_category_schedules_map(category: str) -> dict:
    """Return {quality: schedule_dict} for a specific category."""
    return {s["quality"]: s for s in list_all_category_schedules(category=category)}


def set_category_schedule_interval(
    category: str,
    quality: str,
    interval_minutes: int,
    activate: bool = True,
) -> None:
    _ensure_ready()
    cat = norm_category(category)
    qual = norm_quality(quality)
    skey = _cat_schedule_key(cat, qual)
    mins = int(interval_minutes)
    next_run = time.time() + mins * 60
    if USING_MONGO:
        _category_schedules_col.update_one(
            {"_id": skey},
            {
                "$set": {
                    "category": cat,
                    "quality": qual,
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
            INSERT INTO category_schedules (schedule_key, category, quality, interval_minutes, is_active, next_run_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(schedule_key) DO UPDATE SET
                interval_minutes = excluded.interval_minutes,
                is_active = excluded.is_active,
                next_run_at = excluded.next_run_at
            """,
            (skey, cat, qual, mins, 1 if activate else 0, next_run),
        )
        conn.commit()


def toggle_category_schedule(category: str, quality: str) -> bool:
    """Toggle is_active for a (category, quality) schedule; creates default 60m schedule if missing."""
    _ensure_ready()
    cat = norm_category(category)
    qual = norm_quality(quality)
    skey = _cat_schedule_key(cat, qual)
    now = time.time()
    if USING_MONGO:
        doc = _category_schedules_col.find_one({"_id": skey})
        if not doc:
            _category_schedules_col.insert_one(
                {
                    "_id": skey,
                    "category": cat,
                    "quality": qual,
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
            _category_schedules_col.update_one(
                {"_id": skey},
                {"$set": {"is_active": True, "next_run_at": next_run, "category": cat, "quality": qual}},
            )
        else:
            _category_schedules_col.update_one(
                {"_id": skey},
                {"$set": {"is_active": False, "category": cat, "quality": qual}},
            )
        return new_state

    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT is_active, interval_minutes, next_run_at FROM category_schedules WHERE schedule_key = ?",
            (skey,),
        ).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO category_schedules (schedule_key, category, quality, interval_minutes, is_active, next_run_at)
                VALUES (?, ?, ?, 60, 1, ?)
                """,
                (skey, cat, qual, now + 3600),
            )
            conn.commit()
            return True

        new_state = not bool(row["is_active"])
        if new_state:
            existing_next = row["next_run_at"]
            next_run = existing_next if (existing_next and existing_next > now) else (now + row["interval_minutes"] * 60)
            conn.execute(
                "UPDATE category_schedules SET is_active = 1, next_run_at = ? WHERE schedule_key = ?",
                (next_run, skey),
            )
        else:
            conn.execute(
                "UPDATE category_schedules SET is_active = 0 WHERE schedule_key = ?",
                (skey,),
            )
        conn.commit()
        return new_state


def set_all_category_schedules_active(active: bool, category: Optional[str] = None) -> int:
    """Pause or resume all schedules (globally, or for a single category). Returns count updated."""
    _ensure_ready()
    now = time.time()
    if USING_MONGO:
        query = _mongo_cat_filter(category) if category is not None else {}
        scheds = list(_category_schedules_col.find(query))
        changed = 0
        for s in scheds:
            skey = s.get("_id")
            if not skey:
                continue
            if active:
                existing_next = s.get("next_run_at")
                mins = int(s.get("interval_minutes") or 60)
                next_run = existing_next if (existing_next and existing_next > now) else (now + mins * 60)
                _category_schedules_col.update_one(
                    {"_id": skey},
                    {"$set": {"is_active": True, "next_run_at": next_run}},
                )
            else:
                _category_schedules_col.update_one(
                    {"_id": skey},
                    {"$set": {"is_active": False}},
                )
            changed += 1
        return changed

    with _lock:
        conn = _get_conn()
        if category is not None:
            cat = norm_category(category)
            rows = conn.execute(
                "SELECT schedule_key, interval_minutes, next_run_at FROM category_schedules WHERE COALESCE(NULLIF(category, ''), ?) = ?",
                (DEFAULT_CATEGORY, cat),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT schedule_key, interval_minutes, next_run_at FROM category_schedules"
            ).fetchall()
        changed = 0
        for r in rows:
            skey = r["schedule_key"]
            if active:
                existing_next = r["next_run_at"]
                mins = int(r["interval_minutes"] or 60)
                next_run = existing_next if (existing_next and existing_next > now) else (now + mins * 60)
                conn.execute(
                    "UPDATE category_schedules SET is_active = 1, next_run_at = ? WHERE schedule_key = ?",
                    (next_run, skey),
                )
            else:
                conn.execute(
                    "UPDATE category_schedules SET is_active = 0 WHERE schedule_key = ?",
                    (skey,),
                )
            changed += 1
        conn.commit()
        return changed


def add_scheduled_post(
    category: str,
    quality: str,
    file_id: Optional[str],
    media_type: str,
    link: str,
) -> int:
    """Add a post to the (category, quality) queue and return its new pending count."""
    _ensure_ready()
    cat = norm_category(category)
    qual = norm_quality(quality)
    if USING_MONGO:
        post_id = _next_seq("scheduled_post_id")
        _scheduled_posts_col.insert_one(
            {
                "_id": post_id,
                "id": post_id,
                "channel_id": "",
                "category": cat,
                "quality": qual,
                "file_id": file_id,
                "media_type": media_type,
                "link": link,
                "status": "pending",
                "priority": 0,
                "claimed_at": None,
                "created_at": time.time(),
                "posted_at": None,
                "migrated_v2": True,
            }
        )
        return int(_scheduled_posts_col.count_documents(_mongo_post_query(cat, qual, "pending")))

    with _lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO scheduled_posts (channel_id, category, quality, file_id, media_type, link, status, priority, created_at)
            VALUES ('', ?, ?, ?, ?, ?, 'pending', 0, ?)
            """,
            (cat, qual, file_id, media_type, link, time.time()),
        )
        count = conn.execute(
            """
            SELECT COUNT(*) FROM scheduled_posts
            WHERE COALESCE(NULLIF(category, ''), ?) = ?
              AND COALESCE(NULLIF(quality, ''), ?) = ?
              AND status = 'pending'
            """,
            (DEFAULT_CATEGORY, cat, DEFAULT_QUALITY, qual),
        ).fetchone()[0]
        conn.commit()
        return count


def count_pending_scheduled_posts(category: Optional[str] = None, quality: Optional[str] = None):
    _ensure_ready()
    if USING_MONGO:
        if category is not None:
            q = _mongo_post_query(category=category, quality=quality, status="pending")
            return int(_scheduled_posts_col.count_documents(q))
        pipeline = [
            {"$match": {"status": "pending"}},
            {"$group": {"_id": "$category", "cnt": {"$sum": 1}}},
        ]
        out: dict[str, int] = {}
        for row in _scheduled_posts_col.aggregate(pipeline):
            c = norm_category(row.get("_id"))
            out[c] = out.get(c, 0) + int(row["cnt"])
        return out

    with _lock:
        conn = _get_conn()
        if category is not None:
            cat = norm_category(category)
            if quality is not None:
                qual = norm_quality(quality)
                return conn.execute(
                    """
                    SELECT COUNT(*) FROM scheduled_posts
                    WHERE COALESCE(NULLIF(category, ''), ?) = ?
                      AND COALESCE(NULLIF(quality, ''), ?) = ?
                      AND status = 'pending'
                    """,
                    (DEFAULT_CATEGORY, cat, DEFAULT_QUALITY, qual),
                ).fetchone()[0]
            return conn.execute(
                """
                SELECT COUNT(*) FROM scheduled_posts
                WHERE COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                """,
                (DEFAULT_CATEGORY, cat),
            ).fetchone()[0]
        rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(category, ''), ?) AS cat, COUNT(*) AS cnt
            FROM scheduled_posts
            WHERE status = 'pending'
            GROUP BY cat
            """,
            (DEFAULT_CATEGORY,),
        ).fetchall()
        return {str(r["cat"]): int(r["cnt"]) for r in rows}


def count_pending_by_quality(category: str) -> dict:
    """Return {'high': n1, 'medium': n2, 'low': n3} pending counts for a category."""
    _ensure_ready()
    cat = norm_category(category)
    out = {QUALITY_HIGH: 0, QUALITY_MEDIUM: 0, QUALITY_LOW: 0}
    if USING_MONGO:
        pipeline = [
            {"$match": _mongo_post_query(category=cat, quality=None, status="pending")},
            {"$group": {"_id": "$quality", "cnt": {"$sum": 1}}},
        ]
        for row in _scheduled_posts_col.aggregate(pipeline):
            q = norm_quality(row.get("_id"))
            out[q] = out.get(q, 0) + int(row["cnt"])
        return out

    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(quality, ''), ?) AS qual, COUNT(*) AS cnt
            FROM scheduled_posts
            WHERE COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
            GROUP BY qual
            """,
            (DEFAULT_QUALITY, DEFAULT_CATEGORY, cat),
        ).fetchall()
        for r in rows:
            q = norm_quality(r["qual"])
            out[q] = out.get(q, 0) + int(r["cnt"])
        return out


def count_total_pending_scheduled_posts() -> int:
    _ensure_ready()
    if USING_MONGO:
        return int(_scheduled_posts_col.count_documents({"status": "pending"}))
    with _lock:
        conn = _get_conn()
        return int(conn.execute("SELECT COUNT(*) FROM scheduled_posts WHERE status = 'pending'").fetchone()[0])


def clear_scheduled_posts(category: str, quality: Optional[str] = None) -> int:
    _ensure_ready()
    cat = norm_category(category)
    if USING_MONGO:
        q = _mongo_post_query(category=cat, quality=quality, status="pending")
        res = _scheduled_posts_col.delete_many(q)
        return int(res.deleted_count)
    with _lock:
        conn = _get_conn()
        if quality is not None:
            qual = norm_quality(quality)
            cur = conn.execute(
                """
                DELETE FROM scheduled_posts
                WHERE COALESCE(NULLIF(category, ''), ?) = ?
                  AND COALESCE(NULLIF(quality, ''), ?) = ?
                  AND status = 'pending'
                """,
                (DEFAULT_CATEGORY, cat, DEFAULT_QUALITY, qual),
            )
        else:
            cur = conn.execute(
                """
                DELETE FROM scheduled_posts
                WHERE COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                """,
                (DEFAULT_CATEGORY, cat),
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
    """
    Return active (category, quality) schedules whose next_run_at has arrived,
    have >=1 pending post in that (category, quality), AND have >=1 channel in that category.
    """
    _ensure_ready()
    now = time.time()
    if USING_MONGO:
        candidates = list(
            _category_schedules_col.find(
                {
                    "is_active": True,
                    "$or": [{"next_run_at": None}, {"next_run_at": {"$lte": now}}],
                }
            )
        )
        due = []
        for sched in candidates:
            cat = norm_category(sched.get("category"))
            qual = norm_quality(sched.get("quality"))
            if not _channels_col.find_one(_mongo_cat_filter(cat), {"_id": 1}):
                continue
            if _scheduled_posts_col.find_one(_mongo_post_query(cat, qual, "pending"), {"_id": 1}):
                due.append(_schedule_dict(sched))
        return due

    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            """
            SELECT cs.*
            FROM category_schedules cs
            WHERE cs.is_active = 1
              AND (cs.next_run_at IS NULL OR cs.next_run_at <= ?)
              AND EXISTS (
                  SELECT 1 FROM channels ch
                  WHERE COALESCE(NULLIF(ch.category, ''), ?) = COALESCE(NULLIF(cs.category, ''), ?)
              )
              AND EXISTS (
                  SELECT 1 FROM scheduled_posts sp
                  WHERE COALESCE(NULLIF(sp.category, ''), ?) = COALESCE(NULLIF(cs.category, ''), ?)
                    AND COALESCE(NULLIF(sp.quality, ''), ?) = COALESCE(NULLIF(cs.quality, ''), ?)
                    AND sp.status = 'pending'
              )
            """,
            (
                now,
                DEFAULT_CATEGORY, DEFAULT_CATEGORY,
                DEFAULT_CATEGORY, DEFAULT_CATEGORY,
                DEFAULT_QUALITY, DEFAULT_QUALITY,
            ),
        ).fetchall()
        return [_schedule_dict(r) for r in rows]


def get_next_scheduled_post(category: str, quality: Optional[str] = None) -> Optional[dict]:
    _ensure_ready()
    cat = norm_category(category)
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one(
            _mongo_post_query(category=cat, quality=quality, status="pending"),
            sort=[("priority", -1), ("id", 1)],
        )
        return _norm_post_doc(doc)
    with _lock:
        conn = _get_conn()
        if quality is not None:
            qual = norm_quality(quality)
            row = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE COALESCE(NULLIF(category, ''), ?) = ?
                  AND COALESCE(NULLIF(quality, ''), ?) = ?
                  AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT 1
                """,
                (DEFAULT_CATEGORY, cat, DEFAULT_QUALITY, qual),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT 1
                """,
                (DEFAULT_CATEGORY, cat),
            ).fetchone()
        return _norm_post_doc(dict(row)) if row else None


def claim_next_scheduled_post(category: str, quality: str) -> Optional[dict]:
    """Atomically claim the highest-priority / oldest pending post for a (category, quality)."""
    _ensure_ready()
    cat = norm_category(category)
    qual = norm_quality(quality)
    now = time.time()
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one_and_update(
            _mongo_post_query(category=cat, quality=qual, status="pending"),
            {"$set": {"status": "processing", "claimed_at": now}},
            sort=[("priority", -1), ("id", 1)],
            return_document=ReturnDocument.AFTER,
        )
        return _norm_post_doc(doc)

    with _lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT * FROM scheduled_posts
            WHERE COALESCE(NULLIF(category, ''), ?) = ?
              AND COALESCE(NULLIF(quality, ''), ?) = ?
              AND status = 'pending'
            ORDER BY priority DESC, id ASC
            LIMIT 1
            """,
            (DEFAULT_CATEGORY, cat, DEFAULT_QUALITY, qual),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE scheduled_posts SET status = 'processing', claimed_at = ? WHERE id = ?",
            (now, row["id"]),
        )
        conn.commit()
        return _norm_post_doc(dict(row))


def list_pending_scheduled_posts(
    category: str,
    quality: Optional[str] = None,
    limit: int = 5,
    offset: int = 0,
) -> list:
    _ensure_ready()
    cat = norm_category(category)
    lim = max(1, int(limit))
    off = max(0, int(offset))
    if USING_MONGO:
        docs = list(
            _scheduled_posts_col.find(_mongo_post_query(category=cat, quality=quality, status="pending"))
            .sort([("priority", -1), ("id", 1)])
        )
        return [_norm_post_doc(d) for d in docs[off : off + lim]]
    with _lock:
        conn = _get_conn()
        if quality is not None:
            qual = norm_quality(quality)
            rows = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE COALESCE(NULLIF(category, ''), ?) = ?
                  AND COALESCE(NULLIF(quality, ''), ?) = ?
                  AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT ? OFFSET ?
                """,
                (DEFAULT_CATEGORY, cat, DEFAULT_QUALITY, qual, lim, off),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE COALESCE(NULLIF(category, ''), ?) = ? AND status = 'pending'
                ORDER BY priority DESC, id ASC
                LIMIT ? OFFSET ?
                """,
                (DEFAULT_CATEGORY, cat, lim, off),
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
    """Bump a pending queued post to the front of its (category, quality) queue."""
    _ensure_ready()
    pid = int(post_id)
    if USING_MONGO:
        doc = _scheduled_posts_col.find_one({"id": pid, "status": "pending"})
        if not doc:
            return None
        cat = norm_category(doc.get("category"))
        qual = norm_quality(doc.get("quality"))
        top_doc = _scheduled_posts_col.find_one(
            _mongo_post_query(category=cat, quality=qual, status="pending"),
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
        cat = norm_category(row["category"])
        qual = norm_quality(row["quality"])
        max_prio = conn.execute(
            """
            SELECT COALESCE(MAX(priority), 0) FROM scheduled_posts
            WHERE COALESCE(NULLIF(category, ''), ?) = ?
              AND COALESCE(NULLIF(quality, ''), ?) = ?
              AND status = 'pending'
            """,
            (DEFAULT_CATEGORY, cat, DEFAULT_QUALITY, qual),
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


def mark_scheduled_post_done(
    post_id: int,
    category: str,
    quality: str,
    ok: bool,
    is_manual: bool = False,
) -> None:
    """Mark a queued post sent/failed and advance that (category, quality) schedule's next_run_at."""
    _ensure_ready()
    cat = norm_category(category)
    qual = norm_quality(quality)
    skey = _cat_schedule_key(cat, qual)
    status = "sent" if ok else "failed"
    now = time.time()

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
        sched = _category_schedules_col.find_one({"_id": skey})
        if sched:
            mins = int(sched.get("interval_minutes") or 60)
            next_run = _calc_next_run(sched.get("next_run_at"), mins)
            _category_schedules_col.update_one(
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
            "SELECT interval_minutes, next_run_at FROM category_schedules WHERE schedule_key = ?",
            (skey,),
        ).fetchone()
        if row:
            next_run = _calc_next_run(row["next_run_at"], row["interval_minutes"])
            conn.execute(
                """
                UPDATE category_schedules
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


# ---------- per-channel post filters (header/footer replace & text/link replace) ----------

def _norm_channel_filter(doc: Optional[dict]) -> Optional[dict]:
    if not doc:
        return None
    d = dict(doc)
    d.pop("_id", None)
    raw_rules = d.get("replace_rules")
    if raw_rules is None and "replace_rules_json" in d:
        try:
            raw_rules = json.loads(d.get("replace_rules_json") or "[]")
        except Exception:
            raw_rules = []
    clean_rules = []
    if isinstance(raw_rules, list):
        for r in raw_rules:
            if isinstance(r, dict) and (r.get("old") or ""):
                clean_rules.append(
                    {
                        "id": int(r.get("id") or (len(clean_rules) + 1)),
                        "old": str(r.get("old") or ""),
                        "new": str(r.get("new") or ""),
                    }
                )
    return {
        "channel_id": str(d.get("channel_id") or ""),
        "enabled": bool(d.get("enabled", True)),
        "old_header": str(d.get("old_header") or ""),
        "new_header": str(d.get("new_header") or ""),
        "old_footer": str(d.get("old_footer") or ""),
        "new_footer": str(d.get("new_footer") or ""),
        "replace_rules": clean_rules,
        "updated_at": d.get("updated_at"),
    }


def has_filter_rules(flt: Optional[dict]) -> bool:
    if not flt:
        return False
    return bool(
        (flt.get("old_header") or "").strip()
        or (flt.get("new_header") or "").strip()
        or (flt.get("old_footer") or "").strip()
        or (flt.get("new_footer") or "").strip()
        or flt.get("replace_rules")
    )


def get_channel_filter(channel_id: str) -> Optional[dict]:
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        return _norm_channel_filter(_channel_filters_col.find_one({"_id": cid}))
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM channel_filters WHERE channel_id = ?", (cid,)).fetchone()
        return _norm_channel_filter(dict(row)) if row else None


def list_channel_filters() -> dict:
    """Return {channel_id: filter_dict} for all channels that have filter records."""
    _ensure_ready()
    if USING_MONGO:
        out = {}
        for doc in _channel_filters_col.find({}):
            norm = _norm_channel_filter(doc)
            if norm and norm["channel_id"]:
                out[norm["channel_id"]] = norm
        return out
    with _lock:
        conn = _get_conn()
        rows = conn.execute("SELECT * FROM channel_filters").fetchall()
        out = {}
        for r in rows:
            norm = _norm_channel_filter(dict(r))
            if norm and norm["channel_id"]:
                out[norm["channel_id"]] = norm
        return out


def upsert_channel_filter(channel_id: str, **fields) -> dict:
    """Create or partially update a channel's post filter settings."""
    _ensure_ready()
    cid = str(channel_id)
    allowed = {"enabled", "old_header", "new_header", "old_footer", "new_footer", "replace_rules"}
    invalid = set(fields) - allowed
    if invalid:
        raise ValueError(f"Invalid channel filter fields: {sorted(invalid)}")

    existing = get_channel_filter(cid) or {
        "channel_id": cid,
        "enabled": True,
        "old_header": "",
        "new_header": "",
        "old_footer": "",
        "new_footer": "",
        "replace_rules": [],
    }
    merged = dict(existing)
    for k, v in fields.items():
        if k == "enabled":
            merged[k] = bool(v)
        elif k == "replace_rules":
            merged[k] = list(v or [])
        else:
            merged[k] = str(v or "")
    merged["channel_id"] = cid
    merged["updated_at"] = time.time()

    if USING_MONGO:
        _channel_filters_col.update_one(
            {"_id": cid},
            {"$set": merged},
            upsert=True,
        )
        return _norm_channel_filter(merged)

    with _lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO channel_filters (
                channel_id, enabled, old_header, new_header, old_footer, new_footer, replace_rules_json, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET
                enabled = excluded.enabled,
                old_header = excluded.old_header,
                new_header = excluded.new_header,
                old_footer = excluded.old_footer,
                new_footer = excluded.new_footer,
                replace_rules_json = excluded.replace_rules_json,
                updated_at = excluded.updated_at
            """,
            (
                cid,
                1 if merged["enabled"] else 0,
                merged["old_header"],
                merged["new_header"],
                merged["old_footer"],
                merged["new_footer"],
                json.dumps(merged["replace_rules"], ensure_ascii=False),
                merged["updated_at"],
            ),
        )
        conn.commit()
    return _norm_channel_filter(merged)


def toggle_channel_filter(channel_id: str) -> bool:
    existing = get_channel_filter(channel_id)
    new_enabled = not bool(existing["enabled"]) if existing else True
    upsert_channel_filter(channel_id, enabled=new_enabled)
    return new_enabled


def add_channel_replace_rule(channel_id: str, old_text: str, new_text: str) -> dict:
    existing = get_channel_filter(channel_id)
    rules = list(existing["replace_rules"]) if existing else []
    next_id = max((int(r["id"]) for r in rules), default=0) + 1
    rules.append({"id": next_id, "old": str(old_text), "new": str(new_text)})
    return upsert_channel_filter(channel_id, replace_rules=rules, enabled=True)


def remove_channel_replace_rule(channel_id: str, rule_id: int) -> bool:
    existing = get_channel_filter(channel_id)
    if not existing:
        return False
    rid = int(rule_id)
    rules = [r for r in existing["replace_rules"] if int(r["id"]) != rid]
    if len(rules) == len(existing["replace_rules"]):
        return False
    upsert_channel_filter(channel_id, replace_rules=rules)
    return True


def clear_channel_filter(channel_id: str) -> None:
    _ensure_ready()
    cid = str(channel_id)
    if USING_MONGO:
        _channel_filters_col.delete_one({"_id": cid})
        return
    with _lock:
        conn = _get_conn()
        conn.execute("DELETE FROM channel_filters WHERE channel_id = ?", (cid,))
        conn.commit()
