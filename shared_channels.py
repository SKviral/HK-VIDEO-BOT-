"""
⏳ Shared Waiting Channel Hub (Cross-Bot Channel & Category Sync)
================================================================
প্রজেক্টের কানেক্টেড বটগুলোর (Shortener Bot, Approve Bot ও ভবিষ্যতের যেকোনো বট)
মধ্যে চ্যানেল ও ক্যাটাগরি শেয়ার করার কেন্দ্রীয় হাব।
(Post Bot সম্পূর্ণ আলাদা — এই মডিউলে কানেক্ট নয়।)

কীভাবে কাজ করে:
- যেকোনো কানেক্টেড বটে চ্যানেল (ক্যাটাগরিসহ বা ছাড়া) অ্যাড বা অটো-ডিটেক্ট হলে
  `publish_channel(...)` কল করে `shared_waiting_channels`-এ সেভ হয়।
- অন্য বটের "⏳ ওয়েটিং চ্যানেল" মেনুতে শুধু সেই চ্যানেলগুলোই দেখায় যেগুলো
  ওই বটে এখনো অ্যাড করা হয়নি এবং বাদ (dismiss) দেওয়া হয়নি।
- MongoDB (`telegram_bot_db.shared_waiting_channels`) প্রাইমারি স্টোরেজ;
  লোকাল বা MONGO_URL না থাকলে অটোমেটিক SQLite ফলব্যাক কাজ করে।
- শূন্য ব্যাকগ্রাউন্ড পোলিং — Render-এর 5GB ব্যান্ডউইথে কোনো চাপ ফেলে না।
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Iterable, Optional

try:
    from pymongo import MongoClient
except ImportError:
    MongoClient = None

logger = logging.getLogger("SharedChannels")

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_SQLITE_PATH = os.path.join(_BASE_DIR, "shared_waiting_channels.db")
_INIT_LOCK = threading.Lock()
_SQLITE_LOCK = threading.Lock()

_MONGO_CLIENT = None
_MONGO_DB = None
_WC_COL = None
_USING_MONGO = False
_INITIALIZED = False

BOT_LABELS = {
    "shortener_bot": "Shortener Bot",
    "approve_bot": "Approve Bot",
    "web_bot": "Web Bot",
}

_EMPTY_CAT_VALUES = {"", "uncategorized", "none", "null", "সাধারণ", "ক্যাটাগরি ছাড়া"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_channel_id(raw) -> str:
    """চ্যানেল আইডি বা @username নর্মালাইজ করে স্ট্রিং হিসেবে ফেরত দেয়।"""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith("@"):
        return s.lower()
    return s


def normalize_username(raw) -> str:
    s = str(raw or "").strip().lstrip("@").lower()
    return s


def clean_category(cat) -> str:
    s = str(cat or "").strip()
    if s.lower() in _EMPTY_CAT_VALUES:
        return ""
    return s


def to_int_channel_id(raw) -> Optional[int]:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        return int(s)
    except (ValueError, TypeError):
        return None


def _get_sqlite() -> sqlite3.Connection:
    conn = sqlite3.connect(_SQLITE_PATH, timeout=20, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _init_sqlite() -> None:
    with _SQLITE_LOCK:
        conn = _get_sqlite()
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS shared_waiting_channels (
                    wc_id        TEXT UNIQUE NOT NULL,
                    channel_id   TEXT PRIMARY KEY,
                    title        TEXT DEFAULT '',
                    username     TEXT DEFAULT '',
                    invite_link  TEXT DEFAULT '',
                    category     TEXT DEFAULT '',
                    channel_type TEXT DEFAULT 'ad',
                    lang         TEXT DEFAULT 'en',
                    source_bot   TEXT DEFAULT '',
                    source_label TEXT DEFAULT '',
                    dismissed_by TEXT DEFAULT '[]',
                    created_at   TEXT DEFAULT '',
                    updated_at   TEXT DEFAULT ''
                )
            """)
            conn.commit()
        finally:
            conn.close()


def init_store(force: bool = False) -> bool:
    """MongoDB বা SQLite ফলব্যাক ইনিশিয়ালাইজ করে। MongoDB সক্রিয় হলে True।"""
    global _MONGO_CLIENT, _MONGO_DB, _WC_COL, _USING_MONGO, _INITIALIZED
    with _INIT_LOCK:
        if _INITIALIZED and not force:
            return _USING_MONGO
        _USING_MONGO = False
        _WC_COL = None
        _MONGO_DB = None

        mongo_url = (os.environ.get("MONGO_URL") or "").strip()
        if (
            MongoClient is not None
            and mongo_url
            and mongo_url != "আপনার_MongoDB_URL"
            and mongo_url.startswith(("mongodb://", "mongodb+srv://"))
        ):
            try:
                _MONGO_CLIENT = MongoClient(
                    mongo_url,
                    serverSelectionTimeoutMS=5000,
                    connectTimeoutMS=5000,
                    socketTimeoutMS=10000,
                )
                _MONGO_DB = _MONGO_CLIENT["telegram_bot_db"]
                _WC_COL = _MONGO_DB["shared_waiting_channels"]
                _WC_COL.create_index("channel_id", unique=True, background=True)
                _WC_COL.create_index("wc_id", unique=True, background=True)
                _WC_COL.create_index("updated_at", background=True)
                _USING_MONGO = True
                logger.info("✅ Shared Waiting Channel Hub initialized (MongoDB)")
            except Exception as e:
                logger.warning(f"⚠️ SharedChannels MongoDB init failed, using SQLite fallback: {e}")
                _USING_MONGO = False

        if not _USING_MONGO:
            try:
                _init_sqlite()
                logger.info("✅ Shared Waiting Channel Hub initialized (SQLite fallback)")
            except Exception as e:
                logger.error(f"❌ SharedChannels SQLite init failed: {e}")

        _INITIALIZED = True
        return _USING_MONGO


def _row_to_doc(row) -> dict:
    d = dict(row)
    raw_dis = d.get("dismissed_by")
    if isinstance(raw_dis, str):
        try:
            parsed = json.loads(raw_dis)
            d["dismissed_by"] = parsed if isinstance(parsed, list) else []
        except Exception:
            d["dismissed_by"] = []
    elif not isinstance(raw_dis, list):
        d["dismissed_by"] = []
    return d


def publish_channel(
    channel_id,
    title: str = "",
    username: str = "",
    invite_link: str = "",
    category: str = "",
    channel_type: str = "",
    lang: str = "",
    source_bot: str = "",
    clear_dismiss_for: Optional[str] = None,
) -> Optional[dict]:
    """
    যেকোনো কানেক্টেড বটে চ্যানেল অ্যাড/আপডেট/অটো-ডিটেক্ট হলে শেয়ার্ড হাবে সেভ করে।
    - আগের থাকা ভালো তথ্য (যেমন title, category, username) খালি মান দিয়ে মুছে ফেলে না।
    """
    init_store()
    norm_id = normalize_channel_id(channel_id)
    if not norm_id:
        return None

    clean_title = str(title or "").strip()
    clean_uname = normalize_username(username)
    if not clean_uname and norm_id.startswith("@"):
        clean_uname = norm_id[1:]
    clean_link = str(invite_link or "").strip()
    clean_cat = clean_category(category)
    clean_type = str(channel_type or "").strip().lower()
    if clean_type not in ("ad", "premium", "log", "fs"):
        clean_type = ""
    clean_lang = str(lang or "").strip().lower()
    if clean_lang not in ("bn", "hi", "en"):
        clean_lang = ""
    src_bot = str(source_bot or "").strip()
    src_lbl = BOT_LABELS.get(src_bot, src_bot or "Bot")
    now = _now_iso()

    if _USING_MONGO and _WC_COL is not None:
        try:
            existing = _WC_COL.find_one({"channel_id": norm_id})
            if not existing and clean_uname:
                existing = _WC_COL.find_one({"username": clean_uname})
            if existing:
                updates = {"updated_at": now}
                # যদি আগে @username হিসেবে সেভ থাকে আর এখন numeric -100... আইডি পাওয়া যায়
                if norm_id.startswith("-") and str(existing.get("channel_id", "")).startswith("@"):
                    updates["channel_id"] = norm_id
                if clean_title:
                    updates["title"] = clean_title
                if clean_uname:
                    updates["username"] = clean_uname
                if clean_link:
                    updates["invite_link"] = clean_link
                if clean_cat:
                    updates["category"] = clean_cat
                if clean_type:
                    updates["channel_type"] = clean_type
                if clean_lang:
                    updates["lang"] = clean_lang
                if src_bot:
                    updates["source_bot"] = src_bot
                    updates["source_label"] = src_lbl
                if not existing.get("wc_id"):
                    updates["wc_id"] = uuid.uuid4().hex[:8]
                ops = {"$set": updates}
                if clear_dismiss_for:
                    ops["$pull"] = {"dismissed_by": str(clear_dismiss_for)}
                _WC_COL.update_one({"_id": existing["_id"]}, ops)
                doc = _WC_COL.find_one({"_id": existing["_id"]}, {"_id": 0})
                return doc
            else:
                doc = {
                    "wc_id": uuid.uuid4().hex[:8],
                    "channel_id": norm_id,
                    "title": clean_title or norm_id,
                    "username": clean_uname,
                    "invite_link": clean_link,
                    "category": clean_cat,
                    "channel_type": clean_type or "ad",
                    "lang": clean_lang or "en",
                    "source_bot": src_bot,
                    "source_label": src_lbl,
                    "dismissed_by": [],
                    "created_at": now,
                    "updated_at": now,
                }
                _WC_COL.insert_one(dict(doc))
                return doc
        except Exception as e:
            logger.warning(f"SharedChannels publish_channel mongo error: {e}")
            return None

    # SQLite fallback
    with _SQLITE_LOCK:
        conn = _get_sqlite()
        try:
            row = conn.execute(
                "SELECT * FROM shared_waiting_channels WHERE channel_id = ?", (norm_id,)
            ).fetchone()
            if not row and clean_uname:
                row = conn.execute(
                    "SELECT * FROM shared_waiting_channels WHERE username = ?", (clean_uname,)
                ).fetchone()
            if row:
                cur = _row_to_doc(row)
                dis = list(cur.get("dismissed_by") or [])
                if clear_dismiss_for and str(clear_dismiss_for) in dis:
                    dis = [x for x in dis if x != str(clear_dismiss_for)]
                new_cid = norm_id if (norm_id.startswith("-") and str(cur.get("channel_id", "")).startswith("@")) else cur["channel_id"]
                merged = {
                    "wc_id": cur.get("wc_id") or uuid.uuid4().hex[:8],
                    "channel_id": new_cid,
                    "title": clean_title or cur.get("title") or new_cid,
                    "username": clean_uname or cur.get("username") or "",
                    "invite_link": clean_link or cur.get("invite_link") or "",
                    "category": clean_cat or cur.get("category") or "",
                    "channel_type": clean_type or cur.get("channel_type") or "ad",
                    "lang": clean_lang or cur.get("lang") or "en",
                    "source_bot": src_bot or cur.get("source_bot") or "",
                    "source_label": src_lbl if src_bot else (cur.get("source_label") or "Bot"),
                    "dismissed_by": dis,
                    "created_at": cur.get("created_at") or now,
                    "updated_at": now,
                }
                conn.execute(
                    """
                    UPDATE shared_waiting_channels
                    SET channel_id=?, title=?, username=?, invite_link=?, category=?,
                        channel_type=?, lang=?, source_bot=?, source_label=?,
                        dismissed_by=?, updated_at=?
                    WHERE wc_id=?
                    """,
                    (
                        merged["channel_id"], merged["title"], merged["username"],
                        merged["invite_link"], merged["category"], merged["channel_type"],
                        merged["lang"], merged["source_bot"], merged["source_label"],
                        json.dumps(merged["dismissed_by"]), merged["updated_at"], merged["wc_id"],
                    ),
                )
                conn.commit()
                return merged
            else:
                doc = {
                    "wc_id": uuid.uuid4().hex[:8],
                    "channel_id": norm_id,
                    "title": clean_title or norm_id,
                    "username": clean_uname,
                    "invite_link": clean_link,
                    "category": clean_cat,
                    "channel_type": clean_type or "ad",
                    "lang": clean_lang or "en",
                    "source_bot": src_bot,
                    "source_label": src_lbl,
                    "dismissed_by": [],
                    "created_at": now,
                    "updated_at": now,
                }
                conn.execute(
                    """
                    INSERT INTO shared_waiting_channels
                    (wc_id, channel_id, title, username, invite_link, category,
                     channel_type, lang, source_bot, source_label, dismissed_by, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        doc["wc_id"], doc["channel_id"], doc["title"], doc["username"],
                        doc["invite_link"], doc["category"], doc["channel_type"],
                        doc["lang"], doc["source_bot"], doc["source_label"],
                        "[]", doc["created_at"], doc["updated_at"],
                    ),
                )
                conn.commit()
                return doc
        except Exception as e:
            logger.warning(f"SharedChannels publish_channel sqlite error: {e}")
            return None
        finally:
            conn.close()


def get_by_wc_id(wc_id: str) -> Optional[dict]:
    init_store()
    wid = str(wc_id or "").strip()
    if not wid:
        return None
    if _USING_MONGO and _WC_COL is not None:
        try:
            return _WC_COL.find_one({"wc_id": wid}, {"_id": 0})
        except Exception as e:
            logger.warning(f"SharedChannels get_by_wc_id mongo error: {e}")
            return None
    with _SQLITE_LOCK:
        conn = _get_sqlite()
        try:
            row = conn.execute("SELECT * FROM shared_waiting_channels WHERE wc_id = ?", (wid,)).fetchone()
            return _row_to_doc(row) if row else None
        finally:
            conn.close()


def get_by_channel_id(channel_id, username: str = "") -> Optional[dict]:
    init_store()
    norm_id = normalize_channel_id(channel_id)
    uname = normalize_username(username)
    if _USING_MONGO and _WC_COL is not None:
        try:
            if norm_id:
                d = _WC_COL.find_one({"channel_id": norm_id}, {"_id": 0})
                if d:
                    return d
            if uname:
                return _WC_COL.find_one({"username": uname}, {"_id": 0})
            return None
        except Exception as e:
            logger.warning(f"SharedChannels get_by_channel_id mongo error: {e}")
            return None
    with _SQLITE_LOCK:
        conn = _get_sqlite()
        try:
            row = None
            if norm_id:
                row = conn.execute("SELECT * FROM shared_waiting_channels WHERE channel_id = ?", (norm_id,)).fetchone()
            if not row and uname:
                row = conn.execute("SELECT * FROM shared_waiting_channels WHERE username = ?", (uname,)).fetchone()
            return _row_to_doc(row) if row else None
        finally:
            conn.close()


def _list_all_docs() -> list[dict]:
    init_store()
    if _USING_MONGO and _WC_COL is not None:
        try:
            return list(_WC_COL.find({}, {"_id": 0}).sort("updated_at", -1))
        except Exception as e:
            logger.warning(f"SharedChannels list mongo error: {e}")
            return []
    with _SQLITE_LOCK:
        conn = _get_sqlite()
        try:
            rows = conn.execute("SELECT * FROM shared_waiting_channels ORDER BY updated_at DESC").fetchall()
            return [_row_to_doc(r) for r in rows]
        finally:
            conn.close()


def sync_existing_mongo_channels() -> int:
    """
    আগে থেকেই Shortener Bot ও Approve Bot-এ সেভ থাকা চ্যানেলগুলো
    একবার শেয়ার্ড হাবে সিঙ্ক করে (যাতে পুরনো চ্যানেলগুলোও অন্য বটের ওয়েটিং লিস্টে আসে)।
    Post Bot সম্পূর্ণ আলাদা থাকায় এখানে স্ক্যান করা হয় না।
    """
    init_store()
    if not (_USING_MONGO and _MONGO_DB is not None and _WC_COL is not None):
        return 0
    synced = 0
    try:
        # ১. Shortener Bot: categories + auto_channels
        cat_by_cid = {}
        for cat in _MONGO_DB["categories"].find({}):
            cat_name = clean_category(cat.get("name"))
            cat_lang = str(cat.get("lang") or "en").strip().lower()
            for ch in (cat.get("channels") or []):
                if not isinstance(ch, dict):
                    continue
                if ch.get("type") == "log":
                    continue
                cid = normalize_channel_id(ch.get("channel_id"))
                if not cid:
                    continue
                cat_by_cid[cid] = {
                    "name": ch.get("name") or cid,
                    "category": cat_name,
                    "type": ch.get("type") or "ad",
                    "lang": ch.get("lang") or cat_lang or "en",
                }
                if not _WC_COL.find_one({"channel_id": cid}):
                    publish_channel(
                        channel_id=cid,
                        title=ch.get("name") or cid,
                        category=cat_name,
                        channel_type=ch.get("type") or "ad",
                        lang=ch.get("lang") or cat_lang or "en",
                        source_bot="shortener_bot",
                    )
                    synced += 1

        for ch in _MONGO_DB["auto_channels"].find({}):
            if ch.get("type") == "log":
                continue
            cid = normalize_channel_id(ch.get("channel_id"))
            if not cid:
                continue
            if not _WC_COL.find_one({"channel_id": cid}):
                meta = cat_by_cid.get(cid, {})
                publish_channel(
                    channel_id=cid,
                    title=ch.get("name") or meta.get("name") or cid,
                    category=meta.get("category", ""),
                    channel_type=ch.get("type") or meta.get("type") or "ad",
                    lang=ch.get("lang") or meta.get("lang") or "en",
                    source_bot="shortener_bot",
                )
                synced += 1

        # ২. Approve Bot: approve_channels
        for ch in _MONGO_DB["approve_channels"].find({}):
            cid = normalize_channel_id(ch.get("channel_id"))
            if not cid:
                continue
            if not _WC_COL.find_one({"channel_id": cid}):
                publish_channel(
                    channel_id=cid,
                    title=ch.get("title") or cid,
                    username=ch.get("username") or "",
                    invite_link=ch.get("invite_link") or "",
                    category=ch.get("category") or "",
                    source_bot="approve_bot",
                )
                synced += 1
    except Exception as e:
        logger.warning(f"SharedChannels sync_existing_mongo_channels error: {e}")
    return synced


def list_waiting_for(
    bot_key: str,
    existing_channel_ids: Iterable = (),
    existing_usernames: Iterable = (),
    include_dismissed: bool = False,
) -> list[dict]:
    """
    নির্দিষ্ট বটের জন্য ওয়েটিং চ্যানেল লিস্ট ফেরত দেয়:
    - যেগুলো এখনো ওই বটে অ্যাড করা হয়নি
    - এবং ওই বটের জন্য dismiss করা হয়নি (include_dismissed=False হলে)
    """
    existing_ids = {normalize_channel_id(x) for x in existing_channel_ids if normalize_channel_id(x)}
    existing_unames = {normalize_username(x) for x in existing_usernames if normalize_username(x)}
    # @username হিসেবে existing_ids-এ থাকলে সেগুলোও username সেটে যোগ
    for eid in list(existing_ids):
        if eid.startswith("@"):
            existing_unames.add(eid[1:])

    out = []
    for doc in _list_all_docs():
        cid = normalize_channel_id(doc.get("channel_id"))
        uname = normalize_username(doc.get("username")) or (cid[1:] if cid.startswith("@") else "")
        if not cid:
            continue
        if cid in existing_ids:
            continue
        if uname and (uname in existing_unames or f"@{uname}" in existing_ids):
            continue
        dismissed = doc.get("dismissed_by") or []
        if not include_dismissed and bot_key in dismissed:
            continue
        out.append(doc)
    return out


def count_dismissed_for(
    bot_key: str,
    existing_channel_ids: Iterable = (),
    existing_usernames: Iterable = (),
) -> int:
    all_missing = list_waiting_for(
        bot_key, existing_channel_ids, existing_usernames, include_dismissed=True
    )
    return sum(1 for d in all_missing if bot_key in (d.get("dismissed_by") or []))


def dismiss_for(wc_id: str, bot_key: str) -> bool:
    """শুধু এই বটের ওয়েটিং লিস্ট থেকে বাদ দেয় (অন্য বটে অক্ষত থাকে)।"""
    init_store()
    wid = str(wc_id or "").strip()
    bkey = str(bot_key or "").strip()
    if not wid or not bkey:
        return False
    if _USING_MONGO and _WC_COL is not None:
        try:
            res = _WC_COL.update_one(
                {"wc_id": wid},
                {"$addToSet": {"dismissed_by": bkey}},
            )
            return res.matched_count > 0
        except Exception as e:
            logger.warning(f"SharedChannels dismiss_for mongo error: {e}")
            return False
    with _SQLITE_LOCK:
        conn = _get_sqlite()
        try:
            row = conn.execute("SELECT dismissed_by FROM shared_waiting_channels WHERE wc_id = ?", (wid,)).fetchone()
            if not row:
                return False
            dis = _row_to_doc(row).get("dismissed_by") or []
            if bkey not in dis:
                dis.append(bkey)
                conn.execute(
                    "UPDATE shared_waiting_channels SET dismissed_by = ? WHERE wc_id = ?",
                    (json.dumps(dis), wid),
                )
                conn.commit()
            return True
        finally:
            conn.close()


def restore_dismissed_for(bot_key: str) -> int:
    """এই বটের বাদ দেওয়া সব ওয়েটিং চ্যানেল আবার ফিরিয়ে আনে।"""
    init_store()
    bkey = str(bot_key or "").strip()
    if not bkey:
        return 0
    if _USING_MONGO and _WC_COL is not None:
        try:
            res = _WC_COL.update_many(
                {"dismissed_by": bkey},
                {"$pull": {"dismissed_by": bkey}},
            )
            return int(res.modified_count)
        except Exception as e:
            logger.warning(f"SharedChannels restore_dismissed_for mongo error: {e}")
            return 0
    with _SQLITE_LOCK:
        conn = _get_sqlite()
        try:
            rows = conn.execute("SELECT wc_id, dismissed_by FROM shared_waiting_channels").fetchall()
            n = 0
            for r in rows:
                dis = _row_to_doc(r).get("dismissed_by") or []
                if bkey in dis:
                    dis = [x for x in dis if x != bkey]
                    conn.execute(
                        "UPDATE shared_waiting_channels SET dismissed_by = ? WHERE wc_id = ?",
                        (json.dumps(dis), r["wc_id"]),
                    )
                    n += 1
            conn.commit()
            return n
        finally:
            conn.close()
