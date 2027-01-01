"""
╔══════════════════════════════════════════════════════════════╗
║           🚀 PREMIUM FILE SHARE BOT v6.0                     ║
║   Category System · Scheduled Post · Post Buttons ON/OFF     ║
║   Link/Text Filter · Protect Content · Force Subscribe       ║
╚══════════════════════════════════════════════════════════════╝
"""

import os, sys, io, re, gzip, time, json, uuid, shutil, tempfile, subprocess, threading, requests, telebot, logging, base64, hmac, hashlib, secrets
import html as _html
from datetime import datetime, timedelta, timezone
from functools import wraps
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError
from flask import Blueprint, Response, request, jsonify
from urllib.parse import quote, quote_plus, parse_qsl, urlsplit

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_BASE_DIR)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)
try:
    import shared_channels
except Exception:
    shared_channels = None

# ══════════════════════════════════════════════════
#  লগিং
# ══════════════════════════════════════════════════
if not logging.getLogger().handlers:
    _log_handlers = [logging.StreamHandler()]
    if __name__ == "__main__":
        _log_handlers.insert(0, logging.FileHandler(os.path.join(_BASE_DIR, "bot.log"), encoding="utf-8", delay=True))
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
        handlers=_log_handlers
    )
logger = logging.getLogger(__name__)

# ══════════════════════════════════════════════════
#  কনফিগারেশন
# ══════════════════════════════════════════════════
BOT_TOKEN     = os.environ.get("SHORTENER_BOT_TOKEN") or os.environ.get("BOT_TOKEN")
BOT_USERNAME  = os.environ.get("BOT_USERNAME",  "YourBotUsername")
WEBBOT_USERNAME = os.environ.get("WEBBOT_USERNAME", "StreamXVideoBot")
MAIN_ADMIN_ID = os.environ.get("MAIN_ADMIN_ID", "5991854507")
TERABOX_TOKEN = os.environ.get("TERABOX_TOKEN", "").strip()
IMGBB_API_KEY = (os.environ.get("IMGBB_API_KEY") or os.environ.get("IMGBB_KEY") or os.environ.get("IMG_BB_API_KEY") or "").strip().strip('"').strip("'")
FIREBASE_DB_URL = os.environ.get("FIREBASE_DB_URL", "https://telegram-bot-ca2a6-default-rtdb.firebaseio.com/")
MONGO_URL     = (os.environ.get("MONGO_URL") or "").strip()
BOT_VERSION   = "6.0.0"

# ── অ্যাড/আনলক সিকিউরিটি কনফিগ ──
# Mini App (Web bot) যে বটের মাধ্যমে খোলা হয়, তার টোকেন দিয়েই initData সাইন হয়
WEBBOT_TOKEN = os.environ.get("WEBBOT_TOKEN", "").strip()
# অ্যাড শুরুর পর কমপক্ষে এত সেকেন্ড না গেলে আনলক টোকেন দেওয়া হবে না
try:
    UNLOCK_MIN_AD_SECONDS = int(os.environ.get("UNLOCK_MIN_AD_SECONDS") or "8")
except ValueError:
    UNLOCK_MIN_AD_SECONDS = 8
UNLOCK_TOKEN_TTL      = 300    # টোকেন ব্যবহারের সময়সীমা (সেকেন্ড)
AD_SESSION_TTL        = 600    # অ্যাড সেশনের সময়সীমা (সেকেন্ড)
INITDATA_MAX_AGE      = 3600   # initData কতক্ষণ পর্যন্ত বৈধ (সেকেন্ড)
UNLOCK_MAX_PER_HOUR   = 20     # প্রতি ইউজারের ঘণ্টায় সর্বোচ্চ আনলক
_KEY_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")   # file_key / batch_id ফরম্যাট (uuid hex)
_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")

# ── রেফারেল ও লাইফ কনফিগ ──
try:
    REF_LIVES_PER_REFERRAL = int(os.environ.get("REF_LIVES_PER_REFERRAL") or "3")
    if REF_LIVES_PER_REFERRAL < 1:
        REF_LIVES_PER_REFERRAL = 3
except ValueError:
    REF_LIVES_PER_REFERRAL = 3
try:
    _raw_ref_min_sec = (os.environ.get("REF_MIN_ACTIVATE_SECONDS") or "").strip()
    REF_MIN_ACTIVATE_SECONDS = int(_raw_ref_min_sec) if _raw_ref_min_sec else 15
    if REF_MIN_ACTIVATE_SECONDS < 0:
        REF_MIN_ACTIVATE_SECONDS = 15
except ValueError:
    REF_MIN_ACTIVATE_SECONDS = 15
REF_ME_RATE_LIMIT = 30         # প্রতি ইউজার প্রতি মিনিটে সর্বোচ্চ /api/ref/me কল
REDEEM_RATE_LIMIT = 15         # প্রতি ইউজার প্রতি মিনিটে সর্বোচ্চ রিডিম কোড চেষ্টা
_REF_PARAM_RE = re.compile(r"^ref_(\d{1,20})$")
_REF_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REDEEM_CODE_RE = re.compile(r"^[A-Z0-9_-]{3,32}$")

bot = telebot.TeleBot(BOT_TOKEN or "DUMMY_TOKEN", parse_mode="HTML", threaded=True, num_threads=8)

# ══════════════════════════════════════════════════
#  MongoDB
# ══════════════════════════════════════════════════
def _scrub_mongo_err(err):
    return re.sub(r"://([^:/@\s]+):([^\s/'\"]+)@", r"://\1:***@", str(err))

_MONGO_VALID = bool(
    MONGO_URL
    and MONGO_URL != "আপনার_MongoDB_URL"
    and MONGO_URL.startswith(("mongodb://", "mongodb+srv://"))
)
try:
    if _MONGO_VALID:
        client = MongoClient(MONGO_URL, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, connect=False)
    else:
        client = MongoClient("mongodb://127.0.0.1:27017", serverSelectionTimeoutMS=2000, connectTimeoutMS=2000, connect=False)
except Exception as _mc_err:
    logger.error(f"⚠️ Invalid MONGO_URL or DNS failure during MongoClient init: {_scrub_mongo_err(_mc_err)}")
    _MONGO_VALID = False
    client = MongoClient("mongodb://127.0.0.1:27017", serverSelectionTimeoutMS=2000, connectTimeoutMS=2000, connect=False)

db                = client['telegram_bot_db']
users_col         = db['users']
files_col         = db['files']
queue_col         = db['queue']
admins_col        = db['admins']
channels_col      = db['update_channels']
tutorials_col     = db['tutorials']
auto_channels_col = db['auto_channels']
stats_col         = db['bot_stats']
banned_col        = db['banned_users']
force_sub_col     = db['force_subscribe']
settings_col      = db['bot_settings']
categories_col    = db['categories']
scheduled_col     = db['scheduled_posts']
unlock_tokens_col = db['unlock_tokens']
ad_sessions_col   = db['ad_sessions']
temp_posts_col    = db['temp_posts']
detected_ch_col   = db['detected_channels']   # বট অ্যাডমিন হলে অটো-ডিটেক্ট হওয়া চ্যানেল
post_archive_col  = db['post_archive']        # কোন পোস্ট কোন চ্যানেলে গেছে (অটো-ডিলিটের জন্য)
ref_users_col     = db['ref_users']           # Mini App রেফারেল ও লাইফ ব্যালেন্স
ref_life_log_col  = db['ref_life_log']        # লাইফ খরচের অডিট লগ
redeem_codes_col  = db['redeem_codes']        # গিভওয়ে রিডিম কোডসমূহ
redeem_claims_col = db['redeem_claims']       # কোন ইউজার কোন কোড রিডিম করেছে
polls_col         = db['polls']               # অ্যাডভান্সড ক্রস-চ্যানেল সিঙ্কড পোল
poll_votes_col    = db['poll_votes']          # সব চ্যানেলের একত্রিত পোল ভোট ডাটা

def _init_db_indexes():
    try:
        users_col.create_index("chat_id", unique=True, background=True)
        files_col.create_index("file_key", background=True)
        files_col.create_index("batch_id", background=True)
        queue_col.create_index("delete_at", background=True)
        scheduled_col.create_index("scheduled_at", background=True)
        unlock_tokens_col.create_index("created_at", expireAfterSeconds=300, background=True)
        unlock_tokens_col.create_index("token", background=True)
        post_archive_col.create_index("posted_at", background=True)
        post_archive_col.create_index("group_id", background=True)
        post_archive_col.create_index("file_key", background=True)
        ad_sessions_col.create_index("created_at", expireAfterSeconds=AD_SESSION_TTL, background=True)
        ad_sessions_col.create_index("sid", background=True)
        temp_posts_col.create_index("delete_at", background=True)
        temp_posts_col.create_index("group_id", background=True)
        ref_users_col.create_index("user_id", unique=True, background=True)
        ref_users_col.create_index("referred_by", background=True)
        ref_life_log_col.create_index("user_id", background=True)
        ref_life_log_col.create_index("at", background=True)
        redeem_codes_col.create_index("code", unique=True, background=True)
        redeem_codes_col.create_index("created_at", background=True)
        redeem_claims_col.create_index([("code", 1), ("user_id", 1)], unique=True, background=True)
        redeem_claims_col.create_index("user_id", background=True)
        redeem_claims_col.create_index("claimed_at", background=True)
        polls_col.create_index("poll_id", unique=True, background=True)
        polls_col.create_index("status", background=True)
        polls_col.create_index("created_at", background=True)
        poll_votes_col.create_index([("poll_id", 1), ("user_id", 1)], unique=True, background=True)
        poll_votes_col.create_index([("poll_id", 1), ("option_idx", 1)], background=True)

        if not admins_col.find_one({"chat_id": str(MAIN_ADMIN_ID)}):
            admins_col.insert_one({"chat_id": str(MAIN_ADMIN_ID), "role": "super_admin", "added_at": datetime.now().isoformat()})
    except Exception as e:
        logger.error(f"⚠️ Failed to connect to MongoDB or create indexes: {_scrub_mongo_err(e)}")

if _MONGO_VALID:
    threading.Thread(target=_init_db_indexes, daemon=True).start()
else:
    logger.warning("⚠️ MONGO_URL is not set or invalid. Database initialization skipped.")

# ══════════════════════════════════════════════════
#  গ্লোবাল সেটিংস
# ══════════════════════════════════════════════════
def get_setting(key, default=0):
    doc = settings_col.find_one({"key": key})
    return doc.get("value", default) if doc else default

def set_setting(key, value):
    settings_col.update_one({"key": key}, {"$set": {"value": value}}, upsert=True)

def toggle_setting(key):
    new = 0 if get_setting(key, 0) else 1
    set_setting(key, new)
    return new

def _ico(val):
    return "🟢" if val else "🔴"

def _valid_btn_url(u):
    if not u:
        return ""
    s = str(u).strip()
    if not s or any(c.isspace() for c in s):
        return ""
    if s.startswith("@") and len(s) > 1:
        return f"https://t.me/{s[1:]}"
    if s.startswith("t.me/") and len(s) > 5:
        return f"https://{s}"
    if s.startswith(("http://", "https://")):
        p = urlsplit(s)
        return s if p.netloc else ""
    if s.startswith("tg://") and len(s) > 5:
        return s
    return ""

# ══════════════════════════════════════════════════
#  ফিল্টার ইউটিলিটি
# ══════════════════════════════════════════════════
URL_RE = re.compile(r'(https?://[^\s]+|t\.me/[^\s]+|@[A-Za-z0-9_]{5,})', re.IGNORECASE)

def filter_links(text):
    if not text: return text
    return re.sub(r'\n{3,}', '\n\n', URL_RE.sub('', text)).strip()

def clean_html(text):
    if not text: return ""
    return re.sub(r'<[^>]+>', '', text)

def apply_filters(text, uploader_id):
    u = get_user(uploader_id)
    if not text: return text
    if u.get("text_filter"): return ""
    if u.get("link_filter"):  return filter_links(text)
    return text

# ══════════════════════════════════════════════════
#  ডাটাবেস হেল্পার
# ══════════════════════════════════════════════════
_DEFAULTS = {
    "header": "", "footer": "", "post_header": "", "post_footer": "",
    "saved_title": "",
    "auto_delete": 0, "pending_link": "", "pending_short_link": "",
    "step": "none", "batch_id": "",
    "btn_download": 1, "btn_download_1": 1, "btn_download_2": 1, "btn_share": 1, "btn_tutorial": 1,
    "btn_link_in_caption": 0, 
    "link_repeat_count": 1, "auto_title_from_caption": 1,
    "custom_text_1": "Watch Part 1", "custom_link_1": "",
    "custom_text_2": "Watch Part 2", "custom_link_2": "",
    "custom_buttons": [],
    "temp_media_id": "", "temp_media_type": "",
    "joined_at": "", "last_active": "",
    "total_downloads": 0, "total_uploads": 0,
    "link_filter": 0, "text_filter": 0,
    "pending_category": "", "pending_schedule": "", "temp_caption": "",
    "pending_thumb_url": "", "pending_web_title": "",
    "pending_web_video_id": "", "pending_web_post_link": "",
    "pending_web_ads": 1, # কতটি অ্যাড দেখতে হবে
    "last_thumb_file_id": "",
}

def get_user(chat_id):
    chat_id = str(chat_id)
    now = datetime.now().isoformat()
    user = users_col.find_one({"chat_id": chat_id})
    if not user:
        defaults_copy = {k: (v.copy() if isinstance(v, list) else v) for k, v in _DEFAULTS.items()}
        user = {**defaults_copy, "chat_id": chat_id, "joined_at": now, "last_active": now}
        try:
            users_col.insert_one(user)
            _inc_stat("new_users")
        except DuplicateKeyError:
            user = users_col.find_one({"chat_id": chat_id}) or user
    else:
        upd = {k: (v.copy() if isinstance(v, list) else v) for k, v in _DEFAULTS.items() if k not in user}
        upd["last_active"] = now
        users_col.update_one({"chat_id": chat_id}, {"$set": upd})
        user.update(upd)
    return user

def update_user(chat_id, updates):
    users_col.update_one({"chat_id": str(chat_id)}, {"$set": updates})

def update_step(chat_id, step):
    update_user(chat_id, {"step": step})

def is_admin(chat_id):
    if not chat_id: return False
    cid_str = str(chat_id).strip()
    if cid_str == str(MAIN_ADMIN_ID).strip():
        return True
    return bool(admins_col.find_one({"chat_id": cid_str}))

def is_banned(chat_id): return bool(banned_col.find_one({"chat_id": str(chat_id)}))

# ══════════════════════════════════════════════════
#  স্ট্যাটিস্টিক্স
# ══════════════════════════════════════════════════
def _inc_stat(field, n=1):
    today = datetime.now().strftime("%Y-%m-%d")
    stats_col.update_one({"date": today}, {"$inc": {field: n}}, upsert=True)

def get_stats():
    today    = datetime.now().strftime("%Y-%m-%d")
    td       = stats_col.find_one({"date": today}) or {}
    active   = users_col.count_documents({"last_active": {"$regex": f"^{today}"}})
    return {
        "total_users":  users_col.count_documents({}),
        "total_files":  files_col.count_documents({}),
        "total_admins": admins_col.count_documents({}),
        "total_banned": banned_col.count_documents({}),
        "active_today": active,
        "dl_today":     td.get("downloads", 0),
        "ul_today":     td.get("uploads", 0),
    }

# ══════════════════════════════════════════════════
#  ফোর্স সাবস্ক্রাইব
# ══════════════════════════════════════════════════
def check_force_sub(chat_id):
    chs = list(force_sub_col.find({"status": "on"}))
    if not chs: return True, []
    not_joined = []
    for ch in chs:
        try:
            m = bot.get_chat_member(ch['channel_id'], int(chat_id))
            if m.status in ['left', 'kicked']: not_joined.append(ch)
        except: not_joined.append(ch)
    return len(not_joined) == 0, not_joined

def send_force_sub_msg(chat_id, not_joined, file_key=None):
    mk = InlineKeyboardMarkup()
    for ch in not_joined:
        u = _valid_btn_url(ch.get('url'))
        if u:
            mk.add(InlineKeyboardButton(f"📢 {ch.get('name', 'Channel')} — Join করুন", url=u))
    mk.add(InlineKeyboardButton("✅ Join করেছি — যাচাই করুন", callback_data=f"check_sub_{file_key or 'none'}"))
    bot.send_message(chat_id, "🔒 <b>ফাইল পেতে নিচের চ্যানেলগুলোতে Join করুন!</b>\n\nJoin করার পর ✅ বাটনে ক্লিক করুন।", reply_markup=mk)

# ══════════════════════════════════════════════════
#  অটো-ডিলিট ওয়ার্কার
# ══════════════════════════════════════════════════
def _auto_delete_worker():
    while True:
        if not _MONGO_VALID:
            time.sleep(60)
            continue
        try:
            now = int(time.time())
            for item in list(queue_col.find({"delete_at": {"$lte": now}})):
                try:
                    bot.delete_message(item['chat_id'], item['message_id'])
                    mk = InlineKeyboardMarkup()
                    for ch in channels_col.find():
                        u = _valid_btn_url(ch.get('url'))
                        if u:
                            mk.add(InlineKeyboardButton(f"📢 {ch.get('name', 'Channel')}", url=u))
                    bot.send_message(item['chat_id'], "⚠️ <b>সময় শেষ! ফাইলটি মুছে গেছে।</b>\n🔁 আবার পেতে লিংকে ক্লিক করুন।", reply_markup=mk if mk.keyboard else None)
                except Exception as e:
                    logger.warning(f"AutoDelete: {e}")
                finally:
                    queue_col.delete_one({"_id": item["_id"]})
        except Exception as e:
            logger.error(f"AutoDelete worker: {e}")
        time.sleep(10)

threading.Thread(target=_auto_delete_worker, daemon=True).start()

# ══════════════════════════════════════════════════
#  ব্রডকাস্ট ওয়ার্কার
# ══════════════════════════════════════════════════
def _broadcast_worker(admin_id, from_chat, msg_id, target="all"):
    q = {}
    if target == "active":
        yd = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        q  = {"last_active": {"$gte": yd}}
    all_u = list(users_col.find(q, {"chat_id": 1}))
    total = len(all_u); ok = fail = 0
    try: bot.send_message(admin_id, f"📡 ব্রডকাস্ট শুরু! মোট: <b>{total}</b> জন")
    except: pass
    for i, u in enumerate(all_u):
        try:    bot.copy_message(u['chat_id'], from_chat, msg_id); ok += 1
        except: fail += 1
        time.sleep(0.05)
        if (i+1) % 100 == 0:
            try: bot.send_message(admin_id, f"📊 {i+1}/{total} | ✅{ok} ❌{fail}")
            except: pass
    try: bot.send_message(admin_id, f"✅ <b>ব্রডকাস্ট সম্পন্ন!</b>\n📨 মোট: <b>{total}</b>\n✅ <b>{ok}</b> | ❌ <b>{fail}</b>")
    except: pass

# ══════════════════════════════════════════════════
#  ক্যাটাগরি হেল্পার ও Firebase সিঙ্ক
# ══════════════════════════════════════════════════
def get_categories():
    cats = list(categories_col.find())
    for c in cats:
        if not c.get("cat_id"):
            c_id = str(c["_id"])
            categories_col.update_one({"_id": c["_id"]}, {"$set": {"cat_id": c_id}})
            c["cat_id"] = c_id
    return cats

def get_category(cat_id):
    if not cat_id: return None
    cat_str = str(cat_id).strip()
    cat = categories_col.find_one({"cat_id": cat_str})
    if not cat:
        try:
            from bson import ObjectId
            cat = categories_col.find_one({"_id": ObjectId(cat_str)})
        except:
            cat = categories_col.find_one({"_id": cat_str})
    return cat

def get_auto_channel(ch_id):
    if not ch_id: return None
    chid_str = str(ch_id).strip()
    ch = auto_channels_col.find_one({"ch_id": chid_str})
    if not ch:
        try:
            from bson import ObjectId
            ch = auto_channels_col.find_one({"_id": ObjectId(chid_str)})
        except:
            ch = auto_channels_col.find_one({"_id": chid_str})
    return ch

def sync_categories_to_firebase():
    """ওয়েবসাইটের জন্য ক্যাটাগরি লিস্ট Firebase-এ সিঙ্ক করে"""
    if not FIREBASE_DB_URL: return
    try:
        cats = [c['name'] for c in get_categories()]
        clean_url = FIREBASE_DB_URL.rstrip("/")
        requests.put(f"{clean_url}/categories.json", json=cats, timeout=10)
    except Exception as e:
        logger.warning(f"Firebase category sync error: {e}")

# ══════════════════════════════════════════════════
#  মাল্টি-ল্যাংগুয়েজ ডিকশনারি ও টিউটোরিয়াল হেল্পার
# ══════════════════════════════════════════════════
LANG_TEXTS = {
    "en": {
        "name": "English 🇬🇧",
        "badge": "🇬🇧 EN",
        "ad_caption_cta": "⬇️ Click the button below to download the video",
        "prem_caption_title": "🔗 <b>Direct Download:</b>",
        "file_count": "📁 <b>Total Files: {count}</b>\n",
        "dl_share_prefix": "⬇️ Download:",
        "btn_dl_1": "Download 1",
        "btn_dl_2": "Download 2",
        "btn_tut_1": "🎬 How to Watch 1",
        "btn_tut_2": "🎬 How to Watch 2",
        "btn_share": "🔗 Share"
    },
    "bn": {
        "name": "বাংলা 🇧🇩",
        "badge": "🇧🇩 BN",
        "ad_caption_cta": "⬇️ ভিডিও ডাউনলোড করতে নিচের বাটনে ক্লিক করুন",
        "prem_caption_title": "🔗 <b>সরাসরি ডাউনলোড:</b>",
        "file_count": "📁 <b>মোট ফাইল: {count}টি</b>\n",
        "dl_share_prefix": "⬇️ ডাউনলোড করুন:",
        "btn_dl_1": "ডাউনলোড ১",
        "btn_dl_2": "ডাউনলোড ২",
        "btn_tut_1": "🎬 দেখার নিয়ম ১",
        "btn_tut_2": "🎬 দেখার নিয়ম ২",
        "btn_share": "🔗 শেয়ার করুন"
    },
    "hi": {
        "name": "हिंदी 🇮🇳",
        "badge": "🇮🇳 HI",
        "ad_caption_cta": "⬇️ वीडियो डाउनलोड करने के लिए नीचे दिए गए बटन पर क्लिक करें",
        "prem_caption_title": "🔗 <b>सीधा डाउनलोड:</b>",
        "file_count": "📁 <b>कुल फाइलें: {count}</b>\n",
        "dl_share_prefix": "⬇️ डाउनलोड करें:",
        "btn_dl_1": "डाउनलोड १",
        "btn_dl_2": "डाउनलोड २",
        "btn_tut_1": "🎬 कैसे देखें १",
        "btn_tut_2": "🎬 कैसे देखें २",
        "btn_share": "🔗 शेयर करें"
    }
}

def get_lang_tutorial(lang, num=1):
    """ভাষা ভিত্তিক গ্লোবাল টিউটোরিয়াল লিংক নিয়ে আসে"""
    key = f"lang_tut_{lang}_{num}"
    doc = settings_col.find_one({"key": key})
    return doc.get("value", "") if doc else ""

def set_lang_tutorial(lang, num, url):
    """ভাষা ভিত্তিক গ্লোবাল টিউটোরিয়াল লিংক সেট করে"""
    key = f"lang_tut_{lang}_{num}"
    settings_col.update_one({"key": key}, {"$set": {"key": key, "value": url.strip()}}, upsert=True)

def resolve_channel_tutorial(ch, cat, num, user=None):
    """চ্যানেল, ক্যাটাগরি এবং গ্লোবাল ল্যাংগুয়েজ প্রিসেট মিলিয়ে সঠিক টিউটোরিয়াল লিংক নির্ধারণ করে"""
    num_str = str(num)
    ch = ch or {}
    cat = cat or {}
    ch_lang = ch.get("lang") or cat.get("lang") or "en"
    if ch_lang not in LANG_TEXTS: ch_lang = "en"
    
    # ১. চ্যানেল স্পেসিফিক লিংক
    ch_tut = ch.get(f"tutorial_url_{num_str}")
    if ch_tut and str(ch_tut).strip(): return str(ch_tut).strip()
    
    # ২. ক্যাটাগরি ল্যাংগুয়েজ স্পেসিফিক লিংক (যেমন tutorial_url_1_bn)
    cat_lang_tut = cat.get(f"tutorial_url_{num_str}_{ch_lang}")
    if cat_lang_tut and str(cat_lang_tut).strip(): return str(cat_lang_tut).strip()
    
    # ৩. ক্যাটাগরি জেনারেল লিংক (যদি ভাষার সাথে মিলে বা ক্যাটাগরিতে সরাসরি সেট থাকে)
    cat_tut = cat.get(f"tutorial_url_{num_str}")
    if cat_tut and str(cat_tut).strip() and (not cat.get("lang") or cat.get("lang") == ch_lang):
        return str(cat_tut).strip()
        
    # ৪. গ্লোবাল ল্যাংগুয়েজ প্রিসেট (বাংলা, হিন্দি, ইংরেজি)
    global_tut = get_lang_tutorial(ch_lang, num)
    if global_tut and str(global_tut).strip(): return str(global_tut).strip()
    
    # ৫. ইউজার কাস্টম লিংক ফলব্যাক
    if user:
        u_link = user.get(f"custom_link_{num_str}")
        if u_link and str(u_link).strip(): return str(u_link).strip()
        
    return ""

_ACTIVE_CH_STATUSES = ("on", True, "active", 1, "1", "ON")

def _is_channel_active(ch):
    if not isinstance(ch, dict):
        return False
    st = ch.get("status", "on")
    if st is None or st == "":
        return True
    return st in _ACTIVE_CH_STATUSES

def _norm_ch_key(raw_id):
    s = str(raw_id or "").strip()
    if not s:
        return ""
    return s.lower() if s.startswith("@") else s

def _collect_all_active_channels(include_log=True, dedupe_by_id_only=True):
    """auto_channels_col ও সব categories_col থেকে সব চালু চ্যানেল একসাথে সংগ্রহ করে (ডুপ্লিকেট বাদ)।"""
    out, seen = [], set()
    sources = list(auto_channels_col.find({}))
    for cat in categories_col.find({}):
        cat_lang = cat.get("lang") or "en"
        for c in (cat.get("channels") or []):
            if not isinstance(c, dict):
                continue
            item = dict(c)
            if not item.get("lang"):
                item["lang"] = cat_lang
            sources.append(item)

    for ch in sources:
        if not _is_channel_active(ch):
            continue
        ch_type = ch.get("type", "ad")
        if not include_log and ch_type == "log":
            continue
        raw = str(ch.get("channel_id", "")).strip()
        key_id = _norm_ch_key(raw)
        if not key_id:
            continue
        dedupe_key = key_id if dedupe_by_id_only else (key_id, ch_type)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        item = dict(ch)
        item["channel_id"] = raw
        item["type"] = ch_type
        out.append(item)
    return out

def _ensure_auto_channel_record(name, channel_id, ch_type="ad", lang="en", tut1="", tut2=""):
    """ক্যাটাগরিতে নতুন চ্যানেল যোগ হলে auto_channels_col-এও সিঙ্ক করে (আগে থেকে না থাকলে)।"""
    raw = str(channel_id or "").strip()
    if not raw:
        return
    key_id = _norm_ch_key(raw)
    for existing in auto_channels_col.find({}):
        if _norm_ch_key(existing.get("channel_id")) == key_id and existing.get("type", "ad") == ch_type:
            return
    auto_channels_col.insert_one({
        "ch_id": str(uuid.uuid4().hex)[:8],
        "type": ch_type,
        "name": str(name or raw).strip(),
        "channel_id": raw,
        "lang": lang if lang in LANG_TEXTS else "en",
        "tutorial_url_1": tut1 or "",
        "tutorial_url_2": tut2 or "",
        "status": "on",
    })

def _post_to_category(cat_id, mtype, mid, user, d_link, s_link, is_scheduled=False):
    if cat_id == "__all_preview__":   # "সব চ্যানেল" প্রিভিউয়ের জন্য ভার্চুয়াল ক্যাটাগরি
        cat = {"name": "All", "channels": [
            {"name": c.get("name", "?"), "channel_id": c.get("channel_id", ""), "type": c.get("type", "ad"),
             "lang": c.get("lang", "en"), "tutorial_url_1": c.get("tutorial_url_1", ""),
             "tutorial_url_2": c.get("tutorial_url_2", ""), "status": "on"}
            for c in _collect_all_active_channels(include_log=True, dedupe_by_id_only=False)]}
    else:
        cat = get_category(cat_id)
    if not cat:
        logger.warning(f"Category post: category not found for id {cat_id}")
        return 0
    _set_post_ctx(user, d_link)

    ph = apply_filters(user.get('post_header',''), user['chat_id'])
    pf = apply_filters(user.get('post_footer',''), user['chat_id'])
    ph_t = f"{ph}\n\n" if ph else ""
    pf_t = f"\n\n{pf}" if pf else ""
    protect = bool(get_setting("protect_content", 0))
    silent = bool(get_setting("schedule_silent_mode" if is_scheduled else "direct_silent_mode", 0))
    rpt = max(1, min(user.get("link_repeat_count", 1), 5))

    file_count = _get_file_count_from_link(d_link)

    count = 0
    channels_list = cat.get("channels") or []
    if not channels_list:
        logger.warning(f"Category post [{cat.get('name')}]: has no channels linked!")
        return 0

    for ch in channels_list:
        # স্ট্যাটাস চেক (ডিফল্ট on)
        st = ch.get("status", "on")
        if st not in ["on", True, "active", 1, "1", "ON"]:
            continue

        raw_ch_id = str(ch.get('channel_id', '')).strip()
        if not raw_ch_id:
            logger.warning(f"Category [{cat.get('name')}] channel has empty channel_id: {ch}")
            continue

        try:
            target_chat_id = int(raw_ch_id)
        except ValueError:
            target_chat_id = raw_ch_id

        ch_type = ch.get("type", "ad")
        
        # প্রতি চ্যানেলের নিজস্ব ভাষা নির্ধারণ
        ch_lang = ch.get("lang") or cat.get("lang") or "en"
        if ch_lang not in LANG_TEXTS: ch_lang = "en"
        L = LANG_TEXTS[ch_lang]
        fc_txt = L["file_count"].format(count=file_count) if file_count > 0 else ""

        tut1 = resolve_channel_tutorial(ch, cat, 1, user)
        tut2 = resolve_channel_tutorial(ch, cat, 2, user)

        merged_ctx = {
            "lang": ch_lang,
            "tutorial_url_1": tut1,
            "tutorial_url_2": tut2
        }

        if ch_type == "premium":
            link = d_link
            links_str = "\n".join([link]*rpt)
            caption = f"{ph_t}{fc_txt}{L['prem_caption_title']}\n{links_str}{pf_t}".strip() if user.get("btn_link_in_caption",1) else f"{ph_t}{fc_txt}{pf_t}".strip()
            clean_cap = clean_html(caption)
            markup = _build_post_markup(user, d_link, clean_cap, is_premium=True, ch=merged_ctx)
        elif ch_type == "log":
            caption = f"💾 <b>Backup</b> | 📅 {datetime.now().strftime('%Y-%m-%d %H:%M')}"
            markup = None
        else:  # ad
            caption = f"{ph_t}{fc_txt}{L['ad_caption_cta']}{pf_t}".strip()
            dl_share_link = user.get("pending_web_post_link") or s_link
            clean_cap = clean_html(caption) + f"\n\n{L['dl_share_prefix']}\n{dl_share_link}"
            markup = _build_post_markup(user, s_link, clean_cap, is_premium=False, ch=merged_ctx)

        try:
            _send_media(target_chat_id, mtype, mid, caption, markup, protect if ch_type!="log" else False, track=(ch_type!="log"), disable_notification=silent)
            count += 1
        except Exception as e:
            logger.error(f"Category post failed for [{cat.get('name')} / {ch.get('name')} ({target_chat_id})]: {e}")

    return count

# ══════════════════════════════════════════════════
#  সিডিউল পোস্ট ওয়ার্কার
# ══════════════════════════════════════════════════
def _scheduled_post_worker():
    while True:
        if not _MONGO_VALID:
            time.sleep(60)
            continue
        try:
            now_ts = time.time()
            scheduled_col.update_many(
                {"status": "posting", "claimed_at": {"$lt": now_ts - 600}},
                {"$set": {"status": "pending"}}
            )
            now = datetime.utcnow()
            due = list(scheduled_col.find({"status": "pending", "scheduled_at": {"$lte": now.isoformat()}}))
            for item in due:
                claimed = scheduled_col.find_one_and_update(
                    {"_id": item["_id"], "status": "pending"},
                    {"$set": {"status": "posting", "claimed_at": now_ts}},
                    return_document=ReturnDocument.BEFORE
                )
                if not claimed:
                    continue
                try:
                    admin_id = item['admin_id']
                    user = dict(get_user(admin_id))
                    cat_id = item.get("category_id", "")
                    mtype  = item['media_type']
                    mid_   = item['media_id']
                    d_link = item.get('d_link','')
                    s_link = item.get('s_link','')
                    user["pending_link"] = d_link
                    user["pending_short_link"] = s_link
                    user["pending_web_title"] = item.get("web_title", "")
                    user["pending_thumb_url"] = item.get("thumb_url", "")
                    user["pending_web_video_id"] = item.get("web_video_id", "")
                    user["pending_web_post_link"] = item.get("web_post_link", "")
                    user["pending_web_ads"] = item.get("web_ads", 1)
                    if item.get("post_header_override") is not None:
                        user["post_header"] = item.get("post_header_override", "")

                    sched_silent = bool(get_setting("schedule_silent_mode", 0))
                    silent_note = "\n🔕 সাইলেন্ট মোড: চালু" if sched_silent else ""
                    is_repost = bool(item.get("is_repost"))

                    if cat_id:
                        cat = get_category(cat_id)
                        if not user.get("pending_web_post_link") and not is_repost:
                            user["pending_web_post_link"] = create_web_video_entry(user, cat.get("name", "Others") if cat else "Others", persist_to_user=False)
                        count = _post_to_category(cat_id, mtype, mid_, user, d_link, s_link, is_scheduled=True)
                        cat_name = _html.escape(str(cat['name'])) if cat else "Unknown"
                        title_tag = "🔁 <b>সিডিউল রিপোস্ট সম্পন্ন!</b>" if is_repost else "⏰ <b>সিডিউল পোস্ট সম্পন্ন!</b>"
                        try: bot.send_message(admin_id, f"{title_tag}\n📂 ক্যাটাগরি: <b>{cat_name}</b>\n📤 {count}টি চ্যানেলে পোস্ট হয়েছে।{silent_note}")
                        except: pass
                    else:
                        if not user.get("pending_web_post_link") and not is_repost:
                            user["pending_web_post_link"] = create_web_video_entry(user, "Others", persist_to_user=False)
                        if is_repost:
                            count = _do_post_all_channels(admin_id, user, mtype, mid_, d_link, s_link, reset_state=False, is_scheduled=True)
                            try: bot.send_message(admin_id, f"🔁 <b>সিডিউল রিপোস্ট সম্পন্ন!</b>\n📤 {count}টি চ্যানেলে পোস্ট হয়েছে।{silent_note}")
                            except: pass
                        else:
                            ph = apply_filters(user.get('post_header',''), admin_id)
                            pf = apply_filters(user.get('post_footer',''), admin_id)
                            ph_t = f"{ph}\n\n" if ph else ""
                            pf_t = f"\n\n{pf}" if pf else ""
                            protect = bool(get_setting("protect_content", 0))
                            rpt = max(1, min(user.get("link_repeat_count",1),5))
                            file_count = _get_file_count_from_link(d_link)
                            fc_txt = f"📁 <b>মোট ফাইল: {file_count}টি</b>\n" if file_count > 0 else ""

                            ad_cap = f"{ph_t}{fc_txt}⬇️ ভিডিও ডাউনলোড করতে নিচের বাটনে ক্লিক করুন{pf_t}".strip()
                            dl_share_link = user.get("pending_web_post_link") or s_link
                            ad_share = clean_html(ad_cap) + f"\n\n⬇️ ডাউনলোড করুন:\n{dl_share_link}"
                            ad_mk = _build_post_markup(user, s_link, ad_share)
                            
                            pr_links = "\n".join([d_link]*rpt)
                            pr_cap = f"{ph_t}{fc_txt}🔗 <b>Direct Download:</b>\n{pr_links}{pf_t}".strip() if user.get("btn_link_in_caption",1) else f"{ph_t}{fc_txt}{pf_t}".strip()
                            pr_share = clean_html(pr_cap)
                            pr_mk = _build_post_markup(user, d_link, pr_share, is_premium=True)
                            _set_post_ctx(user, d_link)
                            count = 0
                            for ch in _collect_all_active_channels(include_log=False, dedupe_by_id_only=False):
                                try:
                                    if ch.get("type") == "premium":
                                        _send_media(ch['channel_id'], mtype, mid_, pr_cap, pr_mk, protect, disable_notification=sched_silent)
                                    else:
                                        _send_media(ch['channel_id'], mtype, mid_, ad_cap, ad_mk, protect, disable_notification=sched_silent)
                                    count += 1
                                except: pass
                            try: bot.send_message(admin_id, f"⏰ <b>সিডিউল পোস্ট সম্পন্ন!</b>\n📤 {count}টি চ্যানেলে পোস্ট হয়েছে।{silent_note}")
                            except: pass

                    scheduled_col.update_one(
                        {"_id": item["_id"]},
                        {"$set": {
                            "status": "done",
                            "posted_at": datetime.now().isoformat(),
                            "web_video_id": user.get("pending_web_video_id", ""),
                            "web_post_link": user.get("pending_web_post_link", ""),
                        }}
                    )
                except Exception as e:
                    logger.error(f"Scheduled post exec: {e}")
                    scheduled_col.update_one({"_id": item["_id"]}, {"$set": {"status": "error", "error": str(e)}})
        except Exception as e:
            logger.error(f"Scheduled post worker: {e}")
        time.sleep(30)

threading.Thread(target=_scheduled_post_worker, daemon=True).start()

def _get_file_count_from_link(link):
    try:
        m = re.search(r'[?&]start=([A-Za-z0-9]+)', link)
        if not m: return 0
        fk = m.group(1)
        cnt = files_col.count_documents({"batch_id": fk})
        if cnt > 0: return cnt
        cnt = files_col.count_documents({"file_key": fk})
        return cnt
    except:
        return 0

def _redact_secret(text, secret):
    s = str(text)
    tok = (secret or "").strip()
    if not tok:
        return s
    for v in (tok, quote(tok, safe=""), quote_plus(tok)):
        if v:
            s = s.replace(v, "***")
    return s

def get_short_link(url):
    token = (TERABOX_TOKEN or "").strip()
    if not url or not token:
        return url
    try:
        r = requests.get("https://teraboxlinks.com/api", params={"api": token, "url": url}, timeout=8).json()
        if isinstance(r, dict) and r.get("status") != "error" and r.get("shortenedUrl"):
            return r["shortenedUrl"]
    except Exception as e:
        logger.warning(f"ShortLink: {_redact_secret(e, token)}")
    return url

def upload_photo_to_imgbb(file_id):
    """
    Downloads thumbnail/photo from Telegram and uploads to ImgBB (with fallback support).
    Uses multipart/form-data matching browser HTML FormData for 100% reliability.
    """
    api_key = (os.environ.get("IMGBB_API_KEY") or os.environ.get("IMGBB_KEY") or os.environ.get("IMG_BB_API_KEY") or IMGBB_API_KEY or "").strip().strip('"').strip("'")
    
    if not file_id:
        logger.warning("upload_photo_to_imgbb: file_id is empty")
        return ""

    raw = None
    try:
        tg_file = bot.get_file(file_id)
        if not tg_file or not getattr(tg_file, 'file_path', None):
            logger.warning(f"Failed to get Telegram file path for file_id: {file_id}")
            return ""
        raw = bot.download_file(tg_file.file_path)
    except Exception as e:
        logger.warning(f"Telegram file download error for {file_id}: {e}")
        return ""

    if not raw:
        logger.warning(f"Downloaded empty file bytes for {file_id}")
        return ""

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    }

    # 1. Primary: Multipart upload to ImgBB (identical to browser HTML FormData / fetch)
    if api_key:
        try:
            files = {
                "image": ("thumbnail.jpg", raw, "image/jpeg")
            }
            params = {
                "key": api_key
            }
            resp = requests.post("https://api.imgbb.com/1/upload", params=params, files=files, headers=headers, timeout=30)
            
            try:
                r = resp.json()
            except Exception:
                r = {}

            if r.get("success") and r.get("data", {}).get("url"):
                url = r["data"]["url"]
                logger.info(f"✅ ImgBB multipart upload success: {url}")
                return url
            else:
                err_msg = r.get("error", {}).get("message") or resp.text[:200]
                logger.warning(f"⚠️ ImgBB multipart rejected (HTTP {resp.status_code}): {err_msg}")
        except Exception as e:
            logger.warning(f"⚠️ ImgBB multipart attempt failed: {_redact_secret(e, api_key)}")

        # 2. Secondary fallback: Base64 POST to ImgBB
        try:
            b64_str = base64.b64encode(raw).decode("ascii")
            resp = requests.post(
                "https://api.imgbb.com/1/upload",
                params={"key": api_key},
                data={"image": b64_str},
                headers=headers,
                timeout=30
            )
            try:
                r = resp.json()
            except Exception:
                r = {}
                
            if r.get("success") and r.get("data", {}).get("url"):
                url = r["data"]["url"]
                logger.info(f"✅ ImgBB base64 upload success: {url}")
                return url
            else:
                err_msg = r.get("error", {}).get("message") or resp.text[:200]
                logger.warning(f"⚠️ ImgBB base64 rejected (HTTP {resp.status_code}): {err_msg}")
        except Exception as e:
            logger.warning(f"⚠️ ImgBB base64 attempt failed: {_redact_secret(e, api_key)}")
    else:
        logger.warning("IMGBB_API_KEY not configured in environment variables!")

    # 3. Tertiary fallback: Catbox.moe (Free, direct image hosting, no key needed)
    try:
        resp = requests.post(
            "https://catbox.moe/user/api.php",
            data={"reqtype": "fileupload"},
            files={"fileToUpload": ("thumb.jpg", raw, "image/jpeg")},
            headers=headers,
            timeout=25
        )
        if resp.status_code == 200 and resp.text.startswith("http"):
            url = resp.text.strip()
            logger.info(f"✅ Catbox fallback upload success: {url}")
            return url
        else:
            logger.warning(f"⚠️ Catbox fallback rejected (HTTP {resp.status_code}): {resp.text[:150]}")
    except Exception as e:
        logger.warning(f"⚠️ Catbox fallback attempt failed: {e}")

    # 4. Quaternary fallback: Freeimage.host free API
    try:
        resp = requests.post(
            "https://freeimage.host/api/1/upload",
            params={"key": "6d207e02198a847aa98d0a2a901485a5"},
            files={"source": ("thumb.jpg", raw, "image/jpeg")},
            headers=headers,
            timeout=25
        )
        r = resp.json()
        if r.get("image", {}).get("url"):
            url = r["image"]["url"]
            logger.info(f"✅ Freeimage fallback upload success: {url}")
            return url
    except Exception as e:
        logger.warning(f"⚠️ Freeimage fallback attempt failed: {e}")

    logger.error("❌ All image upload attempts failed.")
    return ""

def _web_app_post_link(video_id):
    return f"https://t.me/{WEBBOT_USERNAME}/app?startapp={video_id}"

def create_web_video_entry(user, category_name="Others", persist_to_user=True):
    existing_id = user.get("pending_web_video_id", "")
    existing_link = user.get("pending_web_post_link", "")
    if existing_id and existing_link:
        return existing_link

    if not FIREBASE_DB_URL:
        logger.warning("FIREBASE_DB_URL not configured; web video entry skipped.")
        return ""

    title = (user.get("pending_web_title") or user.get("post_header") or "Untitled Video").strip()
    title = apply_filters(title, user["chat_id"])
    if not title:
        title = "Untitled Video"
        
    ads_count = int(user.get("pending_web_ads", 1))
    data = {
        "title": title, 
        "category": category_name or "Others",
        "thumb": user.get("pending_thumb_url", ""), 
        "url": user.get("pending_link", ""),
        "watchAds": ads_count,          # ✅ মেইন আনলক বাটনের জন্য অ্যাড সংখ্যা
        "fullCollectionUrl": "", 
        "fullCollectionAds": ads_count, # Full Collection এর জন্য অ্যাড সংখ্যা
        "views": 0, "likes": 0, "dislikes": 0, "posted": False,
        "timestamp": int(time.time() * 1000), "source": "shortener_bot",
    }
    try:
        clean_url = FIREBASE_DB_URL.rstrip("/")
        r = requests.post(f"{clean_url}/videos.json", json=data, timeout=15).json()
        video_id = r.get("name") if isinstance(r, dict) else None
        if video_id:
            post_link = _web_app_post_link(video_id)
            user["pending_web_video_id"] = video_id
            user["pending_web_post_link"] = post_link
            if persist_to_user:
                update_user(user["chat_id"], {"pending_web_video_id": video_id, "pending_web_post_link": post_link})
            return post_link
        logger.warning(f"Firebase video create failed: {r}")
    except Exception as e:
        logger.warning(f"Firebase video create error: {e}")
    return ""

# ══════════════════════════════════════════════════
#  পোস্ট মার্কআপ বিল্ডার
# ══════════════════════════════════════════════════
def _build_post_markup(user, dl_link, share_text, is_premium=False, ch=None):
    mk = InlineKeyboardMarkup()
    ch = ch or {}
    lang = ch.get("lang", "en")
    if lang not in LANG_TEXTS: lang = "en"
    L = LANG_TEXTS[lang]

    if user.get("btn_tutorial", 1):
        for tut in tutorials_col.find():
            t_url = _valid_btn_url(tut.get("url"))
            if t_url:
                mk.add(InlineKeyboardButton(f"📽️ {tut.get('name', 'Tutorial')}", url=t_url))

    for btn in (user.get("custom_buttons") or []):
        b_url = _valid_btn_url(btn.get("url"))
        if btn.get("status") == "on" and b_url:
            mk.add(InlineKeyboardButton(btn.get('name', 'Link'), url=b_url))

    if user.get("btn_download", 1):
        if is_premium:
            web_post_link = dl_link
            second_link = dl_link
        else:
            web_post_link = user.get("pending_web_post_link", "") or user.get("pending_short_link") or dl_link
            second_link = user.get("pending_short_link") or dl_link
        
        # Row 1: Download 1 + Tutorial 1 (only if valid URL exists)
        if user.get("btn_download_1", 1):
            row1 = []
            btn_dl1_label = L["btn_dl_1"]
            target_dl1 = _valid_btn_url(web_post_link or second_link or dl_link)
            if target_dl1:
                row1.append(InlineKeyboardButton(btn_dl1_label, url=target_dl1))
                
            ct1_url = _valid_btn_url(ch.get("tutorial_url_1") or user.get("custom_link_1"))
            ct1_text = user.get("custom_text_1") if (not ch.get("tutorial_url_1") and user.get("custom_text_1")) else L["btn_tut_1"]
            if ct1_url:
                row1.append(InlineKeyboardButton(ct1_text, url=ct1_url))
            
            if row1:
                mk.row(*row1)

        # Row 2: Download 2 + Tutorial 2 (only if valid URL exists)
        if user.get("btn_download_2", 1):
            row2 = []
            btn_dl2_label = L["btn_dl_2"]
            target_dl2 = _valid_btn_url(second_link or web_post_link or dl_link)
            if target_dl2:
                row2.append(InlineKeyboardButton(btn_dl2_label, url=target_dl2))
                
            ct2_url = _valid_btn_url(ch.get("tutorial_url_2") or user.get("custom_link_2"))
            ct2_text = user.get("custom_text_2") if (not ch.get("tutorial_url_2") and user.get("custom_text_2")) else L["btn_tut_2"]
            if ct2_url:
                row2.append(InlineKeyboardButton(ct2_text, url=ct2_url))
                
            if row2:
                mk.row(*row2)

    if user.get("btn_share", 1) and share_text and str(share_text).strip():
        encoded = quote(str(share_text), safe='')
        share_url = f"https://t.me/share/url?url=&text={encoded}"
        mk.row(InlineKeyboardButton(L["btn_share"], url=share_url))

    return mk if (mk.keyboard and len(mk.keyboard) > 0) else None

# ══════════════════════════════════════════════════
#  পোস্ট অপশন
# ══════════════════════════════════════════════════
def _build_post_options_markup(user):
    cats = get_categories()
    m = _mk()
    if cats:
        for c in cats:
            m.add(_btn(f"📂 {c['name']}", f"postcat_{c['cat_id']}"))
        m.add(_btn("🌐 সব চ্যানেলে পোস্ট করো","postcat_all"))
    else:
        m.add(_btn("📤 এখনই পোস্ট করো","postcat_all"))
    
    # অ্যাড সংখ্যা সেট করার বাটন (নতুন)
    m.add(_btn(f"🔢 অ্যাড সংখ্যা: {user.get('pending_web_ads', 1)}টি", "set_ads_count"))
    
    # ডিরেক্ট পোস্ট সাইলেন্ট মোড টগল
    d_silent = get_setting("direct_silent_mode", 0)
    m.add(_btn(f"🔕 ডিরেক্ট পোস্ট সাইলেন্ট মোড: {_ico(d_silent)}", "toggle_direct_silent_post"))
    
    m.add(_btn("⏰ সিডিউল করুন","ask_schedule"))
    return m

def _ask_post_options(chat_id, user, mtype, mid):
    update_user(chat_id, {"temp_media_id": mid, "temp_media_type": mtype, "step":"wait_post_options"})
    m = _build_post_options_markup(user)
    bot.send_message(chat_id,
        "📂 <b>পোস্ট অপশন সিলেক্ট করুন</b>\n\nকোন ক্যাটাগরিতে পোস্ট করবেন?\nঅথবা সিডিউল করতে ⏰ বাটনে চাপুন।",
        reply_markup=m
    )

def _ask_web_title(chat_id, user, mtype, mid):
    update_user(chat_id, {"temp_media_id": mid, "temp_media_type": mtype, "step": "wait_web_title"})
    default_title = (user.get("post_header") or "").strip()
    hint = f"\n\nবর্তমান caption/title: <b>{_html.escape(default_title[:80])}</b>" if default_title else ""
    m = InlineKeyboardMarkup()
    m.row(
        InlineKeyboardButton("📝 Use Post Title", callback_data="use_post_title"),
        InlineKeyboardButton("💾 Save Title", callback_data="use_saved_title")
    )
    m.row(
        InlineKeyboardButton("🚫 No Title", callback_data="use_no_title")
    )
    bot.send_message(
        chat_id,
        "ভিডিওর title/name দিন।\nনা দিতে চাইলে বাটন ব্যবহার করুন বা <code>/skip</code> লিখুন।"
        f"{hint}",
        reply_markup=m
    )

# ══════════════════════════════════════════════════
#  পোস্ট ট্র্যাকিং (অটো-ডিলিটের জন্য), ফেইলিওর হ্যান্ডলিং ও প্রিভিউ
# ══════════════════════════════════════════════════
_post_ctx = threading.local()

def _set_post_ctx(user, d_link, preview_to=None):
    """এই থ্রেডের বর্তমান পোস্টের তথ্য (কোন ফাইল/ওয়েব ভিডিও) মনে রাখে।"""
    cur = getattr(_post_ctx, "data", None)
    if cur and cur.get("preview_to") and preview_to is None:
        return   # প্রিভিউ চলাকালীন আসল কনটেক্সট বদলানো যাবে না
    user = user or {}
    vid = str(user.get("pending_web_video_id") or "")
    m = re.search(r'startapp=([A-Za-z0-9_\-]+)', str(user.get("pending_web_post_link") or ""))
    if m: vid = m.group(1)
    fk = ""
    mm = re.search(r'[?&]start=([A-Za-z0-9]+)', str(d_link or ""))
    if mm: fk = mm.group(1)
    _post_ctx.data = {
        "group_id": uuid.uuid4().hex[:10], "file_key": fk, "video_id": vid,
        "title": str(user.get("pending_web_title") or "")[:80],
        "preview_to": preview_to, "previewed": False,
    }

def _record_post(ctx, ch_id, msg):
    """চ্যানেলে পাঠানো মেসেজ আইডি সংরক্ষণ — মেয়াদ শেষে ডিলিট করার জন্য।"""
    try:
        if not ctx or not msg or not getattr(msg, "message_id", None): return
        gid = ctx.get("group_id")
        post_archive_col.update_one(
            {"group_id": gid},
            {"$setOnInsert": {"group_id": gid, "file_key": ctx.get("file_key", ""),
                              "video_id": ctx.get("video_id", ""), "title": ctx.get("title", ""),
                              "posted_at": datetime.utcnow()},
             "$push": {"messages": {"ch": str(ch_id), "mid": msg.message_id}}},
            upsert=True)
    except Exception as e:
        logger.warning(f"post record failed: {e}")

_PERM_ERR_KEYS = ("chat not found", "bot was kicked", "bot is not a member", "not enough rights",
                  "have no rights", "chat_write_forbidden", "channel_private", "forbidden",
                  "chat_admin_required", "need administrator rights", "peer_id_invalid",
                  "bot was blocked", "chat was deleted")

def _ch_is_on(c):
    return c.get("status", "on") in ["on", True, "active", 1, "1", "ON"]

def _disable_channel(sid, reason):
    """সব লিস্টে (অটো চ্যানেল + ক্যাটাগরি) চ্যানেল বন্ধ করে; বন্ধ হওয়া নামের লিস্ট ফেরত দেয়।"""
    names = []
    for c in auto_channels_col.find({"channel_id": sid, "status": "on"}):
        auto_channels_col.update_one({"_id": c["_id"]}, {"$set": {"status": "off", "auto_disabled": True, "disabled_reason": reason}})
        names.append(c.get("name", "?"))
    for cat in categories_col.find({"channels.channel_id": sid}):
        chs, mod = cat.get("channels", []), False
        for c in chs:
            if str(c.get("channel_id")).strip() == sid and _ch_is_on(c):
                c["status"] = "off"; c["auto_disabled"] = True; mod = True
                names.append(f"{c.get('name', '?')} ({cat.get('name', '?')})")
        if mod: categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
    return names

def _handle_post_failure(ch_id, err):
    """স্থায়ী ত্রুটি (বট সরানো/পারমিশন নেই) হলে চ্যানেল অটো-বন্ধ করে এডমিনকে জানায়।"""
    try:
        s = str(err).lower()
        if not any(k in s for k in _PERM_ERR_KEYS): return
        sid = str(ch_id).strip()
        reason = str(err)[:150]
        names = _disable_channel(sid, reason)
        if not names: return   # আগেই বন্ধ — বারবার নোটিফাই নয়
        m = _mk()
        m.add(_btn("🩺 চ্যানেল হেলথ চেক", "chk_run"))
        _dc_send(MAIN_ADMIN_ID,
                 "🚨 <b>চ্যানেলে পোস্ট ব্যর্থ — চ্যানেল অটো-বন্ধ করা হয়েছে!</b>\n\n"
                 f"🆔 <code>{sid}</code>\n📡 {_html.escape(', '.join(names))}\n"
                 f"⚠️ কারণ: <code>{_html.escape(reason)}</code>\n\n"
                 "💡 বটকে আবার অ্যাডমিন বানালে চ্যানেল নিজে থেকেই চালু হয়ে যাবে।", m)
    except Exception as e:
        logger.error(f"post failure handler error: {e}")

def _reenable_channel(ch_id):
    """অটো-বন্ধ হওয়া চ্যানেল আবার চালু করে (বট আবার অ্যাডমিন হলে)।"""
    sid, n = str(ch_id).strip(), 0
    try:
        n += auto_channels_col.update_many({"channel_id": sid, "auto_disabled": True},
                                           {"$set": {"status": "on"}, "$unset": {"auto_disabled": "", "disabled_reason": ""}}).modified_count
        for cat in categories_col.find({"channels.channel_id": sid}):
            chs, mod = cat.get("channels", []), False
            for c in chs:
                if str(c.get("channel_id")).strip() == sid and c.get("auto_disabled"):
                    c["status"] = "on"; c.pop("auto_disabled", None); mod = True; n += 1
            if mod: categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
    except Exception as e:
        logger.warning(f"re-enable channel error: {e}")
    return n

def _download_tg_file_bytes(file_id):
    """Telegram file_id থেকে কাঁচা বাইটস ডাউনলোড করে (Thumbnail->Photo রূপান্তরের জন্য)।"""
    if not file_id:
        return None
    tg_file = bot.get_file(file_id)
    if not tg_file or not getattr(tg_file, "file_path", None):
        return None
    return bot.download_file(tg_file.file_path)


def _materialize_thumb_as_photo(chat_id, thumb_file_id, thumb_url="", caption=""):
    """
    Video/Document এর Thumbnail file_id (যা Telegram send_photo-তে সরাসরি চলে না)
    ডাউনলোড করে আসল Telegram Photo হিসেবে পাঠিয়ে বৈধ Photo file_id ফেরত দেয়।
    """
    raw = None
    if thumb_file_id:
        try:
            raw = _download_tg_file_bytes(thumb_file_id)
        except Exception as e:
            logger.warning(f"Thumb bytes download from TG failed: {e}")
    if not raw and thumb_url and str(thumb_url).startswith(("http://", "https://")):
        try:
            r = requests.get(thumb_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            r.raise_for_status()
            raw = r.content
        except Exception as e:
            logger.warning(f"Thumb bytes download from URL failed: {e}")
    if raw:
        try:
            bio = io.BytesIO(raw)
            bio.name = "thumb.jpg"
            sent = bot.send_photo(chat_id, bio, caption=caption or None)
            if sent and getattr(sent, "photo", None):
                return sent.photo[-1].file_id, True
        except Exception as e:
            logger.warning(f"Materialize thumb preview send failed: {e}")
    if thumb_url and str(thumb_url).startswith(("http://", "https://")):
        return str(thumb_url).strip(), False
    return thumb_file_id, False


def _get_ffmpeg_bin():
    """সিস্টেম ffmpeg অথবা imageio-ffmpeg বান্ডেল বাইনারি খুঁজে বের করে।"""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return ""


def _generate_video_gif_bytes(video_file_id, duration_sec=4, video_duration=0, file_size=0):
    """
    ভিডিও থেকে ৩-৫ সেকেন্ডের সাউন্ডবিহীন লুপিং MP4 GIF (Telegram Animation) তৈরি করে।
    রিটার্ন: (bytes_or_None, error_code)
    """
    if not video_file_id:
        return None, "no_video"
    try:
        if file_size and int(file_size) > 20 * 1024 * 1024:
            return None, "too_big"
    except (ValueError, TypeError):
        pass

    ffmpeg_bin = _get_ffmpeg_bin()
    if not ffmpeg_bin:
        return None, "no_ffmpeg"

    try:
        raw_video = _download_tg_file_bytes(video_file_id)
    except Exception as e:
        if "file is too big" in str(e).lower():
            return None, "too_big"
        logger.warning(f"GIF source video download failed: {e}")
        return None, "download_failed"

    if not raw_video:
        return None, "download_failed"

    clip_dur = max(2, min(int(duration_sec or 4), 8))
    try:
        vdur = float(video_duration or 0)
    except (ValueError, TypeError):
        vdur = 0.0

    if vdur >= clip_dur + 6:
        start_sec = min(max(2.0, vdur * 0.2), max(0.0, vdur - clip_dur - 1.0))
    elif vdur > clip_dur + 1:
        start_sec = 1.0
    else:
        start_sec = 0.0

    try:
        with tempfile.TemporaryDirectory(prefix="botgif_") as td:
            in_path = os.path.join(td, "input.mp4")
            out_path = os.path.join(td, "preview.mp4")
            with open(in_path, "wb") as f:
                f.write(raw_video)

            def _run_encode(ss_val):
                cmd = [
                    ffmpeg_bin, "-y",
                    "-ss", f"{ss_val:.2f}",
                    "-i", in_path,
                    "-t", str(clip_dur),
                    "-an",
                    "-vf", "scale='min(480,iw)':-2:flags=lanczos,fps=15",
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-crf", "26",
                    "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart",
                    "-threads", "1",
                    out_path,
                ]
                return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=50)

            res = _run_encode(start_sec)
            if (res.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 1024) and start_sec > 0:
                res = _run_encode(0.0)

            if res.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) >= 1024:
                with open(out_path, "rb") as f:
                    return f.read(), ""
            err_tail = (res.stderr or b"").decode("utf-8", "ignore")[-250:]
            logger.warning(f"ffmpeg GIF encode failed (rc={res.returncode}): {err_tail}")
            return None, "encode_failed"
    except Exception as e:
        logger.warning(f"GIF generation exception: {e}")
        return None, "encode_failed"


def _materialize_video_as_gif(chat_id, video_file_id, duration_sec=4, video_duration=0, file_size=0, caption=""):
    """ভিডিও থেকে GIF বানিয়ে অ্যাডমিনের চ্যাটে প্রিভিউ পাঠায় ও আসল Telegram animation file_id ফেরত দেয়।"""
    clip_dur = max(2, min(int(duration_sec or 4), 8))
    gif_bytes, err_code = _generate_video_gif_bytes(
        video_file_id, duration_sec=clip_dur, video_duration=video_duration, file_size=file_size
    )
    if not gif_bytes:
        return None, None, err_code
    try:
        bio = io.BytesIO(gif_bytes)
        bio.name = "preview.mp4"
        sent = bot.send_animation(chat_id, bio, duration=clip_dur, caption=caption or None)
        if sent:
            if getattr(sent, "animation", None):
                return sent.animation.file_id, "animation", ""
            if getattr(sent, "video", None):
                return sent.video.file_id, "video", ""
            if getattr(sent, "document", None):
                return sent.document.file_id, "animation", ""
    except Exception as e:
        logger.warning(f"Materialize GIF send_animation failed: {e}")
        return None, None, "send_failed"
    return None, None, "send_failed"


def _build_thumb_prompt_markup():
    gif_on = bool(get_setting("auto_gif_mode", 0))
    gif_dur = int(get_setting("auto_gif_duration", 4) or 4)
    auto_lbl = f"🎞️ Auto Generate (GIF {gif_dur}s)" if gif_on else "🤖 Auto Generate (Image)"
    m = InlineKeyboardMarkup()
    m.row(
        InlineKeyboardButton(auto_lbl, callback_data="autogen_thumb"),
        InlineKeyboardButton("⏩ Skip", callback_data="skip_thumb")
    )
    m.row(
        InlineKeyboardButton(f"🎞️ চ্যানেলে GIF মোড: {_ico(gif_on)}", callback_data="toggle_auto_gif_thumb"),
        InlineKeyboardButton("🔗 ম্যানুয়াল লিংক", callback_data="manual_thumb_url")
    )
    return m


def _send_media(ch_id, mtype, mid, caption, markup, protect=False, track=True, disable_notification=False):
    ctx = getattr(_post_ctx, "data", None) or {}
    pv = ctx.get("preview_to")
    if pv:   # প্রিভিউ মোড: শুধু এডমিনকে একবার দেখাও, চ্যানেলে পাঠাও না
        if ctx.get("previewed") or markup is None: return None
        ctx["previewed"] = True
        ch_id = pv
    kw = {"caption": caption, "reply_markup": markup, "protect_content": False}
    if disable_notification and not pv:
        kw["disable_notification"] = True
    try:
        if mtype == 'photo' and mid:
            photo_src = ctx.get("_cached_photo_fid") or mid
            used_fallback = False
            try:
                msg = bot.send_photo(ch_id, photo_src, **kw)
            except Exception as pe:
                err_low = str(pe).lower()
                # ১. এক্সটার্নাল থাম্বনেইল URL টেলিগ্রাম সরাসরি ফেচ করতে না পারলে ডাউনলোড করে পাঠানো
                if isinstance(photo_src, str) and photo_src.startswith(('http://', 'https://')):
                    resp_img = requests.get(photo_src, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
                    resp_img.raise_for_status()
                    bio_img = io.BytesIO(resp_img.content)
                    bio_img.name = "thumb.jpg"
                    msg = bot.send_photo(ch_id, bio_img, **kw)
                    used_fallback = True
                # ২. পুরনো/ভিডিও Thumbnail file_id হলে ("can't use file of type Thumbnail as Photo") বাইটস ডাউনলোড করে আসল ফটো হিসেবে পাঠানো
                elif isinstance(photo_src, str) and any(k in err_low for k in ("thumbnail", "type of file", "wrong file identifier", "file_id", "can't use file")):
                    raw_bytes = _download_tg_file_bytes(photo_src)
                    if not raw_bytes:
                        raise pe
                    bio_img = io.BytesIO(raw_bytes)
                    bio_img.name = "thumb.jpg"
                    msg = bot.send_photo(ch_id, bio_img, **kw)
                    used_fallback = True
                else:
                    raise pe
            if msg and getattr(msg, "photo", None) and ctx and (used_fallback or (isinstance(mid, str) and mid.startswith(('http://', 'https://')))):
                ctx["_cached_photo_fid"] = msg.photo[-1].file_id
        elif mtype == 'animation' and mid: msg = bot.send_animation(ch_id, mid, **kw)
        elif mtype == 'video' and mid: msg = bot.send_video(ch_id, mid, **kw)
        elif mtype == 'document' and mid: msg = bot.send_document(ch_id, mid, **kw)
        elif mtype == 'audio' and mid: msg = bot.send_audio(ch_id, mid, **kw)
        elif mtype == 'text' or not mid:
            msg_kw = {"reply_markup": markup, "disable_web_page_preview": True}
            if disable_notification and not pv:
                msg_kw["disable_notification"] = True
            msg = bot.send_message(ch_id, caption or "🎬", **msg_kw)
        else: return None
    except Exception as e:
        if not pv: _handle_post_failure(ch_id, e)
        raise
    if track and not pv: _record_post(ctx, ch_id, msg)
    return msg

def execute_channel_post(chat_id, user, mtype, mid, scheduled_at=None):
    d_link = user.get("pending_link", "")
    s_link = user.get("pending_short_link", "")

    if scheduled_at:
        sched_id = str(uuid.uuid4().hex)[:10]
        is_draft = str(scheduled_at).startswith("203")
        scheduled_col.insert_one({
            "sched_id": sched_id, "admin_id": chat_id, "media_type": mtype, "media_id": mid,
            "d_link": d_link, "s_link": s_link, "category_id": user.get("pending_category",""),
            "web_title": user.get("pending_web_title", ""), "thumb_url": user.get("pending_thumb_url", ""),
            "web_video_id": "", "web_post_link": "",
            "web_ads": user.get("pending_web_ads", 1),
            "scheduled_at": scheduled_at, "time_set": not is_draft, "status": "pending", "created_at": datetime.now().isoformat()
        })
        cat = get_category(user.get("pending_category","")) if user.get("pending_category") else None
        cat_name = f"📂 {_html.escape(str(cat['name']))}" if cat else "🌐 সব চ্যানেল"
        time_txt = "অনির্ধারিত (প্যানেল থেকে সেট করুন)" if is_draft else scheduled_at[:16].replace('T',' ')
        sched_silent = bool(get_setting("schedule_silent_mode", 0))
        bot.send_message(chat_id, f"⏰ <b>সিডিউল পোস্ট সেভ হয়েছে!</b>\n📅 সময়: <b>{time_txt}</b>\n📌 ক্যাটাগরি: {cat_name}\n🔕 সাইলেন্ট মোড: {_ico(sched_silent)}\n🆔 ID: <code>{sched_id}</code>\n\n💡 <i>নির্ধারিত সময়ে পোস্ট হওয়ার সময় স্বয়ংক্রিয়ভাবে ওয়েবসাইট ও ওয়েব বটে ভিডিওটি যোগ হবে।</i>")
        update_user(chat_id, {"step":"none","pending_link":"","pending_short_link":"","pending_category":"","pending_schedule":"","temp_media_id":"","temp_media_type":"","pending_thumb_url":"","pending_web_title":"","pending_web_video_id":"","pending_web_post_link":""})
        return

    cat_id = user.get("pending_category","")
    if cat_id:
        cat = get_category(cat_id)
        count = _post_to_category(cat_id, mtype, mid, user, d_link, s_link, is_scheduled=False)
        protect = bool(get_setting("protect_content", 0))
        direct_silent = bool(get_setting("direct_silent_mode", 0))
        _inc_stat("uploads")
        bot.send_message(chat_id, f"✅ <b>পোস্ট সম্পন্ন!</b>\n📂 ক্যাটাগরি: <b>{_html.escape(str(cat['name'])) if cat else 'Unknown'}</b>\n📤 <b>{count}</b>টি চ্যানেলে পোস্ট হয়েছে।\n🔒 Protect: {_ico(protect)} | 🔕 Silent: {_ico(direct_silent)} | 🔗 LF: {_ico(user.get('link_filter'))} | 📝 TF: {_ico(user.get('text_filter'))}")
        update_user(chat_id, {"step":"none","pending_link":"","pending_short_link":"","pending_category":"","temp_media_id":"","temp_media_type":"","pending_thumb_url":"","pending_web_title":"","pending_web_video_id":"","pending_web_post_link":""})
        return

    cats = get_categories()
    if cats:
        update_user(chat_id, {"temp_media_id": mid, "temp_media_type": mtype, "step": "wait_category_select"})
        m = _mk()
        for c in cats:
            m.add(_btn(f"📂 {c['name']}", f"postcat_{c['cat_id']}"))
        m.add(_btn("🌐 সব চ্যানেলে পোস্ট করো","postcat_all"))
        bot.send_message(chat_id, "📂 <b>কোন ক্যাটাগরিতে পোস্ট করবেন?</b>\n\nএকটি ক্যাটাগরি সিলেক্ট করুন বা সব চ্যানেলে পোস্ট করুন।", reply_markup=m)
        return

    _do_post_all_channels(chat_id, user, mtype, mid, d_link, s_link)

def _do_post_all_channels(chat_id, user, mtype, mid, d_link, s_link, reset_state=True, is_scheduled=False):
    _set_post_ctx(user, d_link)
    ph = apply_filters(user.get('post_header',''), chat_id)
    pf = apply_filters(user.get('post_footer',''), chat_id)
    ph_t = f"{ph}\n\n" if ph else ""
    pf_t = f"\n\n{pf}" if pf else ""
    protect = bool(get_setting("protect_content", 0))
    silent = bool(get_setting("schedule_silent_mode" if is_scheduled else "direct_silent_mode", 0))
    rpt = max(1, min(user.get("link_repeat_count", 1), 5))

    file_count = _get_file_count_from_link(d_link)

    post_count = 0
    for ch in _collect_all_active_channels(include_log=True, dedupe_by_id_only=False):
        ch_type = ch.get("type", "ad")
        lang = ch.get("lang", "en")
        if lang not in LANG_TEXTS: lang = "en"
        L = LANG_TEXTS[lang]
        fc_txt = L["file_count"].format(count=file_count) if file_count > 0 else ""

        tut1 = resolve_channel_tutorial(ch, None, 1, user)
        tut2 = resolve_channel_tutorial(ch, None, 2, user)
        ch_ctx = {
            "lang": lang,
            "tutorial_url_1": tut1,
            "tutorial_url_2": tut2
        }

        if ch_type == "premium":
            pr_links = "\n".join([d_link]*rpt)
            links_str = pr_links   # আগে এই ভ্যারিয়েবল ছিল না → NameError হয়ে "পোস্ট অল" মাঝপথে থেমে যেত
            prem_caption = f"{ph_t}{fc_txt}{L['prem_caption_title']}\n{links_str}{pf_t}".strip() if user.get("btn_link_in_caption",1) else f"{ph_t}{fc_txt}{pf_t}".strip()
            pr_share = clean_html(prem_caption)
            prem_markup = _build_post_markup(user, d_link, pr_share, is_premium=True, ch=ch_ctx)
            try:
                _send_media(ch['channel_id'], mtype, mid, prem_caption, prem_markup, protect, disable_notification=silent)
                post_count += 1
            except Exception as e:
                logger.warning(f"Premium post {ch.get('name')}: {e}")
        elif ch_type == "log":
            try:
                log_cap = f"💾 <b>Backup</b> | 📅 {datetime.now().strftime('%Y-%m-%d %H:%M')}"
                _send_media(ch['channel_id'], mtype, mid, log_cap, None, False, track=False, disable_notification=silent)
            except Exception as e:
                logger.warning(f"Log post: {e}")
        else:  # ad
            ad_caption = f"{ph_t}{fc_txt}{L['ad_caption_cta']}{pf_t}".strip()
            dl_share_link = user.get("pending_web_post_link") or s_link
            ad_share = clean_html(ad_caption) + f"\n\n{L['dl_share_prefix']}\n{dl_share_link}"
            ad_markup = _build_post_markup(user, s_link, ad_share, is_premium=False, ch=ch_ctx)
            try:
                _send_media(ch['channel_id'], mtype, mid, ad_caption, ad_markup, protect, disable_notification=silent)
                post_count += 1
            except Exception as e:
                logger.warning(f"Ad post {ch.get('name')}: {e}")

    _inc_stat("uploads")
    if reset_state:
        bot.send_message(chat_id, f"✅ <b>পোস্ট সম্পন্ন!</b>\n📤 <b>{post_count}</b>টি চ্যানেলে পোস্ট হয়েছে।\n🔒 Protect: {_ico(protect)} | 🔕 Silent: {_ico(silent)} | 🔗 LF: {_ico(user.get('link_filter'))} | 📝 TF: {_ico(user.get('text_filter'))}")
        update_user(chat_id, {"step":"none","pending_link":"","pending_short_link":"","pending_category":"","temp_media_id":"","temp_media_type":"","post_header":"","post_footer":"","pending_thumb_url":"","pending_web_title":"","pending_web_video_id":"","pending_web_post_link":""})
    return post_count

# ══════════════════════════════════════════════════
#  ফাইল ডেলিভারি
# ══════════════════════════════════════════════════
def _deliver_files(chat_id, file_key, user, is_unlocked=False):
    if file_key.startswith("unprotect_"):
        raw = file_key[10:]  # "unprotect_" এর পরের অংশ
        parts = raw.rsplit("_", 1)  # শেষ _ দিয়ে split: [actual_key, token]
        if len(parts) == 2 and _KEY_RE.match(parts[0]) and _TOKEN_RE.match(parts[1]):
            actual_key, token = parts
            now = datetime.utcnow()
            # অ্যাটমিক রিডিম: একই টোকেন দুবার ব্যবহার করা যাবে না (রেস কন্ডিশন নেই),
            # টোকেন শুধু যে ইউজারের জন্য ইস্যু হয়েছে সেই ইউজারই ব্যবহার করতে পারবে।
            token_doc = unlock_tokens_col.find_one_and_update(
                {
                    "token": token,
                    "file_key": actual_key,
                    "user_id": str(chat_id),
                    "used": False,
                    "created_at": {"$gte": now - timedelta(seconds=UNLOCK_TOKEN_TTL)},
                },
                {"$set": {"used": True, "used_at": now}},
                return_document=ReturnDocument.BEFORE,
            )
            if token_doc:
                file_key = actual_key
                is_unlocked = True
                logger.info(f"✅ Unlock token verified for file_key={actual_key}, user={chat_id}")
            else:
                bot.send_message(chat_id, "❌ <b>আনলক টোকেন অবৈধ, মেয়াদোত্তীর্ণ বা ইতিমধ্যে ব্যবহৃত!</b>\nআবার অ্যাড দেখে চেষ্টা করুন।")
                return
        else:
            bot.send_message(chat_id, "❌ <b>অবৈধ আনলক লিংক!</b>\nসঠিক লিংক ব্যবহার করুন।")
            return

    # খালি/অবৈধ কী দিয়ে সব ফাইল ম্যাচ হওয়া আটকানো (IDOR ফিক্স)
    if not isinstance(file_key, str) or not _KEY_RE.match(file_key):
        bot.send_message(chat_id, "❌ <b>অবৈধ লিংক!</b>")
        return

    files = list(files_col.find({"$or": [{"file_key": file_key}, {"batch_id": file_key}]}))
    if not files:
        bot.send_message(chat_id, "❌ <b>ফাইল পাওয়া যায়নি!</b>\nলিংকটি মেয়াদোত্তীর্ণ হতে পারে।")
        return

    bot.send_message(chat_id, f"⏳ {'ফাইলগুলো' if len(files)>1 else 'ফাইলটি'} পাঠানো হচ্ছে...")
    uploader = get_user(files[0]['uploader'])
    h  = uploader.get('header','')
    f_ = uploader.get('footer','')
    caption = apply_filters(f"{h}\n\n{f_}".strip() if (h or f_) else "", files[0]['uploader'])

    mk = InlineKeyboardMarkup()
    if uploader.get("btn_tutorial", 1):
        for tut in tutorials_col.find():
            t_url = _valid_btn_url(tut.get('url'))
            if t_url:
                mk.add(InlineKeyboardButton(f"📽️ {tut.get('name', 'Tutorial')}", url=t_url))
    for ch in channels_col.find():
        c_url = _valid_btn_url(ch.get('url'))
        if c_url:
            mk.add(InlineKeyboardButton(f"📢 {ch.get('name', 'Channel')}", url=c_url))

    protect  = bool(get_setting("protect_content", 0))

    if protect and not is_unlocked:
        web_app_url = f"https://t.me/{WEBBOT_USERNAME}/app?startapp=dl_unprotect_{file_key}"
        mk.add(InlineKeyboardButton("🔓 গ্যালারিতে সেভ/ডাউনলোড (অ্যাড দেখুন)", url=web_app_url))
    elif is_unlocked:
        protect = False
        caption = "✅ <b>ডাউনলোড ও সেভ আনলক সম্পন্ন!</b>\n\nফাইলটি নিচে দেওয়া হলো। এখন আপনি এটি সরাসরি ডাউনলোড বা গ্যালারিতে সেভ করতে পারবেন।\n\n" + caption

    delivered = 0

    for f in files:
        sent_id = None
        kw = {"caption": caption, "reply_markup": mk if mk.keyboard else None, "protect_content": protect}
        try:
            res = None
            if f['type']=='document': res = bot.send_document(chat_id, f['file_id'], **kw)
            elif f['type']=='video':  res = bot.send_video(chat_id,    f['file_id'], **kw)
            elif f['type']=='photo':  res = bot.send_photo(chat_id,    f['file_id'], **kw)
            elif f['type']=='audio':  res = bot.send_audio(chat_id,    f['file_id'], caption=caption, reply_markup=kw['reply_markup'], protect_content=protect)
            if res: sent_id = res.message_id; delivered += 1
        except:
            # ফলব্যাক: সব লগ চ্যানেলের কপি থেকে একে একে চেষ্টা (যেকোনো একটি কাজ করলেই হবে)
            copies = list(f.get('log_copies') or [])
            if f.get('log_chat_id') and f.get('log_msg_id') and not any(
                    str(c.get('chat_id')) == str(f['log_chat_id']) and c.get('msg_id') == f['log_msg_id'] for c in copies):
                copies.append({"chat_id": f['log_chat_id'], "msg_id": f['log_msg_id']})
            for c in copies:
                try:
                    res = bot.copy_message(chat_id, c['chat_id'], c['msg_id'], caption=caption, reply_markup=mk if mk.keyboard else None, protect_content=protect)
                    sent_id = res.message_id; delivered += 1
                    break
                except Exception:
                    continue

        if sent_id and uploader.get("auto_delete", 0) > 0:
            queue_col.insert_one({"chat_id": chat_id, "message_id": sent_id, "delete_at": int(time.time()) + uploader["auto_delete"]*60})
        time.sleep(0.3)

    if delivered:
        _inc_stat("downloads", delivered)
        update_user(chat_id, {"total_downloads": user.get("total_downloads",0)+delivered})
        if uploader.get("auto_delete",0) > 0:
            bot.send_message(chat_id, f"⚠️ <i>ফাইল{'গুলো' if delivered>1 else 'টি'} <b>{uploader['auto_delete']} মিনিট</b> পর মুছে যাবে।</i>")
    else:
        bot.send_message(chat_id, "❌ ফাইল পাঠানো সম্ভব হয়নি।")

# ══════════════════════════════════════════════════
#  মেনু হেল্পার
# ══════════════════════════════════════════════════
def _mk(): return InlineKeyboardMarkup()
def _back(cb): return InlineKeyboardButton("🔙 ব্যাক", callback_data=cb)
def _btn(label, cb): return InlineKeyboardButton(label, callback_data=cb)

def _main_menu():
    m = _mk()
    m.add(_btn("📦 ব্যাচ আপলোড", "start_batch"))
    m.row(_btn("⚙️ সেটিংস", "settings"), _btn("📊 স্ট্যাটস", "show_stats"))
    m.row(_btn("📢 ব্রডকাস্ট", "broadcast"), _btn("⏰ সিডিউল", "menu_schedule"))
    m.row(_btn("📂 ক্যাটাগরি", "menu_categories"), _btn("ℹ️ হেল্প", "help_menu"))
    m.row(_btn("📊 পোল সিস্টেম", "menu_poll"), _btn("🕒 Temp Post", "menu_temp_post"))
    wc_cnt = _wc_count()
    wc_lbl = f"⏳ ওয়েটিং চ্যানেল ({wc_cnt})" if wc_cnt else "⏳ ওয়েটিং চ্যানেল"
    m.row(_btn(wc_lbl, "wc_menu"), _btn("🔁 পুরনো পোস্ট রিপোস্ট", "menu_repost"))
    return m

def _admin_reply_keyboard():
    rk = ReplyKeyboardMarkup(resize_keyboard=True)
    rk.row(KeyboardButton("📦 ব্যাচ আপলোড"), KeyboardButton("🤖 এডমিন প্যানেল"))
    rk.row(KeyboardButton("❌ বাতিল"))
    return rk

def _post_btn_menu(u):
    dl  = _ico(u.get("btn_download",1))
    dl1 = _ico(u.get("btn_download_1",1))
    dl2 = _ico(u.get("btn_download_2",1))
    sh  = _ico(u.get("btn_share",1))
    tut = _ico(u.get("btn_tutorial",1))
    lc  = _ico(u.get("btn_link_in_caption",1))
    at  = _ico(u.get("auto_title_from_caption",1))
    rc  = u.get("link_repeat_count",1)

    m = _mk()
    m.row(_btn(f"📥 ডাউনলোড ১ বাটন {dl1}", "togbtn_download_1"), _btn(f"📥 ডাউনলোড ২ বাটন {dl2}", "togbtn_download_2"))
    m.row(_btn(f"📥 মাষ্টার ডাউনলোড {dl}", "togbtn_download"), _btn(f"🔗 শেয়ার বাটন {sh}",    "togbtn_share"))
    m.row(_btn(f"📽️ টিউটোরিয়াল {tut}",   "togbtn_tutorial"), _btn(f"📝 ক্যাপশনে লিংক {lc}", "togbtn_link_caption"))
    m.row(_btn(f"🤖 অটো টাইটেল {at}",     "togbtn_auto_title"), _btn(f"🔄 লিংক রিপিট: {rc}x", "set_link_repeat"))
    m.add(_btn("🔘 কাস্টম ডাউনলোড টেক্সট/লিংক", "menu_custom_dl"))
    m.add(_btn("➕ সাধারণ কাস্টম বাটন", "menu_custom_buttons"))
    m.add(_back("menu_post_settings"))
    return m

# ══════════════════════════════════════════════════
#  কলব্যাক হ্যান্ডলার
# ══════════════════════════════════════════════════
# ══════════════════════════════════════════════════
#  🕒 TEMP POST — সময় সেট করে পোস্ট, সময় শেষে অটো ডিলিট
#  মেনু → Temp Post → সময় → (ভিডিও/ছবি/ফাইল ও/বা টেক্সট) → ক্যাটাগরি
# ══════════════════════════════════════════════════
TEMP_MAX_MINUTES = 47 * 60          # টেলিগ্রাম ৪৮ ঘণ্টার বেশি পুরনো মেসেজ ডিলিট করতে দেয় না
TEMP_DURATIONS = [30, 60, 180, 360, 720, 1440]   # প্রিসেট (মিনিট)
TEMP_MAX_ATTEMPTS = 5               # ডিলিট ব্যর্থ হলে সর্বোচ্চ চেষ্টা
BOT_TZ_NAME = os.environ.get("BOT_TZ", "Asia/Dhaka")

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_UNIT_MIN = {"": 1, "m": 1, "min": 1, "mins": 1, "minute": 1, "minutes": 1, "মিনিট": 1, "মি": 1,
             "h": 60, "hr": 60, "hrs": 60, "hour": 60, "hours": 60, "ঘণ্টা": 60, "ঘন্টা": 60, "ঘণ্টা": 60,
             "d": 1440, "day": 1440, "days": 1440, "দিন": 1440}


def parse_duration_minutes(text):
    """'30', '30m', '2h', '1d', '1h30m', '২ ঘণ্টা' → মিনিট (int)। অবৈধ হলে None।"""
    s = (text or "").strip().lower().translate(_BN_DIGITS)
    if not s:
        return None
    pos, total, found = 0, 0.0, False
    for m in re.finditer(r"\s*(\d+(?:\.\d+)?)\s*([a-zA-Zঀ-৿]*)", s):
        if m.start() != pos:
            return None
        unit = m.group(2)
        if unit not in _UNIT_MIN:
            return None
        total += float(m.group(1)) * _UNIT_MIN[unit]
        pos, found = m.end(), True
    if not found or pos != len(s.rstrip()) and s[pos:].strip():
        return None
    minutes = int(round(total))
    return minutes if minutes >= 1 else None


def fmt_duration(minutes):
    minutes = int(minutes)
    d, rem = divmod(minutes, 1440)
    h, mi = divmod(rem, 60)
    parts = []
    if d: parts.append(f"{d} দিন")
    if h: parts.append(f"{h} ঘণ্টা")
    if mi or not parts: parts.append(f"{mi} মিনিট")
    return " ".join(parts)


def _tp_local_time(ts):
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(ts, ZoneInfo(BOT_TZ_NAME)).strftime("%d %b, %I:%M %p")
    except Exception:
        if BOT_TZ_NAME == "Asia/Dhaka":
            return datetime.fromtimestamp(ts, timezone(timedelta(hours=6))).strftime("%d %b, %I:%M %p")
        return datetime.fromtimestamp(ts).strftime("%d %b, %I:%M %p")


def _tp_clear(cid):
    update_user(cid, {"step": "none", "tp_minutes": 0, "tp_text": "", "tp_media_id": "", "tp_media_type": ""})


def _tp_is_parse_error(e):
    return "parse entities" in str(e).lower() or "can't parse" in str(e).lower()


def _tp_send(target, text, mtype, mid, disable_notification=False):
    """একটি চ্যানেলে Temp Post পাঠায়। সফল হলে পাঠানো সব message_id-র লিস্ট ফেরত দেয়।"""
    text = text or ""
    ids = []
    extra = {"disable_notification": True} if disable_notification else {}

    def attempt(fn, *a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:
            if _tp_is_parse_error(e):            # ইউজারের টেক্সটে ভুল HTML থাকলে প্লেইন টেক্সট হিসেবে পাঠানো
                k2 = dict(k)
                if "caption" in k2 and k2["caption"]: k2["caption"] = _html.escape(k2["caption"])
                if "text" in k2: k2["text"] = _html.escape(k2["text"])
                return fn(*a, **k2)
            raise

    if mid and mtype in ("photo", "video", "document", "audio"):
        senders = {"photo": bot.send_photo, "video": bot.send_video, "document": bot.send_document, "audio": bot.send_audio}
        cap = text if 0 < len(text) <= 1024 else None
        res = attempt(senders[mtype], target, mid, caption=cap, **extra)
        ids.append(res.message_id)
        if text and cap is None:                 # ক্যাপশন ১০২৪ অক্ষরের বেশি → আলাদা মেসেজ
            res2 = attempt(bot.send_message, target, text=text, **extra)
            ids.append(res2.message_id)
    elif text:
        res = attempt(bot.send_message, target, text=text, **extra)
        ids.append(res.message_id)
    return ids


def _tp_channels_for(cat_id):
    """ক্যাটাগরির (বা সব) চালু চ্যানেল — লগ চ্যানেল বাদ। [(name, channel_id)]"""
    out, seen = [], set()
    if cat_id == "all":
        src = _collect_all_active_channels(include_log=False, dedupe_by_id_only=True)
    else:
        cat = get_category(cat_id)
        src = (cat or {}).get("channels", [])
    for ch in src:
        if not _is_channel_active(ch):
            continue
        if ch.get("type") == "log":
            continue
        raw = str(ch.get("channel_id", "")).strip()
        key = _norm_ch_key(raw)
        if not key or key in seen:
            continue
        seen.add(key)
        try: target = int(raw)
        except ValueError: target = raw
        out.append((ch.get("name") or raw, target))
    return out


def _tp_content_summary(user):
    txt = (user.get("tp_text") or "").strip()
    mt = user.get("tp_media_type") or ""
    icons = {"video": "🎬 ভিডিও", "photo": "🖼️ ছবি", "document": "📄 ফাইল", "audio": "🎵 অডিও"}
    parts = []
    if mt: parts.append(icons.get(mt, "📎 মিডিয়া"))
    if txt:
        short = txt if len(txt) <= 80 else txt[:80] + "…"
        parts.append("📝 " + _html.escape(short))
    return "\n".join(parts) if parts else "—"


def _tp_ask_category(cid, user):
    cats = get_categories()
    m = _mk()
    for c in cats:
        cnt = len(_tp_channels_for(c['cat_id']))
        m.add(_btn(f"📂 {c['name']} ({cnt}টি)", f"tp_cat_{c['cat_id']}"))
    all_cnt = len(_tp_channels_for("all"))
    m.add(_btn(f"🌐 সব চ্যানেলে ({all_cnt}টি)", "tp_cat_all"))
    m.row(_btn("🗑 কন্টেন্ট বদলাবো", "tp_reset"), _btn("❌ বাতিল", "tp_cancel"))
    bot.send_message(
        cid,
        f"✅ <b>কন্টেন্ট নেওয়া হয়েছে</b>\n{'─'*24}\n{_tp_content_summary(user)}\n{'─'*24}\n"
        f"⏱ ডিলিট হবে: <b>{fmt_duration(user.get('tp_minutes') or 0)}</b> পর\n\n"
        f"📂 <b>কোন ক্যাটাগরিতে পোস্ট করবেন?</b>\n"
        f"<i>💡 নতুন কোনো চ্যানেল ক্যাটাগরিতে যুক্ত না থাকলে <b>🌐 সব চ্যানেলে</b> সিলেক্ট করলে সব চালু চ্যানেলেই পোস্ট হবে।</i>\n"
        f"<i>💡 আরও টেক্সট/ভিডিও পাঠালে কন্টেন্টে যোগ হবে (ভিডিও + টেক্সট একসাথে)।</i>",
        reply_markup=m)


def _tp_start_content(cid, minutes):
    update_user(cid, {"tp_minutes": int(minutes), "tp_text": "", "tp_media_id": "", "tp_media_type": "", "step": "wait_temp_content"})
    m = _mk(); m.add(_btn("❌ বাতিল", "tp_cancel"))
    bot.send_message(
        cid,
        f"🕒 <b>Temp Post</b> — ⏱ <b>{fmt_duration(minutes)}</b> পর অটো ডিলিট\n\n"
        f"এখন পোস্টের কন্টেন্ট পাঠান:\n• 🎬 ভিডিও / 🖼️ ছবি / 📄 ফাইল\n• 📝 টেক্সট\n• অথবা ভিডিওর সাথে ক্যাপশন দিয়ে <b>দুটো একসাথে</b>",
        reply_markup=m)


def _tp_duration_menu(cid, mid=None):
    update_user(cid, {"step": "wait_temp_duration"})
    m = _mk()
    row = []
    for mins in TEMP_DURATIONS:
        row.append(_btn(f"⏱️ {fmt_duration(mins)}", f"tp_dur_{mins}"))
        if len(row) == 2: m.row(*row); row = []
    if row: m.row(*row)
    m.add(_btn("✍️ নিজে লিখব (যেমন 45m, 2h, 1h30m)", "tp_dur_custom"))
    m.add(_back("menu_temp_post"))
    txt = ("🕒 <b>Temp Post — সময় সেট করুন</b>\n\nকতক্ষণ পর পোস্টটি নিজে থেকে ডিলিট হবে?\n"
           f"<i>সর্বোচ্চ {fmt_duration(TEMP_MAX_MINUTES)} (টেলিগ্রাম ৪৮ ঘণ্টার বেশি পুরনো মেসেজ ডিলিট করতে দেয় না)।</i>")
    if mid: bot.edit_message_text(txt, cid, mid, reply_markup=m)
    else: bot.send_message(cid, txt, reply_markup=m)


def _tp_active_groups():
    groups = {}
    for d in temp_posts_col.find({"status": {"$in": ["active", "deleting"]}}):
        g = groups.setdefault(d["group_id"], {"group_id": d["group_id"], "delete_at": d["delete_at"], "n": 0, "title": d.get("summary", "")})
        g["n"] += 1
        g["delete_at"] = min(g["delete_at"], d["delete_at"])
    return sorted(groups.values(), key=lambda g: g["delete_at"])


def _tp_do_post(cid, user, cat_id):
    minutes = int(user.get("tp_minutes") or 0)
    text = (user.get("tp_text") or "").strip()
    mid, mtype = user.get("tp_media_id") or "", user.get("tp_media_type") or ""
    if minutes < 1 or not (text or mid):
        bot.send_message(cid, "⚠️ কন্টেন্ট বা সময় সেট নেই। আবার শুরু করুন।", reply_markup=_main_menu()); _tp_clear(cid); return
    targets = _tp_channels_for(cat_id)
    if not targets:
        bot.send_message(cid, "⚠️ এই ক্যাটাগরিতে কোনো চালু চ্যানেল নেই।"); return

    cat_name = "সব চ্যানেল" if cat_id == "all" else ((get_category(cat_id) or {}).get("name") or cat_id)
    group_id = uuid.uuid4().hex[:8]
    delete_at = int(time.time()) + minutes * 60
    summary = ((text or "").replace("\n", " ")[:40]) or {"video": "ভিডিও", "photo": "ছবি", "document": "ফাইল", "audio": "অডিও"}.get(mtype, "পোস্ট")
    ok, fail = [], []
    tp_silent = bool(get_setting("direct_silent_mode", 0))
    status_msg = bot.send_message(cid, f"⏳ <b>{len(targets)}</b>টি চ্যানেলে পোস্ট হচ্ছে...")
    for name, target in targets:
        try:
            ids = _tp_send(target, text, mtype, mid, disable_notification=tp_silent)
            temp_posts_col.insert_one({
                "group_id": group_id, "admin_id": str(cid), "chat_id": target, "channel_name": name,
                "message_ids": ids, "delete_at": delete_at, "status": "active", "attempts": 0,
                "cat_name": cat_name, "summary": summary, "created_at": datetime.now().isoformat()})
            ok.append(name)
        except Exception as e:
            logger.warning(f"TempPost [{name} / {target}]: {type(e).__name__}: {e}")
            fail.append(f"{name}: {str(e)[:90]}")
        time.sleep(0.3)

    _tp_clear(cid)
    lines = [f"✅ <b>Temp Post সম্পন্ন!</b>", f"📂 ক্যাটাগরি: <b>{_html.escape(str(cat_name))}</b>",
             f"📤 পোস্ট হয়েছে: <b>{len(ok)}/{len(targets)}</b>টি চ্যানেলে",
             f"🗑 অটো ডিলিট: <b>{_tp_local_time(delete_at)}</b> ({fmt_duration(minutes)} পর)", f"🆔 <code>{group_id}</code>"]
    if tp_silent:
        lines.insert(3, "🔕 সাইলেন্ট মোড: চালু")
    if fail:
        lines.append("\n⚠️ <b>ব্যর্থ:</b>\n" + "\n".join(f"• {_html.escape(x)}" for x in fail))
        lines.append("💡 বটকে চ্যানেলে অ্যাডমিন (পোস্ট করার অনুমতিসহ) করুন।")
    m = _mk()
    if ok: m.add(_btn("🗑 এখনই ডিলিট করুন", f"tp_del_{group_id}"))
    m.add(_btn("🕒 Temp Post মেনু", "menu_temp_post"))
    try: bot.delete_message(cid, status_msg.message_id)
    except Exception: pass
    bot.send_message(cid, "\n".join(lines), reply_markup=m)


def _handle_temp_callback(call, cid, mid, data):
    try: bot.answer_callback_query(call.id)
    except Exception: pass
    user = get_user(cid)

    if data == "menu_temp_post":
        update_step(cid, "none")
        n = len(_tp_active_groups())
        m = _mk()
        m.add(_btn("➕ নতুন Temp Post", "tp_new"))
        m.add(_btn(f"📋 সক্রিয় Temp Post ({n}টি)", "tp_list"))
        m.add(_back("main_menu"))
        bot.edit_message_text(
            "🕒 <b>Temp Post</b>\n" + "─" * 26 + "\n"
            "সময় সেট করে ভিডিও/টেক্সট পোস্ট করুন — ক্যাটাগরির চ্যানেলগুলোতে পোস্ট হবে এবং <b>সেট করা সময়ে নিজে থেকে ডিলিট</b> হয়ে যাবে।\n\n"
            "⚠️ বটকে চ্যানেলে <b>মেসেজ ডিলিট</b> করার অনুমতি দিতে হবে।",
            cid, mid, reply_markup=m)
    elif data == "tp_new":
        _tp_duration_menu(cid, mid)
    elif data == "tp_dur_custom":
        update_step(cid, "wait_temp_duration")
        m = _mk(); m.add(_btn("❌ বাতিল", "tp_cancel"))
        bot.send_message(cid, "✍️ সময় লিখুন। উদাহরণ: <code>45m</code>, <code>2h</code>, <code>1h30m</code>, <code>1d</code> (শুধু সংখ্যা লিখলে মিনিট)।", reply_markup=m)
    elif data.startswith("tp_dur_"):
        try: mins = int(data[7:])
        except ValueError: return
        if mins < 1 or mins > TEMP_MAX_MINUTES: return
        _tp_start_content(cid, mins)
    elif data == "tp_reset":
        mins = int(user.get("tp_minutes") or 0)
        if mins: _tp_start_content(cid, mins)
        else: _tp_duration_menu(cid)
    elif data == "tp_cancel":
        _tp_clear(cid)
        s = get_stats()
        bot.edit_message_text(f"❌ Temp Post বাতিল।\n\n👥 মোট ইউজার : <b>{s['total_users']}</b>", cid, mid, reply_markup=_main_menu())
    elif data.startswith("tp_cat_"):
        cat_id = data[7:]
        if user.get("step") != "wait_temp_content" and not (user.get("tp_text") or user.get("tp_media_id")):
            bot.send_message(cid, "⚠️ সেশন শেষ। আবার শুরু করুন।", reply_markup=_main_menu()); return
        # ডাবল-ক্লিকে দুবার পোস্ট ঠেকাতে ধাপ আগেই বদলে নেওয়া
        update_step(cid, "none")
        _tp_do_post(cid, get_user(cid), cat_id)
    elif data == "tp_list":
        groups = _tp_active_groups()
        m = _mk()
        if not groups:
            txt = "📋 <b>সক্রিয় Temp Post</b>\n\nএখন কোনো সক্রিয় Temp Post নেই।"
        else:
            lines = [f"📋 <b>সক্রিয় Temp Post ({len(groups)}টি)</b>\n"]
            now = int(time.time())
            for g in groups[:15]:
                left = max(0, (g["delete_at"] - now) // 60)
                lines.append(f"• <code>{g['group_id']}</code> — {_html.escape(g['title'])}\n   ⏳ বাকি: {fmt_duration(left) if left else '১ মিনিটের কম'} | 📢 {g['n']}টি চ্যানেল")
                m.add(_btn(f"🗑 ডিলিট {g['group_id']}", f"tp_del_{g['group_id']}"))
            txt = "\n".join(lines)
        m.add(_back("menu_temp_post"))
        bot.edit_message_text(txt, cid, mid, reply_markup=m)
    elif data.startswith("tp_del_"):
        gid = data[7:]
        n = temp_posts_col.update_many({"group_id": gid, "status": "active"}, {"$set": {"delete_at": 0}}).modified_count
        if n:
            _temp_post_tick()
            bot.send_message(cid, f"🗑 <code>{gid}</code> — ডিলিট প্রক্রিয়া শুরু হয়েছে ({n}টি চ্যানেল)।")
        else:
            bot.send_message(cid, "⚠️ এই Temp Post আগেই ডিলিট হয়েছে বা পাওয়া যায়নি।")


def _handle_temp_message(message, cid, user, step):
    """Temp Post ধাপের মেসেজ হ্যান্ডেল। হ্যান্ডেল করলে True।"""
    text = (message.text or message.caption or "").strip()
    if step == "wait_temp_duration":
        if not message.text:
            return False
        mins = parse_duration_minutes(text)
        if mins is None:
            bot.send_message(cid, "⚠️ সময় বোঝা যায়নি। উদাহরণ: <code>45m</code>, <code>2h</code>, <code>1h30m</code>, <code>1d</code>")
        elif mins > TEMP_MAX_MINUTES:
            bot.send_message(cid, f"⚠️ সর্বোচ্চ <b>{fmt_duration(TEMP_MAX_MINUTES)}</b> দেওয়া যাবে (টেলিগ্রামের ৪৮ ঘণ্টার সীমা)।")
        else:
            _tp_start_content(cid, mins)
        return True

    if step == "wait_temp_content":
        updates = {}
        if message.photo:
            updates.update(tp_media_id=message.photo[-1].file_id, tp_media_type="photo")
        elif message.video:
            updates.update(tp_media_id=message.video.file_id, tp_media_type="video")
        elif message.document:
            updates.update(tp_media_id=message.document.file_id, tp_media_type="document")
        elif message.audio:
            updates.update(tp_media_id=message.audio.file_id, tp_media_type="audio")
        if text:
            if len(text) > 4000:
                bot.send_message(cid, "⚠️ টেক্সট অনেক বড় (সর্বোচ্চ ৪০০০ অক্ষর)।"); return True
            updates["tp_text"] = text
        if not updates:
            return False
        update_user(cid, updates)
        _tp_ask_category(cid, get_user(cid))
        return True
    return False


# ── অটো-ডিলিট ওয়ার্কার ──
def _tp_notify(admin_id, msg):
    try: bot.send_message(admin_id, msg)
    except Exception: pass


def _temp_post_tick():
    now = int(time.time())
    # আটকে থাকা (ক্র্যাশের পর "deleting") রেকর্ড আবার সক্রিয় করা
    temp_posts_col.update_many({"status": "deleting", "claimed_at": {"$lt": now - 120}}, {"$set": {"status": "active"}})
    for d in list(temp_posts_col.find({"status": "active", "delete_at": {"$lte": now}})):
        # অ্যাটমিক ক্লেইম — একাধিক প্রসেস/থ্রেডে একই পোস্ট দুবার ডিলিট হবে না
        claimed = temp_posts_col.update_one({"_id": d["_id"], "status": "active"}, {"$set": {"status": "deleting", "claimed_at": now}})
        if claimed.modified_count != 1:
            continue
        remaining, last_err = [], ""
        for m_id in d.get("message_ids", []):
            try:
                bot.delete_message(d["chat_id"], m_id)
            except Exception as e:
                desc = str(e).lower()
                if "message to delete not found" in desc or "message_id_invalid" in desc:
                    continue                         # আগেই মুছে গেছে
                remaining.append(m_id); last_err = str(e)[:120]
        if not remaining:
            temp_posts_col.delete_one({"_id": d["_id"]})
            if not temp_posts_col.find_one({"group_id": d["group_id"], "status": {"$in": ["active", "deleting"]}}):
                _tp_notify(d["admin_id"], f"🗑 <b>Temp Post মুছে গেছে</b>\n🆔 <code>{d['group_id']}</code> — {_html.escape(d.get('summary',''))}")
            continue
        attempts = d.get("attempts", 0) + 1
        if attempts >= TEMP_MAX_ATTEMPTS:
            temp_posts_col.update_one({"_id": d["_id"]}, {"$set": {"status": "failed", "message_ids": remaining, "last_error": last_err}})
            _tp_notify(d["admin_id"],
                       f"⚠️ <b>Temp Post ডিলিট করা যায়নি</b>\n📢 {_html.escape(str(d.get('channel_name')))}\n❗ {_html.escape(last_err)}\n"
                       f"💡 বটকে ওই চ্যানেলে <b>Delete messages</b> অনুমতি দিন, তারপর হাতে মুছুন।")
        else:
            temp_posts_col.update_one({"_id": d["_id"]}, {"$set": {"status": "active", "message_ids": remaining,
                                                                  "attempts": attempts, "delete_at": now + 60}})


def _temp_post_worker():
    while True:
        if not _MONGO_VALID:
            time.sleep(60)
            continue
        try:
            _temp_post_tick()
        except Exception as e:
            logger.error(f"TempPost worker: {type(e).__name__}: {e}")
        time.sleep(15)

threading.Thread(target=_temp_post_worker, daemon=True).start()

# ══════════════════════════════════════════════════
#  📡 অটো চ্যানেল ডিটেকশন
#  বটকে কোনো চ্যানেলে অ্যাডমিন বানালে বট নিজে থেকেই এডমিনকে মেসেজ দেয়,
#  কনফার্ম করলে এক ক্লিকে চ্যানেল সেভ হয় (Ad / Premium / Log / Force Sub
#  এবং চাইলে ক্যাটাগরিতেও)। পোলিং মোডেই কাজ করে — Render ফ্রি টায়ারে সমস্যা নেই।
# ══════════════════════════════════════════════════
ALLOWED_UPDATES = [
    "message", "edited_message", "channel_post", "edited_channel_post",
    "inline_query", "chosen_inline_result", "callback_query",
    "shipping_query", "pre_checkout_query", "poll", "poll_answer",
    "my_chat_member", "chat_join_request",
]

_DC_TYPE_NAMES = {"ad": "📺 Ad", "premium": "💎 Premium", "log": "💾 Log", "fs": "🔒 Force Sub"}
_DC_LANGS = [("bn", "🇧🇩 বাংলা"), ("hi", "🇮🇳 Hindi"), ("en", "🇬🇧 English")]

def _sbtn(label, cb_data, style=None):
    """রঙসহ বাটন (style: primary / success / danger)"""
    b = _btn(label, cb_data)
    if style: b.style = style
    return b

def _dc_edit(txt, cid, mid, m=None):
    try:
        bot.edit_message_text(txt, cid, mid, reply_markup=m, disable_web_page_preview=True)
    except Exception as e:
        if "not modified" not in str(e):
            logger.warning(f"DetectChannel edit: {e}")

def _dc_saved_where(ch_id):
    """চ্যানেলটি বর্তমানে কোথায় কোথায় সেভ আছে"""
    where = []
    for c in auto_channels_col.find({"channel_id": ch_id}):
        where.append(_DC_TYPE_NAMES.get(c.get("type"), str(c.get("type", "?"))))
    if force_sub_col.find_one({"channel_id": ch_id}):
        where.append(_DC_TYPE_NAMES["fs"])
    for cat in categories_col.find({"channels.channel_id": ch_id}, {"name": 1}):
        where.append(f"📂 {_html.escape(str(cat.get('name', '?')))}")
    return where

def _dc_perm_text(member):
    def f(attr): return "✅" if getattr(member, attr, False) else "❌"
    return (f"{f('can_post_messages')} পোস্ট  {f('can_edit_messages')} এডিট  "
            f"{f('can_delete_messages')} ডিলিট  {f('can_invite_users')} ইনভাইট")

def _dc_header(rec):
    uname = f"@{rec['username']}" if rec.get("username") else "🔒 প্রাইভেট"
    saved = _dc_saved_where(rec["channel_id"])
    return (f"📡 <b>{_html.escape(rec.get('name', '?'))}</b>\n"
            f"🆔 <code>{rec['channel_id']}</code> | {uname}\n"
            f"💾 সেভ আছে: <b>{', '.join(saved) if saved else 'কোথাও না'}</b>\n")

_DC_RECENT_NOTIFY = {}
_WC_BOOTSTRAPPED = False
_ME_BOT_ID_CACHE = None

def _wc_publish(channel_id, title="", username="", invite_link="", category="",
                channel_type="", lang="", clear_dismiss=False):
    """অন্য কানেক্টেড বটগুলোর 'ওয়েটিং চ্যানেল'-এ চ্যানেলটি (ক্যাটাগরিসহ) পাঠায়।"""
    if not shared_channels:
        return None
    try:
        return shared_channels.publish_channel(
            channel_id=channel_id,
            title=title,
            username=username,
            invite_link=invite_link,
            category=category,
            channel_type=channel_type,
            lang=lang,
            source_bot="shortener_bot",
            clear_dismiss_for="shortener_bot" if clear_dismiss else None,
        )
    except Exception as e:
        logger.warning(f"WaitingChannel publish error: {e}")
        return None

def _wc_existing_ids():
    ids = set()
    try:
        for c in auto_channels_col.find({}, {"channel_id": 1}):
            k = _norm_ch_key(c.get("channel_id"))
            if k: ids.add(k)
        for cat in categories_col.find({}, {"channels": 1}):
            for c in (cat.get("channels") or []):
                if isinstance(c, dict):
                    k = _norm_ch_key(c.get("channel_id"))
                    if k: ids.add(k)
        for fc in force_sub_col.find({}, {"channel_id": 1}):
            k = _norm_ch_key(fc.get("channel_id"))
            if k: ids.add(k)
    except Exception as e:
        logger.warning(f"_wc_existing_ids error: {e}")
    return ids

def _wc_ensure_bootstrapped():
    global _WC_BOOTSTRAPPED
    if _WC_BOOTSTRAPPED or not shared_channels:
        return
    try:
        shared_channels.sync_existing_mongo_channels()
        _WC_BOOTSTRAPPED = True
    except Exception as e:
        logger.debug(f"WaitingChannel bootstrap skipped: {e}")

def _wc_list(include_dismissed=False):
    if not shared_channels:
        return []
    _wc_ensure_bootstrapped()
    try:
        return shared_channels.list_waiting_for(
            "shortener_bot",
            existing_channel_ids=_wc_existing_ids(),
            include_dismissed=include_dismissed,
        )
    except Exception as e:
        logger.warning(f"_wc_list error: {e}")
        return []

def _wc_count():
    try:
        return len(_wc_list())
    except Exception:
        return 0

def _wc_get_bot_id():
    global _ME_BOT_ID_CACHE
    if _ME_BOT_ID_CACHE:
        return _ME_BOT_ID_CACHE
    me = bot.get_me()
    _ME_BOT_ID_CACHE = me.id
    return _ME_BOT_ID_CACHE

def _wc_check_admin(raw_cid):
    """Shortener Bot ওই চ্যানেলে Admin কি না যাচাই করে। (ok, chat_id_str, title, username, err_msg)"""
    raw = str(raw_cid or "").strip()
    if not raw:
        return False, "", "", "", "চ্যানেল আইডি খালি।"
    try:
        target = int(raw)
    except ValueError:
        target = raw
    try:
        chat = bot.get_chat(target)
        resolved_id = str(chat.id)
        title = chat.title or raw
        username = chat.username or ""
    except Exception as e:
        return False, raw, "", "", f"চ্যানেল খুঁজে পাওয়া যায়নি ({str(e)[:80]})। আগে বটকে চ্যানেলে Admin বানান।"
    try:
        me_id = _wc_get_bot_id()
        mem = bot.get_chat_member(chat.id, me_id)
        if getattr(mem, "status", "") not in ("administrator", "creator"):
            return False, resolved_id, title, username, "Shortener Bot এখনো এই চ্যানেলে Admin নয়! আগে Admin বানান।"
    except Exception as e:
        return False, resolved_id, title, username, f"অ্যাডমিন যাচাই ব্যর্থ ({str(e)[:80]})।"
    return True, resolved_id, title, username, ""

def _wc_find_or_create_category(cat_name, lang="en"):
    clean_nm = shared_channels.clean_category(cat_name) if shared_channels else str(cat_name or "").strip()
    if not clean_nm:
        return None
    low = clean_nm.lower()
    for c in get_categories():
        if str(c.get("name") or "").strip().lower() == low:
            return c
    new_id = str(uuid.uuid4().hex)[:8]
    doc = {
        "cat_id": new_id,
        "name": clean_nm,
        "lang": lang if lang in LANG_TEXTS else "en",
        "channels": [],
        "created_at": datetime.now().isoformat(),
    }
    categories_col.insert_one(doc)
    try:
        sync_categories_to_firebase()
    except Exception as e:
        logger.warning(f"Category sync: {e}")
    return get_category(new_id)

def _wc_add_item(item, ch_type=None, lang=None, cat_name=None, explicit_cat_id=None, skip_admin_check=False):
    """ওয়েটিং চ্যানেল থেকে ১-ক্লিকে চ্যানেল (ও ক্যাটাগরি) Shortener Bot-এ যোগ করে। (ok, message)"""
    raw_cid = item.get("channel_id") or ""
    title = item.get("title") or raw_cid
    username = item.get("username") or ""
    c_type = (ch_type or item.get("channel_type") or "ad").strip().lower()
    if c_type not in ("ad", "premium", "log", "fs"):
        c_type = "ad"
    c_lang = (lang or item.get("lang") or "en").strip().lower()
    if c_lang not in LANG_TEXTS:
        c_lang = "en"

    resolved_id = str(raw_cid).strip()
    if not skip_admin_check:
        ok, resolved_id, fresh_title, fresh_uname, err = _wc_check_admin(raw_cid)
        if not ok:
            return False, err
        if fresh_title:
            title = fresh_title
        if fresh_uname:
            username = fresh_uname

    if c_type == "fs":
        if not force_sub_col.find_one({"channel_id": resolved_id}):
            url = item.get("invite_link") or (f"https://t.me/{username}" if username else "")
            if not url:
                try:
                    url = bot.export_chat_invite_link(int(resolved_id))
                except Exception:
                    url = ""
            if not url:
                return False, "ইনভাইট লিংক তৈরি করা যায়নি! বটকে 'Invite Users' পারমিশন দিন।"
            force_sub_col.insert_one({
                "fs_id": uuid.uuid4().hex[:8],
                "name": title,
                "channel_id": resolved_id,
                "url": url,
                "status": "on",
            })
        _wc_publish(resolved_id, title=title, username=username, channel_type="fs", clear_dismiss=True)
        return True, f"✅ <b>{_html.escape(str(title))}</b> → 🔒 Force Sub হিসেবে যোগ হয়েছে!"

    _ensure_auto_channel_record(title, resolved_id, ch_type=c_type, lang=c_lang)
    cat_obj = None
    if explicit_cat_id:
        cat_obj = get_category(explicit_cat_id)
    else:
        target_cat = cat_name if cat_name is not None else (item.get("category") or "")
        if target_cat:
            cat_obj = _wc_find_or_create_category(target_cat, lang=c_lang)

    cat_label = ""
    if cat_obj:
        channels = list(cat_obj.get("channels") or [])
        ch_key = _norm_ch_key(resolved_id)
        if not any(_norm_ch_key(c.get("channel_id")) == ch_key for c in channels):
            channels.append({
                "name": title,
                "channel_id": resolved_id,
                "type": c_type,
                "lang": c_lang,
                "tutorial_url_1": "",
                "tutorial_url_2": "",
                "status": "on",
            })
            categories_col.update_one({"_id": cat_obj["_id"]}, {"$set": {"channels": channels}})
            try:
                sync_categories_to_firebase()
            except Exception:
                pass
        cat_label = cat_obj.get("name") or ""

    detected_ch_col.update_one({"channel_id": resolved_id}, {"$set": {"status": "saved"}})
    _wc_publish(
        resolved_id,
        title=title,
        username=username,
        category=cat_label,
        channel_type=c_type,
        lang=c_lang,
        clear_dismiss=True,
    )
    type_lbl = _DC_TYPE_NAMES.get(c_type, c_type)
    cat_part = f" · 📂 <b>{_html.escape(str(cat_label))}</b>" if cat_label else ""
    return True, f"✅ <b>{_html.escape(str(title))}</b> → {type_lbl}{cat_part} যোগ হয়েছে!"

def _wc_render_list(cid, mid, page=0):
    items = _wc_list()
    per_page = 6
    total = len(items)
    max_page = max(0, (total - 1) // per_page)
    page = max(0, min(page, max_page))
    chunk = items[page * per_page : (page + 1) * per_page]
    dismissed_cnt = (
        shared_channels.count_dismissed_for("shortener_bot", _wc_existing_ids())
        if shared_channels else 0
    )

    m = _mk()
    if not chunk:
        txt = (
            "⏳ <b>ওয়েটিং চ্যানেল</b>\n"
            f"{'─'*26}\n"
            "✅ এখন কোনো ওয়েটিং চ্যানেল নেই!\n\n"
            "💡 <i>অন্য কোনো কানেক্টেড বটে (যেমন Approve Bot) নতুন চ্যানেল অ্যাড করলে বা বট অ্যাডমিন হলে তা এখানে স্বয়ংক্রিয়ভাবে দেখাবে।</i>"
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
                f"• <b>{_html.escape(str(ttl))}</b> (<code>{_html.escape(str(it.get('channel_id')))}</code>)\n"
                f"   🏷 {_html.escape(str(src))}{_html.escape(cat_badge)}"
            )
            btn_lbl = f"➕ {str(ttl)[:20]}" + (f" [📂 {cat_nm[:12]}]" if cat_nm else "")
            m.row(
                _sbtn(btn_lbl, f"wc_q_{it['wc_id']}", "success"),
                _sbtn("⚙️", f"wc_v_{it['wc_id']}", "primary"),
                _sbtn("✖", f"wc_d_{it['wc_id']}", "danger"),
            )
        txt = "\n".join(lines)

        nav = []
        if page > 0:
            nav.append(_btn("◀️", f"wc_p_{page - 1}"))
        if total > per_page:
            nav.append(_btn(f"{page + 1}/{max_page + 1}", "noop"))
        if (page + 1) * per_page < total:
            nav.append(_btn("▶️", f"wc_p_{page + 1}"))
        if nav:
            m.row(*nav)
        m.add(_sbtn(f"⚡ সবগুলো এক ক্লিকে যোগ ({total}টি)", "wc_all", "success"))

    if dismissed_cnt > 0:
        m.add(_btn(f"🔄 বাদ দেওয়া ফিরিয়ে আনুন ({dismissed_cnt}টি)", "wc_rst"))
    m.row(_btn("🔄 রিফ্রেশ", f"wc_p_{page}"), _back("main_menu"))
    _dc_edit(txt, cid, mid, m)

def _wc_render_detail(cid, mid, wc_id):
    item = shared_channels.get_by_wc_id(wc_id) if shared_channels else None
    if not item:
        _wc_render_list(cid, mid, 0)
        return
    ttl = item.get("title") or item.get("channel_id") or "?"
    cat_nm = item.get("category") or ""
    src = item.get("source_label") or "Bot"
    ctype = item.get("channel_type") or "ad"
    lang = item.get("lang") or "en"
    uname = f"@{item['username']}" if item.get("username") else "🔒 প্রাইভেট"
    txt = (
        f"⏳ <b>ওয়েটিং চ্যানেল ডিটেইলস</b>\n"
        f"{'─'*26}\n"
        f"📡 <b>{_html.escape(str(ttl))}</b>\n"
        f"🆔 <code>{_html.escape(str(item.get('channel_id')))}</code> | {uname}\n"
        f"🏷 সোর্স: <b>{_html.escape(str(src))}</b>\n"
        f"📂 ক্যাটাগরি: <b>{_html.escape(cat_nm) if cat_nm else 'সেট নেই'}</b>\n\n"
        f"নিচের অপশন থেকে এক ক্লিকে যোগ করুন:"
    )
    m = _mk()
    quick_lbl = (
        f"✅ ১-ক্লিকে যোগ ({_DC_TYPE_NAMES.get(ctype, '📺 Ad')} · 📂 {cat_nm[:14]})"
        if cat_nm else f"✅ ১-ক্লিকে যোগ ({_DC_TYPE_NAMES.get(ctype, '📺 Ad')})"
    )
    m.add(_sbtn(quick_lbl, f"wc_q_{wc_id}", "success"))
    m.row(
        _sbtn("📺 Ad", f"wc_t_{wc_id}_ad", "primary"),
        _sbtn("💎 Premium", f"wc_t_{wc_id}_premium", "primary"),
    )
    m.row(
        _sbtn("💾 Log", f"wc_t_{wc_id}_log", "primary"),
        _sbtn("🔒 Force Sub", f"wc_t_{wc_id}_fs", "primary"),
    )
    m.add(_sbtn("📂 অন্য ক্যাটাগরি বেছে যোগ করুন", f"wc_cats_{wc_id}", "primary"))
    m.row(_sbtn("❌ বাদ দিন", f"wc_d_{wc_id}", "danger"), _back("wc_menu"))
    _dc_edit(txt, cid, mid, m)

def _handle_waiting_ch_cb(call, cid, mid, data):
    if not shared_channels:
        bot.answer_callback_query(call.id, "⚠️ শেয়ার্ড চ্যানেল মডিউল লোড হয়নি!", show_alert=True)
        return
    if data == "wc_menu":
        bot.answer_callback_query(call.id)
        _wc_render_list(cid, mid, 0)
        return
    if data.startswith("wc_p_"):
        bot.answer_callback_query(call.id)
        try: p = int(data[5:])
        except ValueError: p = 0
        _wc_render_list(cid, mid, p)
        return
    if data.startswith("wc_v_"):
        bot.answer_callback_query(call.id)
        _wc_render_detail(cid, mid, data[5:])
        return
    if data.startswith("wc_q_"):
        wc_id = data[5:]
        item = shared_channels.get_by_wc_id(wc_id)
        if not item:
            bot.answer_callback_query(call.id, "⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True)
            _wc_render_list(cid, mid, 0); return
        ok, msg = _wc_add_item(item)
        bot.answer_callback_query(call.id, "✅ যোগ হয়েছে!" if ok else msg[:180], show_alert=not ok)
        if ok:
            try: bot.send_message(cid, msg)
            except Exception: pass
            _wc_render_list(cid, mid, 0)
        return
    if data.startswith("wc_t_"):
        parts = data[5:].rsplit("_", 1)
        if len(parts) != 2: return
        wc_id, ctype = parts
        item = shared_channels.get_by_wc_id(wc_id)
        if not item:
            bot.answer_callback_query(call.id, "⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True); return
        ok, msg = _wc_add_item(item, ch_type=ctype)
        bot.answer_callback_query(call.id, "✅ যোগ হয়েছে!" if ok else msg[:180], show_alert=not ok)
        if ok:
            try: bot.send_message(cid, msg)
            except Exception: pass
            _wc_render_list(cid, mid, 0)
        return
    if data.startswith("wc_cats_"):
        wc_id = data[8:]
        item = shared_channels.get_by_wc_id(wc_id)
        if not item:
            bot.answer_callback_query(call.id, "⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True); return
        bot.answer_callback_query(call.id)
        m = _mk()
        for c in get_categories():
            m.add(_sbtn(f"📂 {c.get('name', '?')}", f"wc_c_{wc_id}_{c['cat_id']}", "primary"))
        m.add(_sbtn("🌐 ক্যাটাগরি ছাড়া (শুধু Ad)", f"wc_c_{wc_id}_none", "primary"))
        m.add(_back(f"wc_v_{wc_id}"))
        _dc_edit(
            f"📂 <b>{_html.escape(str(item.get('title') or item.get('channel_id')))}</b> কোন ক্যাটাগরিতে যোগ করবেন?",
            cid, mid, m,
        )
        return
    if data.startswith("wc_c_"):
        parts = data[5:].split("_", 1)
        if len(parts) != 2: return
        wc_id, target_cat = parts
        item = shared_channels.get_by_wc_id(wc_id)
        if not item:
            bot.answer_callback_query(call.id, "⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True); return
        if target_cat == "none":
            ok, msg = _wc_add_item(item, ch_type="ad", cat_name="")
        else:
            ok, msg = _wc_add_item(item, ch_type="ad", explicit_cat_id=target_cat)
        bot.answer_callback_query(call.id, "✅ যোগ হয়েছে!" if ok else msg[:180], show_alert=not ok)
        if ok:
            try: bot.send_message(cid, msg)
            except Exception: pass
            _wc_render_list(cid, mid, 0)
        return
    if data.startswith("wc_d_"):
        wc_id = data[5:]
        shared_channels.dismiss_for(wc_id, "shortener_bot")
        bot.answer_callback_query(call.id, "❌ ওয়েটিং লিস্ট থেকে বাদ দেওয়া হয়েছে")
        _wc_render_list(cid, mid, 0)
        return
    if data == "wc_rst":
        n = shared_channels.restore_dismissed_for("shortener_bot")
        bot.answer_callback_query(call.id, f"🔄 {n}টি চ্যানেল ফিরিয়ে আনা হয়েছে!", show_alert=True)
        _wc_render_list(cid, mid, 0)
        return
    if data == "wc_all":
        items = _wc_list()
        if not items:
            bot.answer_callback_query(call.id, "কোনো ওয়েটিং চ্যানেল নেই!", show_alert=True)
            return
        bot.answer_callback_query(call.id, f"⏳ {len(items)}টি চ্যানেল যাচাই করে যোগ করা হচ্ছে...")
        added, skipped = [], []
        for it in items:
            ok, msg = _wc_add_item(it)
            if ok:
                added.append(it.get("title") or it.get("channel_id"))
            else:
                skipped.append(f"{it.get('title') or it.get('channel_id')}: {msg}")
            time.sleep(0.15)
        lines = [
            f"⚡ <b>বাল্ক ওয়েটিং চ্যানেল যোগ সম্পন্ন!</b>",
            f"✅ যোগ হয়েছে: <b>{len(added)}</b>টি",
        ]
        if skipped:
            lines.append(f"⚠️ বাদ পড়েছে (বট Admin নয়/ত্রুটি): <b>{len(skipped)}</b>টি\n" + "\n".join(f"• {_html.escape(str(s))}" for s in skipped[:10]))
        try:
            bot.send_message(cid, "\n".join(lines))
        except Exception:
            pass
        _wc_render_list(cid, mid, 0)
        return

def _dc_main_kb(dc, ch_id=None, username=""):
    m = _mk()
    if shared_channels and ch_id:
        shared_doc = shared_channels.get_by_channel_id(ch_id, username)
        if shared_doc and shared_doc.get("category") and shared_doc.get("wc_id"):
            cat_nm = shared_doc["category"]
            m.add(_sbtn(f"✅ ১-ক্লিকে সেভ (📺 Ad · 📂 {cat_nm[:16]})", f"wc_q_{shared_doc['wc_id']}", "success"))
    m.row(_sbtn("📺 Ad চ্যানেল", f"dc_save_{dc}_ad", "primary"),
          _sbtn("💎 Premium চ্যানেল", f"dc_save_{dc}_premium", "primary"))
    m.row(_sbtn("💾 Log চ্যানেল", f"dc_save_{dc}_log", "primary"),
          _sbtn("🔒 Force Sub", f"dc_save_{dc}_fs", "primary"))
    m.add(_sbtn("❌ সেভ করবো না", f"dc_ignore_{dc}", "danger"))
    return m

def _dc_send(target, txt, m=None):
    # যিনি অ্যাড করেছেন (যদি এডমিন হন) এবং মেইন এডমিন — দুজনকেই নোটিফাই করে যাতে মেসেজ মিস না হয়
    sent = 0
    for t_id in dict.fromkeys([str(target), str(MAIN_ADMIN_ID)]):
        if not t_id:
            continue
        try:
            bot.send_message(t_id, txt, reply_markup=m, disable_web_page_preview=True)
            sent += 1
        except Exception as e:
            logger.warning(f"DetectChannel notify {t_id} failed: {e}")
    return sent > 0

@bot.my_chat_member_handler()
def on_bot_chat_member_update(upd):
    try:
        chat = upd.chat
        if chat.type != "channel":
            return
        old_s = upd.old_chat_member.status if upd.old_chat_member else "left"
        new_s = upd.new_chat_member.status if upd.new_chat_member else "left"
        actor = upd.from_user.id if upd.from_user else None
        actor_is_admin = bool(actor and is_admin(actor))
        target = str(actor) if actor_is_admin else str(MAIN_ADMIN_ID)
        ch_id = str(chat.id)
        adder = (f"{_html.escape(upd.from_user.first_name or '')} (<code>{actor}</code>)"
                 if upd.from_user else "অজানা")

        # ✅ বট অ্যাডমিন হয়েছে (অথবা আগে থেকেই অ্যাডমিন থাকলেও এখনো সেভ করা না থাকলে)
        if new_s == "administrator" and (old_s != "administrator" or not _dc_saved_where(ch_id)):
            now_ts = time.time()
            if old_s == "administrator" and (now_ts - _DC_RECENT_NOTIFY.get(ch_id, 0) < 30):
                return
            _DC_RECENT_NOTIFY[ch_id] = now_ts

            old = detected_ch_col.find_one({"channel_id": ch_id})
            dc = old["dc_id"] if old and old.get("dc_id") else uuid.uuid4().hex[:8]
            rec = {
                "dc_id": dc, "channel_id": ch_id, "name": chat.title or "Unknown",
                "username": chat.username or "", "added_by": str(actor or ""),
                "status": "pending", "detected_at": datetime.now().isoformat(),
            }
            detected_ch_col.update_one({"channel_id": ch_id}, {"$set": rec}, upsert=True)
            _wc_publish(ch_id, title=chat.title or "Unknown", username=chat.username or "", clear_dismiss=True)
            re_n = _reenable_channel(ch_id)
            re_txt = f"\n🔄 <b>অটো-বন্ধ থাকা {re_n}টি এন্ট্রি আবার চালু হয়েছে!</b>\n" if re_n else ""
            warn = "" if actor_is_admin else "\n⚠️ <i>যিনি অ্যাড করেছেন তিনি বটের এডমিন নন!</i>\n"
            perm_warn = ("" if getattr(upd.new_chat_member, "can_post_messages", False)
                         else "\n⚠️ <b>বটের পোস্ট করার পারমিশন নেই!</b> চ্যানেল সেটিংসে চালু করুন।\n")
            txt = (f"🎉 <b>নতুন চ্যানেলে বটকে অ্যাডমিন বানানো হয়েছে!</b>\n\n"
                   f"{_dc_header(rec)}"
                   f"👤 অ্যাড করেছেন: {adder}\n"
                   f"🔑 পারমিশন: {_dc_perm_text(upd.new_chat_member)}\n"
                   f"{warn}{perm_warn}{re_txt}\n"
                   f"❓ <b>চ্যানেলটি বটে সেভ করবেন?</b> কোন হিসেবে সেভ করবেন সিলেক্ট করুন 👇")
            _dc_send(target, txt, _dc_main_kb(dc, ch_id=ch_id, username=chat.username or ""))

        # ⚠️ বটকে অ্যাডমিন থেকে সরানো / চ্যানেল থেকে বের করা হয়েছে
        elif old_s == "administrator" and new_s != "administrator":
            rec = detected_ch_col.find_one({"channel_id": ch_id})
            if rec:
                detected_ch_col.update_one({"_id": rec["_id"]}, {"$set": {"status": "removed"}})
            else:
                detected_ch_col.insert_one({
                    "dc_id": uuid.uuid4().hex[:8], "channel_id": ch_id, "name": chat.title or "Unknown",
                    "username": chat.username or "", "added_by": "", "status": "removed",
                    "detected_at": datetime.now().isoformat(),
                })
                rec = detected_ch_col.find_one({"channel_id": ch_id})
            saved = _dc_saved_where(ch_id)
            txt = (f"⚠️ <b>বটকে একটি চ্যানেল থেকে সরানো হয়েছে!</b>\n\n"
                   f"📡 <b>{_html.escape(chat.title or '?')}</b>\n🆔 <code>{ch_id}</code>\n"
                   f"👤 সরিয়েছেন: {adder}\n"
                   f"💾 সেভ আছে: <b>{', '.join(saved) if saved else 'কোথাও না'}</b>\n\n"
                   + ("❗ এই চ্যানেলে আর পোস্ট হবে না। লিস্ট থেকে মুছে দিতে চান?" if saved else ""))
            m = None
            if saved and rec:
                m = _mk()
                m.row(_sbtn("🗑 সব লিস্ট থেকে মুছুন", f"dc_rm_{rec['dc_id']}", "danger"),
                      _sbtn("📌 রেখে দিন", f"dc_done_{rec['dc_id']}", "primary"))
            _dc_send(target, txt, m)
    except Exception as e:
        logger.error(f"my_chat_member handler error: {e}")

def _handle_detected_channel_cb(call, cid, mid, data):
    parts = data.split("_")          # dc_<action>_<dc_id>_...
    if len(parts) < 3:
        return
    action, dc, extra = parts[1], parts[2], parts[3:]
    rec = detected_ch_col.find_one({"dc_id": dc})
    if not rec:
        bot.answer_callback_query(call.id, "⚠️ চ্যানেলের তথ্য পাওয়া যায়নি!", show_alert=True); return
    ch_id, name = rec["channel_id"], rec.get("name", "?")

    if action == "ignore":
        detected_ch_col.update_one({"_id": rec["_id"]}, {"$set": {"status": "ignored"}})
        bot.answer_callback_query(call.id, "সেভ করা হয়নি")
        _dc_edit(f"{_dc_header(rec)}\n❌ <b>চ্যানেলটি সেভ করা হয়নি।</b>", cid, mid)
        return

    if action in ("back", "done"):
        bot.answer_callback_query(call.id)
        if action == "back":
            _dc_edit(f"{_dc_header(rec)}\n❓ <b>কোন হিসেবে সেভ করবেন?</b> 👇", cid, mid, _dc_main_kb(dc, ch_id=ch_id, username=rec.get("username", "")))
        else:
            _dc_edit(f"{_dc_header(rec)}\n✔️ <b>সম্পন্ন!</b>", cid, mid)
        return

    if action == "save" and extra:
        ctype = extra[0]
        if ctype in ("ad", "premium", "log"):
            if auto_channels_col.find_one({"channel_id": ch_id, "type": ctype}):
                bot.answer_callback_query(call.id, f"ℹ️ আগে থেকেই {_DC_TYPE_NAMES[ctype]} হিসেবে সেভ আছে")
            else:
                auto_channels_col.insert_one({"ch_id": uuid.uuid4().hex[:8], "type": ctype, "name": name,
                                              "channel_id": ch_id, "status": "on"})
                bot.answer_callback_query(call.id, f"✅ {_DC_TYPE_NAMES[ctype]} চ্যানেল হিসেবে সেভ হয়েছে!")
            if ctype != "log":
                _wc_publish(ch_id, title=name, username=rec.get("username", ""), channel_type=ctype, clear_dismiss=True)
        elif ctype == "fs":
            if force_sub_col.find_one({"channel_id": ch_id}):
                bot.answer_callback_query(call.id, "ℹ️ আগে থেকেই Force Sub এ আছে")
            else:
                url = f"https://t.me/{rec['username']}" if rec.get("username") else ""
                if not url:
                    try: url = bot.export_chat_invite_link(int(ch_id))
                    except Exception as e:
                        logger.warning(f"Invite link export failed: {e}")
                if not url:
                    bot.answer_callback_query(call.id, "❌ ইনভাইট লিংক তৈরি করা যায়নি!\nবটকে 'Invite Users' পারমিশন দিন।", show_alert=True)
                    return
                force_sub_col.insert_one({"fs_id": uuid.uuid4().hex[:8], "name": name,
                                          "channel_id": ch_id, "url": url, "status": "on"})
                _wc_publish(ch_id, title=name, username=rec.get("username", ""), invite_link=url, channel_type="fs", clear_dismiss=True)
                bot.answer_callback_query(call.id, "✅ Force Sub চ্যানেল হিসেবে সেভ হয়েছে!")
        else:
            return
        detected_ch_col.update_one({"_id": rec["_id"]}, {"$set": {"status": "saved"}})
        m = _mk()
        if ctype != "fs" and categories_col.count_documents({}) > 0:
            m.add(_sbtn("📂 ক্যাটাগরিতেও যোগ করুন", f"dc_cats_{dc}_{ctype}", "success"))
        m.row(_sbtn("➕ অন্য হিসেবেও সেভ", f"dc_back_{dc}", "primary"),
              _sbtn("✔️ শেষ", f"dc_done_{dc}", "success"))
        _dc_edit(f"{_dc_header(rec)}\n✅ <b>{_DC_TYPE_NAMES[ctype]} হিসেবে সেভ হয়েছে!</b>", cid, mid, m)
        return

    if action == "cats" and extra:
        ctype = extra[0]
        m = _mk()
        for c in get_categories():
            m.add(_sbtn(f"📂 {c.get('name', '?')}", f"dc_cp_{dc}_{ctype}_{c['cat_id']}", "primary"))
        m.add(_back(f"dc_back_{dc}"))
        bot.answer_callback_query(call.id)
        _dc_edit(f"{_dc_header(rec)}\n📂 <b>কোন ক্যাটাগরিতে যোগ করবেন?</b>", cid, mid, m)
        return

    if action == "cp" and len(extra) >= 2:
        ctype, cat_id = extra[0], "_".join(extra[1:])
        m = _mk()
        m.row(*[_sbtn(lbl, f"dc_cl_{dc}_{ctype}_{cat_id}_{lg}", "primary") for lg, lbl in _DC_LANGS])
        m.add(_back(f"dc_cats_{dc}_{ctype}"))
        bot.answer_callback_query(call.id)
        _dc_edit(f"{_dc_header(rec)}\n🌐 <b>চ্যানেলের ভাষা সিলেক্ট করুন</b>", cid, mid, m)
        return

    if action == "cl" and len(extra) >= 3:
        ctype, lang, cat_id = extra[0], extra[-1], "_".join(extra[1:-1])
        cat = get_category(cat_id)
        if not cat:
            bot.answer_callback_query(call.id, "⚠️ ক্যাটাগরি পাওয়া যায়নি!", show_alert=True); return
        channels = cat.get("channels", [])
        if any(str(c.get("channel_id")) == ch_id for c in channels):
            bot.answer_callback_query(call.id, "ℹ️ এই ক্যাটাগরিতে আগে থেকেই আছে", show_alert=True)
        else:
            src = auto_channels_col.find_one({"channel_id": ch_id}) or {}
            channels.append({"name": name, "channel_id": ch_id, "type": ctype, "lang": lang,
                             "tutorial_url_1": src.get("tutorial_url_1", ""),
                             "tutorial_url_2": src.get("tutorial_url_2", ""), "status": "on"})
            categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
            if ctype != "log":
                _wc_publish(ch_id, title=name, username=rec.get("username", ""),
                            category=cat.get("name", ""), channel_type=ctype, lang=lang, clear_dismiss=True)
            try: sync_categories_to_firebase()
            except Exception as e: logger.warning(f"Category sync: {e}")
            bot.answer_callback_query(call.id, f"✅ '{cat.get('name')}' ক্যাটাগরিতে যোগ হয়েছে!")
        m = _mk()
        m.row(_sbtn("📂 আরেক ক্যাটাগরিতে", f"dc_cats_{dc}_{ctype}", "primary"),
              _sbtn("✔️ শেষ", f"dc_done_{dc}", "success"))
        _dc_edit(f"{_dc_header(rec)}\n✅ <b>ক্যাটাগরিতে যোগ সম্পন্ন!</b>", cid, mid, m)
        return

    if action == "rm":
        auto_channels_col.delete_many({"channel_id": ch_id})
        force_sub_col.delete_many({"channel_id": ch_id})
        categories_col.update_many({}, {"$pull": {"channels": {"channel_id": ch_id}}})
        try: sync_categories_to_firebase()
        except Exception as e: logger.warning(f"Category sync: {e}")
        detected_ch_col.update_one({"_id": rec["_id"]}, {"$set": {"status": "deleted"}})
        bot.answer_callback_query(call.id, "🗑 সব লিস্ট থেকে মুছে ফেলা হয়েছে")
        _dc_edit(f"🗑 <b>{_html.escape(name)}</b> (<code>{ch_id}</code>) সব লিস্ট থেকে মুছে ফেলা হয়েছে।", cid, mid)
        return

# ══════════════════════════════════════════════════
#  🩺 চ্যানেল হেলথ চেক + 👥 মেম্বার সংখ্যা
# ══════════════════════════════════════════════════
def _collect_channels():
    d = {}
    def add(chid, name, tag):
        chid = str(chid or "").strip()
        if not chid: return
        e = d.setdefault(chid, {"name": name or chid, "tags": set()})
        e["tags"].add(tag)
    for c in auto_channels_col.find({}):
        add(c.get("channel_id"), c.get("name"), _DC_TYPE_NAMES.get(c.get("type"), "?"))
    for cat in categories_col.find({}):
        for c in cat.get("channels", []):
            add(c.get("channel_id"), c.get("name"), f"📂 {cat.get('name', '?')}")
    for c in force_sub_col.find({}):
        add(c.get("channel_id"), c.get("name"), _DC_TYPE_NAMES["fs"])
    return d

def _channel_health_report():
    chans = _collect_channels()
    try: me = bot.get_me().id
    except Exception as e:
        return {"text": f"❌ বটের তথ্য আনা যায়নি: {_html.escape(str(e))}", "bad": [], "total": 0, "n": 0, "ok": 0}
    lines, bad, counts, total, ok = [], [], {}, 0, 0
    for chid, info in chans.items():
        name = _html.escape(str(info["name"]))
        tag = _html.escape(", ".join(sorted(info["tags"]))[:70])
        try:
            mem = bot.get_chat_member(chid, me)
            if mem.status not in ("administrator", "creator"):
                raise Exception("বট এখন অ্যাডমিন নয়")
            owner = mem.status == "creator"
            can_post = owner or getattr(mem, "can_post_messages", None) is not False
            can_del = owner or getattr(mem, "can_delete_messages", None) is not False
            try: n = bot.get_chat_member_count(chid)
            except Exception: n = None
            if n: total += n; counts[chid] = n
            n_txt = f"{n:,}" if n else "?"
            if can_post:
                ok += 1
            else:
                bad.append(chid)
            lines.append(f"{'🟢' if can_post else '🟠'} <b>{name}</b> — 👥 {n_txt} | {'✅' if can_post else '❌'}পোস্ট {'✅' if can_del else '❌'}ডিলিট\n      └ {tag}")
        except Exception as e:
            bad.append(chid)
            lines.append(f"🔴 <b>{name}</b> — ❌ {_html.escape(str(e)[-70:])}\n      └ {tag}")
        time.sleep(0.05)
    head = (f"🩺 <b>চ্যানেল হেলথ চেক</b>\n{'─'*26}\n"
            f"📡 মোট: <b>{len(chans)}</b> | 🟢 ঠিক: <b>{ok}</b> | 🔴 সমস্যা: <b>{len(bad)}</b>\n"
            f"👥 মোট মেম্বার: <b>{total:,}</b>\n{'─'*26}\n")
    body, size = [], len(head) + 200
    for ln in lines:
        if size + len(ln) > 3800:
            body.append(f"… আরও {len(lines) - len(body)}টি চ্যানেল"); break
        body.append(ln); size += len(ln) + 1
    try:
        set_setting("health_bad", bad); set_setting("ch_member_counts", counts)
        set_setting("last_health_check", time.time())
    except Exception: pass
    return {"text": head + ("\n".join(body) if body else "কোনো চ্যানেল সেভ করা নেই।"),
            "bad": bad, "total": total, "n": len(chans), "ok": ok}

def _health_kb(bad):
    m = _mk()
    m.add(_sbtn("🔄 আবার চেক করুন", "chk_run", "primary"))
    if bad: m.add(_sbtn("⏸ সমস্যাযুক্ত চ্যানেল বন্ধ করুন", "chk_off", "danger"))
    m.add(_back("menu_auto_post"))
    return m

# ══════════════════════════════════════════════════
#  👁 পোস্ট প্রিভিউ
# ══════════════════════════════════════════════════
def _firebase_delete_video(video_id):
    if not (FIREBASE_DB_URL and video_id): return False
    try:
        r = requests.delete(f"{FIREBASE_DB_URL.rstrip('/')}/videos/{video_id}.json", timeout=15)
        return r.status_code == 200
    except Exception as e:
        logger.warning(f"Firebase video delete error: {e}")
        return False

def _post_preview(call, cid, mid, target):
    user = get_user(cid)
    mtype, mmid = user.get("temp_media_type", ""), user.get("temp_media_id", "")
    cat = None
    if target != "all":
        cat = get_category(target)
        if not cat:
            bot.answer_callback_query(call.id, "⚠️ ক্যাটাগরি পাওয়া যায়নি!", show_alert=True); return
    bot.answer_callback_query(call.id, "👁 প্রিভিউ তৈরি হচ্ছে...")
    update_user(cid, {"pending_category": target if cat else ""})
    user2 = get_user(cid)
    if not user2.get("pending_web_post_link"):
        create_web_video_entry(user2, cat.get("name", "Others") if cat else "Others")
        user2 = get_user(cid)
    _set_post_ctx(user2, user2.get("pending_link", ""), preview_to=cid)
    try:
        _post_to_category(target if cat else "__all_preview__", mtype, mmid, user2,
                          user2.get("pending_link", ""), user2.get("pending_short_link", ""))
    except Exception as e:
        logger.warning(f"Preview error: {e}")
    finally:
        _post_ctx.data = None
    if cat: n_ch = sum(1 for c in cat.get("channels", []) if _ch_is_on(c))
    else: n_ch = auto_channels_col.count_documents({"status": "on"})
    m = _mk()
    m.row(_sbtn("✅ কনফার্ম — পোস্ট করুন", f"postgo_{target}", "success"),
          _sbtn("❌ বাতিল", "postprev_cancel", "danger"))
    d_silent_txt = "চালু 🟢 (নোটিফিকেশন যাবে না)" if get_setting("direct_silent_mode", 0) else "বন্ধ 🔴 (নোটিফিকেশন যাবে)"
    bot.send_message(cid, f"👆 <b>এটাই প্রিভিউ</b> (একটি চ্যানেলের নমুনা)\n"
                          f"📂 {_html.escape(cat['name']) if cat else '🌐 সব চ্যানেল'} → <b>{n_ch}</b>টি চ্যানেলে যাবে।\n"
                          f"🔕 ডিরেক্ট পোস্ট সাইলেন্ট মোড: {d_silent_txt}\n\nকনফার্ম করলে পোস্ট হবে।",
                     reply_markup=m)

# ══════════════════════════════════════════════════
#  🗓 পোস্ট অটো-ডিলিট (MongoDB + Firebase + চ্যানেল)
# ══════════════════════════════════════════════════
_EXPIRE_LABELS = {90: "৩ মাস", 180: "৬ মাস", 365: "১ বছর", 730: "২ বছর"}

def _expire_label(days):
    return _EXPIRE_LABELS.get(days, f"{days} দিন")

def run_expiry_sweep(dry_run=False):
    """মেয়াদ পার হওয়া পোস্ট চ্যানেল, MongoDB (ফাইল) ও Firebase (ওয়েব ভিডিও) থেকে মুছে দেয়।"""
    days = int(get_setting("expire_days", 0) or 0)
    if days <= 0: return None
    cutoff = datetime.utcnow() - timedelta(days=days)
    q = {"posted_at": {"$lte": cutoff}}
    if dry_run:
        return {"groups": post_archive_col.count_documents(q), "days": days}
    res = {"groups": 0, "msgs": 0, "msg_fail": 0, "files": 0, "videos": 0, "days": days}
    keys_fk, keys_vid = set(), set()
    deadline = time.time() + 240
    while time.time() < deadline:
        batch = list(post_archive_col.find(q).limit(50))
        if not batch: break
        for g in batch:
            for x in g.get("messages", []):
                try:
                    bot.delete_message(int(x["ch"]), int(x["mid"])); res["msgs"] += 1
                except Exception:
                    res["msg_fail"] += 1   # আগেই ডিলিট / বট সরানো — সমস্যা নেই
                time.sleep(0.05)
            if g.get("file_key"): keys_fk.add(g["file_key"])
            if g.get("video_id"): keys_vid.add(g["video_id"])
            post_archive_col.delete_one({"_id": g["_id"]}); res["groups"] += 1
    # অন্য নতুন পোস্টে একই ফাইল/ভিডিও ব্যবহার হলে ডাটা মুছবো না
    for fk in keys_fk:
        if post_archive_col.count_documents({"file_key": fk}) == 0:
            res["files"] += files_col.delete_many({"$or": [{"batch_id": fk}, {"file_key": fk}]}).deleted_count
    for vid in keys_vid:
        if post_archive_col.count_documents({"video_id": vid}) == 0 and _firebase_delete_video(vid):
            res["videos"] += 1
    return res

def _expiry_summary(res):
    return (f"🧹 <b>অটো-ডিলিট সম্পন্ন</b> ({_expire_label(res['days'])} পুরনো)\n{'─'*26}\n"
            f"📝 পোস্ট গ্রুপ: <b>{res['groups']}</b>\n"
            f"📤 চ্যানেল মেসেজ ডিলিট: <b>{res['msgs']}</b> (ব্যর্থ/আগেই ডিলিট: {res['msg_fail']})\n"
            f"📁 MongoDB ফাইল: <b>{res['files']}</b>\n🎬 Firebase ভিডিও: <b>{res['videos']}</b>")

def _db_usage_text():
    try:
        st = db.command("dbstats")
        used = (st.get("dataSize", 0) + st.get("indexSize", 0)) / (1024 * 1024)
        return f"💽 MongoDB ব্যবহার: <b>{used:.1f} MB</b> / 512 MB (ফ্রি)"
    except Exception:
        return ""

def _expire_menu(cid, mid):
    days = int(get_setting("expire_days", 0) or 0)
    tracked = post_archive_col.count_documents({})
    oldest = post_archive_col.find_one({}, sort=[("posted_at", 1)])
    oldest_txt = oldest["posted_at"].strftime("%d %b %Y") if oldest and oldest.get("posted_at") else "—"
    due = (run_expiry_sweep(dry_run=True) or {}).get("groups", 0) if days > 0 else 0
    m = _mk()
    row = []
    for d in (90, 180, 365, 730):
        row.append(_sbtn(f"{'✅ ' if days == d else '🗓 '}{_expire_label(d)}", f"exp_set_{d}", "primary" if days != d else "success"))
        if len(row) == 2: m.row(*row); row = []
    if days and days not in _EXPIRE_LABELS:
        m.add(_sbtn(f"✅ {days} দিন (কাস্টম)", "exp_custom", "success"))
    else:
        m.add(_sbtn("✏️ কাস্টম দিন সংখ্যা", "exp_custom", "primary"))
    if days: m.add(_sbtn("🔴 অটো-ডিলিট বন্ধ করুন", "exp_off", "danger"))
    m.add(_sbtn(f"🧹 এখনই চালান (মেয়াদ পার: {due}টি)", "exp_run", "success"))
    m.add(_back("menu_advanced"))
    status = f"{_ico(days)} <b>{_expire_label(days)} পর ডিলিট</b>" if days else "🔴 <b>বন্ধ</b>"
    bot.edit_message_text(
        f"🗓 <b>পোস্ট অটো-ডিলিট</b>\n{'─'*26}\n"
        f"বর্তমান: {status}\n"
        f"📝 ট্র্যাক করা পোস্ট: <b>{tracked}</b> | সবচেয়ে পুরনো: <b>{oldest_txt}</b>\n"
        f"{_db_usage_text()}\n{'─'*26}\n"
        "মেয়াদ শেষ হলে বট নিজে থেকেই পোস্টটি <b>সব চ্যানেল</b>, <b>MongoDB (ফাইল)</b> ও <b>Firebase (ওয়েব ভিডিও)</b> থেকে মুছে দেবে — ফ্রি ডাটাবেজের জায়গা বাঁচবে।\n\n"
        "ℹ️ <i>শুধু এই আপডেটের পর করা পোস্ট ট্র্যাক হয়। Log চ্যানেলের ব্যাকআপ মুছবে না।</i>",
        cid, mid, reply_markup=m)

def _handle_extra_cb(call, cid, mid, data):
    if data == "toggle_post_preview":
        v = toggle_setting("post_preview")
        bot.answer_callback_query(call.id, f"👁 পোস্ট প্রিভিউ: {'চালু' if v else 'বন্ধ'}")
        call.data = "menu_advanced"; cb(call); return

    if data == "postprev_cancel":
        u = get_user(cid)
        vid = u.get("pending_web_video_id", "")
        if vid: _firebase_delete_video(vid)
        update_user(cid, {"pending_category": "", "pending_web_video_id": "", "pending_web_post_link": ""})
        try: bot.delete_message(cid, mid)
        except Exception: pass
        bot.answer_callback_query(call.id, "❌ বাতিল করা হয়েছে")
        _ask_post_options(cid, get_user(cid), u.get("temp_media_type", ""), u.get("temp_media_id", ""))
        return

    if data == "chk_run":
        bot.answer_callback_query(call.id, "🩺 চেক হচ্ছে...")
        try: bot.edit_message_text("⏳ <b>সব চ্যানেল চেক করা হচ্ছে...</b> একটু অপেক্ষা করুন।", cid, mid)
        except Exception: pass
        rep = _channel_health_report()
        _dc_edit(rep["text"], cid, mid, _health_kb(rep["bad"]))
        return

    if data == "chk_off":
        bad = get_setting("health_bad", []) or []
        total = 0
        for chid in bad:
            total += len(_disable_channel(str(chid), "health check: সমস্যাযুক্ত"))
        bot.answer_callback_query(call.id, f"⏸ {total}টি এন্ট্রি বন্ধ করা হয়েছে", show_alert=True)
        set_setting("health_bad", [])
        _dc_edit(f"⏸ <b>{total}টি সমস্যাযুক্ত চ্যানেল এন্ট্রি বন্ধ করা হয়েছে।</b>\n\nবটকে আবার অ্যাডমিন বানালে সেগুলো নিজে থেকেই চালু হবে।", cid, mid, _health_kb([]))
        return

    if data == "menu_expire":
        update_step(cid, "none"); _expire_menu(cid, mid); return

    if data.startswith("exp_set_"):
        try: d = int(data[8:])
        except ValueError: return
        set_setting("expire_days", d)
        bot.answer_callback_query(call.id, f"✅ {_expire_label(d)} পর অটো-ডিলিট চালু")
        _expire_menu(cid, mid); return

    if data == "exp_off":
        set_setting("expire_days", 0)
        bot.answer_callback_query(call.id, "🔴 অটো-ডিলিট বন্ধ")
        _expire_menu(cid, mid); return

    if data == "exp_custom":
        update_step(cid, "wait_expire_days")
        bot.answer_callback_query(call.id)
        bot.send_message(cid, "✏️ কত দিন পর পোস্ট ডিলিট হবে? সংখ্যা লিখুন (৭ থেকে ৩৬৫০)।\nযেমন: <code>45</code> বা <code>1000</code>")
        return

    if data == "exp_run":
        days = int(get_setting("expire_days", 0) or 0)
        if days <= 0:
            bot.answer_callback_query(call.id, "⚠️ আগে মেয়াদ সেট করুন!", show_alert=True); return
        due = (run_expiry_sweep(dry_run=True) or {}).get("groups", 0)
        if due == 0:
            bot.answer_callback_query(call.id, "✅ মেয়াদ পার হওয়া কোনো পোস্ট নেই", show_alert=True); return
        m = _mk()
        m.row(_sbtn("🗑 হ্যাঁ, মুছে ফেলুন", "exp_run_go", "danger"), _sbtn("❌ না", "menu_expire", "primary"))
        bot.answer_callback_query(call.id)
        bot.edit_message_text(f"⚠️ <b>{due}টি পোস্ট</b> ({_expire_label(days)}+ পুরনো) চ্যানেল, MongoDB ও Firebase থেকে <b>স্থায়ীভাবে মুছে যাবে!</b>\n\nনিশ্চিত?", cid, mid, reply_markup=m)
        return

    if data == "exp_run_go":
        bot.answer_callback_query(call.id, "🧹 চলছে...")
        try: bot.edit_message_text("⏳ <b>পুরনো পোস্ট মুছে ফেলা হচ্ছে...</b>", cid, mid)
        except Exception: pass
        res = run_expiry_sweep()
        m = _mk(); m.add(_back("menu_expire"))
        _dc_edit(_expiry_summary(res) if res else "⚠️ অটো-ডিলিট চালু নেই।", cid, mid, m)
        return

# ══════════════════════════════════════════════════
#  🔧 ব্যাকগ্রাউন্ড মেইনটেন্যান্স (অটো-ডিলিট সুইপ + দৈনিক হেলথ চেক)
#  Render ফ্রি টায়ার রিস্টার্ট হলেও সমস্যা নেই — শেষ রানের সময় MongoDB-তে থাকে।
# ══════════════════════════════════════════════════
def _maintenance_worker():
    time.sleep(90)
    while True:
        if not _MONGO_VALID:
            time.sleep(60)
            continue
        try:
            now = time.time()
            if int(get_setting("expire_days", 0) or 0) > 0 and now - float(get_setting("last_expiry_sweep", 0) or 0) > 6 * 3600:
                set_setting("last_expiry_sweep", now)
                res = run_expiry_sweep()
                if res and (res["groups"] or res["files"] or res["videos"]):
                    _dc_send(MAIN_ADMIN_ID, _expiry_summary(res))
            if now - float(get_setting("last_health_check", 0) or 0) > 24 * 3600 and auto_channels_col.count_documents({}) + categories_col.count_documents({}) > 0:
                rep = _channel_health_report()   # last_health_check এখানেই আপডেট হয়
                if rep["bad"]:
                    _dc_send(MAIN_ADMIN_ID, "🌙 <b>দৈনিক অটো হেলথ চেক — সমস্যা পাওয়া গেছে!</b>\n\n" + rep["text"], _health_kb(rep["bad"]))
        except Exception as e:
            logger.error(f"Maintenance worker: {e}")
        time.sleep(1800)

threading.Thread(target=_maintenance_worker, daemon=True).start()


# ══════════════════════════════════════════════════
#  📊 অ্যাডভান্সড ক্রস-চ্যানেল সিঙ্কড পোল সিস্টেম
#  একটি পোল সব চ্যানেলে পোস্ট হয়; যেকোনো চ্যানেলে ভোট দিলে
#  সব চ্যানেলের একত্রিত লাইভ ফলাফল অটোমেটিক সিঙ্ক হয়ে যায়।
#  ছবি/ভিডিও + টেক্সট + কালারফুল প্রিমিয়াম বাটন (Green/Red/Blue)
# ══════════════════════════════════════════════════
_POLL_STYLE_CYCLE = ("success", "danger", "primary")
_POLL_STYLE_META = {
    "success": ("🟢", "সবুজ"),
    "danger":  ("🔴", "লাল"),
    "primary": ("🔵", "নীল"),
}
_POLL_PRESETS = {
    "yn_bn": [
        {"label": "✅ হ্যাঁ", "style": "success"},
        {"label": "❌ না", "style": "danger"},
    ],
    "ynm_bn": [
        {"label": "👍 হ্যাঁ", "style": "success"},
        {"label": "👎 না", "style": "danger"},
        {"label": "🤔 নিশ্চিত না", "style": "primary"},
    ],
    "yn_en": [
        {"label": "✅ Yes", "style": "success"},
        {"label": "❌ No", "style": "danger"},
    ],
    "rate_bn": [
        {"label": "🔥 অসাধারণ", "style": "success"},
        {"label": "👍 ভালো", "style": "primary"},
        {"label": "👎 ভালো না", "style": "danger"},
    ],
}

_poll_locks_guard = threading.Lock()
_poll_locks = {}
_poll_dirty_lock = threading.Lock()
_poll_dirty = {}       # poll_id -> {"at": ts, "force": bool}
_poll_sync_ev = threading.Event()
_POLL_SYNC_DEBOUNCE = 1.0  # দ্রুত একাধিক ভোট এলে একসাথে ব্যাচ করে সব চ্যানেলে সিঙ্ক


def _get_poll_lock(poll_id):
    with _poll_locks_guard:
        lk = _poll_locks.get(poll_id)
        if lk is None:
            lk = threading.Lock()
            _poll_locks[poll_id] = lk
        return lk


def _poll_clear(cid):
    update_user(cid, {
        "step": "none",
        "poll_text": "",
        "poll_media_id": "",
        "poll_media_type": "",
        "poll_options": [],
        "poll_allow_change": 1,
        "poll_layout": "stack",
        "poll_silent": -1,
    })


def _poll_channels_for(cat_id):
    """পোলের জন্য চালু চ্যানেল তালিকা (লগ চ্যানেল বাদ, ডুপ্লিকেট বাদ)। [(name, target_chat_id)]"""
    return _tp_channels_for(cat_id)


def _poll_bar(pct, width=10):
    filled = int(round((pct / 100.0) * width)) if pct > 0 else 0
    filled = max(0, min(width, filled))
    return "▰" * filled + "▱" * (width - filled)


def _poll_recount(poll_id, num_options):
    """poll_votes কালেকশন থেকে নির্ভুল কাউন্ট গণনা করে polls কালেকশনে সেভ করে।"""
    counts = [0] * num_options
    pipeline = [
        {"$match": {"poll_id": poll_id}},
        {"$group": {"_id": "$option_idx", "c": {"$sum": 1}}},
    ]
    for row in poll_votes_col.aggregate(pipeline):
        idx = row.get("_id")
        if isinstance(idx, int) and 0 <= idx < num_options:
            counts[idx] = int(row.get("c", 0))
    total = sum(counts)
    polls_col.update_one(
        {"poll_id": poll_id},
        {"$set": {"counts": counts, "total_votes": total}},
    )
    return counts, total


def _poll_render_text(poll, escape_body=False):
    """চ্যানেলে দেখানোর জন্য প্রিমিয়াম পোল টেক্সট/ক্যাপশন তৈরি করে (লিমিট-সেফ)।"""
    body = (poll.get("text") or "").strip()
    if escape_body:
        body = _html.escape(body)
    options = poll.get("options") or []
    counts = list(poll.get("counts") or [0] * len(options))
    while len(counts) < len(options):
        counts.append(0)
    total = sum(counts)
    closed = (poll.get("status") == "closed")
    has_media = bool(poll.get("media_id") and poll.get("media_type"))
    max_len = 1000 if has_media else 3900

    header = "🔒 <b>পোল বন্ধ হয়েছে — চূড়ান্ত ফলাফল</b>" if closed else "📊 <b>লাইভ ভোট ফলাফল</b>"
    top_cnt = max(counts) if (closed and total > 0) else -1

    # ফুল ফরম্যাট (প্রগ্রেস বারসহ)
    full_lines = []
    if body:
        full_lines.append(body)
        full_lines.append("")
    full_lines.append("━━━━━━━━━━━━━━━━━━━━")
    full_lines.append(header)
    full_lines.append("")
    for i, opt in enumerate(options):
        lbl = _html.escape(str(opt.get("label", f"Option {i+1}")))
        cnt = counts[i]
        pct = int(round((cnt / total) * 100)) if total > 0 else 0
        crown = "🏆 " if (closed and top_cnt > 0 and cnt == top_cnt) else ""
        full_lines.append(f"{crown}<b>{lbl}</b> — <b>{pct}%</b> (<code>{cnt}</code>)")
        full_lines.append(_poll_bar(pct, 10))
    full_lines.append("")
    footer_tail = " • 🏁 সম্পন্ন" if closed else " • 👇 নিচের বাটনে ভোট দিন"
    full_lines.append(f"👥 মোট ভোট: <b>{total}</b>{footer_tail}")
    full_txt = "\n".join(full_lines)
    if len(full_txt) <= max_len:
        return full_txt

    # কম্প্যাক্ট ফরম্যাট (যদি টেক্সট লম্বা হয়)
    comp_lines = []
    if body:
        comp_lines.append(body)
        comp_lines.append("")
    comp_lines.append("━━━━━━━━━━━━━━━━")
    comp_lines.append(header)
    for i, opt in enumerate(options):
        lbl = _html.escape(str(opt.get("label", f"Option {i+1}")))
        cnt = counts[i]
        pct = int(round((cnt / total) * 100)) if total > 0 else 0
        comp_lines.append(f"• <b>{lbl}</b>: {pct}% (<code>{cnt}</code>)")
    comp_lines.append(f"👥 মোট ভোট: <b>{total}</b>")
    comp_txt = "\n".join(comp_lines)
    if len(comp_txt) <= max_len:
        return comp_txt

    # আল্ট্রা-কম্প্যাক্ট ফলব্যাক (ক্যাপশন লিমিট কখনো অতিক্রম করবে না)
    foot = f"\n\n━━━━━━━━━━━━━━━━\n{header}\n👥 মোট ভোট: <b>{total}</b>"
    keep = max(0, max_len - len(foot) - 3)
    trimmed_body = (body[:keep] + "…") if keep > 0 and body else ""
    return (trimmed_body + foot).strip()


def _poll_build_markup(poll):
    """কালারফুল প্রিমিয়াম ইনলাইন ভোট বাটন তৈরি করে (Telegram Bot API style সহ)।"""
    poll_id = poll["poll_id"]
    options = poll.get("options") or []
    counts = list(poll.get("counts") or [0] * len(options))
    while len(counts) < len(options):
        counts.append(0)
    total = sum(counts)
    closed = (poll.get("status") == "closed")
    top_cnt = max(counts) if (closed and total > 0) else -1
    layout = poll.get("layout", "stack")

    buttons = []
    for i, opt in enumerate(options):
        lbl = str(opt.get("label", f"Option {i+1}")).strip()
        style = opt.get("style", "primary")
        if style not in ("success", "danger", "primary"):
            style = "primary"
        cnt = counts[i]
        pct = int(round((cnt / total) * 100)) if total > 0 else 0
        crown = "🏆 " if (closed and top_cnt > 0 and cnt == top_cnt) else ""
        if total > 0:
            btn_label = f"{crown}{lbl}  •  {cnt} ({pct}%)"
        else:
            btn_label = f"{crown}{lbl}  •  0"
        cb_key = f"pollc_{poll_id}_{i}" if closed else f"pollv_{poll_id}_{i}"
        buttons.append(_sbtn(btn_label, cb_key, style=style))

    mk = _mk()
    if layout == "row" and len(buttons) >= 2:
        for i in range(0, len(buttons), 2):
            pair = buttons[i:i+2]
            mk.row(*pair)
    else:
        for b in buttons:
            mk.add(b)
    return mk


def _poll_schedule_sync(poll_id, immediate=False):
    """পোলের সব চ্যানেলে আপডেট সিঙ্ক শিডিউল করে।"""
    now = time.time()
    with _poll_dirty_lock:
        entry = _poll_dirty.get(poll_id)
        if entry is None:
            _poll_dirty[poll_id] = {"at": now, "force": bool(immediate)}
        else:
            if immediate:
                entry["force"] = True
    _poll_sync_ev.set()


def _poll_extract_retry_after(err_text):
    m = re.search(r"retry after (\d+)", str(err_text), re.IGNORECASE)
    return min(int(m.group(1)), 30) if m else 0


def _poll_sync_all_channels(poll_id):
    """একটি পোলের সর্বশেষ একত্রিত ফলাফল সব চ্যানেলের মেসেজে আপডেট করে।"""
    poll = polls_col.find_one({"poll_id": poll_id})
    if not poll:
        return 0, 0
    msgs = list(poll.get("messages") or [])
    if not msgs:
        return 0, 0

    has_media = bool(poll.get("media_id") and poll.get("media_type"))
    txt = _poll_render_text(poll, escape_body=False)
    mk = _poll_build_markup(poll)

    ok_cnt, fail_cnt = 0, 0
    dead = []

    def _edit_one(chat_id, message_id, text_val):
        if has_media:
            bot.edit_message_caption(
                caption=text_val,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=mk,
                parse_mode="HTML",
            )
        else:
            bot.edit_message_text(
                text=text_val,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=mk,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

    for entry in msgs:
        ch_id = entry.get("chat_id")
        msg_id = entry.get("message_id")
        if ch_id is None or msg_id is None:
            continue
        for attempt_no in range(2):
            try:
                _edit_one(ch_id, msg_id, txt)
                ok_cnt += 1
                break
            except Exception as e:
                low = str(e).lower()
                if "message is not modified" in low:
                    ok_cnt += 1
                    break
                if _tp_is_parse_error(e):
                    try:
                        esc_txt = _poll_render_text(poll, escape_body=True)
                        _edit_one(ch_id, msg_id, esc_txt)
                        ok_cnt += 1
                        break
                    except Exception as e2:
                        if "message is not modified" in str(e2).lower():
                            ok_cnt += 1
                            break
                        fail_cnt += 1
                        break
                retry_sec = _poll_extract_retry_after(e)
                if retry_sec > 0 and attempt_no == 0:
                    time.sleep(retry_sec + 0.5)
                    continue
                if any(k in low for k in ("message to edit not found", "message_id_invalid", "chat not found")):
                    dead.append((ch_id, msg_id))
                else:
                    # ফলব্যাক: শুধু বাটন মার্কআপ আপডেট চেষ্টা
                    try:
                        bot.edit_message_reply_markup(chat_id=ch_id, message_id=msg_id, reply_markup=mk)
                        ok_cnt += 1
                        break
                    except Exception:
                        pass
                fail_cnt += 1
                logger.warning(f"Poll sync [{poll_id}] ch={ch_id} msg={msg_id}: {e}")
                break
        time.sleep(0.12)

    if dead:
        dead_set = set(dead)
        alive = [m for m in msgs if (m.get("chat_id"), m.get("message_id")) not in dead_set]
        polls_col.update_one({"poll_id": poll_id}, {"$set": {"messages": alive}})

    return ok_cnt, fail_cnt


def _poll_sync_worker():
    """ব্যাকগ্রাউন্ড ওয়ার্কার: ভোট আসার সাথে সাথে সব চ্যানেলে লাইভ সিঙ্ক চালায়।"""
    while True:
        _poll_sync_ev.wait(timeout=30)
        _poll_sync_ev.clear()
        if not _MONGO_VALID:
            continue
        while True:
            ready = []
            next_wait = None
            now = time.time()
            with _poll_dirty_lock:
                for pid, info in list(_poll_dirty.items()):
                    elapsed = now - info["at"]
                    if info["force"] or elapsed >= _POLL_SYNC_DEBOUNCE:
                        ready.append(pid)
                        del _poll_dirty[pid]
                    else:
                        rem = _POLL_SYNC_DEBOUNCE - elapsed
                        if next_wait is None or rem < next_wait:
                            next_wait = rem
            for pid in ready:
                try:
                    _poll_sync_all_channels(pid)
                except Exception as e:
                    logger.error(f"Poll sync worker [{pid}]: {e}")
            if next_wait is not None:
                time.sleep(min(next_wait, 1.5))
                continue
            with _poll_dirty_lock:
                if not _poll_dirty:
                    break


threading.Thread(target=_poll_sync_worker, daemon=True).start()


def _handle_poll_vote_cb(call, actor_id, cid, data):
    """চ্যানেল ইউজারের পোল ভোট ক্লিক হ্যান্ডেল করে (অ্যাডমিন চেকের আগেই চলে)।"""
    if data.startswith("pollc_"):
        parts = data.split("_")
        pid = parts[1] if len(parts) >= 3 else ""
        poll = polls_col.find_one({"poll_id": pid}) if pid else None
        tot = poll.get("total_votes", 0) if poll else 0
        try:
            bot.answer_callback_query(call.id, f"🔒 এই পোলটি বন্ধ হয়ে গেছে! মোট {tot}টি ভোট পড়েছে।", show_alert=True)
        except Exception:
            pass
        return

    parts = data.split("_")
    if len(parts) < 3:
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        return
    poll_id = parts[1]
    try:
        opt_idx = int(parts[2])
    except ValueError:
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        return

    lk = _get_poll_lock(poll_id)
    with lk:
        poll = polls_col.find_one({"poll_id": poll_id})
        if not poll:
            try: bot.answer_callback_query(call.id, "⚠️ এই পোলটি আর বিদ্যমান নেই।", show_alert=True)
            except Exception: pass
            return
        if poll.get("status") != "active":
            try: bot.answer_callback_query(call.id, "🔒 এই পোলটি বন্ধ হয়ে গেছে। আর ভোট দেওয়া যাবে না।", show_alert=True)
            except Exception: pass
            return
        options = poll.get("options") or []
        if not (0 <= opt_idx < len(options)):
            try: bot.answer_callback_query(call.id, "⚠️ অবৈধ অপশন।", show_alert=False)
            except Exception: pass
            return

        chosen_label = str(options[opt_idx].get("label", f"Option {opt_idx+1}"))
        allow_change = bool(poll.get("allow_change", True))
        existing = poll_votes_col.find_one({"poll_id": poll_id, "user_id": actor_id})

        if existing:
            prev_idx = existing.get("option_idx")
            if prev_idx == opt_idx:
                msg = (
                    f"ℹ️ আপনি ইতিমধ্যেই '{chosen_label}'-এ ভোট দিয়েছেন। অন্য বাটনে ক্লিক করে ভোট বদলাতে পারবেন।"
                    if allow_change else
                    f"ℹ️ আপনি ইতিমধ্যেই '{chosen_label}'-এ ভোট দিয়েছেন।"
                )
                try: bot.answer_callback_query(call.id, msg, show_alert=False)
                except Exception: pass
                return
            if not allow_change:
                try: bot.answer_callback_query(call.id, "⚠️ আপনি আগেই ভোট দিয়েছেন! এই পোলে ভোট পরিবর্তন করা যাবে না।", show_alert=True)
                except Exception: pass
                return
            poll_votes_col.update_one(
                {"_id": existing["_id"]},
                {"$set": {
                    "option_idx": opt_idx,
                    "channel_id": str(cid),
                    "voted_at": datetime.now().isoformat(),
                }},
            )
            counts, total = _poll_recount(poll_id, len(options))
            popup = f"🔄 আপনার ভোট পরিবর্তন হয়েছে: {chosen_label} (মোট {total} ভোট)"
        else:
            try:
                poll_votes_col.insert_one({
                    "poll_id": poll_id,
                    "user_id": actor_id,
                    "option_idx": opt_idx,
                    "channel_id": str(cid),
                    "voted_at": datetime.now().isoformat(),
                })
            except Exception:
                # রেস কন্ডিশন ফলব্যাক
                poll_votes_col.update_one(
                    {"poll_id": poll_id, "user_id": actor_id},
                    {"$set": {
                        "option_idx": opt_idx,
                        "channel_id": str(cid),
                        "voted_at": datetime.now().isoformat(),
                    }},
                    upsert=True,
                )
            counts, total = _poll_recount(poll_id, len(options))
            popup = f"✅ আপনার ভোট সফল হয়েছে: {chosen_label} (মোট {total} ভোট)"

    try:
        bot.answer_callback_query(call.id, popup, show_alert=False)
    except Exception:
        pass
    _poll_schedule_sync(poll_id, immediate=False)


def _poll_parse_custom_options(raw_text):
    """ইউজারের লেখা কাস্টম পোল অপশন পার্স করে। প্রতি লাইনে ১টি অপশন (অপশনাল `| green/red/blue`)।"""
    color_map = {
        "green": "success", "g": "success", "success": "success", "সবুজ": "success", "🟢": "success",
        "red": "danger", "r": "danger", "danger": "danger", "লাল": "danger", "🔴": "danger",
        "blue": "primary", "b": "primary", "primary": "primary", "নীল": "primary", "🔵": "primary",
    }
    raw_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if len(raw_lines) == 1 and "," in raw_lines[0]:
        raw_lines = [p.strip() for p in raw_lines[0].split(",") if p.strip()]

    parsed = []
    for ln in raw_lines[:8]:
        style = None
        label = ln
        if "|" in ln:
            left, right = ln.rsplit("|", 1)
            cand = color_map.get(right.strip().lower())
            if cand:
                label = left.strip()
                style = cand
        if label:
            parsed.append({"label": label[:40], "style": style})

    if len(parsed) < 2:
        return []

    # অটো স্মার্ট কালার: ২টি হলে সবুজ+লাল, বেশি হলে স্মার্ট সাইকেল
    default_2 = ["success", "danger"]
    default_n = ["success", "primary", "danger", "primary", "success", "danger", "primary", "success"]
    for i, opt in enumerate(parsed):
        if not opt["style"]:
            opt["style"] = default_2[i] if len(parsed) == 2 else default_n[i % len(default_n)]
    return parsed


def _poll_content_summary(user):
    txt = (user.get("poll_text") or "").strip()
    mt = user.get("poll_media_type") or ""
    icons = {"photo": "🖼️ ছবি", "video": "🎬 ভিডিও"}
    parts = []
    if mt:
        parts.append(icons.get(mt, "📎 মিডিয়া"))
    if txt:
        short = txt if len(txt) <= 120 else txt[:120] + "…"
        parts.append("📝 " + _html.escape(short))
    return "\n".join(parts) if parts else "—"


def _poll_send_content_prompt(cid, mid=None):
    _poll_clear(cid)
    update_user(cid, {"step": "wait_poll_content", "poll_silent": int(bool(get_setting("direct_silent_mode", 0)))})
    m = _mk()
    m.add(_sbtn("❌ বাতিল", "poll_cancel", "danger"))
    txt = (
        "📊 <b>নতুন পোল তৈরি — ধাপ ১/৩ (কন্টেন্ট)</b>\n"
        f"{'─'*26}\n"
        "এখন পোলের <b>ছবি/ভিডিও</b> এবং/অথবা <b>প্রশ্ন (টেক্সট)</b> পাঠান:\n\n"
        "• 🖼️ ছবি + ক্যাপশন (প্রশ্ন)\n"
        "• 🎬 ভিডিও + ক্যাপশন (প্রশ্ন)\n"
        "• 📝 শুধু টেক্সট (প্রশ্ন)\n"
        "• অথবা আগে ছবি ও পরে টেক্সট আলাদাভাবে পাঠাতেও পারবেন।"
    )
    if mid:
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
    else:
        bot.send_message(cid, txt, reply_markup=m)


def _poll_send_options_menu(cid, user, mid=None):
    update_step(cid, "wait_poll_content")  # যেন আরও টেক্সট/ছবি বদলাতে চাইলে পারে
    m = _mk()
    m.add(_sbtn("✅ হ্যাঁ  /  ❌ না  (সবুজ + লাল)", "poll_pre_yn_bn", "success"))
    m.add(_sbtn("👍 হ্যাঁ  /  👎 না  /  🤔 নিশ্চিত না", "poll_pre_ynm_bn", "primary"))
    m.add(_sbtn("✅ Yes  /  ❌ No  (Green + Red)", "poll_pre_yn_en", "success"))
    m.add(_sbtn("🔥 অসাধারণ  /  👍 ভালো  /  👎 ভালো না", "poll_pre_rate_bn", "primary"))
    m.add(_sbtn("🎨 কাস্টম বাটন অপশন লিখুন (২–৮টি)", "poll_opts_custom", "primary"))
    m.row(_btn("🗑 কন্টেন্ট বদলাবো", "poll_new"), _sbtn("❌ বাতিল", "poll_cancel", "danger"))
    txt = (
        "🎨 <b>নতুন পোল তৈরি — ধাপ ২/৩ (ভোট বাটন)</b>\n"
        f"{'─'*26}\n"
        f"{_poll_content_summary(user)}\n"
        f"{'─'*26}\n"
        "নিচ থেকে একটি কালারফুল প্রিসেট বেছে নিন অথবা নিজের মতো কাস্টম বাটন লিখুন:"
    )
    if mid:
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
    else:
        bot.send_message(cid, txt, reply_markup=m)


def _poll_send_review(cid, user, mid=None):
    update_step(cid, "none")
    options = user.get("poll_options") or []
    if len(options) < 2:
        _poll_send_options_menu(cid, user, mid)
        return
    allow_change = bool(user.get("poll_allow_change", 1))
    layout = user.get("poll_layout", "stack")
    p_silent = user.get("poll_silent", -1)
    if p_silent == -1:
        p_silent = int(bool(get_setting("direct_silent_mode", 0)))
    else:
        p_silent = int(bool(p_silent))

    opt_lines = []
    for i, opt in enumerate(options):
        dot, cname = _POLL_STYLE_META.get(opt.get("style", "primary"), ("🔵", "নীল"))
        opt_lines.append(f"{i+1}. {dot} <b>{_html.escape(str(opt['label']))}</b> <i>({cname})</i>")

    all_chs = _poll_channels_for("all")
    txt = (
        "🚀 <b>নতুন পোল তৈরি — ধাপ ৩/৩ (রিভিউ ও পোস্ট)</b>\n"
        f"{'─'*26}\n"
        f"{_poll_content_summary(user)}\n"
        f"{'─'*26}\n"
        "🎨 <b>ভোট বাটনসমূহ (রঙ বদলাতে বাটনে চাপুন):</b>\n"
        + "\n".join(opt_lines) + "\n"
        f"{'─'*26}\n"
        f"🔄 ভোট পরিবর্তন: <b>{'অনুমোদিত 🟢' if allow_change else 'বন্ধ 🔴'}</b>\n"
        f"📐 বাটন লেআউট: <b>{'পাশাপাশি (২ কলাম)' if layout == 'row' else 'নিচে নিচে (ফুল-উইডথ)'}</b>\n"
        f"🔕 সাইলেন্ট পোস্ট: <b>{'চালু 🟢' if p_silent else 'বন্ধ 🔴'}</b>\n\n"
        f"📢 <b>কোন চ্যানেলে পোলটি পোস্ট করবেন?</b> (সব চ্যানেলের ভোট একসাথে সিঙ্ক হবে)"
    )

    m = _mk()
    # রঙ পরিবর্তনের বাটন (প্রতি সারিতে ২টি করে)
    color_btns = []
    for i, opt in enumerate(options):
        st = opt.get("style", "primary")
        dot, _ = _POLL_STYLE_META.get(st, ("🔵", "নীল"))
        short_lbl = str(opt["label"])[:14]
        color_btns.append(_sbtn(f"🎨 {dot} {short_lbl}", f"poll_col_{i}", style=st))
    for i in range(0, len(color_btns), 2):
        m.row(*color_btns[i:i+2])

    m.row(
        _btn(f"🔄 ভোট বদল: {_ico(allow_change)}", "poll_tog_change"),
        _btn(f"📐 {'পাশাপাশি' if layout == 'row' else 'নিচে নিচে'}", "poll_tog_layout"),
    )
    m.add(_btn(f"🔕 সাইলেন্ট পোস্ট: {_ico(p_silent)}", "poll_tog_silent"))
    m.add(_btn("─────────────────────────", "noop"))

    for c in get_categories():
        m.add(_btn(f"📂 {c['name']}", f"poll_post_cat_{c['cat_id']}"))
    m.add(_sbtn(f"🌐 সব চ্যানেলে পোস্ট করুন ({len(all_chs)}টি)", "poll_post_all", "success"))
    m.row(_btn("✏️ অপশন বদলান", "poll_step_opts"), _sbtn("❌ বাতিল", "poll_cancel", "danger"))

    if mid:
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
    else:
        bot.send_message(cid, txt, reply_markup=m)


def _poll_do_post(cid, user, cat_id):
    text = (user.get("poll_text") or "").strip()
    media_id = user.get("poll_media_id") or ""
    media_type = user.get("poll_media_type") or ""
    options = user.get("poll_options") or []
    if len(options) < 2 or not (text or media_id):
        bot.send_message(cid, "⚠️ পোলের তথ্য অসম্পূর্ণ। আবার শুরু করুন।", reply_markup=_main_menu())
        _poll_clear(cid)
        return

    targets = _poll_channels_for(cat_id)
    if not targets:
        bot.send_message(cid, "⚠️ নির্বাচিত ক্যাটাগরি/লিস্টে কোনো চালু চ্যানেল পাওয়া যায়নি!")
        return

    cat_name = "সব চ্যানেল" if cat_id == "all" else ((get_category(cat_id) or {}).get("name") or cat_id)
    poll_id = uuid.uuid4().hex[:8]
    allow_change = bool(user.get("poll_allow_change", 1))
    layout = user.get("poll_layout", "stack")
    p_silent = user.get("poll_silent", -1)
    silent = bool(get_setting("direct_silent_mode", 0)) if p_silent == -1 else bool(p_silent)

    poll_doc = {
        "poll_id": poll_id,
        "admin_id": str(cid),
        "text": text,
        "media_id": media_id,
        "media_type": media_type,
        "options": options,
        "counts": [0] * len(options),
        "total_votes": 0,
        "allow_change": allow_change,
        "layout": layout,
        "status": "active",
        "cat_name": cat_name,
        "messages": [],
        "created_at": datetime.now().isoformat(),
        "closed_at": "",
    }
    polls_col.insert_one(poll_doc)

    rendered = _poll_render_text(poll_doc, escape_body=False)
    mk = _poll_build_markup(poll_doc)
    extra = {"disable_notification": True} if silent else {}

    status_msg = bot.send_message(cid, f"⏳ <b>{len(targets)}</b>টি চ্যানেলে সিঙ্কড পোল পোস্ট হচ্ছে...")
    posted_msgs = []
    failed = []

    def _send_one(target_chat, body_txt):
        if media_id and media_type == "photo":
            return bot.send_photo(target_chat, media_id, caption=body_txt, reply_markup=mk, parse_mode="HTML", **extra)
        if media_id and media_type == "video":
            return bot.send_video(target_chat, media_id, caption=body_txt, reply_markup=mk, parse_mode="HTML", **extra)
        return bot.send_message(target_chat, body_txt, reply_markup=mk, parse_mode="HTML", disable_web_page_preview=True, **extra)

    for ch_name, target_chat in targets:
        try:
            try:
                res = _send_one(target_chat, rendered)
            except Exception as e_parse:
                if _tp_is_parse_error(e_parse):
                    esc = _poll_render_text(poll_doc, escape_body=True)
                    res = _send_one(target_chat, esc)
                else:
                    raise
            posted_msgs.append({
                "chat_id": target_chat,
                "message_id": res.message_id,
                "channel_name": ch_name,
            })
        except Exception as e:
            logger.warning(f"Poll post [{poll_id}] {ch_name} ({target_chat}): {e}")
            failed.append(f"{ch_name}: {str(e)[:80]}")
        time.sleep(0.25)

    polls_col.update_one({"poll_id": poll_id}, {"$set": {"messages": posted_msgs}})
    _poll_clear(cid)

    try: bot.delete_message(cid, status_msg.message_id)
    except Exception: pass

    if not posted_msgs:
        polls_col.delete_one({"poll_id": poll_id})
        fail_txt = "\n".join(f"• {_html.escape(x)}" for x in failed[:10])
        bot.send_message(cid, f"❌ <b>কোনো চ্যানেলে পোল পোস্ট করা যায়নি!</b>\n\n{fail_txt}", reply_markup=_main_menu())
        return

    lines = [
        "✅ <b>ক্রস-চ্যানেল পোল পোস্ট সম্পন্ন!</b>",
        "─" * 26,
        f"🆔 পোল আইডি: <code>{poll_id}</code>",
        f"📂 ক্যাটাগরি: <b>{_html.escape(str(cat_name))}</b>",
        f"📢 পোস্ট হয়েছে: <b>{len(posted_msgs)}/{len(targets)}</b>টি চ্যানেলে",
        f"🔕 সাইলেন্ট মোড: <b>{'চালু 🟢' if silent else 'বন্ধ 🔴'}</b>",
        "",
        "✨ <i>যেকোনো চ্যানেলে কেউ ভোট দিলেই সব চ্যানেলে একত্রিত ফলাফল অটোমেটিক আপডেট হবে!</i>",
    ]
    if failed:
        lines.append("\n⚠️ <b>ব্যর্থ চ্যানেল:</b>\n" + "\n".join(f"• {_html.escape(x)}" for x in failed[:8]))

    m_done = _mk()
    m_done.add(_sbtn("📊 লাইভ রেজাল্ট ও কন্ট্রোল", f"poll_view_{poll_id}", "primary"))
    m_done.add(_btn("📋 পোল মেনু", "menu_poll"))
    bot.send_message(cid, "\n".join(lines), reply_markup=m_done)


def _poll_render_admin_detail(poll):
    pid = poll["poll_id"]
    options = poll.get("options") or []
    counts = list(poll.get("counts") or [0] * len(options))
    while len(counts) < len(options):
        counts.append(0)
    total = sum(counts)
    is_active = (poll.get("status") == "active")
    msgs = poll.get("messages") or []
    q_preview = (poll.get("text") or "মিডিয়া পোল").replace("\n", " ")[:90]

    lines = [
        f"📊 <b>পোল ডিটেইলস ও লাইভ অ্যানালিটিক্স</b>",
        "─" * 26,
        f"🆔 আইডি: <code>{pid}</code> | স্ট্যাটাস: <b>{'🟢 সক্রিয়' if is_active else '🔒 বন্ধ'}</b>",
        f"📂 ক্যাটাগরি: <b>{_html.escape(str(poll.get('cat_name', '—')))}</b>",
        f"📢 সিঙ্কড চ্যানেল: <b>{len(msgs)}</b>টি | 👥 মোট ভোট: <b>{total}</b>",
        f"📝 প্রশ্ন: <i>{_html.escape(q_preview)}</i>",
        "─" * 26,
    ]
    for i, opt in enumerate(options):
        dot, _ = _POLL_STYLE_META.get(opt.get("style", "primary"), ("🔵", "নীল"))
        lbl = _html.escape(str(opt.get("label", f"Option {i+1}")))
        cnt = counts[i]
        pct = int(round((cnt / total) * 100)) if total > 0 else 0
        lines.append(f"{dot} <b>{lbl}</b> — <b>{pct}%</b> (<code>{cnt}</code>)")
        lines.append(_poll_bar(pct, 10))

    # চ্যানেলভিত্তিক ভোট ব্রেকডাউন (টপ ৮ চ্যানেল)
    if total > 0:
        ch_names = {str(m.get("chat_id")): m.get("channel_name") or str(m.get("chat_id")) for m in msgs}
        ch_pipe = [
            {"$match": {"poll_id": pid}},
            {"$group": {"_id": "$channel_id", "c": {"$sum": 1}}},
            {"$sort": {"c": -1}},
            {"$limit": 8},
        ]
        ch_rows = list(poll_votes_col.aggregate(ch_pipe))
        if ch_rows:
            lines.append("─" * 26)
            lines.append("📡 <b>চ্যানেলভিত্তিক ভোট:</b>")
            for r in ch_rows:
                chid_s = str(r.get("_id") or "")
                cname = _html.escape(str(ch_names.get(chid_s, chid_s or "অজানা")))
                lines.append(f"• {cname}: <b>{r.get('c', 0)}</b>টি")

    m = _mk()
    m.add(_sbtn("🔄 রিফ্রেশ ও সব চ্যানেল সিঙ্ক", f"poll_sync_{pid}", "primary"))
    if is_active:
        m.add(_sbtn("🔒 পোল বন্ধ করুন", f"poll_close_{pid}", "danger"))
    else:
        m.add(_sbtn("🔓 পোল পুনরায় চালু করুন", f"poll_reopen_{pid}", "success"))
    m.add(_sbtn("🗑 সব চ্যানেল থেকে ডিলিট", f"poll_del_{pid}", "danger"))
    m.add(_back("poll_list_active" if is_active else "poll_list_closed"))
    return "\n".join(lines), m


def _handle_poll_callback(call, cid, mid, data):
    user = get_user(cid)

    if data == "menu_poll":
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        update_step(cid, "none")
        n_act = polls_col.count_documents({"status": "active"})
        n_cls = polls_col.count_documents({"status": "closed"})
        m = _mk()
        m.add(_sbtn("➕ নতুন পোল তৈরি করুন", "poll_new", "success"))
        m.row(
            _btn(f"📋 সক্রিয় পোল ({n_act}টি)", "poll_list_active"),
            _btn(f"📁 বন্ধ পোল ({n_cls}টি)", "poll_list_closed"),
        )
        m.add(_back("main_menu"))
        txt = (
            "📊 <b>অ্যাডভান্সড ক্রস-চ্যানেল পোল সিস্টেম</b>\n"
            f"{'─'*26}\n"
            f"🟢 সক্রিয় পোল: <b>{n_act}</b>টি\n"
            f"🔒 বন্ধ পোল: <b>{n_cls}</b>টি\n"
            f"{'─'*26}\n"
            "✨ <i>একটি পোল তৈরি করলে আপনার সব চ্যানেলে ছবি/টেক্সট ও কালারফুল প্রিমিয়াম বাটনসহ পোস্ট হবে। "
            "যেকোনো চ্যানেলের ভোট একত্রিত হয়ে সব চ্যানেলে অটোমেটিক লাইভ দেখাবে!</i>"
        )
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
        return

    if data == "poll_new":
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        _poll_send_content_prompt(cid, mid)
        return

    if data == "poll_cancel":
        try: bot.answer_callback_query(call.id, "❌ পোল তৈরি বাতিল হয়েছে।")
        except Exception: pass
        _poll_clear(cid)
        s = get_stats()
        try:
            bot.edit_message_text(f"❌ পোল তৈরি বাতিল করা হয়েছে।\n\n👥 মোট ইউজার : <b>{s['total_users']}</b>", cid, mid, reply_markup=_main_menu())
        except Exception:
            bot.send_message(cid, "❌ পোল তৈরি বাতিল করা হয়েছে।", reply_markup=_main_menu())
        return

    if data == "poll_step_opts":
        if not (user.get("poll_text") or user.get("poll_media_id")):
            bot.answer_callback_query(call.id, "⚠️ আগে পোলের ছবি বা টেক্সট দিন!", show_alert=True)
            return
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        _poll_send_options_menu(cid, user, mid)
        return

    if data.startswith("poll_pre_"):
        key = data[9:]
        preset = _POLL_PRESETS.get(key)
        if not preset:
            return
        try: bot.answer_callback_query(call.id, "✅ প্রিসেট বাটন সেট হয়েছে!")
        except Exception: pass
        opts_copy = [dict(o) for o in preset]
        update_user(cid, {"poll_options": opts_copy, "step": "none"})
        _poll_send_review(cid, get_user(cid), mid)
        return

    if data == "poll_opts_custom":
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        update_step(cid, "wait_poll_options")
        m = _mk()
        m.add(_back("poll_step_opts"))
        m.add(_sbtn("❌ বাতিল", "poll_cancel", "danger"))
        txt = (
            "🎨 <b>কাস্টম ভোট বাটন লিখুন (২ থেকে ৮টি)</b>\n"
            f"{'─'*26}\n"
            "প্রতি লাইনে একটি করে অপশন লিখুন।\n"
            "ইচ্ছা করলে <code>|</code> দিয়ে রঙও দিতে পারেন (<code>green</code> / <code>red</code> / <code>blue</code>):\n\n"
            "<b>উদাহরণ ১ (সহজ):</b>\n"
            "<code>✅ হ্যাঁ\n❌ না</code>\n\n"
            "<b>উদাহরণ ২ (রঙসহ):</b>\n"
            "<code>🔥 অবশ্যই চাই | green\n🤔 দেখা যাক | blue\n❌ দরকার নেই | red</code>"
        )
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
        return

    if data.startswith("poll_col_"):
        try: idx = int(data[9:])
        except ValueError: return
        opts = [dict(o) for o in (user.get("poll_options") or [])]
        if 0 <= idx < len(opts):
            cur = opts[idx].get("style", "primary")
            nxt = _POLL_STYLE_CYCLE[(_POLL_STYLE_CYCLE.index(cur) + 1) % len(_POLL_STYLE_CYCLE)] if cur in _POLL_STYLE_CYCLE else "success"
            opts[idx]["style"] = nxt
            update_user(cid, {"poll_options": opts})
            dot, cname = _POLL_STYLE_META[nxt]
            try: bot.answer_callback_query(call.id, f"{dot} বাটন {idx+1} রঙ: {cname}")
            except Exception: pass
            _poll_send_review(cid, get_user(cid), mid)
        return

    if data == "poll_tog_change":
        nv = 0 if user.get("poll_allow_change", 1) else 1
        update_user(cid, {"poll_allow_change": nv})
        try: bot.answer_callback_query(call.id, f"🔄 ভোট পরিবর্তন: {'চালু 🟢' if nv else 'বন্ধ 🔴'}")
        except Exception: pass
        _poll_send_review(cid, get_user(cid), mid)
        return

    if data == "poll_tog_layout":
        nl = "row" if user.get("poll_layout", "stack") != "row" else "stack"
        update_user(cid, {"poll_layout": nl})
        try: bot.answer_callback_query(call.id, f"📐 লেআউট: {'পাশাপাশি (২ কলাম)' if nl == 'row' else 'নিচে নিচে'}")
        except Exception: pass
        _poll_send_review(cid, get_user(cid), mid)
        return

    if data == "poll_tog_silent":
        cur = user.get("poll_silent", -1)
        cur_bool = bool(get_setting("direct_silent_mode", 0)) if cur == -1 else bool(cur)
        ns = 0 if cur_bool else 1
        update_user(cid, {"poll_silent": ns})
        try: bot.answer_callback_query(call.id, f"🔕 সাইলেন্ট পোস্ট: {'চালু 🟢' if ns else 'বন্ধ 🔴'}")
        except Exception: pass
        _poll_send_review(cid, get_user(cid), mid)
        return

    if data == "poll_post_all" or data.startswith("poll_post_cat_"):
        cat_id = "all" if data == "poll_post_all" else data[14:]
        if not (user.get("poll_options") and len(user.get("poll_options")) >= 2):
            bot.answer_callback_query(call.id, "⚠️ পোল সেশন শেষ! আবার নতুন পোল তৈরি করুন।", show_alert=True)
            return
        try: bot.answer_callback_query(call.id, "🚀 পোল পোস্ট শুরু হচ্ছে...")
        except Exception: pass
        try: bot.delete_message(cid, mid)
        except Exception: pass
        _poll_do_post(cid, get_user(cid), cat_id)
        return

    if data in ("poll_list_active", "poll_list_closed"):
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        st = "active" if data == "poll_list_active" else "closed"
        items = list(polls_col.find({"status": st}).sort("created_at", -1).limit(15))
        m = _mk()
        title = "📋 সক্রিয় পোলসমূহ" if st == "active" else "📁 বন্ধ হওয়া পোলসমূহ"
        if not items:
            txt = f"<b>{title}</b>\n{'─'*26}\nকোনো পোল পাওয়া যায়নি।"
        else:
            lines = [f"<b>{title} ({len(items)}টি)</b>\n{'─'*26}"]
            for p in items:
                q = (p.get("text") or "মিডিয়া পোল").replace("\n", " ")[:32]
                tot = p.get("total_votes", 0)
                nch = len(p.get("messages") or [])
                lines.append(f"• <code>{p['poll_id']}</code> — {_html.escape(q)} (👥 {tot} | 📢 {nch})")
                m.add(_btn(f"📊 {q[:22]} • 👥{tot}", f"poll_view_{p['poll_id']}"))
            txt = "\n".join(lines)
        m.add(_back("menu_poll"))
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
        return

    if data.startswith("poll_view_"):
        pid = data[10:]
        poll = polls_col.find_one({"poll_id": pid})
        if not poll:
            bot.answer_callback_query(call.id, "⚠️ পোলটি পাওয়া যায়নি!", show_alert=True)
            return
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        txt, m = _poll_render_admin_detail(poll)
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
        return

    if data.startswith("poll_sync_"):
        pid = data[10:]
        poll = polls_col.find_one({"poll_id": pid})
        if not poll:
            bot.answer_callback_query(call.id, "⚠️ পোলটি পাওয়া যায়নি!", show_alert=True)
            return
        with _get_poll_lock(pid):
            _poll_recount(pid, len(poll.get("options") or []))
        ok_n, fail_n = _poll_sync_all_channels(pid)
        try: bot.answer_callback_query(call.id, f"✅ সিঙ্ক সম্পন্ন! সফল: {ok_n}টি চ্যানেল" + (f", ব্যর্থ: {fail_n}" if fail_n else ""), show_alert=True)
        except Exception: pass
        poll2 = polls_col.find_one({"poll_id": pid})
        if poll2:
            txt, m = _poll_render_admin_detail(poll2)
            try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
            except Exception: pass
        return

    if data.startswith("poll_close_"):
        pid = data[11:]
        poll = polls_col.find_one({"poll_id": pid})
        if not poll:
            bot.answer_callback_query(call.id, "⚠️ পোলটি পাওয়া যায়নি!", show_alert=True)
            return
        with _get_poll_lock(pid):
            polls_col.update_one({"poll_id": pid}, {"$set": {"status": "closed", "closed_at": datetime.now().isoformat()}})
            _poll_recount(pid, len(poll.get("options") or []))
        _poll_schedule_sync(pid, immediate=True)
        try: bot.answer_callback_query(call.id, "🔒 পোল বন্ধ করা হয়েছে! সব চ্যানেলে চূড়ান্ত ফলাফল আপডেট হচ্ছে।", show_alert=True)
        except Exception: pass
        poll2 = polls_col.find_one({"poll_id": pid})
        if poll2:
            txt, m = _poll_render_admin_detail(poll2)
            try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
            except Exception: pass
        return

    if data.startswith("poll_reopen_"):
        pid = data[12:]
        poll = polls_col.find_one({"poll_id": pid})
        if not poll:
            bot.answer_callback_query(call.id, "⚠️ পোলটি পাওয়া যায়নি!", show_alert=True)
            return
        with _get_poll_lock(pid):
            polls_col.update_one({"poll_id": pid}, {"$set": {"status": "active", "closed_at": ""}})
        _poll_schedule_sync(pid, immediate=True)
        try: bot.answer_callback_query(call.id, "🔓 পোল পুনরায় চালু করা হয়েছে!", show_alert=True)
        except Exception: pass
        poll2 = polls_col.find_one({"poll_id": pid})
        if poll2:
            txt, m = _poll_render_admin_detail(poll2)
            try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
            except Exception: pass
        return

    if data.startswith("poll_del_"):
        pid = data[9:]
        poll = polls_col.find_one({"poll_id": pid})
        if not poll:
            bot.answer_callback_query(call.id, "⚠️ পোলটি পাওয়া যায়নি!", show_alert=True)
            return
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        m = _mk()
        m.row(_sbtn("🗑 হ্যাঁ, সব চ্যানেল থেকে মুছুন", f"poll_delok_{pid}", "danger"), _btn("❌ না", f"poll_view_{pid}"))
        bot.edit_message_text(
            f"⚠️ <b>পোল ডিলিট নিশ্চিত করুন</b>\n\n🆔 <code>{pid}</code>\n📢 <b>{len(poll.get('messages') or [])}</b>টি চ্যানেল থেকে পোল মেসেজ ও সব ভোট ডাটা মুছে ফেলা হবে।",
            cid, mid, reply_markup=m,
        )
        return

    if data.startswith("poll_delok_"):
        pid = data[11:]
        poll = polls_col.find_one({"poll_id": pid})
        if not poll:
            bot.answer_callback_query(call.id, "⚠️ পোলটি আগেই মুছে গেছে!", show_alert=True)
            return
        del_ok = 0
        for entry in (poll.get("messages") or []):
            try:
                bot.delete_message(entry["chat_id"], entry["message_id"])
                del_ok += 1
            except Exception:
                pass
            time.sleep(0.08)
        polls_col.delete_one({"poll_id": pid})
        poll_votes_col.delete_many({"poll_id": pid})
        try: bot.answer_callback_query(call.id, f"🗑 পোল মুছে ফেলা হয়েছে ({del_ok}টি চ্যানেল থেকে ডিলিট)!", show_alert=True)
        except Exception: pass
        call.data = "menu_poll"
        _handle_poll_callback(call, cid, mid, "menu_poll")
        return


def _handle_poll_message(message, cid, user, step):
    """পোল তৈরির ধাপের মেসেজ (ছবি/ভিডিও/টেক্সট ও কাস্টম অপশন) হ্যান্ডেল করে।"""
    text = (message.text or message.caption or "").strip()

    if step == "wait_poll_content":
        updates = {}
        if message.photo:
            updates.update(poll_media_id=message.photo[-1].file_id, poll_media_type="photo")
        elif message.video:
            updates.update(poll_media_id=message.video.file_id, poll_media_type="video")
        if text:
            if len(text) > 3500:
                bot.send_message(cid, "⚠️ টেক্সট অনেক বড় (সর্বোচ্চ ৩৫০০ অক্ষর)।")
                return True
            updates["poll_text"] = text
        if not updates:
            bot.send_message(cid, "⚠️ অনুগ্রহ করে ছবি, ভিডিও অথবা টেক্সট পাঠান।")
            return True
        update_user(cid, updates)
        _poll_send_options_menu(cid, get_user(cid))
        return True

    if step == "wait_poll_options":
        if not message.text:
            bot.send_message(cid, "⚠️ অনুগ্রহ করে টেক্সটে কমপক্ষে ২টি অপশন লিখুন (প্রতি লাইনে একটি করে)।")
            return True
        opts = _poll_parse_custom_options(message.text)
        if len(opts) < 2:
            bot.send_message(cid, "⚠️ কমপক্ষে ২টি অপশন দিন! প্রতি লাইনে একটি করে লিখুন।\nযেমন:\n<code>✅ হ্যাঁ\n❌ না</code>")
            return True
        update_user(cid, {"poll_options": opts, "step": "none"})
        _poll_send_review(cid, get_user(cid))
        return True

    return False


# ══════════════════════════════════════════════════
#  🔁 পুরনো ভিডিও রিপোস্ট ও সিডিউল সিস্টেম
#  Firebase-এর পুরনো ভিডিও ওয়েবসাইটে নতুন কপি না বানিয়েই
#  বর্তমান বাটন, ভিডিও দেখার নিয়ম ও চ্যানেল সেটিংসসহ
#  চ্যানেলে রিপোস্ট অথবা সিডিউল করার সিস্টেম।
# ══════════════════════════════════════════════════
_repost_fb_cache = {"ts": 0.0, "items": []}
_repost_fb_lock = threading.Lock()
_repost_page_cache = {}   # cid -> [video_id, ...]


def _norm_fb_video_item(vid_id, v):
    if not isinstance(v, dict):
        return None
    vid_key = str(vid_id or "").strip()
    if not vid_key:
        return None
    try:
        ts_val = int(v.get("timestamp") or 0)
    except (ValueError, TypeError):
        ts_val = 0
    try:
        views_val = int(v.get("views") or 0)
    except (ValueError, TypeError):
        views_val = 0
    try:
        likes_val = int(v.get("likes") or 0)
    except (ValueError, TypeError):
        likes_val = 0
    try:
        ads_val = max(1, int(v.get("watchAds") or 1))
    except (ValueError, TypeError):
        ads_val = 1
    return {
        "video_id": vid_key,
        "title": str(v.get("title") or "Untitled Video").strip(),
        "category": str(v.get("category") or "Others").strip() or "Others",
        "thumb": str(v.get("thumb") or "").strip(),
        "url": str(v.get("url") or "").strip(),
        "views": views_val,
        "likes": likes_val,
        "watchAds": ads_val,
        "timestamp": ts_val,
        "web_post_link": _web_app_post_link(vid_key),
    }


def _fetch_firebase_videos_list(force_refresh=False):
    """Firebase /videos থেকে পুরনো ভিডিও তালিকা আনে (২৫ সেকেন্ড ক্যাশসহ)।"""
    if not FIREBASE_DB_URL:
        return []
    now = time.time()
    with _repost_fb_lock:
        if not force_refresh and _repost_fb_cache["items"] and (now - _repost_fb_cache["ts"] < 25):
            return list(_repost_fb_cache["items"])
    try:
        clean_url = FIREBASE_DB_URL.rstrip("/")
        resp = requests.get(f"{clean_url}/videos.json", timeout=15)
        resp.raise_for_status()
        raw = resp.json()
        items = []
        if isinstance(raw, dict):
            for k, v in raw.items():
                norm = _norm_fb_video_item(k, v)
                if norm:
                    items.append(norm)
        elif isinstance(raw, list):
            for idx, v in enumerate(raw):
                norm = _norm_fb_video_item(str(idx), v)
                if norm:
                    items.append(norm)
        items.sort(key=lambda x: (x["timestamp"], x["video_id"]), reverse=True)
        with _repost_fb_lock:
            _repost_fb_cache["ts"] = time.time()
            _repost_fb_cache["items"] = items
        return list(items)
    except Exception as e:
        logger.warning(f"Repost Firebase list error: {e}")
        with _repost_fb_lock:
            return list(_repost_fb_cache["items"])


def _fetch_firebase_video_by_id(video_id):
    """একটি নির্দিষ্ট Firebase ভিডিওর তথ্য আনে।"""
    vid = str(video_id or "").strip()
    if not vid or not FIREBASE_DB_URL:
        return None
    try:
        clean_url = FIREBASE_DB_URL.rstrip("/")
        resp = requests.get(f"{clean_url}/videos/{quote(vid, safe='')}.json", timeout=12)
        if resp.ok:
            data = resp.json()
            norm = _norm_fb_video_item(vid, data)
            if norm:
                return norm
    except Exception as e:
        logger.warning(f"Repost Firebase single fetch [{vid}]: {e}")
    return None


def _resolve_repost_media(d_link, thumb_url):
    """রিপোস্টের জন্য থাম্বনেইল মিডিয়া নির্ধারণ করে: আগে URL/Telegram thumb_file_id, না থাকলে টেক্সট।"""
    t_url = str(thumb_url or "").strip()
    if t_url.startswith(("http://", "https://")):
        return "photo", t_url
    # যদি Firebase-এ থাম্বনেইল না থাকে তবে MongoDB files কালেকশন থেকে খোঁজা
    if d_link:
        m = re.search(r'[?&]start=([A-Za-z0-9]+)', str(d_link))
        if m:
            key = m.group(1)
            fdoc = files_col.find_one({"$or": [{"file_key": key}, {"batch_id": key}]})
            if fdoc:
                if fdoc.get("auto_thumb_url") and str(fdoc["auto_thumb_url"]).startswith(("http://", "https://")):
                    return "photo", str(fdoc["auto_thumb_url"]).strip()
                if fdoc.get("thumb_file_id"):
                    return "photo", fdoc["thumb_file_id"]
    return "text", ""


def _execute_old_video_repost(admin_id, video_id, mode="now", category_id="", scheduled_at_bd="", custom_title=None, fallback_video=None):
    """
    পুরনো ভিডিও চ্যানেলে রিপোস্ট বা সিডিউল করে।
    • ওয়েবসাইট / Firebase-এ নতুন এন্ট্রি তৈরি করে না (পুরনো লিংকই থাকে)।
    • বর্তমান বটের বাটন, ভিডিও দেখার নিয়ম (টিউটোরিয়াল), কাস্টম বাটন, ফুটার ও সাইলেন্ট মোড ব্যবহার করে।
    """
    vid = str(video_id or "").strip()
    if not vid:
        return {"ok": False, "error": "ভিডিও আইডি দেওয়া হয়নি"}

    v = _fetch_firebase_video_by_id(vid)
    if not v and isinstance(fallback_video, dict):
        v = _norm_fb_video_item(vid, fallback_video)
    if not v:
        return {"ok": False, "error": "Firebase-এ ভিডিওটি পাওয়া যায়নি"}

    d_link = (v.get("url") or "").strip()
    web_post_link = _web_app_post_link(vid)
    s_link = get_short_link(d_link) if d_link else web_post_link
    raw_title = (v.get("title") or "Untitled Video").strip()

    if isinstance(custom_title, str) and custom_title.strip():
        caption_header = custom_title.strip()
    else:
        caption_header = "" if raw_title.lower() in ("untitled video", "untitled") else raw_title

    mtype, mid_val = _resolve_repost_media(d_link, v.get("thumb", ""))
    cat_clean = "" if str(category_id or "").strip() in ("", "all") else str(category_id).strip()

    if cat_clean and not get_category(cat_clean):
        return {"ok": False, "error": "নির্বাচিত ক্যাটাগরি পাওয়া যায়নি"}

    # বর্তমান অ্যাডমিন সেটিংস নিয়ে টেম্পোরারি কনটেক্সট (DB-তে অ্যাডমিনের সেটিংস বদলাবে না)
    user_ctx = dict(get_user(admin_id))
    user_ctx["pending_link"] = d_link
    user_ctx["pending_short_link"] = s_link
    user_ctx["pending_web_video_id"] = vid
    user_ctx["pending_web_post_link"] = web_post_link
    user_ctx["pending_web_title"] = raw_title
    user_ctx["pending_thumb_url"] = v.get("thumb", "")
    user_ctx["pending_web_ads"] = int(v.get("watchAds") or 1)
    user_ctx["post_header"] = caption_header

    mode = str(mode or "now").strip().lower()

    if mode == "now":
        if cat_clean:
            count = _post_to_category(cat_clean, mtype, mid_val, user_ctx, d_link, s_link, is_scheduled=False)
        else:
            count = _do_post_all_channels(admin_id, user_ctx, mtype, mid_val, d_link, s_link, reset_state=False, is_scheduled=False)
        _inc_stat("uploads")
        return {
            "ok": True,
            "mode": "now",
            "count": count,
            "video_id": vid,
            "title": raw_title,
            "web_post_link": web_post_link,
            "silent": bool(get_setting("direct_silent_mode", 0)),
        }

    if mode in ("schedule", "draft"):
        raw_time = str(scheduled_at_bd or "").strip().replace("T", " ")
        if mode == "draft" or not raw_time:
            dt_iso = (datetime.utcnow() + timedelta(days=3650)).isoformat()
            time_set = False
            time_label = "অনির্ধারিত (ড্রাফট কিউ)"
        else:
            try:
                dt_bd = datetime.strptime(raw_time[:16], "%Y-%m-%d %H:%M")
                dt_utc = dt_bd - timedelta(hours=6)
                dt_iso = dt_utc.isoformat()
                time_set = True
                time_label = dt_bd.strftime("%Y-%m-%d %H:%M")
            except ValueError:
                return {"ok": False, "error": "সময়ের ফরম্যাট সঠিক নয়! ফরম্যাট: YYYY-MM-DD HH:MM"}

        sched_id = str(uuid.uuid4().hex)[:10]
        scheduled_col.insert_one({
            "sched_id": sched_id,
            "admin_id": str(admin_id),
            "media_type": mtype,
            "media_id": mid_val,
            "d_link": d_link,
            "s_link": s_link,
            "category_id": cat_clean,
            "web_title": raw_title,
            "post_header_override": caption_header,
            "thumb_url": v.get("thumb", ""),
            "web_video_id": vid,
            "web_post_link": web_post_link,
            "web_ads": int(v.get("watchAds") or 1),
            "is_repost": True,
            "scheduled_at": dt_iso,
            "time_set": time_set,
            "status": "pending",
            "created_at": datetime.now().isoformat(),
        })
        return {
            "ok": True,
            "mode": mode,
            "sched_id": sched_id,
            "time_label": time_label,
            "video_id": vid,
            "title": raw_title,
            "web_post_link": web_post_link,
            "silent": bool(get_setting("schedule_silent_mode", 0)),
        }

    return {"ok": False, "error": "অবৈধ মোড (now / schedule / draft দিন)"}


def _repost_fmt_date(ts_ms):
    if not ts_ms:
        return "—"
    try:
        dt = datetime.fromtimestamp(int(ts_ms) / 1000.0, timezone(timedelta(hours=6)))
        return dt.strftime("%d %b %Y")
    except Exception:
        return "—"


def _repost_render_list(cid, mid, sort_key="new", page=0, query=""):
    items = _fetch_firebase_videos_list(force_refresh=False)
    q = str(query or "").strip().lower()
    if q:
        items = [x for x in items if q in x["title"].lower() or q in x["category"].lower() or q in x["video_id"].lower()]

    if sort_key == "old":
        items = sorted(items, key=lambda x: (x["timestamp"], x["video_id"]))
        heading = "🕰️ পুরনো ভিডিও (পুরনো → নতুন)"
    elif sort_key == "top":
        items = sorted(items, key=lambda x: (x["views"], x["likes"]), reverse=True)
        heading = "🔥 সর্বাধিক দেখা ভিডিও"
    else:
        items = sorted(items, key=lambda x: (x["timestamp"], x["video_id"]), reverse=True)
        heading = "📋 সাম্প্রতিক ভিডিও (নতুন → পুরনো)"

    if q:
        heading = f"🔍 সার্চ ফলাফল: \"{_html.escape(query[:30])}\""

    per_page = 8
    total = len(items)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    slice_items = items[page * per_page : (page + 1) * per_page]

    _repost_page_cache[cid] = [x["video_id"] for x in slice_items]

    m = _mk()
    if not slice_items:
        txt = f"<b>{heading}</b>\n{'─'*26}\nকোনো ভিডিও পাওয়া যায়নি।"
    else:
        lines = [f"<b>{heading}</b>", f"মোট: <b>{total}</b>টি | পেজ: <b>{page+1}/{total_pages}</b>", "─" * 26]
        for idx, it in enumerate(slice_items):
            t_short = it["title"][:28] + ("…" if len(it["title"]) > 28 else "")
            lines.append(f"{page*per_page + idx + 1}. <b>{_html.escape(t_short)}</b> — 👁️ {it['views']} | 📂 {_html.escape(it['category'])}")
            m.add(_btn(f"🎬 {t_short[:24]} (👁️{it['views']})", f"rp_pick_{idx}"))
        txt = "\n".join(lines)

    if total_pages > 1 and not q:
        nav = []
        if page > 0:
            nav.append(_btn("◀️ আগের", f"rp_list_{sort_key}_{page-1}"))
        nav.append(_btn(f"{page+1}/{total_pages}", "noop"))
        if page < total_pages - 1:
            nav.append(_btn("পরের ▶️", f"rp_list_{sort_key}_{page+1}"))
        m.row(*nav)

    m.add(_btn("🔍 নতুন সার্চ", "rp_search"))
    m.add(_back("menu_repost"))
    if mid:
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
    else:
        bot.send_message(cid, txt, reply_markup=m)


def _repost_show_video_card(cid, mid, video_id, custom_title=None):
    v = _fetch_firebase_video_by_id(video_id)
    if not v:
        if mid:
            try: bot.edit_message_text("⚠️ ভিডিওটি Firebase-এ পাওয়া যায়নি।", cid, mid, reply_markup=_mk().add(_back("menu_repost")))
            except Exception: pass
        else:
            bot.send_message(cid, "⚠️ ভিডিওটি Firebase-এ পাওয়া যায়নি।")
        return

    update_user(cid, {
        "repost_vid": video_id,
        "repost_custom_title": (custom_title if custom_title is not None else ""),
        "step": "none",
    })
    shown_title = (custom_title.strip() if isinstance(custom_title, str) and custom_title.strip() else v["title"])
    thumb_st = "✅ আছে" if v["thumb"] else "⚠️ নেই (টেক্সট/অটো ফলব্যাক)"
    d_silent = get_setting("direct_silent_mode", 0)
    s_silent = get_setting("schedule_silent_mode", 0)

    txt = (
        f"🔁 <b>পুরনো ভিডিও রিপোস্ট প্রিভিউ</b>\n"
        f"{'─'*26}\n"
        f"🎬 <b>শিরোনাম:</b> {_html.escape(shown_title)}\n"
        f"📂 <b>আগের ক্যাটাগরি:</b> {_html.escape(v['category'])}\n"
        f"👁️ <b>ভিউ:</b> <b>{v['views']}</b> | ❤️ <b>লাইক:</b> {v['likes']}\n"
        f"📅 <b>আপলোড তারিখ:</b> {_repost_fmt_date(v['timestamp'])}\n"
        f"🖼️ <b>থাম্বনেইল:</b> {thumb_st}\n"
        f"🔗 <b>লিংক:</b> <code>{_html.escape(v['web_post_link'])}</code>\n"
        f"{'─'*26}\n"
        f"🔕 ডিরেক্ট সাইলেন্ট: {_ico(d_silent)} | সিডিউল সাইলেন্ট: {_ico(s_silent)}\n"
        f"💡 <i>ওয়েবসাইটে নতুন কপি তৈরি হবে না — শুধু চ্যানেলে বর্তমান বাটন ও ভিডিও দেখার নিয়মসহ রিপোস্ট হবে।</i>"
    )
    m = _mk()
    m.add(_sbtn("🚀 এখনই চ্যানেলে রিপোস্ট করুন", "rp_mode_now", "success"))
    m.add(_sbtn("⏰ সিডিউল করে রাখুন", "rp_mode_sched", "primary"))
    m.add(_btn("✏️ ক্যাপশন পরিবর্তন (ঐচ্ছিক)", "rp_edit_title"))
    m.add(_back("menu_repost"))
    if mid:
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m, disable_web_page_preview=True)
        except Exception: bot.send_message(cid, txt, reply_markup=m, disable_web_page_preview=True)
    else:
        bot.send_message(cid, txt, reply_markup=m, disable_web_page_preview=True)


def _handle_repost_callback(call, cid, mid, data):
    user = get_user(cid)

    if data in ("menu_repost", "rp_refresh"):
        try: bot.answer_callback_query(call.id, "🔄 লোড হচ্ছে..." if data == "rp_refresh" else "")
        except Exception: pass
        update_step(cid, "none")
        items = _fetch_firebase_videos_list(force_refresh=(data == "rp_refresh"))
        m = _mk()
        m.add(_sbtn("🔍 নাম বা আইডি দিয়ে খুঁজুন", "rp_search", "primary"))
        m.add(_btn("📋 সাম্প্রতিক ভিডিও (নতুন → পুরনো)", "rp_list_new_0"))
        m.add(_btn("🕰️ পুরনো ভিডিও (পুরনো → নতুন)", "rp_list_old_0"))
        m.add(_btn("🔥 সর্বাধিক দেখা ভিডিও", "rp_list_top_0"))
        m.add(_btn("🔄 লিস্ট রিফ্রেশ", "rp_refresh"))
        m.add(_back("main_menu"))
        txt = (
            "🔁 <b>পুরনো পোস্ট রিপোস্ট ও সিডিউল</b>\n"
            f"{'─'*26}\n"
            f"🎬 ওয়েব পোর্টালে মোট ভিডিও: <b>{len(items)}</b>টি\n"
            f"{'─'*26}\n"
            "✨ <i>আগের যেকোনো ভিডিও বেছে নিয়ে চ্যানেলে ক্যাটাগরি অনুযায়ী পুনরায় পোস্ট বা সিডিউল করুন। "
            "ওয়েবসাইটে নতুন কপি তৈরি হবে না — পুরনো লিংকই থাকবে, আর বাটন ও ভিডিও দেখার নিয়ম বর্তমান সেটিংস অনুযায়ী যাবে!</i>"
        )
        try: bot.edit_message_text(txt, cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, txt, reply_markup=m)
        return

    if data == "rp_search":
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        update_step(cid, "wait_repost_search")
        m = _mk(); m.add(_back("menu_repost"))
        bot.send_message(cid, "🔍 <b>কোন পুরনো ভিডিওটি খুঁজছেন?</b>\n\nভিডিওর শিরোনামের অংশ, ক্যাটাগরি অথবা ভিডিও আইডি লিখে পাঠান:", reply_markup=m)
        return

    if data.startswith("rp_list_"):
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        parts = data[8:].split("_")
        sort_key = parts[0] if parts else "new"
        try: page = int(parts[1]) if len(parts) > 1 else 0
        except ValueError: page = 0
        _repost_render_list(cid, mid, sort_key=sort_key, page=page)
        return

    if data.startswith("rp_pick_"):
        try: idx = int(data[8:])
        except ValueError: return
        cached = _repost_page_cache.get(cid) or []
        if not (0 <= idx < len(cached)):
            bot.answer_callback_query(call.id, "⚠️ লিস্টের সময় শেষ — আবার ওপেন করুন।", show_alert=True)
            return
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        _repost_show_video_card(cid, mid, cached[idx])
        return

    if data == "rp_edit_title":
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        if not user.get("repost_vid"):
            bot.send_message(cid, "⚠️ সেশন শেষ! আবার ভিডিও সিলেক্ট করুন।", reply_markup=_main_menu()); return
        update_step(cid, "wait_repost_custom_title")
        bot.send_message(cid, "✏️ এই রিপোস্টের জন্য নতুন ক্যাপশন/শিরোনাম লিখুন (আগেরটাই রাখতে চাইলে <code>/skip</code> লিখুন):")
        return

    if data in ("rp_mode_now", "rp_mode_sched"):
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        vid = user.get("repost_vid")
        if not vid:
            bot.answer_callback_query(call.id, "⚠️ ভিডিও সিলেক্ট করা নেই!", show_alert=True); return
        is_sched = (data == "rp_mode_sched")
        prefix = "rp_sc_" if is_sched else "rp_go_"
        cats = get_categories()
        m = _mk()
        for c in cats:
            m.add(_btn(f"📂 {c['name']}", f"{prefix}{c['cat_id']}"))
        m.add(_sbtn("🌐 সব চ্যানেলে " + ("সিডিউল করুন" if is_sched else "রিপোস্ট করুন"), f"{prefix}all", "success"))
        m.add(_back("menu_repost"))
        title_txt = "⏰ <b>কোন ক্যাটাগরিতে সিডিউল করবেন?</b>" if is_sched else "🚀 <b>কোন ক্যাটাগরিতে এখনই রিপোস্ট করবেন?</b>"
        try: bot.edit_message_text(f"{title_txt}\n\nবর্তমান বাটন ও ভিডিও দেখার নিয়মসহ পোস্ট হবে (ওয়েবসাইটে ডুপ্লিকেট হবে না)।", cid, mid, reply_markup=m)
        except Exception: bot.send_message(cid, title_txt, reply_markup=m)
        return

    if data.startswith("rp_go_"):
        cat_target = data[6:]
        vid = user.get("repost_vid")
        if not vid:
            bot.answer_callback_query(call.id, "⚠️ সেশন শেষ! আবার শুরু করুন।", show_alert=True); return
        try: bot.answer_callback_query(call.id, "🚀 চ্যানেলে রিপোস্ট হচ্ছে...")
        except Exception: pass
        try: bot.edit_message_text("⏳ <b>চ্যানেলে রিপোস্ট করা হচ্ছে...</b>", cid, mid)
        except Exception: pass
        res = _execute_old_video_repost(
            cid, vid, mode="now", category_id=cat_target,
            custom_title=user.get("repost_custom_title") or None,
        )
        update_user(cid, {"repost_vid": "", "repost_custom_title": "", "step": "none"})
        m_end = _mk()
        m_end.add(_btn("🔁 আরও ভিডিও রিপোস্ট", "menu_repost"))
        m_end.add(_back("main_menu"))
        if res.get("ok"):
            cat_obj = get_category(cat_target) if cat_target != "all" else None
            cat_lbl = _html.escape(str(cat_obj["name"])) if cat_obj else "🌐 সব চ্যানেল"
            txt_ok = (
                f"✅ <b>পুরনো ভিডিও রিপোস্ট সম্পন্ন!</b>\n"
                f"{'─'*26}\n"
                f"🎬 <b>{_html.escape(str(res.get('title','')))}</b>\n"
                f"📂 ক্যাটাগরি: <b>{cat_lbl}</b>\n"
                f"📤 পোস্ট হয়েছে: <b>{res.get('count', 0)}</b>টি চ্যানেলে\n"
                f"🔕 সাইলেন্ট মোড: {_ico(res.get('silent'))}\n"
                f"🌐 ওয়েবসাইটে ডুপ্লিকেট: <b>না (পুরনো লিংক ব্যবহৃত)</b>"
            )
            try: bot.edit_message_text(txt_ok, cid, mid, reply_markup=m_end)
            except Exception: bot.send_message(cid, txt_ok, reply_markup=m_end)
        else:
            err_msg = f"❌ রিপোস্ট ব্যর্থ: {_html.escape(str(res.get('error', 'Unknown error')))}"
            try: bot.edit_message_text(err_msg, cid, mid, reply_markup=m_end)
            except Exception: bot.send_message(cid, err_msg, reply_markup=m_end)
        return

    if data.startswith("rp_sc_"):
        sub = data[6:]
        vid = user.get("repost_vid")
        if not vid:
            bot.answer_callback_query(call.id, "⚠️ সেশন শেষ! আবার শুরু করুন।", show_alert=True); return
        if sub == "save_draft":
            try: bot.answer_callback_query(call.id, "⏳ ড্রাফট কিউতে সেভ হচ্ছে...")
            except Exception: pass
            res = _execute_old_video_repost(
                cid, vid, mode="draft", category_id=user.get("repost_sched_cat", "all"),
                custom_title=user.get("repost_custom_title") or None,
            )
            update_user(cid, {"repost_vid": "", "repost_custom_title": "", "repost_sched_cat": "", "step": "none"})
            m_end = _mk()
            m_end.add(_btn("⏰ সিডিউল মেনু", "menu_schedule"))
            m_end.add(_btn("🔁 আরও ভিডিও রিপোস্ট", "menu_repost"))
            if res.get("ok"):
                txt_ok = (
                    f"⏰ <b>রিপোস্ট সিডিউল ড্রাফটে সেভ হয়েছে!</b>\n"
                    f"{'─'*26}\n"
                    f"🎬 <b>{_html.escape(str(res.get('title','')))}</b>\n"
                    f"🆔 ID: <code>{res.get('sched_id')}</code>\n"
                    f"📅 সময়: <b>{res.get('time_label')}</b>\n"
                    f"🔕 সিডিউল সাইলেন্ট: {_ico(res.get('silent'))}\n\n"
                    f"💡 <i>সিডিউল প্যানেল বা মেনু থেকে যেকোনো সময় টাইম/বাল্ক ইনটারভাল সেট করতে পারবেন।</i>"
                )
                try: bot.edit_message_text(txt_ok, cid, mid, reply_markup=m_end)
                except Exception: bot.send_message(cid, txt_ok, reply_markup=m_end)
            else:
                bot.send_message(cid, f"❌ সেভ ব্যর্থ: {_html.escape(str(res.get('error')))}", reply_markup=m_end)
            return

        if sub == "ask_time":
            try: bot.answer_callback_query(call.id)
            except Exception: pass
            update_step(cid, "wait_repost_sched_time")
            bot.send_message(cid, "⏰ <b>রিপোস্ট সিডিউল সময় দিন (বাংলাদেশ সময়):</b>\n\nফরম্যাট: <code>YYYY-MM-DD HH:MM</code>\n(যেমন: <code>2026-12-16 21:30</code>)")
            return

        # ক্যাটাগরি সিলেক্ট হয়েছে → ড্রাফট নাকি নির্দিষ্ট সময় জিজ্ঞাসা
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        update_user(cid, {"repost_sched_cat": sub})
        cat_obj = get_category(sub) if sub != "all" else None
        cat_lbl = _html.escape(str(cat_obj["name"])) if cat_obj else "🌐 সব চ্যানেল"
        m = _mk()
        m.add(_sbtn("⏳ সিডিউল ড্রাফট কিউতে রাখুন (১ ক্লিক)", "rp_sc_save_draft", "success"))
        m.add(_sbtn("📅 নির্দিষ্ট সময় সেট করুন (BDT)", "rp_sc_ask_time", "primary"))
        m.add(_back("rp_mode_sched"))
        try:
            bot.edit_message_text(
                f"⏰ <b>রিপোস্ট সিডিউল অপশন</b>\n📂 ক্যাটাগরি: <b>{cat_lbl}</b>\n\nএখনই নির্দিষ্ট সময় দেবেন নাকি ড্রাফট কিউতে রেখে প্যানেল থেকে বাল্ক সিডিউল করবেন?",
                cid, mid, reply_markup=m
            )
        except Exception:
            bot.send_message(cid, f"⏰ <b>রিপোস্ট সিডিউল অপশন</b>\n📂 ক্যাটাগরি: <b>{cat_lbl}</b>", reply_markup=m)
        return


def _handle_repost_message(message, cid, user, step):
    text = (message.text or "").strip()
    if not text:
        return False

    if step == "wait_repost_search":
        update_step(cid, "none")
        _repost_render_list(cid, None, sort_key="new", page=0, query=text)
        return True

    if step == "wait_repost_custom_title":
        vid = user.get("repost_vid")
        if not vid:
            update_step(cid, "none")
            return True
        custom_val = "" if text.lower() in ("/skip", "skip") else text
        _repost_show_video_card(cid, None, vid, custom_title=custom_val)
        return True

    if step == "wait_repost_sched_time":
        vid = user.get("repost_vid")
        if not vid:
            update_step(cid, "none")
            bot.send_message(cid, "⚠️ সেশন শেষ! আবার রিপোস্ট মেনু থেকে শুরু করুন।")
            return True
        res = _execute_old_video_repost(
            cid, vid, mode="schedule",
            category_id=user.get("repost_sched_cat", "all"),
            scheduled_at_bd=text,
            custom_title=user.get("repost_custom_title") or None,
        )
        if not res.get("ok"):
            bot.send_message(cid, f"⚠️ {_html.escape(str(res.get('error')))}\nআবার সঠিক ফরম্যাটে দিন: <code>YYYY-MM-DD HH:MM</code>")
            return True
        update_user(cid, {"repost_vid": "", "repost_custom_title": "", "repost_sched_cat": "", "step": "none"})
        m_end = _mk()
        m_end.add(_btn("⏰ সিডিউল মেনু", "menu_schedule"))
        m_end.add(_btn("🔁 আরও ভিডিও রিপোস্ট", "menu_repost"))
        bot.send_message(
            cid,
            f"✅ <b>পুরনো ভিডিও রিপোস্ট সিডিউল হয়েছে!</b>\n{'─'*26}\n"
            f"🎬 <b>{_html.escape(str(res.get('title','')))}</b>\n"
            f"📅 সময় (BDT): <b>{res.get('time_label')}</b>\n"
            f"🆔 ID: <code>{res.get('sched_id')}</code>\n"
            f"🔕 সিডিউল সাইলেন্ট: {_ico(res.get('silent'))}\n"
            f"🌐 ওয়েবসাইটে ডুপ্লিকেট হবে না।",
            reply_markup=m_end,
        )
        return True

    return False




@bot.callback_query_handler(func=lambda call: True)
def cb(call):
    if not call or not call.message or not call.data:
        return
    try:
        _cb_inner(call)
    except Exception as e:
        if "message is not modified" not in str(e).lower():
            logger.error(f"Callback handler error [{call.data}]: {e}")

def _cb_inner(call):
    cid  = str(call.message.chat.id)
    actor_id = str(call.from_user.id) if getattr(call, "from_user", None) else cid
    mid  = call.message.message_id
    data = call.data

    if is_banned(actor_id):
        bot.answer_callback_query(call.id, "🚫 আপনি ব্যান করা হয়েছেন!", show_alert=True); return

    # 📊 চ্যানেল ইউজারের পোল ভোট (get_user/অ্যাডমিন চেকের আগে, যাতে চ্যানেল ID ইউজার লিস্টে না ঢোকে)
    if data.startswith(("pollv_", "pollc_")):
        _handle_poll_vote_cb(call, actor_id, cid, data)
        return

    user = get_user(cid)

    if data.startswith("check_sub_"):
        fk = data[10:]
        joined, nj = check_force_sub(actor_id)
        if joined:
            bot.answer_callback_query(call.id, "✅ Join নিশ্চিত হয়েছে!", show_alert=True)
            try: bot.delete_message(cid, mid)
            except: pass
            if fk and fk != "none": _deliver_files(cid, fk, user)
        else:
            bot.answer_callback_query(call.id, "❌ এখনো সব চ্যানেলে Join করেননি!", show_alert=True)
        return

    if not is_admin(actor_id):
        bot.answer_callback_query(call.id, "⛔ এডমিন অ্যাক্সেস প্রয়োজন!", show_alert=True); return

    if data.startswith("dc_"):
        _handle_detected_channel_cb(call, cid, mid, data); return

    if data.startswith("wc_"):
        _handle_waiting_ch_cb(call, cid, mid, data); return

    if data.startswith(("chk_", "exp_")) or data in ("menu_expire", "toggle_post_preview", "postprev_cancel"):
        _handle_extra_cb(call, cid, mid, data); return

    # 👁 পোস্ট প্রিভিউ: চালু থাকলে postcat_ এ আগে প্রিভিউ দেখায়, postgo_ কনফার্ম করলে আসল পোস্ট হয়
    if data.startswith("postgo_"):
        data = "postcat_" + data[7:]; call.data = data
    elif data.startswith("postcat_") and get_setting("post_preview", 0):
        _post_preview(call, cid, mid, data[8:]); return

    if data == "menu_temp_post" or data.startswith("tp_"):
        _handle_temp_callback(call, cid, mid, data); return

    if data == "menu_poll" or data.startswith("poll_"):
        _handle_poll_callback(call, cid, mid, data); return

    if data == "menu_repost" or data.startswith("rp_"):
        _handle_repost_callback(call, cid, mid, data); return

    if data == "autogen_thumb":
        user = get_user(cid)
        pending_link = user.get("pending_link", "")
        match = re.search(r'[?&]start=([A-Za-z0-9]+)', pending_link)
        auto_thumb_url = None
        orig_file_id = None
        orig_file_type = None
        thumb_file_id = None
        vid_file_id = None
        vid_duration = 0
        vid_file_size = 0
        key = None
        file_doc = None
        
        if match:
            key = match.group(1)
            file_doc = files_col.find_one({"$or": [{"file_key": key}, {"batch_id": key}]})
            if file_doc:
                orig_file_id = file_doc.get("file_id")
                orig_file_type = file_doc.get("type")
                auto_thumb_url = file_doc.get("auto_thumb_url")
                thumb_file_id = file_doc.get("thumb_file_id")
                if orig_file_type == "video":
                    vid_file_id = orig_file_id
                    vid_duration = file_doc.get("duration") or 0
                    vid_file_size = file_doc.get("file_size") or 0
                
                # Check batch for video (for GIF mode)
                if not vid_file_id:
                    other_vid = files_col.find_one({"batch_id": key, "type": "video"})
                    if other_vid:
                        vid_file_id = other_vid.get("file_id")
                        vid_duration = other_vid.get("duration") or 0
                        vid_file_size = other_vid.get("file_size") or 0

                # Check batch for auto_thumb_url
                if not auto_thumb_url:
                    other_doc = files_col.find_one({"batch_id": key, "auto_thumb_url": {"$exists": True, "$ne": ""}})
                    if other_doc:
                        auto_thumb_url = other_doc.get("auto_thumb_url")
                
                # Check batch for thumb_file_id
                if not thumb_file_id:
                    other_doc_thumb = files_col.find_one({"batch_id": key, "thumb_file_id": {"$exists": True, "$ne": None}})
                    if other_doc_thumb:
                        thumb_file_id = other_doc_thumb.get("thumb_file_id")
        
        if not orig_file_id:
            bot.answer_callback_query(call.id, "❌ কোনো ফাইল পাওয়া যায়নি!", show_alert=True)
            return

        if not thumb_file_id and orig_file_type == "photo":
            thumb_file_id = orig_file_id

        gif_mode = bool(get_setting("auto_gif_mode", 0))
        gif_dur = int(get_setting("auto_gif_duration", 4) or 4)
            
        if not thumb_file_id and not (gif_mode and vid_file_id):
            bot.answer_callback_query(call.id, "⚠️ এই ফাইল থেকে থাম্বনেইল জেনারেট করা সম্ভব নয়!", show_alert=True)
            return

        cb_answered = False
        # ওয়েবসাইটের জন্য সাধারণ ইমেজ সবসময় ImgBB-তে আপলোড হবে (GIF মোড অন থাকলেও!)
        if thumb_file_id and not auto_thumb_url:
            try:
                bot.answer_callback_query(call.id, "⏳ থাম্বনেইল ও প্রিভিউ তৈরি হচ্ছে...")
                cb_answered = True
            except Exception:
                pass
            status_msg = bot.send_message(cid, "⏳ ওয়েবসাইটের জন্য থাম্বনেইল ইমেজ ImgBB-তে আপলোড হচ্ছে...")
            thumb_url = upload_photo_to_imgbb(thumb_file_id)
            if thumb_url:
                auto_thumb_url = thumb_url
            else:
                auto_thumb_url = ""
            try: bot.delete_message(cid, status_msg.message_id)
            except: pass

        if not cb_answered:
            try: bot.answer_callback_query(call.id, "⏳ প্রিভিউ তৈরি হচ্ছে...")
            except Exception: pass

        final_mtype = "photo"
        final_mid = ""
        preview_sent = False
        gif_fallback_note = ""

        # 🎞️ GIF মোড চালু থাকলে ও ভিডিও থাকলে ৩-৫ সেকেন্ডের GIF (Telegram Animation) তৈরি হবে চ্যানেলের জন্য
        if gif_mode and vid_file_id:
            gif_status = bot.send_message(cid, f"🎞️ চ্যানেলের জন্য <b>{gif_dur} সেকেন্ডের অটো-GIF</b> তৈরি হচ্ছে...")
            cap_gif = f"🎞️ <b>{gif_dur} সেকেন্ডের অটো-GIF তৈরি হয়েছে!</b>\n📢 চ্যানেলে এই GIF পোস্ট হবে\n🌐 ওয়েবসাইটে সাধারণ থাম্বনেইল ইমেজ যাবে।"
            anim_fid, anim_mtype, gif_err = _materialize_video_as_gif(
                cid, vid_file_id, duration_sec=gif_dur, video_duration=vid_duration, file_size=vid_file_size, caption=cap_gif
            )
            try: bot.delete_message(cid, gif_status.message_id)
            except: pass
            if anim_fid and anim_mtype:
                final_mtype = anim_mtype
                final_mid = anim_fid
                preview_sent = True
            else:
                if gif_err == "too_big":
                    gif_fallback_note = "⚠️ ভিডিওটি ২০ MB-এর বড় হওয়ায় Telegram API থেকে GIF তৈরি করা যায়নি (সীমা ২০ MB) — তাই ইমেজ থাম্বনেইল সেট করা হয়েছে।"
                elif gif_err == "no_ffmpeg":
                    gif_fallback_note = "⚠️ সার্ভারে FFmpeg না থাকায় GIF তৈরি করা যায়নি — ইমেজ থাম্বনেইল সেট করা হয়েছে।"
                else:
                    gif_fallback_note = "⚠️ এই ভিডিও থেকে GIF তৈরি করা যায়নি — বিকল্প হিসেবে ইমেজ থাম্বনেইল সেট করা হয়েছে।"

        if not final_mid:
            if orig_file_type == "photo" and thumb_file_id == orig_file_id:
                final_mid, preview_sent = orig_file_id, False
            elif thumb_file_id:
                cap_prev = "✅ থাম্বনেইল অটো-জেনারেট করা হয়েছে।" if auto_thumb_url else ""
                final_mid, preview_sent = _materialize_thumb_as_photo(cid, thumb_file_id, auto_thumb_url, caption=cap_prev)
            elif auto_thumb_url:
                final_mid = auto_thumb_url

        update_user(cid, {
            "pending_thumb_url": auto_thumb_url or "",
            "temp_media_id": final_mid,
            "temp_media_type": final_mtype,
            "last_thumb_file_id": thumb_file_id or final_mid or "",
            "step": "none"
        })

        if gif_fallback_note:
            bot.send_message(cid, gif_fallback_note)
        
        if auto_thumb_url:
            if not preview_sent:
                bot.send_message(cid, "✅ থাম্বনেইল অটো-জেনারেট করা হয়েছে।")
            try: bot.delete_message(cid, mid)
            except: pass
            user2 = get_user(cid)
            _ask_web_title(cid, user2, final_mtype, final_mid)
        else:
            m = InlineKeyboardMarkup()
            m.row(
                InlineKeyboardButton("🔄 রি-আপলোড ImgBB", callback_data="reupload_thumb_imgbb"),
                InlineKeyboardButton("🔗 ম্যানুয়াল লিংক", callback_data="manual_thumb_url")
            )
            m.row(
                InlineKeyboardButton("⏩ স্কিপ / কনটিনিউ", callback_data="continue_no_thumb")
            )
            try: bot.delete_message(cid, mid)
            except: pass
            bot.send_message(cid, "⚠️ ImgBB সার্ভার সমস্যার কারণে ওয়েবসাইটের থাম্বনেইল ইমেজ আপলোড করা যায়নি।\nনিচের অপশন সিলেক্ট করুন:", reply_markup=m)
        return

    if data == "skip_thumb":
        user = get_user(cid)
        pending_link = user.get("pending_link", "")
        match = re.search(r'[?&]start=([A-Za-z0-9]+)', pending_link)
        orig_file_id = None
        orig_file_type = None
        
        if match:
            key = match.group(1)
            file_doc = files_col.find_one({"$or": [{"file_key": key}, {"batch_id": key}]})
            if file_doc:
                orig_file_id = file_doc.get("file_id")
                orig_file_type = file_doc.get("type")
                
        if not orig_file_id:
            bot.answer_callback_query(call.id, "❌ কোনো ফাইল পাওয়া যায়নি!", show_alert=True)
            return
            
        bot.answer_callback_query(call.id, "⏩ থাম্বনেইল স্কিপ করা হয়েছে।")
        update_user(cid, {
            "pending_thumb_url": "",
            "temp_media_id": orig_file_id,
            "temp_media_type": orig_file_type,
            "step": "none"
        })
        try: bot.delete_message(cid, mid)
        except: pass
        user2 = get_user(cid)
        _ask_web_title(cid, user2, orig_file_type, orig_file_id)
        return

    if data == "confirm_vid_thumb":
        bot.delete_message(cid, mid)
        _ask_web_title(cid, user, user.get("temp_media_type"), user.get("temp_media_id")); return
    if data == "cancel_vid_thumb":
        bot.delete_message(cid, mid)
        update_user(cid, {"step":"wait_thumbnail","temp_media_id":"","temp_media_type":""})
        bot.send_message(cid, "❌ বাতিল। নতুন থাম্বনেইল দিন।"); return

    if data == "manual_thumb_url":
        try: bot.delete_message(cid, mid)
        except: pass
        update_step(cid, "wait_manual_thumb_url")
        bot.send_message(
            cid,
            "🖼️ <b>ম্যানুয়াল থাম্বনেইল ইমেজ লিংক দিন</b>\n\n"
            "ছবির সরাসরি URL লিখে পাঠান (যেমন: <code>https://i.ibb.co/xxxx/image.jpg</code>)\n\n"
            "অথবা স্কিপ করতে <code>/skip</code> লিখুন।"
        )
        return

    if data == "reupload_thumb_imgbb":
        user = get_user(cid)
        last_fid = user.get("last_thumb_file_id") or user.get("temp_media_id")
        if not last_fid:
            bot.answer_callback_query(call.id, "❌ কোনো থাম্বনেইল ফাইল পাওয়া যায়নি!", show_alert=True)
            return
        
        bot.answer_callback_query(call.id, "⏳ ImgBB তে আবার আপলোড করা হচ্ছে...")
        status_msg = bot.send_message(cid, "⏳ ImgBB তে রি-আপলোড হচ্ছে...")
        thumb_url = upload_photo_to_imgbb(last_fid)
        try: bot.delete_message(cid, status_msg.message_id)
        except: pass
        
        if thumb_url:
            mtype = user.get("temp_media_type") or "photo"
            mid_val = user.get("temp_media_id") or thumb_url
            update_user(cid, {"pending_thumb_url": thumb_url, "temp_media_type": mtype, "temp_media_id": mid_val})
            bot.send_message(cid, "✅ থাম্বনেইল সফলভাবে ImgBB তে রি-আপলোড হয়েছে!")
            try: bot.delete_message(cid, mid)
            except: pass
            _ask_web_title(cid, get_user(cid), mtype, mid_val)
        else:
            m = InlineKeyboardMarkup()
            m.row(
                InlineKeyboardButton("🔄 আবার চেষ্টা করুন", callback_data="reupload_thumb_imgbb"),
                InlineKeyboardButton("🔗 ম্যানুয়াল লিংক", callback_data="manual_thumb_url")
            )
            m.row(
                InlineKeyboardButton("⏩ স্কিপ / কনটিনিউ", callback_data="continue_no_thumb")
            )
            bot.send_message(cid, "❌ আবার চেষ্টা করা হয়েছে কিন্তু ImgBB আপলোড ফেল হয়েছে। ম্যানুয়াল লিংক ব্যবহার করতে পারেন:", reply_markup=m)
        return

    if data == "continue_no_thumb":
        try: bot.delete_message(cid, mid)
        except: pass
        user = get_user(cid)
        mtype = user.get("temp_media_type") or "photo"
        mid_val = user.get("temp_media_id") or ""
        _ask_web_title(cid, user, mtype, mid_val)
        return

    if data in ["use_post_title", "skip_web_title"]:
        try: bot.delete_message(cid, mid)
        except: pass
        user = get_user(cid)
        title = (user.get("post_header") or "Untitled Video").strip()
        if not title:
            title = "Untitled Video"
        update_user(cid, {"pending_web_title": title, "post_header": title, "step": "none"})
        user2 = get_user(cid)
        _ask_post_options(cid, user2, user2.get("temp_media_type"), user2.get("temp_media_id"))
        return

    if data == "use_saved_title":
        user = get_user(cid)
        title = user.get("saved_title", "").strip()
        if not title:
            bot.answer_callback_query(call.id, "⚠️ সেটিংস থেকে প্রথমে Save Title সেট করুন!", show_alert=True)
            return
        
        bot.answer_callback_query(call.id, "✅ সেভ টাইটেল ব্যবহার করা হয়েছে।")
        try: bot.delete_message(cid, mid)
        except: pass
        
        update_user(cid, {"pending_web_title": title, "post_header": title, "step": "none"})
        user2 = get_user(cid)
        _ask_post_options(cid, user2, user2.get("temp_media_type"), user2.get("temp_media_id"))
        return

    if data == "use_no_title":
        try: bot.delete_message(cid, mid)
        except: pass
        bot.answer_callback_query(call.id, "✅ টাইটেল ছাড়া পোস্ট করা হবে।")
        update_user(cid, {"pending_web_title": "", "post_header": "", "step": "none"})
        user2 = get_user(cid)
        _ask_post_options(cid, user2, user2.get("temp_media_type"), user2.get("temp_media_id"))
        return

    # ── Ads Count Selector (নতুন) ──
    if data == "set_ads_count":
        user = get_user(cid)
        m = _mk()
        for i in range(1, 6):
            m.add(_btn(f"📺 {i}টি অ্যাড", f"setads_{i}"))
        m.add(_btn("✏️ কাস্টম সংখ্যা", "setads_custom"))
        m.add(_btn("🔙 ব্যাক", "back_to_post_options"))
        try:
            bot.edit_message_text(f"🔢 <b>কতটি অ্যাড দেখতে হবে নির্বাচন করুন</b>\nবর্তমান: <b>{user.get('pending_web_ads', 1)}টি</b>", cid, mid, reply_markup=m)
        except:
            bot.send_message(cid, f"🔢 <b>কতটি অ্যাড দেখতে হবে নির্বাচন করুন</b>\nবর্তমান: <b>{user.get('pending_web_ads', 1)}টি</b>", reply_markup=m)
        return
        
    elif data == "back_to_post_options":
        try: bot.delete_message(cid, mid)
        except: pass
        user = get_user(cid)
        _ask_post_options(cid, user, user.get("temp_media_type"), user.get("temp_media_id"))
        return
        
    elif data.startswith("setads_"):
        val = data[7:]
        if val == "custom":
            update_step(cid, "wait_custom_ads")
            bot.send_message(cid, "✏️ কাস্টম অ্যাড সংখ্যা লিখুন (যেমন: 7):")
        else:
            try:
                ads_n = int(val)
                if ads_n < 1:
                    raise ValueError
            except ValueError:
                return
            update_user(cid, {"pending_web_ads": ads_n})
            user = get_user(cid)
            try: bot.delete_message(cid, mid)
            except: pass
            _ask_post_options(cid, user, user.get("temp_media_type"), user.get("temp_media_id"))
        return

    if data == "main_menu":
        update_step(cid, "none")
        s = get_stats()
        bot.edit_message_text(
            f"╔══════════════════════════╗\n║   🤖 <b>এডমিন প্যানেল</b>   ║\n╚══════════════════════════╝\n\n👥 মোট ইউজার : <b>{s['total_users']}</b>\n📁 মোট ফাইল  : <b>{s['total_files']}</b>\n🟢 আজ সক্রিয় : <b>{s['active_today']}</b>\n📥 আজ ডাউনলোড: <b>{s['dl_today']}</b>",
            cid, mid, reply_markup=_main_menu()
        )

    elif data == "show_stats":
        s = get_stats(); m = _mk(); m.add(_btn("🩺 চ্যানেল হেলথ ও মেম্বার সংখ্যা", "chk_run")); m.add(_back("main_menu"))
        bot.edit_message_text(
            f"📊 <b>বট স্ট্যাটিস্টিক্স</b>\n{'─'*26}\n👥 মোট ইউজার   : <b>{s['total_users']}</b>\n🟢 আজ সক্রিয়   : <b>{s['active_today']}</b>\n📁 মোট ফাইল    : <b>{s['total_files']}</b>\n📥 আজ ডাউনলোড : <b>{s['dl_today']}</b>\n📤 আজ আপলোড   : <b>{s['ul_today']}</b>\n👑 এডমিন       : <b>{s['total_admins']}</b>\n🚫 ব্যানড       : <b>{s['total_banned']}</b>\n{'─'*26}\n🕐 {datetime.now().strftime('%d %b %Y, %I:%M %p')}",
            cid, mid, reply_markup=m
        )

    elif data == "broadcast":
        m = _mk()
        m.row(_btn("📡 সবাইকে", "bc_all"), _btn("🟢 সক্রিয়দের", "bc_active"))
        m.add(_back("main_menu"))
        bot.edit_message_text("📢 <b>ব্রডকাস্ট</b>\nকাদের কাছে পাঠাবেন?", cid, mid, reply_markup=m)

    elif data in ["bc_all","bc_active"]:
        tgt = "all" if data=="bc_all" else "active"
        update_user(cid, {"step": f"wait_broadcast_{tgt}"})
        bot.send_message(cid, "📢 ব্রডকাস্টের মেসেজ/ছবি/ভিডিও পাঠান:")

    elif data == "start_batch":
        bid = str(uuid.uuid4().hex)[:10]
        update_user(cid, {"batch_id": bid, "step": "wait_batch"})
        m = _mk(); m.add(_btn("✅ আপলোড শেষ — Finish", "finish_batch"))
        bot.edit_message_text("📦 <b>ব্যাচ আপলোড শুরু হয়েছে!</b>\n\nফাইলগুলো একে একে পাঠান।\nশেষ হলে Finish বাটনে ক্লিক করুন।", cid, mid, reply_markup=m)

    elif data == "finish_batch":
        bid = user.get("batch_id")
        if not bid:
            bot.answer_callback_query(call.id, "⚠️ ব্যাচ আগেই শেষ!", show_alert=True); return
        cnt = files_col.count_documents({"batch_id": bid})
        if cnt == 0:
            bot.answer_callback_query(call.id, "⚠️ কোনো ফাইল যোগ হয়নি!", show_alert=True); return
        bot.edit_message_text("⏳ লিংক তৈরি হচ্ছে...", cid, mid)
        dl = f"https://t.me/{BOT_USERNAME}?start={bid}"
        sl = get_short_link(dl)
        update_user(cid, {"step":"wait_thumbnail","pending_link":dl,"pending_short_link":sl,"batch_id":"","pending_thumb_url":"","pending_web_title":"","pending_web_video_id":"","pending_web_post_link":""})
        m = _build_thumb_prompt_markup()
        bot.edit_message_text(
            f"✅ <b>{cnt}টি ফাইল সেভ হয়েছে!</b>\n\n💎 Direct Link:\n<code>{_html.escape(dl)}</code>\n\n📺 Short Link:\n<code>{_html.escape(sl)}</code>\n\n🖼️ থাম্বনেইল (ছবি/GIF/ভিডিও) পাঠান অথবা নিচের বাটন ব্যবহার করুন।",
            cid, mid, disable_web_page_preview=True,
            reply_markup=m
        )

    elif data == "toggle_auto_gif_thumb":
        v = toggle_setting("auto_gif_mode")
        gd = int(get_setting("auto_gif_duration", 4) or 4)
        msg = f"🎞️ অটো GIF মোড চালু ({gd} সেকেন্ড)!\nAuto Generate চাপলে চ্যানেলে GIF যাবে এবং ওয়েবসাইটে ইমেজ যাবে।" if v else "🖼️ অটো ইমেজ মোড চালু!\nAuto Generate চাপলে চ্যানেল ও ওয়েবসাইট দুটোতেই ইমেজ যাবে।"
        bot.answer_callback_query(call.id, msg, show_alert=True)
        try:
            bot.edit_message_reply_markup(cid, mid, reply_markup=_build_thumb_prompt_markup())
        except Exception:
            pass
        return

    elif data == "toggle_auto_gif":
        v = toggle_setting("auto_gif_mode")
        gd = int(get_setting("auto_gif_duration", 4) or 4)
        msg = f"🎞️ অটো থাম্বনেইল GIF মোড চালু ({gd} সেকেন্ড)!\nচ্যানেলে GIF পোস্ট হবে, আর ওয়েবসাইটে সাধারণ ইমেজ ImgBB-তে আপলোড হবে।" if v else "🖼️ অটো থাম্বনেইল GIF মোড বন্ধ!\nচ্যানেল ও ওয়েবসাইট দুটোতেই সাধারণ ইমেজ যাবে।"
        bot.answer_callback_query(call.id, msg, show_alert=True)
        call.data = "menu_post_settings"; cb(call)
        return

    elif data == "cycle_auto_gif_dur":
        cur = int(get_setting("auto_gif_duration", 4) or 4)
        nxt = {3: 4, 4: 5, 5: 3}.get(cur, 4)
        set_setting("auto_gif_duration", nxt)
        bot.answer_callback_query(call.id, f"⏱️ অটো GIF সময় সেট হয়েছে: {nxt} সেকেন্ড!", show_alert=True)
        call.data = "menu_post_settings"; cb(call)
        return

    elif data == "toggle_direct_silent_post":
        v = toggle_setting("direct_silent_mode")
        msg = "🔕 ডিরেক্ট পোস্ট সাইলেন্ট মোড চালু!\nএখন ডিরেক্টলি পোস্ট করলে ইউজারদের কাছে নোটিফিকেশন যাবে না।" if v else "🔔 ডিরেক্ট পোস্ট সাইলেন্ট মোড বন্ধ!\nএখন ডিরেক্টলি পোস্ট করলে নোটিফিকেশন যাবে।"
        bot.answer_callback_query(call.id, msg, show_alert=True)
        u_cur = get_user(cid)
        try:
            bot.edit_message_reply_markup(cid, mid, reply_markup=_build_post_options_markup(u_cur))
        except Exception:
            pass
        return

    elif data == "toggle_sched_silent_ask":
        v = toggle_setting("schedule_silent_mode")
        msg = "🔕 শিডিউল পোস্ট সাইলেন্ট মোড চালু!\nশিডিউল করা পোস্ট হলে ইউজারদের কাছে নোটিফিকেশন যাবে না।" if v else "🔔 শিডিউল পোস্ট সাইলেন্ট মোড বন্ধ!\nশিডিউল করা পোস্ট হলে নোটিফিকেশন যাবে।"
        bot.answer_callback_query(call.id, msg, show_alert=True)
        call.data = "ask_schedule"; cb(call)
        return

    elif data == "toggle_sched_silent_menu":
        v = toggle_setting("schedule_silent_mode")
        msg = "🔕 শিডিউল পোস্ট সাইলেন্ট মোড চালু!\nশিডিউল করা পোস্ট হলে ইউজারদের কাছে নোটিফিকেশন যাবে না।" if v else "🔔 শিডিউল পোস্ট সাইলেন্ট মোড বন্ধ!\nশিডিউল করা পোস্ট হলে নোটিফিকেশন যাবে।"
        bot.answer_callback_query(call.id, msg, show_alert=True)
        call.data = "menu_schedule"; cb(call)
        return

    elif data == "toggle_direct_silent":
        v = toggle_setting("direct_silent_mode")
        msg = "🔕 ডিরেক্ট পোস্ট সাইলেন্ট মোড চালু!\nএখন ডিরেক্টলি পোস্ট করলে ইউজারদের কাছে নোটিফিকেশন যাবে না।" if v else "🔔 ডিরেক্ট পোস্ট সাইলেন্ট মোড বন্ধ!\nএখন ডিরেক্টলি পোস্ট করলে নোটিফিকেশন যাবে।"
        bot.answer_callback_query(call.id, msg, show_alert=True)
        call.data = "menu_post_settings"; cb(call)
        return

    elif data == "toggle_schedule_silent":
        v = toggle_setting("schedule_silent_mode")
        msg = "🔕 শিডিউল পোস্ট সাইলেন্ট মোড চালু!\nশিডিউল করা পোস্ট হলে ইউজারদের কাছে নোটিফিকেশন যাবে না।" if v else "🔔 শিডিউল পোস্ট সাইলেন্ট মোড বন্ধ!\nশিডিউল করা পোস্ট হলে নোটিফিকেশন যাবে।"
        bot.answer_callback_query(call.id, msg, show_alert=True)
        call.data = "menu_post_settings"; cb(call)
        return

    elif data.startswith("postcat_"):
        user = get_user(cid)
        mtype = user.get("temp_media_type","")
        mmid  = user.get("temp_media_id","")
        cat_target = data[8:]  

        if cat_target == "all":
            update_user(cid, {"pending_category":"","step":"none"})
            user2 = get_user(cid)
            if not user2.get("pending_web_post_link"):
                user2["pending_web_post_link"] = create_web_video_entry(user2, "Others")
                user2 = get_user(cid)
            _do_post_all_channels(cid, user2, mtype, mmid, user2.get("pending_link",""), user2.get("pending_short_link",""), is_scheduled=False)
        else:
            cat = get_category(cat_target)
            if cat:
                update_user(cid, {"pending_category": cat_target})
                user2 = get_user(cid)
                if not user2.get("pending_web_post_link"):
                    user2["pending_web_post_link"] = create_web_video_entry(user2, cat.get("name", "Others"))
                    user2 = get_user(cid)
                count = _post_to_category(cat_target, mtype, mmid, user2, user2.get("pending_link",""), user2.get("pending_short_link",""), is_scheduled=False)
                protect = bool(get_setting("protect_content", 0))
                direct_silent = bool(get_setting("direct_silent_mode", 0))
                _inc_stat("uploads")
                safe_cat_name = _html.escape(str(cat['name']))
                try:
                    bot.edit_message_text(f"✅ <b>পোস্ট সম্পন্ন!</b>\n📂 ক্যাটাগরি: <b>{safe_cat_name}</b>\n📤 <b>{count}</b>টি চ্যানেলে পোস্ট হয়েছে।\n🔒 Protect: {_ico(protect)} | 🔕 Silent: {_ico(direct_silent)}", cid, mid)
                except:
                    bot.send_message(cid, f"✅ <b>পোস্ট সম্পন্ন!</b>\n📂 ক্যাটাগরি: <b>{safe_cat_name}</b>\n📤 <b>{count}</b>টি চ্যানেলে পোস্ট হয়েছে।\n🔕 Silent: {_ico(direct_silent)}")
                update_user(cid,{"step":"none","pending_link":"","pending_short_link":"","pending_category":"","temp_media_id":"","temp_media_type":"","post_header":"","post_footer":"","pending_thumb_url":"","pending_web_title":"","pending_web_video_id":"","pending_web_post_link":""})
            else:
                bot.answer_callback_query(call.id,"⚠️ ক্যাটাগরি পাওয়া যায়নি!", show_alert=True)

    elif data == "ask_schedule":
        cats = get_categories()
        s_silent = get_setting("schedule_silent_mode", 0)
        m = _mk()
        if cats:
            for c in cats:
                m.add(_btn(f"📂 {c['name']}", f"schedcat_{c['cat_id']}"))
            m.add(_btn("🌐 সব চ্যানেলে সিডিউল করো", "schedcat_all"))
        else:
            m.add(_btn("⏰ সব চ্যানেলে সিডিউল করো", "schedcat_all"))
        m.add(_btn(f"🔕 শিডিউল পোস্ট সাইলেন্ট মোড: {_ico(s_silent)}", "toggle_sched_silent_ask"))
        m.add(_back("back_to_post_options"))
        bot.edit_message_text(
            f"⏰ <b>সিডিউল পোস্টের জন্য ক্যাটাগরি সিলেক্ট করুন:</b>\n\n"
            f"🔕 শিডিউল সাইলেন্ট মোড: <b>{'চালু 🟢' if s_silent else 'বন্ধ 🔴'}</b>\n\n"
            f"কোন ক্যাটাগরিতে সিডিউল পোস্টটি সেভ করতে চান?",
            cid, mid, reply_markup=m
        )

    elif data.startswith("schedcat_"):
        try: bot.delete_message(cid, mid)
        except: pass
        cat_target = data[9:]
        if cat_target == "all":
            cat_target = ""
        
        # Set a placeholder far-future scheduled time (e.g. 10 years from now)
        future_dt = datetime.utcnow() + timedelta(days=3650)
        future_iso = future_dt.isoformat()
        
        update_user(cid, {"pending_category": cat_target})
        user2 = get_user(cid)
        mtype_s = user2.get("temp_media_type","")
        mmid_s  = user2.get("temp_media_id","")
        
        # Video is NOT created on Firebase now; it will be created dynamically when the scheduled post fires!
        execute_channel_post(cid, user2, mtype_s, mmid_s, scheduled_at=future_iso)
        return

    elif data == "menu_schedule":
        all_pending = list(scheduled_col.find({"status": "pending"}))
        unscheduled = [s for s in all_pending if str(s.get("scheduled_at","")).startswith("203") or s.get("time_set") is False]
        timed = [s for s in all_pending if not str(s.get("scheduled_at","")).startswith("203") and s.get("time_set") is not False]
        timed.sort(key=lambda x: x.get("scheduled_at",""))
        s_silent = get_setting("schedule_silent_mode", 0)
        silent_status = "চালু 🟢 (নোটিফিকেশন যাবে না)" if s_silent else "বন্ধ 🔴 (নোটিফিকেশন যাবে)"

        txt = (
            f"⏰ <b>সিডিউল পোস্ট ম্যানেজমেন্ট</b>\n"
            f"{'─'*26}\n"
            f"⏳ <b>টাইম সেট বাকি (ড্রাফট কিউ):</b> <b>{len(unscheduled)}</b>টি\n"
            f"⏰ <b>টাইম সেট করা (রেডি সিডিউল):</b> <b>{len(timed)}</b>টি\n"
            f"🔕 <b>শিডিউল সাইলেন্ট মোড:</b> {silent_status}\n"
            f"{'─'*26}\n"
            f"💡 <i>শিডিউল সাইলেন্ট মোড চালু থাকলে অটো-সিডিউল করা পোস্ট চ্যানেলে নোটিফিকেশন ছাড়াই পোস্ট হবে।</i>"
        )
        m = _mk()
        m.add(_btn(f"🔕 শিডিউল পোস্ট সাইলেন্ট মোড: {_ico(s_silent)}", "toggle_sched_silent_menu"))
        m.add(_btn(f"⏳ টাইম সেট বাকি ড্রাফট ({len(unscheduled)}টি)", "schedlist_unscheduled"))
        m.add(_btn(f"⏰ টাইম সেট করা পোস্ট ({len(timed)}টি)", "schedlist_timed"))
        m.add(_back("main_menu"))
        bot.edit_message_text(txt, cid, mid, reply_markup=m)

    elif data == "schedlist_unscheduled":
        all_pending = list(scheduled_col.find({"status": "pending"}))
        unscheduled = [s for s in all_pending if str(s.get("scheduled_at","")).startswith("203") or s.get("time_set") is False]
        unscheduled.sort(key=lambda x: x.get("created_at",""), reverse=True)
        m = _mk()
        for s in unscheduled[:15]:
            cat = get_category(s.get("category_id","")) if s.get("category_id") else None
            cat_txt = cat['name'] if cat else "সব চ্যানেল"
            m.row(_btn(f"⏳ {s.get('web_title') or cat_txt} ({s['sched_id'][:6]})", f"scheddetail_{s['sched_id']}"), _btn("🗑️", f"del_sched_{s['sched_id']}"))
        m.add(_back("menu_schedule"))
        bot.edit_message_text(f"⏳ <b>টাইম সেট বাকি ড্রাফট পোস্ট ({len(unscheduled)}টি)</b>\n{'─'*26}\nটাইম সেট করতে বা এখনই পোস্ট করতে যেকোনো পোস্টে ক্লিক করুন।", cid, mid, reply_markup=m)

    elif data == "schedlist_timed":
        all_pending = list(scheduled_col.find({"status": "pending"}))
        timed = [s for s in all_pending if not str(s.get("scheduled_at","")).startswith("203") and s.get("time_set") is not False]
        timed.sort(key=lambda x: x.get("scheduled_at",""))
        m = _mk()
        for s in timed[:15]:
            cat = get_category(s.get("category_id","")) if s.get("category_id") else None
            cat_txt = cat['name'] if cat else "সব চ্যানেল"
            s_time = s.get("scheduled_at","")[:16].replace("T"," ")
            m.row(_btn(f"⏰ {s_time} — {cat_txt}", f"scheddetail_{s['sched_id']}"), _btn("🗑️", f"del_sched_{s['sched_id']}"))
        m.add(_back("menu_schedule"))
        bot.edit_message_text(f"⏰ <b>টাইম সেট করা রেডি পোস্ট ({len(timed)}টি)</b>\n{'─'*26}\nডিটেইলস দেখতে বা সময় পরিবর্তন করতে পোস্টে ক্লিক করুন।", cid, mid, reply_markup=m)

    elif data.startswith("scheddetail_"):
        sid = data[12:]
        s = scheduled_col.find_one({"sched_id": sid})
        if not s:
            bot.answer_callback_query(call.id, "⚠️ পোস্টটি পাওয়া যায়নি!", show_alert=True); return
        cat = get_category(s.get("category_id","")) if s.get("category_id") else None
        cat_txt = cat['name'] if cat else "🌐 সব চ্যানেল"
        is_timed = not str(s.get("scheduled_at","")).startswith("203") and s.get("time_set") is not False
        time_display = s.get("scheduled_at","")[:16].replace("T"," ") if is_timed else "⏳ টাইম সেট করা নেই (ড্রাফট)"
        
        txt = (
            f"📌 <b>সিডিউল পোস্ট ডিটেইলস</b>\n"
            f"{'─'*26}\n"
            f"🆔 <b>আইডি:</b> <code>{_html.escape(str(s['sched_id']))}</code>\n"
            f"📂 <b>ক্যাটাগরি:</b> <b>{_html.escape(str(cat_txt))}</b>\n"
            f"🎬 <b>টাইটেল:</b> {_html.escape(str(s.get('web_title') or 'ডিফল্ট'))}\n"
            f"📅 <b>সিডিউল সময়:</b> <b>{_html.escape(str(time_display))}</b>\n"
            f"📊 <b>স্ট্যাটাস:</b> {_html.escape(str(s.get('status')))}\n"
        )
        m = _mk()
        m.row(_btn("✏️ সময় সেট / পরিবর্তন", f"sched_settime_{sid}"), _btn("🚀 এখনই পোস্ট করুন", f"sched_postnow_{sid}"))
        m.add(_btn("🗑️ এই পোস্টটি মুছুন", f"del_sched_{sid}"))
        m.add(_back("schedlist_timed" if is_timed else "schedlist_unscheduled"))
        bot.edit_message_text(txt, cid, mid, reply_markup=m)

    elif data.startswith("sched_settime_"):
        sid = data[14:]
        update_user(cid, {"step": f"wait_sched_newtime_{sid}"})
        bot.send_message(cid, f"⏰ <b>সিডিউল সময় দিন (বাংলাদেশ সময়):</b>\n\nফরম্যাট: <code>YYYY-MM-DD HH:MM</code>\n(যেমন: <code>2026-08-25 20:30</code>)")

    elif data.startswith("sched_postnow_"):
        sid = data[14:]
        item = scheduled_col.find_one_and_update(
            {"sched_id": sid, "status": "pending"},
            {"$set": {"status": "posting", "claimed_at": time.time()}},
            return_document=ReturnDocument.BEFORE
        )
        if not item:
            bot.answer_callback_query(call.id, "⚠️ পোস্ট পাওয়া যায়নি!", show_alert=True); return
        try:
            admin_id = item['admin_id']
            user = dict(get_user(admin_id))
            cat_id = item.get("category_id", "")
            mtype  = item['media_type']
            mid_   = item['media_id']
            d_link = item.get('d_link','')
            s_link = item.get('s_link','')
            user["pending_link"] = d_link
            user["pending_short_link"] = s_link
            user["pending_web_title"] = item.get("web_title", "")
            user["pending_thumb_url"] = item.get("thumb_url", "")
            user["pending_web_video_id"] = item.get("web_video_id", "")
            user["pending_web_post_link"] = item.get("web_post_link", "")
            user["pending_web_ads"] = item.get("web_ads", 1)
            if item.get("post_header_override") is not None:
                user["post_header"] = item.get("post_header_override", "")
            is_repost = bool(item.get("is_repost"))

            count = 0
            if cat_id:
                cat = get_category(cat_id)
                if not user.get("pending_web_post_link") and not is_repost:
                    user["pending_web_post_link"] = create_web_video_entry(user, cat.get("name", "Others") if cat else "Others", persist_to_user=False)
                count = _post_to_category(cat_id, mtype, mid_, user, d_link, s_link, is_scheduled=True)
            else:
                if not user.get("pending_web_post_link") and not is_repost:
                    user["pending_web_post_link"] = create_web_video_entry(user, "Others", persist_to_user=False)
                count = _do_post_all_channels(admin_id, user, mtype, mid_, d_link, s_link, reset_state=False, is_scheduled=True)

            scheduled_col.update_one(
                {"sched_id": sid},
                {"$set": {
                    "status": "done",
                    "posted_at": datetime.now().isoformat(),
                    "web_video_id": user.get("pending_web_video_id", ""),
                    "web_post_link": user.get("pending_web_post_link", ""),
                }}
            )
        except Exception as e:
            scheduled_col.update_one({"sched_id": sid}, {"$set": {"status": "error", "error": str(e)}})
            raise
        try:
            bot.answer_callback_query(call.id, f"✅ পোস্ট সম্পন্ন! ({count}টি চ্যানেলে)", show_alert=True)
        except Exception:
            pass
        call.data = "menu_schedule"; cb(call)

    elif data.startswith("del_sched_"):
        sid = data[10:]
        s_ = scheduled_col.find_one({"sched_id": sid})
        if s_:
            s_time = s_.get("scheduled_at","")[:16].replace("T"," ")
            m = _mk()
            m.row(_btn("🗑️ হ্যাঁ, মুছুন", f"confirm_del_sched_{sid}"), _btn("❌ না","menu_schedule"))
            bot.edit_message_text(f"⚠️ এই সিডিউল পোস্ট মুছবেন?\n⏰ সময়: <b>{s_time}</b>", cid, mid, reply_markup=m)

    elif data.startswith("confirm_del_sched_"):
        sid = data[18:]
        scheduled_col.delete_one({"sched_id": sid})
        bot.answer_callback_query(call.id,"✅ সিডিউল মুছে ফেলা হয়েছে!", show_alert=True)
        call.data="menu_schedule"; cb(call)

    elif data == "menu_categories":
        cats = get_categories()
        m = _mk()
        for c in cats:
            chs = c.get("channels", [])
            bn_c = len([x for x in chs if (x.get('lang') or 'en') == 'bn'])
            hi_c = len([x for x in chs if (x.get('lang') or 'en') == 'hi'])
            en_c = len([x for x in chs if (x.get('lang') or 'en') == 'en'])
            m.row(_btn(f"📂 {c['name']} (🇧🇩{bn_c} 🇮🇳{hi_c} 🇬🇧{en_c})", f"view_cat_{c['cat_id']}"), _btn("🗑️", f"del_cat_{c['cat_id']}"))
        m.add(_btn("➕ নতুন ক্যাটাগরি যোগ করুন","add_category"))
        m.add(_back("settings"))
        bot.edit_message_text(f"📂 <b>ক্যাটাগরি ম্যানেজমেন্ট</b>\n{'─'*26}\nমোট: <b>{len(cats)}</b>টি ক্যাটাগরি\n\n⚙️ <i>ক্যাটাগরির ভাষা ভিত্তিক চ্যানেল ও দেখার নিয়ম সেট করতে নামের ওপর ক্লিক করুন।</i>", cid, mid, reply_markup=m)

    elif data == "add_category":
        update_step(cid, "wait_add_category")
        bot.send_message(cid,"📂 <b>নতুন ক্যাটাগরির নাম লিখুন:</b>\n\nউদাহরণ: <code>Love</code>, <code>Sad</code> বা <code>Funny</code>")

    elif data.startswith("del_cat_"):
        cid2 = data[8:]
        cat = get_category(cid2)
        if cat:
            categories_col.delete_one({"_id": cat["_id"]})
            sync_categories_to_firebase()
            bot.answer_callback_query(call.id, f"✅ '{cat['name']}' মুছে ফেলা হয়েছে!", show_alert=True)
        call.data="menu_categories"; cb(call)

    elif data.startswith("view_cat_"):
        cat_id2 = data[9:]
        cat = get_category(cat_id2)
        if not cat:
            bot.answer_callback_query(call.id,"⚠️ পাওয়া যায়নি!", show_alert=True); return
        channels = cat.get("channels") or []
        bn_chs  = [c for c in channels if (c.get("lang") or "en") == "bn"]
        hi_chs  = [c for c in channels if (c.get("lang") or "en") == "hi"]
        en_chs  = [c for c in channels if (c.get("lang") or "en") == "en"]
        
        ad_chs  = [c for c in channels if c.get("type")=="ad"]
        pr_chs  = [c for c in channels if c.get("type")=="premium"]
        log_chs = [c for c in channels if c.get("type")=="log"]
        
        txt = (
            f"📂 <b>ক্যাটাগরি: {_html.escape(str(cat['name']))}</b>\n"
            f"{'─'*26}\n"
            f"🇧🇩 <b>বাংলা চ্যানেল:</b> <b>{len(bn_chs)}</b>টি\n"
            f"🇮🇳 <b>Hindi চ্যানেল:</b> <b>{len(hi_chs)}</b>টি\n"
            f"🇬🇧 <b>English চ্যানেল:</b> <b>{len(en_chs)}</b>টি\n"
            f"{'─'*26}\n"
            f"📺 Ad: <b>{len(ad_chs)}</b> | 💎 Premium: <b>{len(pr_chs)}</b> | 💾 Log: <b>{len(log_chs)}</b>\n\n"
            f"💡 <i>পোস্ট করার সময় বট প্রতিটি চ্যানেলে তার নির্ধারিত ভাষা ও টিউটোরিয়াল বাটন অনুযায়ী পোস্ট করবে।</i>"
        )
        m = _mk()
        m.add(_btn("➕ নতুন চ্যানেল যোগ করুন", f"catadd_sellang_{cat_id2}"))
        m.row(_btn(f"🇧🇩 বাংলা ({len(bn_chs)}টি)", f"catchlist_{cat_id2}_bn"), _btn(f"🇮🇳 Hindi ({len(hi_chs)}টি)", f"catchlist_{cat_id2}_hi"))
        m.add(_btn(f"🇬🇧 English ({len(en_chs)}টি)", f"catchlist_{cat_id2}_en"))
        m.add(_btn("🎬 ভাষা অনুযায়ী দেখার নিয়ম লিংক", f"cat_langtuts_{cat_id2}"))
        m.add(_btn(f"📺 সব চ্যানেল টাইপ তালিকা ({len(channels)}টি)", f"catlist_ad_{cat_id2}"))
        m.add(_back("menu_categories"))
        bot.edit_message_text(txt, cid, mid, reply_markup=m)

    elif data.startswith("catadd_sellang_"):
        cat_id2 = data[15:]
        cat = get_category(cat_id2)
        if not cat: return
        m = _mk()
        m.add(_btn("🇧🇩 বাংলা চ্যানেল হিসেবে যোগ করুন", f"cataddch_form_{cat_id2}_bn"))
        m.add(_btn("🇮🇳 Hindi চ্যানেল হিসেবে যোগ করুন", f"cataddch_form_{cat_id2}_hi"))
        m.add(_btn("🇬🇧 English চ্যানেল হিসেবে যোগ করুন", f"cataddch_form_{cat_id2}_en"))
        m.add(_back(f"view_cat_{cat_id2}"))
        bot.edit_message_text(f"🌐 <b>কোন ভাষার চ্যানেল যোগ করবেন?</b>\n\n📂 ক্যাটাগরি: <b>{_html.escape(str(cat.get('name')))}</b>", cid, mid, reply_markup=m)

    elif data.startswith("cataddch_form_"):
        parts = data[14:].split("_", 1)
        if len(parts) < 2: return
        cat_id2, lang = parts
        cat = get_category(cat_id2)
        if not cat: return
        lang_name = LANG_TEXTS.get(lang, {}).get("name", lang)
        m = _mk()
        m.add(_btn("📺 Ad চ্যানেল", f"cataddch_type_{cat_id2}_{lang}_ad"))
        m.add(_btn("💎 Premium চ্যানেল", f"cataddch_type_{cat_id2}_{lang}_premium"))
        m.add(_btn("💾 Log চ্যানেল", f"cataddch_type_{cat_id2}_{lang}_log"))
        m.add(_back(f"catadd_sellang_{cat_id2}"))
        bot.edit_message_text(f"📡 <b>চ্যানেল টাইপ নির্বাচন করুন</b>\n\n📂 ক্যাটাগরি: <b>{_html.escape(str(cat.get('name')))}</b>\n🌐 ভাষা: <b>{lang_name}</b>", cid, mid, reply_markup=m)

    elif data.startswith("cataddch_type_"):
        parts = data[14:].split("_", 2)
        if len(parts) < 3: return
        cat_id2, lang, ch_type = parts
        cat = get_category(cat_id2)
        if not cat: return
        lang_name = LANG_TEXTS.get(lang, {}).get("name", lang)
        type_names = {"ad":"📺 Ad","premium":"💎 Premium","log":"💾 Log"}
        
        # সেভ করা অটো চ্যানেলগুলোর মধ্য থেকে সহজে যোগ করার অপশন
        existing = list(auto_channels_col.find({"type": ch_type, "status": "on"}))
        already_ids = [c.get("channel_id") for c in (cat.get("channels") or [])]
        available = [ch for ch in existing if ch.get("channel_id") not in already_ids]
        
        m = _mk()
        if available:
            for ch in available:
                m.add(_btn(f"📡 {ch.get('name','?')} ({ch.get('channel_id','')})", f"catpickch_{cat_id2}_{lang}_{ch_type}_{ch.get('ch_id','')}"))
        m.add(_btn("✏️ নতুন চ্যানেল (নাম ও আইডি লিখে)", f"cataddch_man_{cat_id2}_{lang}_{ch_type}"))
        m.add(_back(f"cataddch_form_{cat_id2}_{lang}"))
        bot.edit_message_text(f"📡 <b>{type_names.get(ch_type,'?')} চ্যানেল যোগ — {lang_name}</b>\n\n📂 ক্যাটাগরি: <b>{_html.escape(str(cat.get('name')))}</b>", cid, mid, reply_markup=m)

    elif data.startswith("catpickch_"):
        parts = data[10:].split("_", 3)
        if len(parts) < 4: return
        cat_id2, lang, ch_type, ch_id = parts
        cat = get_category(cat_id2)
        ch = auto_channels_col.find_one({"ch_id": ch_id})
        if not cat or not ch: return
        channels = list(cat.get("channels") or [])
        channels.append({
            "name": ch.get("name", "?"),
            "channel_id": str(ch.get("channel_id", "")),
            "type": ch_type,
            "lang": lang,
            "tutorial_url_1": ch.get("tutorial_url_1", ""),
            "tutorial_url_2": ch.get("tutorial_url_2", ""),
            "status": "on"
        })
        categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
        if ch_type != "log":
            _wc_publish(str(ch.get("channel_id", "")), title=ch.get("name", "?"),
                        category=cat.get("name", ""), channel_type=ch_type, lang=lang, clear_dismiss=True)
        bot.answer_callback_query(call.id, f"✅ {ch.get('name','?')} যোগ হয়েছে!", show_alert=True)
        call.data = f"catchlist_{cat_id2}_{lang}"; cb(call)

    elif data.startswith("cataddch_man_"):
        parts = data[13:].split("_", 2)
        if len(parts) < 3: return
        cat_id2, lang, ch_type = parts
        update_user(cid, {"step": f"wait_cataddch_{cat_id2}_{lang}_{ch_type}"})
        type_names = {"ad":"📺 Ad","premium":"💎 Premium","log":"💾 Log"}
        bot.send_message(cid, f"📝 <b>{type_names.get(ch_type,'?')} চ্যানেল ম্যানুয়ালি যোগ করুন:</b>\n\nফরম্যাট: <code>নাম | চ্যানেল_আইডি</code>\n(যেমন: <code>বাংলা মুভি | -1001234567890</code>)")

    elif data.startswith("catchlist_"):
        parts = data[10:].split("_", 1)
        if len(parts) < 2: return
        cat_id2, lang = parts
        cat = get_category(cat_id2)
        if not cat: return
        channels = cat.get("channels") or []
        lang_name = LANG_TEXTS.get(lang, {}).get("name", lang)
        
        m = _mk()
        for idx, ch in enumerate(channels):
            if (ch.get("lang") or "en") != lang: continue
            st_ico = _ico(ch.get("status","on") == "on")
            t_badge = "📺" if ch.get("type")=="ad" else ("💎" if ch.get("type")=="premium" else "💾")
            m.row(_btn(f"{st_ico} {t_badge} {ch.get('name','?')}", f"chdetail_{cat_id2}_{idx}"), _btn("🗑️", f"chdel_{cat_id2}_{idx}"))
        
        m.add(_btn(f"➕ নতুন {lang_name} চ্যানেল যোগ করুন", f"cataddch_form_{cat_id2}_{lang}"))
        m.add(_back(f"view_cat_{cat_id2}"))
        bot.edit_message_text(f"📂 <b>{_html.escape(str(cat.get('name')))} — {lang_name} চ্যানেল তালিকা</b>\n{'─'*26}\nচ্যানেল সেটিংস ও দেখার নিয়ম লিংক এডিট করতে চ্যানেলের নামের ওপর ক্লিক করুন।", cid, mid, reply_markup=m)

    elif data.startswith("chdetail_"):
        parts = data[9:].rsplit("_", 1)
        if len(parts) < 2: return
        cat_id2, idx_s = parts
        try: idx = int(idx_s)
        except ValueError: return
        cat = get_category(cat_id2)
        if not cat: return
        channels = cat.get("channels") or []
        if idx < 0 or idx >= len(channels): return
        ch = channels[idx]
        ch_lang = ch.get("lang") or "en"
        lang_name = LANG_TEXTS.get(ch_lang, {}).get("name", ch_lang)
        type_names = {"ad":"📺 Ad","premium":"💎 Premium","log":"💾 Log"}
        
        tut1 = ch.get("tutorial_url_1") or cat.get(f"tutorial_url_1_{ch_lang}") or get_lang_tutorial(ch_lang, 1) or "সেট নেই ❌"
        tut2 = ch.get("tutorial_url_2") or cat.get(f"tutorial_url_2_{ch_lang}") or get_lang_tutorial(ch_lang, 2) or "সেট নেই ❌"
        
        txt = (
            f"📡 <b>চ্যানেল সেটিংস: {_html.escape(str(ch.get('name','?')))}</b>\n"
            f"{'─'*26}\n"
            f"🆔 <b>আইডি:</b> <code>{_html.escape(str(ch.get('channel_id','')))}</code>\n"
            f"🌐 <b>ভাষা:</b> <b>{lang_name}</b>\n"
            f"📺 <b>টাইপ:</b> <b>{type_names.get(ch.get('type','ad'),'?')}</b>\n"
            f"🔛 <b>স্ট্যাটাস:</b> <b>{_ico(ch.get('status','on')=='on')}</b>\n\n"
            f"🎬 <b>দেখার নিয়ম ১ লিংক:</b>\n<code>{_html.escape(str(tut1))}</code>\n"
            f"🎬 <b>দেখার নিয়ম ২ লিংক:</b>\n<code>{_html.escape(str(tut2))}</code>\n"
        )
        m = _mk()
        m.add(_btn(f"🌐 ভাষা পরিবর্তন ({lang_name})", f"ch_changelang_{cat_id2}_{idx}"))
        m.row(_btn("🎬 দেখার নিয়ম ১ সেট", f"ch_settut1_{cat_id2}_{idx}"), _btn("🎬 দেখার নিয়ম ২ সেট", f"ch_settut2_{cat_id2}_{idx}"))
        m.row(_btn(f"📺 টাইপ: {type_names.get(ch.get('type','ad'),'?')}", f"ch_changetype_{cat_id2}_{idx}"), _btn(f"🔛 {_ico(ch.get('status','on')=='on')}", f"ch_togstatus_{cat_id2}_{idx}"))
        m.add(_btn("🗑️ এই চ্যানেল মুছুন", f"chdel_{cat_id2}_{idx}"))
        m.add(_back(f"catchlist_{cat_id2}_{ch_lang}"))
        bot.edit_message_text(txt, cid, mid, reply_markup=m)

    elif data.startswith("ch_changelang_"):
        parts = data[14:].rsplit("_", 1)
        if len(parts) < 2: return
        cat_id2, idx_s = parts
        m = _mk()
        m.add(_btn("🇧🇩 বাংলা (Bengali)", f"ch_setlang_{cat_id2}_{idx_s}_bn"))
        m.add(_btn("🇮🇳 हिंदी (Hindi)", f"ch_setlang_{cat_id2}_{idx_s}_hi"))
        m.add(_btn("🇬🇧 English", f"ch_setlang_{cat_id2}_{idx_s}_en"))
        m.add(_back(f"chdetail_{cat_id2}_{idx_s}"))
        bot.edit_message_text("🌐 <b>চ্যানেলের ভাষা সিলেক্ট করুন:</b>", cid, mid, reply_markup=m)

    elif data.startswith("ch_setlang_"):
        parts = data[11:].rsplit("_", 2)
        if len(parts) < 3: return
        cat_id2, idx_s, new_lang = parts
        cat = get_category(cat_id2)
        if cat:
            channels = list(cat.get("channels") or [])
            try: idx = int(idx_s)
            except ValueError: return
            if 0 <= idx < len(channels):
                channels[idx]["lang"] = new_lang
                categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
                bot.answer_callback_query(call.id, f"✅ ভাষা সেট হয়েছে: {LANG_TEXTS.get(new_lang,{}).get('name',new_lang)}", show_alert=True)
                call.data = f"chdetail_{cat_id2}_{idx_s}"; cb(call)

    elif data.startswith("ch_changetype_"):
        parts = data[14:].rsplit("_", 1)
        if len(parts) < 2: return
        cat_id2, idx_s = parts
        m = _mk()
        m.add(_btn("📺 Ad চ্যানেল", f"ch_settype_{cat_id2}_{idx_s}_ad"))
        m.add(_btn("💎 Premium চ্যানেল", f"ch_settype_{cat_id2}_{idx_s}_premium"))
        m.add(_btn("💾 Log চ্যানেল", f"ch_settype_{cat_id2}_{idx_s}_log"))
        m.add(_back(f"chdetail_{cat_id2}_{idx_s}"))
        bot.edit_message_text("📺 <b>চ্যানেল টাইপ নির্বাচন করুন:</b>", cid, mid, reply_markup=m)

    elif data.startswith("ch_settype_"):
        parts = data[11:].rsplit("_", 2)
        if len(parts) < 3: return
        cat_id2, idx_s, new_type = parts
        cat = get_category(cat_id2)
        if cat:
            channels = list(cat.get("channels") or [])
            try: idx = int(idx_s)
            except ValueError: return
            if 0 <= idx < len(channels):
                channels[idx]["type"] = new_type
                categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
                bot.answer_callback_query(call.id, "✅ চ্যানেল টাইপ পরিবর্তন হয়েছে!", show_alert=True)
                call.data = f"chdetail_{cat_id2}_{idx_s}"; cb(call)

    elif data.startswith("ch_togstatus_"):
        parts = data[13:].rsplit("_", 1)
        if len(parts) < 2: return
        cat_id2, idx_s = parts
        cat = get_category(cat_id2)
        if cat:
            channels = list(cat.get("channels") or [])
            try: idx = int(idx_s)
            except ValueError: return
            if 0 <= idx < len(channels):
                channels[idx]["status"] = "off" if channels[idx].get("status","on") == "on" else "on"
                categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
                call.data = f"chdetail_{cat_id2}_{idx_s}"; cb(call)

    elif data.startswith("chdel_"):
        parts = data[6:].rsplit("_", 1)
        if len(parts) < 2: return
        cat_id2, idx_s = parts
        cat = get_category(cat_id2)
        if cat:
            channels = list(cat.get("channels") or [])
            try: idx = int(idx_s)
            except ValueError: return
            if 0 <= idx < len(channels):
                channels.pop(idx)
                categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
                bot.answer_callback_query(call.id, "✅ চ্যানেল মুছে ফেলা হয়েছে!", show_alert=True)
                call.data = f"view_cat_{cat_id2}"; cb(call)

    elif data.startswith("ch_settut1_"):
        parts = data[11:].rsplit("_", 1)
        if len(parts) < 2: return
        cat_id2, idx_s = parts
        update_step(cid, f"wait_chtut_1_{cat_id2}_{idx_s}")
        bot.send_message(cid, "🎬 <b>এই চ্যানেলের জন্য দেখার নিয়ম ১ (Tutorial 1) লিংক দিন:</b>\n\nভিডিওর URL লিখে পাঠান (যেমন: <code>https://t.me/tutorial/123</code>)\nমুছে ফেলতে চাইলে <code>/none</code> লিখুন।")

    elif data.startswith("ch_settut2_"):
        parts = data[11:].rsplit("_", 1)
        if len(parts) < 2: return
        cat_id2, idx_s = parts
        update_step(cid, f"wait_chtut_2_{cat_id2}_{idx_s}")
        bot.send_message(cid, "🎬 <b>এই চ্যানেলের জন্য দেখার নিয়ম ২ (Tutorial 2) লিংক দিন:</b>\n\nভিডিওর URL লিখে পাঠান (যেমন: <code>https://t.me/tutorial/456</code>)\nমুছে ফেলতে চাইলে <code>/none</code> লিখুন।")

    elif data.startswith("cat_langtuts_"):
        cat_id2 = data[13:]
        cat = get_category(cat_id2)
        if not cat: return
        
        bn1 = _html.escape(str(cat.get("tutorial_url_1_bn") or get_lang_tutorial("bn", 1) or "সেট নেই ❌"))
        bn2 = _html.escape(str(cat.get("tutorial_url_2_bn") or get_lang_tutorial("bn", 2) or "সেট নেই ❌"))
        hi1 = _html.escape(str(cat.get("tutorial_url_1_hi") or get_lang_tutorial("hi", 1) or "সেট নেই ❌"))
        hi2 = _html.escape(str(cat.get("tutorial_url_2_hi") or get_lang_tutorial("hi", 2) or "সেট নেই ❌"))
        en1 = _html.escape(str(cat.get("tutorial_url_1_en") or get_lang_tutorial("en", 1) or "সেট নেই ❌"))
        en2 = _html.escape(str(cat.get("tutorial_url_2_en") or get_lang_tutorial("en", 2) or "সেট নেই ❌"))
        
        txt = (
            f"🎬 <b>ভাষা অনুযায়ী দেখার নিয়ম লিংক — {_html.escape(str(cat.get('name')))}</b>\n"
            f"{'─'*26}\n"
            f"🇧🇩 <b>বাংলা ১:</b> <code>{bn1}</code>\n"
            f"🇧🇩 <b>বাংলা ২:</b> <code>{bn2}</code>\n\n"
            f"🇮🇳 <b>Hindi ১:</b> <code>{hi1}</code>\n"
            f"🇮🇳 <b>Hindi ২:</b> <code>{hi2}</code>\n\n"
            f"🇬🇧 <b>English ১:</b> <code>{en1}</code>\n"
            f"🇬🇧 <b>English ২:</b> <code>{en2}</code>\n"
            f"{'─'*26}\n"
            f"💡 <i>যেকোনো ভাষার দেখার নিয়ম লিংক সেট করতে নিচের বাটনে চাপুন।</i>"
        )
        m = _mk()
        m.row(_btn("🇧🇩 বাংলা ১ লিংক", f"set_cattut_{cat_id2}_bn_1"), _btn("🇧🇩 বাংলা ২ লিংক", f"set_cattut_{cat_id2}_bn_2"))
        m.row(_btn("🇮🇳 Hindi ১ লিংক", f"set_cattut_{cat_id2}_hi_1"), _btn("🇮🇳 Hindi ২ লিংক", f"set_cattut_{cat_id2}_hi_2"))
        m.row(_btn("🇬🇧 English ১ লিংক", f"set_cattut_{cat_id2}_en_1"), _btn("🇬🇧 English ২ লিংক", f"set_cattut_{cat_id2}_en_2"))
        m.add(_back(f"view_cat_{cat_id2}"))
        bot.edit_message_text(txt, cid, mid, reply_markup=m)

    elif data.startswith("set_cattut_"):
        parts = data[11:].rsplit("_", 2)
        if len(parts) < 3: return
        cat_id2, lang, num = parts
        cat = get_category(cat_id2)
        if not cat: return
        update_step(cid, f"wait_cattutlang_{cat_id2}_{lang}_{num}")
        lang_name = LANG_TEXTS.get(lang, {}).get("name", lang)
        bot.send_message(cid, f"🎬 <b>'{_html.escape(str(cat.get('name')))}' ক্যাটাগরির {lang_name} দেখার নিয়ম {num} লিংক দিন:</b>\n\nভিডিওর URL লিখে পাঠান (যেমন: <code>https://t.me/tutorial/123</code>)\nমুছে ফেলতে চাইলে <code>/none</code> লিখুন।")

    elif data == "menu_global_langtuts":
        bn1 = _html.escape(str(get_lang_tutorial("bn", 1) or "সেট নেই ❌"))
        bn2 = _html.escape(str(get_lang_tutorial("bn", 2) or "সেট নেই ❌"))
        hi1 = _html.escape(str(get_lang_tutorial("hi", 1) or "সেট নেই ❌"))
        hi2 = _html.escape(str(get_lang_tutorial("hi", 2) or "সেট নেই ❌"))
        en1 = _html.escape(str(get_lang_tutorial("en", 1) or "সেট নেই ❌"))
        en2 = _html.escape(str(get_lang_tutorial("en", 2) or "সেট নেই ❌"))
        
        txt = (
            f"🌐 <b>গ্লোবাল ভাষা ভিত্তিক দেখার নিয়ম লিংক</b>\n"
            f"{'─'*26}\n"
            f"🇧🇩 <b>বাংলা ১:</b> <code>{bn1}</code>\n"
            f"🇧🇩 <b>বাংলা ২:</b> <code>{bn2}</code>\n\n"
            f"🇮🇳 <b>Hindi ১:</b> <code>{hi1}</code>\n"
            f"🇮🇳 <b>Hindi ২:</b> <code>{hi2}</code>\n\n"
            f"🇬🇧 <b>English ১:</b> <code>{en1}</code>\n"
            f"🇬🇧 <b>English ২:</b> <code>{en2}</code>\n"
            f"{'─'*26}\n"
            f"💡 <i>এখানে সেট করা লিংক সমস্ত ক্যাটাগরির বাংলা/হিন্দি/ইংরেজি চ্যানেলে ডিফল্ট হিসেবে কাজ করবে।</i>"
        )
        m = _mk()
        m.row(_btn("🇧🇩 বাংলা ১ লিংক", "set_globtut_bn_1"), _btn("🇧🇩 বাংলা ২ লিংক", "set_globtut_bn_2"))
        m.row(_btn("🇮🇳 Hindi ১ লিংক", "set_globtut_hi_1"), _btn("🇮🇳 Hindi ২ লিংক", "set_globtut_hi_2"))
        m.row(_btn("🇬🇧 English ১ লিংক", "set_globtut_en_1"), _btn("🇬🇧 English ২ লিংক", "set_globtut_en_2"))
        m.add(_back("menu_post_settings"))
        bot.edit_message_text(txt, cid, mid, reply_markup=m)

    elif data.startswith("set_globtut_"):
        parts = data[12:].split("_", 1)
        if len(parts) < 2: return
        lang, num = parts
        update_step(cid, f"wait_globtut_{lang}_{num}")
        lang_name = LANG_TEXTS.get(lang, {}).get("name", lang)
        bot.send_message(cid, f"🎬 <b>{lang_name} এর জন্য গ্লোবাল দেখার নিয়ম {num} লিংক দিন:</b>\n\nভিডিওর URL লিখে পাঠান (যেমন: <code>https://t.me/tutorial/123</code>)\nমুছে ফেলতে চাইলে <code>/none</code> লিখুন।")

    elif data.startswith("catlist_"):
        parts = data.split("_", 2)
        if len(parts) < 3: return
        ch_type2 = parts[1]; cat_id3 = parts[2]
        cat = get_category(cat_id3)
        if not cat:
            bot.answer_callback_query(call.id,"⚠️ পাওয়া যায়নি!", show_alert=True); return
        channels = cat.get("channels",[])
        type_chs = [c for c in channels if c.get("type")==ch_type2]
        type_names = {"ad":"📺 Ad","premium":"💎 Premium","log":"💾 Log"}
        m = _mk()
        for idx, ch in enumerate(channels):
            if ch.get("type") != ch_type2: continue
            l_badge = LANG_TEXTS.get(ch.get("lang") or "en", {}).get("badge", "🇬🇧 EN")
            m.row(_btn(f"{_ico(ch.get('status','on')=='on')} [{l_badge}] {ch.get('name','?')}", f"chdetail_{cat_id3}_{idx}"), _btn("🗑️", f"chdel_{cat_id3}_{idx}"))
        m.add(_btn(f"➕ {type_names.get(ch_type2,'?')} চ্যানেল যোগ করুন", f"catadd_sellang_{cat_id3}"))
        m.add(_back(f"view_cat_{cat_id3}"))
        bot.edit_message_text(f"<b>{type_names.get(ch_type2,'?')} চ্যানেল — {_html.escape(str(cat['name']))}</b>\nমোট: {len(type_chs)}টি", cid, mid, reply_markup=m)

    elif data == "settings":
        update_step(cid, "none")
        m = _mk()
        m.row(_btn("📝 পোস্ট সেটিংস",  "menu_post_settings"), _btn("📁 ফাইল সেটিংস",   "menu_file_settings"))
        m.row(_btn("📢 আপডেট চ্যানেল", "menu_channels"), _btn("🎥 টিউটোরিয়াল",    "menu_tutorials"))
        m.row(_btn("📤 অটো পোস্ট",     "menu_auto_post"), _btn("🔒 Force Sub",      "menu_force_sub"))
        m.row(_btn("📂 ক্যাটাগরি",      "menu_categories"), _btn("⏰ সিডিউল পোস্ট",   "menu_schedule"))
        m.add(_btn("⚙️ অ্যাডভান্সড সেটিংস", "menu_advanced"))
        m.add(_back("main_menu"))
        bot.edit_message_text("⚙️ <b>বট সেটিংস</b>\n\nযেকোনো সেটিং পরিবর্তন করতে বাটনে ক্লিক করুন।", cid, mid, reply_markup=m)

    elif data == "menu_post_settings":
        u  = get_user(cid)
        ph = u.get("post_header","") or "—"
        pf = u.get("post_footer","") or "—"
        st = u.get("saved_title","") or "—"
        lf = _ico(u.get("link_filter",0))
        tf = _ico(u.get("text_filter",0))
        ds = get_setting("direct_silent_mode", 0)
        ss = get_setting("schedule_silent_mode", 0)
        gm = get_setting("auto_gif_mode", 0)
        gd = int(get_setting("auto_gif_duration", 4) or 4)
        m = _mk()
        m.row(_btn("✏️ Header সেট",  "set_post_header"), _btn("🗑️ Header মুছুন","del_post_header"))
        m.row(_btn("✏️ Footer সেট",  "set_post_footer"), _btn("🗑️ Footer মুছুন","del_post_footer"))
        m.row(_btn("✏️ Save Title সেট", "set_saved_title"), _btn("🗑️ Save Title মুছুন","del_saved_title"))
        m.add(_btn("─────────────────────────", "noop"))
        m.row(_btn(f"🔗 লিংক ফিল্টার {lf}",  "toggle_link_filter"), _btn(f"📝 টেক্সট ফিল্টার {tf}", "toggle_text_filter"))
        m.add(_btn("─────────────────────────", "noop"))
        m.add(_btn(f"🎞️ চ্যানেলে অটো GIF মোড: {_ico(gm)}", "toggle_auto_gif"))
        m.add(_btn(f"⏱️ অটো GIF সময়: {gd} সেকেন্ড (৩/৪/৫s)", "cycle_auto_gif_dur"))
        m.add(_btn("─────────────────────────", "noop"))
        m.add(_btn(f"🔕 ডিরেক্ট পোস্ট সাইলেন্ট মোড: {_ico(ds)}", "toggle_direct_silent"))
        m.add(_btn(f"🔕 শিডিউল পোস্ট সাইলেন্ট মোড: {_ico(ss)}", "toggle_schedule_silent"))
        m.add(_btn("─────────────────────────", "noop"))
        m.add(_btn("🔘 পোস্ট বাটন অন/অফ ও কনফিগ", "menu_post_buttons"))
        m.add(_btn("🌐 ভাষা ভিত্তিক গ্লোবাল টিউটোরিয়াল", "menu_global_langtuts"))
        m.add(_back("settings"))
        bot.edit_message_text(
            f"📝 <b>পোস্ট সেটিংস</b>\n{'─'*26}\n"
            f"📌 <b>Header:</b>\n<i>{_html.escape(str(ph)[:80])}</i>\n\n"
            f"📌 <b>Footer:</b>\n<i>{_html.escape(str(pf)[:80])}</i>\n\n"
            f"📌 <b>Save Title:</b>\n<i>{_html.escape(str(st)[:80])}</i>\n\n"
            f"🎞️ <b>চ্যানেলে অটো GIF মোড:</b> {_ico(gm)} ({gd} সেকেন্ড — ওয়েবসাইটে ইমেজ)\n"
            f"🔕 <b>ডিরেক্ট পোস্ট সাইলেন্ট মোড:</b> {_ico(ds)}\n"
            f"🔕 <b>শিডিউল পোস্ট সাইলেন্ট মোড:</b> {_ico(ss)}",
            cid, mid, reply_markup=m
        )

    elif data == "del_post_header":
        update_user(cid, {"post_header":""}); bot.answer_callback_query(call.id,"✅ Header মুছে ফেলা হয়েছে!", show_alert=True)
        call.data="menu_post_settings"; cb(call)

    elif data == "del_post_footer":
        update_user(cid, {"post_footer":""}); bot.answer_callback_query(call.id,"✅ Footer মুছে ফেলা হয়েছে!", show_alert=True)
        call.data="menu_post_settings"; cb(call)

    elif data == "del_saved_title":
        update_user(cid, {"saved_title":""}); bot.answer_callback_query(call.id,"✅ Save Title মুছে ফেলা হয়েছে!", show_alert=True)
        call.data="menu_post_settings"; cb(call)

    elif data == "toggle_link_filter":
        new = 1 - user.get("link_filter",0)
        update_user(cid, {"link_filter": new, "text_filter": 0 if new else user.get("text_filter",0)})
        bot.answer_callback_query(call.id, f"🔗 লিংক ফিল্টার: {_ico(new)}", show_alert=True)
        call.data="menu_post_settings"; cb(call)

    elif data == "toggle_text_filter":
        new = 1 - user.get("text_filter",0)
        update_user(cid, {"text_filter": new, "link_filter": 0 if new else user.get("link_filter",0)})
        bot.answer_callback_query(call.id, f"📝 টেক্সট ফিল্টার: {_ico(new)}", show_alert=True)
        call.data="menu_post_settings"; cb(call)

    elif data == "noop":
        bot.answer_callback_query(call.id); return

    elif data == "menu_post_buttons":
        u = get_user(cid)
        bot.edit_message_text(
            f"🔘 <b>পোস্ট বাটন কনফিগারেশন</b>\n{'─'*26}\n📥 মাষ্টার ডাউনলোড : {_ico(u.get('btn_download',1))}\n📥 ডাউনলোড ১ বাটন : {_ico(u.get('btn_download_1',1))}\n📥 ডাউনলোড ২ বাটন : {_ico(u.get('btn_download_2',1))}\n🔗 শেয়ার বাটন      : {_ico(u.get('btn_share',1))}\n📽️ টিউটোরিয়াল বাটন : {_ico(u.get('btn_tutorial',1))}\n📝 ক্যাপশনে লিংক   : {_ico(u.get('btn_link_in_caption',1))}\n🔄 লিংক রিপিট      : <b>{u.get('link_repeat_count',1)}x</b>\n🤖 অটো টাইটেল     : {_ico(u.get('auto_title_from_caption',1))}",
            cid, mid, reply_markup=_post_btn_menu(u)
        )

    elif data.startswith("togbtn_"):
        key_map = {
            "togbtn_download": "btn_download", 
            "togbtn_download_1": "btn_download_1",
            "togbtn_download_2": "btn_download_2",
            "togbtn_share": "btn_share", 
            "togbtn_tutorial": "btn_tutorial", "togbtn_link_caption": "btn_link_in_caption",
            "togbtn_auto_title": "auto_title_from_caption"
        }
        if data in key_map:
            k   = key_map[data]
            new = 1 - user.get(k, 1)
            update_user(cid, {k: new})
            bot.answer_callback_query(call.id, f"{_ico(new)} অপশন আপডেট হয়েছে!", show_alert=False)
            call.data = "menu_post_buttons"; cb(call)

    elif data == "menu_custom_dl":
        u = get_user(cid)
        ct1 = _html.escape(str(u.get("custom_text_1", "None")))
        cl1 = _html.escape(str(u.get("custom_link_1", "None")))
        ct2 = _html.escape(str(u.get("custom_text_2", "None")))
        cl2 = _html.escape(str(u.get("custom_link_2", "None")))
        m = _mk()
        m.add(_btn("✏️ টেক্সট ১ সেট করুন", "set_ct1"))
        m.add(_btn("🔗 লিংক ১ সেট করুন", "set_cl1"))
        m.add(_btn("✏️ টেক্সট ২ সেট করুন", "set_ct2"))
        m.add(_btn("🔗 লিংক ২ সেট করুন", "set_cl2"))
        m.add(_back("menu_post_buttons"))
        bot.edit_message_text(
            f"🔘 <b>কাস্টম ডাউনলোড টেক্সট ও লিংক</b>\n{'─'*26}\n<b>বাটন ১:</b>\nটেক্সট: {ct1}\nলিংক: {cl1}\n\n<b>বাটন ২:</b>\nটেক্সট: {ct2}\nলিংক: {cl2}\n",
            cid, mid, reply_markup=m
        )

    elif data == "set_ct1":
        update_step(cid, "wait_set_ct1"); bot.send_message(cid, "১ নম্বর বাটনের জন্য টেক্সট লিখুন:")
    elif data == "set_cl1":
        update_step(cid, "wait_set_cl1"); bot.send_message(cid, "১ নম্বর বাটনের জন্য লিংক দিন:")
    elif data == "set_ct2":
        update_step(cid, "wait_set_ct2"); bot.send_message(cid, "২ নম্বর বাটনের জন্য টেক্সট লিখুন:")
    elif data == "set_cl2":
        update_step(cid, "wait_set_cl2"); bot.send_message(cid, "২ নম্বর বাটনের জন্য লিংক দিন:")

    elif data == "menu_file_settings":
        u  = get_user(cid)
        fh = u.get("header","") or "—"
        ff = u.get("footer","") or "—"
        ad = u.get("auto_delete",0)
        al = f"{ad} মিনিট" if ad>0 else "বন্ধ"
        m = _mk()
        m.row(_btn("✏️ Header সেট",   "set_file_header"), _btn("🗑️ Header মুছুন", "del_file_header"))
        m.row(_btn("✏️ Footer সেট",   "set_file_footer"), _btn("🗑️ Footer মুছুন", "del_file_footer"))
        m.add(_btn(f"⏳ Auto-Delete: {al}", "set_autodelete"))
        m.add(_back("settings"))
        bot.edit_message_text(f"📁 <b>ফাইল সেটিংস</b>\n{'─'*26}\n📌 <b>Header:</b>\n<i>{_html.escape(str(fh)[:80])}</i>\n\n📌 <b>Footer:</b>\n<i>{_html.escape(str(ff)[:80])}</i>\n{'─'*26}\n⏳ Auto-Delete: <b>{al}</b>", cid, mid, reply_markup=m)

    elif data == "del_file_header":
        update_user(cid, {"header":""}); bot.answer_callback_query(call.id,"✅ File Header মুছে ফেলা হয়েছে!", show_alert=True)
        call.data="menu_file_settings"; cb(call)

    elif data == "del_file_footer":
        update_user(cid, {"footer":""}); bot.answer_callback_query(call.id,"✅ File Footer মুছে ফেলা হয়েছে!", show_alert=True)
        call.data="menu_file_settings"; cb(call)

    elif data == "toggle_protect_content":
        v = toggle_setting("protect_content")
        msg = "🔒 Protect Content চালু!" if v else "🔓 Protect Content বন্ধ!"
        bot.answer_callback_query(call.id, msg, show_alert=True)
        call.data="menu_advanced"; cb(call)

    elif data == "menu_force_sub":
        fcs = list(force_sub_col.find())
        m   = _mk()
        for fc in fcs:
            m.row(_btn(f"{_ico(fc.get('status')=='on')} {fc['name']}", f"tog_fs_{fc['fs_id']}"), _btn("🗑️ মুছুন", f"del_fs_{fc['fs_id']}"))
        m.add(_btn("➕ নতুন চ্যানেল যোগ করুন", "add_force_sub"))
        m.add(_back("settings"))
        status = f"চালু — {len(fcs)}টি চ্যানেল 🟢" if fcs else "কোনো চ্যানেল নেই 🔴"
        bot.edit_message_text(f"🔒 <b>ফোর্স সাবস্ক্রাইব</b>\n{'─'*26}\nস্ট্যাটাস: {status}", cid, mid, reply_markup=m)

    elif data == "add_force_sub":
        update_step(cid, "wait_add_force_sub")
        bot.send_message(cid, "📢 <b>Force Subscribe চ্যানেল যোগ করুন:</b>\n\nফরম্যাট:\n<code>নাম | চ্যানেল_আইডি | লিংক</code>")

    elif data.startswith("tog_fs_"):
        fc = force_sub_col.find_one({"fs_id": data[7:]})
        if fc:
            force_sub_col.update_one({"fs_id": data[7:]}, {"$set":{"status":"off" if fc.get("status")=="on" else "on"}})
            call.data="menu_force_sub"; cb(call)

    elif data.startswith("del_fs_"):
        force_sub_col.delete_one({"fs_id": data[7:]})
        bot.answer_callback_query(call.id,"✅ মুছে ফেলা হয়েছে!", show_alert=True)
        call.data="menu_force_sub"; cb(call)

    elif data == "menu_auto_post":
        m = _mk()
        wc_cnt = _wc_count()
        m.add(_btn(f"⏳ ওয়েটিং চ্যানেল ({wc_cnt}টি)", "wc_menu"))
        m.add(_btn(f"📺 Ad Channel   ({auto_channels_col.count_documents({'type':'ad'})}টি)",      "list_ch_ad"))
        m.add(_btn(f"💎 Premium       ({auto_channels_col.count_documents({'type':'premium'})}টি)", "list_ch_premium"))
        m.add(_btn(f"💾 Log Channel   ({auto_channels_col.count_documents({'type':'log'})}টি)",     "list_ch_log"))
        m.add(_btn("🩺 চ্যানেল হেলথ ও মেম্বার সংখ্যা", "chk_run"))
        m.add(_back("settings"))
        bot.edit_message_text("📤 <b>অটো পোস্ট চ্যানেল ম্যানেজমেন্ট</b>", cid, mid, reply_markup=m)

    elif data.startswith("list_ch_"):
        ctype = data[8:]
        chs   = list(auto_channels_col.find({"type": ctype}))
        m     = _mk()
        for ch in chs:
            if not ch.get("ch_id"):
                cid2 = str(uuid.uuid4().hex)[:8]
                auto_channels_col.update_one({"_id":ch["_id"]}, {"$set":{"ch_id":cid2,"status":"on"}})
                ch["ch_id"]=cid2; ch["status"]="on"
            lang_code = ch.get("lang", "en")
            badge = LANG_TEXTS.get(lang_code, {}).get("badge", "🇬🇧 EN")
            m.row(
                _btn(f"{_ico(ch.get('status','on')=='on')} {ch.get('name','Unknown')} [{badge}]", f"chset_{ch['ch_id']}"),
                _btn("⚙️", f"chset_{ch['ch_id']}"),
                _btn("🗑️", f"delch_{ch['ch_id']}")
            )
        m.add(_btn("➕ নতুন চ্যানেল যোগ করুন", f"add_ch_{ctype}"))
        m.add(_back("menu_auto_post"))
        names = {"ad":"📺 Ad","premium":"💎 Premium","log":"💾 Log"}
        bot.edit_message_text(f"<b>{names.get(ctype)} Channels</b>\n\n⚙️ <i>চ্যানেল সেটিংস ও ভাষা পরিবর্তন করতে নামের ওপর ক্লিক করুন।</i>", cid, mid, reply_markup=m)

    elif data.startswith("chset_"):
        chid = data[6:]
        ch = auto_channels_col.find_one({"ch_id": chid})
        if not ch:
            bot.answer_callback_query(call.id, "⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True); return
        lang_code = ch.get("lang", "en")
        lang_name = LANG_TEXTS.get(lang_code, {}).get("name", "English 🇬🇧")
        tut1 = _html.escape(str(ch.get("tutorial_url_1") or "সেট করা নেই ❌"))
        tut2 = _html.escape(str(ch.get("tutorial_url_2") or "সেট করা নেই ❌"))
        
        txt = (
            f"⚙️ <b>চ্যানেল সেটিংস: {_html.escape(str(ch.get('name')))}</b>\n"
            f"{'─'*26}\n"
            f"🆔 <b>Channel ID:</b> <code>{_html.escape(str(ch.get('channel_id')))}</code>\n"
            f"🏷️ <b>টাইপ:</b> <b>{_html.escape(str(ch.get('type')))}</b>\n"
            f"🌐 <b>ভাষা (Language):</b> <b>{lang_name}</b>\n"
            f"🎬 <b>দেখার নিয়ম ১ লিংক:</b>\n<code>{tut1}</code>\n"
            f"🎬 <b>দেখার নিয়ম ২ লিংক:</b>\n<code>{tut2}</code>\n"
            f"🔘 <b>স্ট্যাটাস:</b> <b>{_ico(ch.get('status','on')=='on')}</b>"
        )
        m = _mk()
        m.add(_btn(f"🌐 ভাষা পরিবর্তন ({lang_name})", f"chlang_{chid}"))
        m.row(_btn("🎬 দেখার নিয়ম ১ লিংক", f"chtut1_{chid}"), _btn("🎬 দেখার নিয়ম ২ লিংক", f"chtut2_{chid}"))
        m.row(_btn(f"🔘 স্ট্যাটাস: {_ico(ch.get('status','on')=='on')}", f"togch_{chid}"), _btn("🗑️ চ্যানেল মুছুন", f"delch_{chid}"))
        m.add(_back(f"list_ch_{ch.get('type','ad')}"))
        bot.edit_message_text(txt, cid, mid, reply_markup=m)

    elif data.startswith("chlang_"):
        chid = data[7:]
        ch = auto_channels_col.find_one({"ch_id": chid})
        if not ch:
            bot.answer_callback_query(call.id, "⚠️ চ্যানেল পাওয়া যায়নি!", show_alert=True); return
        m = _mk()
        m.add(_btn("🇬🇧 English (Default)", f"setlang_{chid}_en"))
        m.add(_btn("🇧🇩 বাংলা (Bengali)", f"setlang_{chid}_bn"))
        m.add(_btn("🇮🇳 हिंदी (Hindi)", f"setlang_{chid}_hi"))
        m.add(_back(f"chset_{chid}"))
        bot.edit_message_text(f"🌐 <b>চ্যানেলের ভাষা সিলেক্ট করুন</b>\n\n📌 চ্যানেল: <b>{_html.escape(str(ch.get('name')))}</b>\n\nযে ভাষা সিলেক্ট করবেন, ওই চ্যানেলে পোস্ট এবং বাটন সেই ভাষায় তৈরি হবে।", cid, mid, reply_markup=m)

    elif data.startswith("setlang_"):
        parts = data[8:].rsplit("_", 1)
        if len(parts) == 2:
            chid, selected_lang = parts
            if selected_lang in LANG_TEXTS:
                auto_channels_col.update_one({"ch_id": chid}, {"$set": {"lang": selected_lang}})
                ch = auto_channels_col.find_one({"ch_id": chid})
                if ch:
                    for cat in categories_col.find():
                        chs = cat.get("channels") or []
                        changed = False
                        for c in chs:
                            if c.get("channel_id") == ch.get("channel_id"):
                                c["lang"] = selected_lang
                                changed = True
                        if changed:
                            categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
                bot.answer_callback_query(call.id, f"✅ ভাষা সেট হয়েছে: {LANG_TEXTS[selected_lang]['name']}", show_alert=True)
                call.data = f"chset_{chid}"; cb(call)

    elif data.startswith("chtut1_"):
        chid = data[7:]
        ch = auto_channels_col.find_one({"ch_id": chid})
        if not ch: return
        update_step(cid, f"wait_chtut1_{chid}")
        bot.send_message(cid, f"🎬 <b>'{_html.escape(str(ch.get('name')))}' এর জন্য দেখার নিয়ম ১ (Tutorial 1) লিংক দিন:</b>\n\nভিডিওর URL লিখে পাঠান (যেমন: <code>https://t.me/tutorial/123</code>)\nমুছে ফেলতে চাইলে <code>/none</code> লিখুন।")

    elif data.startswith("chtut2_"):
        chid = data[7:]
        ch = auto_channels_col.find_one({"ch_id": chid})
        if not ch: return
        update_step(cid, f"wait_chtut2_{chid}")
        bot.send_message(cid, f"🎬 <b>'{_html.escape(str(ch.get('name')))}' এর জন্য দেখার নিয়ম ২ (Tutorial 2) লিংক দিন:</b>\n\nভিডিওর URL লিখে পাঠান (যেমন: <code>https://t.me/tutorial/456</code>)\nমুছে ফেলতে চাইলে <code>/none</code> লিখুন।")

    elif data.startswith("togch_"):
        ch = auto_channels_col.find_one({"ch_id": data[6:]})
        if ch:
            new_st = "off" if ch.get("status","on")=="on" else "on"
            auto_channels_col.update_one({"ch_id":ch['ch_id']},{"$set":{"status":new_st}})
            ch_key = _norm_ch_key(ch.get("channel_id"))
            for cat in categories_col.find():
                chs = cat.get("channels", [])
                changed = False
                for c in chs:
                    if _norm_ch_key(c.get("channel_id")) == ch_key:
                        c["status"] = new_st
                        changed = True
                if changed:
                    categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
            call.data=f"chset_{ch['ch_id']}"; cb(call)

    elif data.startswith("delch_"):
        ch = auto_channels_col.find_one({"ch_id": data[6:]})
        if ch:
            auto_channels_col.delete_one({"ch_id":ch['ch_id']})
            ch_key = _norm_ch_key(ch.get("channel_id"))
            for cat in categories_col.find():
                chs = [c for c in cat.get("channels", []) if _norm_ch_key(c.get("channel_id")) != ch_key]
                categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
            bot.answer_callback_query(call.id,"✅ মুছে ফেলা হয়েছে!", show_alert=True)
            call.data=f"list_ch_{ch['type']}"; cb(call)

    elif data.startswith("add_ch_"):
        update_step(cid, f"wait_add_{data[7:]}")
        bot.send_message(cid, "📝 ফরম্যাট:\n<code>নাম | চ্যানেল_আইডি</code>\n\n(ডিফল্ট ভাষা English সেট থাকবে, পরে সেটিংস থেকে পরিবর্তন করতে পারবেন)")

    elif data == "menu_channels":
        m = _mk()
        m.row(_btn("➕ নতুন চ্যানেল","add_channel"), _btn("🗑️ সব মুছুন","clear_channels"))
        m.add(_back("settings"))
        bot.edit_message_text("📢 <b>আপডেট চ্যানেল ম্যানেজমেন্ট</b>", cid, mid, reply_markup=m)

    elif data == "menu_tutorials":
        m = _mk()
        m.row(_btn("➕ নতুন ভিডিও","add_tutorial"), _btn("🗑️ সব মুছুন","clear_tutorials"))
        m.add(_back("settings"))
        bot.edit_message_text("🎥 <b>টিউটোরিয়াল ভিডিও ম্যানেজমেন্ট</b>", cid, mid, reply_markup=m)

    elif data == "clear_channels":   channels_col.delete_many({}); bot.answer_callback_query(call.id,"✅ মুছে ফেলা হয়েছে!", show_alert=True)
    elif data == "clear_tutorials":  tutorials_col.delete_many({}); bot.answer_callback_query(call.id,"✅ মুছে ফেলা হয়েছে!", show_alert=True)

    elif data == "menu_custom_buttons":
        btns = user.get("custom_buttons",[])
        m    = _mk()
        for i, b in enumerate(btns):
            m.row(_btn(f"{_ico(b.get('status')=='on')} {b['name']}", f"togbtn_cb_{i}"), _btn("🗑️", f"delbtn_{i}"))
        m.add(_btn("➕ নতুন কাস্টম বাটন যোগ করুন","add_custom_btn"))
        m.add(_back("menu_post_buttons"))
        bot.edit_message_text(f"🔘 <b>কাস্টম বাটন ({len(btns)}টি)</b>", cid, mid, reply_markup=m)

    elif data.startswith("togbtn_cb_"):
        try: idx = int(data[10:])
        except ValueError: return
        btns = list(user.get("custom_buttons") or [])
        if 0 <= idx < len(btns):
            btns[idx]["status"] = "off" if btns[idx].get("status")=="on" else "on"
            update_user(cid,{"custom_buttons":btns})
            call.data="menu_custom_buttons"; cb(call)

    elif data.startswith("delbtn_"):
        try: idx = int(data[7:])
        except ValueError: return
        btns = list(user.get("custom_buttons") or [])
        if 0 <= idx < len(btns):
            btns.pop(idx); update_user(cid,{"custom_buttons":btns})
            bot.answer_callback_query(call.id,"✅ বাটন মুছে ফেলা হয়েছে!")
            call.data="menu_custom_buttons"; cb(call)

    elif data == "add_custom_btn":
        update_step(cid,"wait_custom_btn")
        bot.send_message(cid,"ফরম্যাট: <code>নাম | লিংক</code>")

    elif data == "menu_advanced":
        pc = get_setting("protect_content",0)
        m  = _mk()
        m.add(_btn(f"🔒 Protect Content: {_ico(pc)}","toggle_protect_content"))
        m.add(_btn("─────────────────────────","noop"))
        m.row(_btn("👥 এডমিন ম্যানেজ","manage_admins"), _btn("🚫 ব্যান ম্যানেজ","manage_bans"))
        m.row(_btn("💾 ব্যাকআপ","cmd_backup"), _btn("🔄 রিস্টোর","cmd_restore"))
        m.add(_btn("🗓 পোস্ট অটো-ডিলিট (ডাটাবেজ সেভ)","menu_expire"))
        m.add(_btn(f"👁 পোস্ট প্রিভিউ: {_ico(get_setting('post_preview',0))}","toggle_post_preview"))
        m.add(_btn("🩺 চ্যানেল হেলথ ও মেম্বার সংখ্যা","chk_run"))
        m.add(_back("settings"))
        bot.edit_message_text(f"⚙️ <b>অ্যাডভান্সড সেটিংস</b>\n{'─'*26}\n🔒 Protect Content: {_ico(pc)}", cid, mid, reply_markup=m)

    elif data == "manage_admins":
        all_a = list(admins_col.find()); m = _mk()
        for a in all_a:
            if a['chat_id'] != str(MAIN_ADMIN_ID):
                m.add(_btn(f"👤 {a['chat_id']} [{a.get('role','admin')}]", f"rem_adm_{a['chat_id']}"))
        m.add(_btn("➕ নতুন এডমিন যোগ করুন","add_admin"))
        m.add(_back("menu_advanced"))
        bot.edit_message_text(f"👥 <b>এডমিন ম্যানেজমেন্ট</b>\nমোট: {len(all_a)} জন", cid, mid, reply_markup=m)

    elif data == "add_admin":
        update_step(cid,"wait_add_admin"); bot.send_message(cid,"➕ নতুন এডমিনের Telegram ID দিন:")

    elif data.startswith("rem_adm_"):
        tid = data[8:]
        if tid == str(MAIN_ADMIN_ID):
            bot.answer_callback_query(call.id,"⛔ সুপার এডমিন সরানো যাবে না!", show_alert=True); return
        admins_col.delete_one({"chat_id":tid}); bot.answer_callback_query(call.id,f"✅ {tid} সরানো হয়েছে!", show_alert=True)
        call.data="manage_admins"; cb(call)

    elif data == "manage_bans":
        bans = list(banned_col.find()); m = _mk()
        for bu in bans[:10]:
            m.add(_btn(f"🚫 {bu['chat_id']}", f"unban_{bu['chat_id']}"))
        m.add(_btn("➕ নতুন ব্যান করুন","add_ban"))
        m.add(_back("menu_advanced"))
        bot.edit_message_text(f"🚫 <b>ব্যান ম্যানেজমেন্ট</b>\nমোট: {len(bans)} জন", cid, mid, reply_markup=m)

    elif data == "add_ban":
        update_step(cid,"wait_ban_user"); bot.send_message(cid,"🚫 ব্যান করতে ID দিন (কারণ লিখতে পারেন):\n<code>1234567890 কারণ</code>")

    elif data.startswith("unban_"):
        tid = data[6:]; banned_col.delete_one({"chat_id":tid})
        bot.answer_callback_query(call.id,f"✅ {tid} আনব্যান হয়েছে!", show_alert=True)
        call.data="manage_bans"; cb(call)

    elif data == "cmd_backup":
        bot.answer_callback_query(call.id,"⏳ ব্যাকআপ তৈরি হচ্ছে...")
        bot.send_message(cid,"⏳ ডাটাবেস ব্যাকআপ তৈরি হচ্ছে...")
        bk = {
            "version":BOT_VERSION,"backup_date":datetime.now().isoformat(),
            "users":list(users_col.find({},{"_id":0})), "files":list(files_col.find({},{"_id":0})),
            "tutorials":list(tutorials_col.find({},{"_id":0})), "channels":list(channels_col.find({},{"_id":0})),
            "auto_channels":list(auto_channels_col.find({},{"_id":0})),
            "force_sub":list(force_sub_col.find({},{"_id":0})),
            "settings":list(settings_col.find({},{"_id":0})),
        }
        try:
            raw_bytes = json.dumps(bk, ensure_ascii=False, indent=2, default=str).encode("utf-8")
            bio = io.BytesIO(raw_bytes)
            bio.name = "backup.json"
            bot.send_document(cid, bio, caption=f"✅ <b>ব্যাকআপ সম্পন্ন!</b>\n📅 {datetime.now().strftime('%d %b %Y, %H:%M')}\n👥 ইউজার: {len(bk['users'])} | 📁 ফাইল: {len(bk['files'])}\n🔖 v{BOT_VERSION}")
        except Exception as e:
            bot.send_message(cid, f"❌ ব্যাকআপ ব্যর্থ:\n<code>{_html.escape(str(e))}</code>")

    elif data == "cmd_restore":
        update_step(cid,"wait_restore"); bot.send_message(cid,"🔄 <code>backup.json</code> ফাইলটি দিন।")

    _step_map = {
        "set_post_header": ("wait_post_header","📝 পোস্টের <b>Header</b> লিখুন:"),
        "set_post_footer": ("wait_post_footer","📝 পোস্টের <b>Footer</b> লিখুন:"),
        "set_saved_title": ("wait_saved_title","📝 সেটিংসের জন্য <b>Save Title</b> লিখুন:"),
        "set_file_header": ("wait_file_header","📁 ফাইলের <b>Header</b> লিখুন:"),
        "set_file_footer": ("wait_file_footer","📁 ফাইলের <b>Footer</b> লিখুন:"),
        "add_channel":     ("wait_add_channel","📢 ফরম্যাট: <code>নাম | লিংক</code>"),
        "add_tutorial":    ("wait_add_tutorial","📽️ ফরম্যাট: <code>নাম | লিংক</code>"),
        "set_autodelete":  ("wait_autodelete","⏳ Auto-Delete সময় লিখুন (মিনিট)। বন্ধ করতে 0।"),
        "set_link_repeat": ("wait_link_repeat","🔄 লিংক কতবার রিপিট হবে? (১–৫)"),
    }
    if data in _step_map:
        sv, prompt = _step_map[data]
        update_step(cid, sv); bot.send_message(cid, prompt, parse_mode="HTML")

    elif data == "help_menu":
        m = _mk(); m.add(_back("main_menu"))
        bot.edit_message_text(
            f"ℹ️ <b>হেল্প — Bot v{BOT_VERSION}</b>\n{'─'*26}\n📝 <b>পোস্ট সেটিংস:</b> Header/Footer সেট,এডিট,ডিলিট\n🔗 <b>লিংক ফিল্টার:</b> লিংক সরিয়ে টেক্সট রাখে\n📝 <b>টেক্সট ফিল্টার:</b> পুরো ক্যাপশন সরায়\n🔘 <b>পোস্ট বাটন:</b> ডাউনলোড/শেয়ার/টিউটোরিয়াল ON/OFF\n📂 <b>ক্যাটাগরি:</b> হিন্দি/বাংলা ইত্যাদি ক্যাটাগরিতে আলাদা Ad/Premium/Log চ্যানেল\n⏰ <b>সিডিউল পোস্ট:</b> ভবিষ্যতে নির্দিষ্ট সময়ে পোস্ট করুন\n🔒 <b>Protect Content:</b> ফরোয়ার্ড/সেভ বন্ধ\n🔒 <b>Force Subscribe:</b> চ্যানেল Join বাধ্যতামূলক\n📦 <b>Batch Upload:</b> একাধিক ফাইল একসাথে\n⏳ <b>Auto-Delete:</b> নির্দিষ্ট সময়ে ফাইল মুছে\n💾 <b>Backup/Restore:</b> ডাটাবেস সুরক্ষিত রাখুন\n{'─'*26}\n<b>Commands:</b>\n/stats | /ban ID কারণ | /unban ID\n/reply ID মেসেজ | /cancel",
            cid, mid, reply_markup=m
        )

# ══════════════════════════════════════════════════
#  মেসেজ হ্যান্ডলার
# ══════════════════════════════════════════════════
# ── আপলোড হেল্পার: লগ ব্যাকআপ ও ব্যাকগ্রাউন্ড প্রসেস ──
from concurrent.futures import ThreadPoolExecutor
_bg_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="upl-bg")


def _do_log_backups(cid, uid, fid, ftype):
    """সব চালু লগ চ্যানেলে ব্যাকআপ পাঠায়। (log_copies, first_chat_id, first_msg_id) ফেরত দেয়; ব্যর্থ হলে আপলোডারকে জানায়।"""
    lch = ""; lmid = ""
    log_copies = []; log_fail = []
    cap_log = f"💾 <b>Backup</b> | 🔑 <code>{uid}</code> | 📅 {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    for log_ch in auto_channels_col.find({"type": "log", "status": "on"}):
        raw_lid = str(log_ch.get('channel_id', '')).strip()
        try: target_lid = int(raw_lid)
        except ValueError: target_lid = raw_lid
        try:
            res = None
            if ftype == "document": res = bot.send_document(target_lid, fid, caption=cap_log)
            elif ftype == "video":  res = bot.send_video(target_lid, fid, caption=cap_log)
            elif ftype == "photo":  res = bot.send_photo(target_lid, fid, caption=cap_log)
            elif ftype == "audio":  res = bot.send_audio(target_lid, fid, caption=cap_log)
            if res:
                log_copies.append({"chat_id": log_ch['channel_id'], "msg_id": res.message_id})
                if not lch: lch, lmid = log_ch['channel_id'], res.message_id   # ডেলিভারি ফলব্যাকের জন্য প্রথমটি
        except Exception as e:
            logger.warning(f"Log backup [{log_ch.get('name')} / {raw_lid}]: {type(e).__name__}: {e}")
            log_fail.append(f"{log_ch.get('name','?')} ({raw_lid}): {str(e)[:120]}")
    if log_fail:
        try:
            bot.send_message(cid, "⚠️ <b>লগ চ্যানেলে ব্যাকআপ ব্যর্থ:</b>\n" + "\n".join(f"• {_html.escape(x)}" for x in log_fail) +
                             "\n\n💡 বটকে ওই চ্যানেলে অ্যাডমিন (পোস্ট করার অনুমতিসহ) করুন এবং চ্যানেল আইডি (-100...) ঠিক আছে কিনা দেখুন।")
        except Exception: pass
    return log_copies, lch, lmid


def _bg_batch_post_process(cid, uid, fid, ftype, thumb_id):
    try:
        copies, lch, lmid = _do_log_backups(cid, uid, fid, ftype)
        upd = {"log_copies": copies, "log_chat_id": lch, "log_msg_id": lmid}
        if thumb_id:
            url = upload_photo_to_imgbb(thumb_id)
            if url: upd["auto_thumb_url"] = url
        files_col.update_one({"file_key": uid}, {"$set": upd})
    except Exception as e:
        logger.error(f"bg batch post-process [{uid}]: {type(e).__name__}: {e}")


@bot.message_handler(content_types=['text','photo','document','video','audio','animation'])
def handle_message(message):
    try:
        _handle_message_inner(message)
    except Exception as e:
        logger.error(f"Message handler error: {e}")

def _handle_message_inner(message):
    cid   = str(message.chat.id)
    text  = message.text or message.caption or ""
    user  = get_user(cid)
    step  = user.get("step", "none")
    adm   = is_admin(cid)

    if is_banned(cid) and not adm:
        try: bot.send_message(cid,"🚫 আপনাকে এই বট ব্যবহার থেকে ব্যান করা হয়েছে।")
        except: pass
        return

    if text.startswith("/start"):
        pts = text.split()   # একাধিক স্পেস থাকলেও খালি আইটেম তৈরি হবে না
        if len(pts)>1:
            fk = pts[1]; joined, nj = check_force_sub(cid)
            if not joined: send_force_sub_msg(cid, nj, fk); return
            _deliver_files(cid, fk, user)
        else:
            if adm:
                s = get_stats()
                bot.send_message(cid,
                    f"╔══════════════════════════╗\n║   🤖 <b>এডমিন প্যানেল</b>   ║\n╚══════════════════════════╝\n\n👥 মোট ইউজার : <b>{s['total_users']}</b>\n📁 মোট ফাইল  : <b>{s['total_files']}</b>\n🟢 আজ সক্রিয় : <b>{s['active_today']}</b>",
                    reply_markup=_main_menu()
                )
                bot.send_message(cid, "📌 কুইক অ্যাকশন কিবোর্ড সক্রিয় করা হয়েছে:", reply_markup=_admin_reply_keyboard())
            else:
                m = InlineKeyboardMarkup()
                for tut in tutorials_col.find():
                    t_url = _valid_btn_url(tut.get('url'))
                    if t_url: m.add(InlineKeyboardButton(f"📽️ {tut.get('name', 'Tutorial')}", url=t_url))
                for ch  in channels_col.find():
                    c_url = _valid_btn_url(ch.get('url'))
                    if c_url: m.add(InlineKeyboardButton(f"📢 {ch.get('name', 'Channel')}", url=c_url))
                bot.send_message(cid,"👋 <b>স্বাগতম!</b>", reply_markup=m if m.keyboard else None)
        return

    if text=="/stats" and adm:
        s = get_stats()
        bot.send_message(cid, f"📊 <b>স্ট্যাটিস্টিক্স</b>\n{'─'*24}\n👥 ইউজার: <b>{s['total_users']}</b> | 🟢 সক্রিয়: <b>{s['active_today']}</b>\n📁 ফাইল: <b>{s['total_files']}</b>\n📥 ডাউনলোড: <b>{s['dl_today']}</b> | 📤 আপলোড: <b>{s['ul_today']}</b>")
        return

    if text.startswith("/ban ") and adm:
        pts=text.split(" ",2); tid=pts[1]; rsn=pts[2] if len(pts)>2 else "কারণ উল্লেখ নেই"
        if tid==str(MAIN_ADMIN_ID): bot.send_message(cid,"⛔ সুপার এডমিন ব্যান করা যাবে না!"); return
        if not banned_col.find_one({"chat_id":tid}):
            banned_col.insert_one({"chat_id":tid,"reason":rsn,"banned_at":datetime.now().isoformat()})
            bot.send_message(cid,f"🚫 <code>{_html.escape(tid)}</code> ব্যান হয়েছে।\nকারণ: {_html.escape(rsn)}")
        else: bot.send_message(cid,f"⚠️ <code>{_html.escape(tid)}</code> আগেই ব্যান।")
        return

    if text.startswith("/unban ") and adm:
        tid=text.split()[1]; r=banned_col.delete_one({"chat_id":tid})
        bot.send_message(cid, f"✅ <code>{_html.escape(tid)}</code> আনব্যান হয়েছে!" if r.deleted_count else "⚠️ ব্যান লিস্টে নেই।"); return

    if text.startswith("/reply ") and adm:
        pts=text.split(" ",2)
        if len(pts)==3:
            try: bot.send_message(pts[1],f"👨‍💻 <b>এডমিনের উত্তর:</b>\n\n{_html.escape(pts[2])}"); bot.send_message(cid,"✅ পাঠানো হয়েছে!")
            except: bot.send_message(cid,"❌ পাঠানো যায়নি।")
        return

    if text in ["/cancel", "❌ বাতিল", "❌ Cancel"]:
        update_step(cid,"none"); bot.send_message(cid,"❌ বাতিল করা হয়েছে।"); return

    if adm and text in ["📦 ব্যাচ আপলোড", "📦 Batch Upload"]:
        bid = str(uuid.uuid4().hex)[:10]
        update_user(cid, {"batch_id": bid, "step": "wait_batch"})
        m = _mk()
        m.add(_btn("✅ আপলোড শেষ — Finish", "finish_batch"))
        bot.send_message(
            cid,
            f"📦 <b>ব্যাচ আপলোড শুরু হয়েছে!</b>\n🆔 Batch ID: <code>{bid}</code>\n\nপরপর সব ফাইল পাঠাতে থাকুন। শেষ হলে নিচের <b>Finish</b> বাটনে চাপুন।",
            reply_markup=m
        )
        return

    if adm and text in ["🤖 এডমিন প্যানেল", "🤖 Admin Panel"]:
        update_step(cid, "none")
        s = get_stats()
        bot.send_message(
            cid,
            f"╔══════════════════════════╗\n║   🤖 <b>এডমিন প্যানেল</b>   ║\n╚══════════════════════════╝\n\n👥 মোট ইউজার : <b>{s['total_users']}</b>\n📁 মোট ফাইল  : <b>{s['total_files']}</b>\n🟢 আজ সক্রিয় : <b>{s['active_today']}</b>",
            reply_markup=_main_menu()
        )
        return

    if not adm:
        try:
            bot.forward_message(MAIN_ADMIN_ID, cid, message.message_id)
            bot.send_message(MAIN_ADMIN_ID,f"📩 নতুন মেসেজ\n👤 <code>{cid}</code>\n💬 <code>/reply {cid} মেসেজ</code>")
            bot.send_message(cid,"✅ এডমিনের কাছে পাঠানো হয়েছে।")
        except: pass
        return

    if step in ("wait_temp_duration", "wait_temp_content"):
        if _handle_temp_message(message, cid, user, step): return

    if step in ("wait_poll_content", "wait_poll_options"):
        if _handle_poll_message(message, cid, user, step): return

    if step in ("wait_repost_search", "wait_repost_sched_time", "wait_repost_custom_title"):
        if _handle_repost_message(message, cid, user, step): return

    # ── Custom DL Text/Link Steps (Button Settings) ──
    if step == "wait_set_ct1" and text:
        update_user(cid, {"custom_text_1": text.strip(), "step": "none"})
        bot.send_message(cid, "✅ <b>বাটন ১ টেক্সট সেট হয়েছে!</b>")
        return
    if step == "wait_set_cl1" and text:
        url_val = "" if text.strip() in ["/none", "/clear", "none"] else text.strip()
        update_user(cid, {"custom_link_1": url_val, "step": "none"})
        bot.send_message(cid, f"✅ <b>বাটন ১ লিংক {'সেট হয়েছে' if url_val else 'মুছে ফেলা হয়েছে'}!</b>")
        return
    if step == "wait_set_ct2" and text:
        update_user(cid, {"custom_text_2": text.strip(), "step": "none"})
        bot.send_message(cid, "✅ <b>বাটন ২ টেক্সট সেট হয়েছে!</b>")
        return
    if step == "wait_set_cl2" and text:
        url_val = "" if text.strip() in ["/none", "/clear", "none"] else text.strip()
        update_user(cid, {"custom_link_2": url_val, "step": "none"})
        bot.send_message(cid, f"✅ <b>বাটন ২ লিংক {'সেট হয়েছে' if url_val else 'মুছে ফেলা হয়েছে'}!</b>")
        return

    # ── Channel Tutorial Steps ──
    if step.startswith("wait_chtut1_"):
        chid = step.replace("wait_chtut1_", "").strip()
        url_val = "" if text.strip() in ["/none", "/clear", "none"] else text.strip()
        auto_channels_col.update_one({"ch_id": chid}, {"$set": {"tutorial_url_1": url_val}})
        ch = auto_channels_col.find_one({"ch_id": chid})
        if ch:
            for cat in categories_col.find():
                chs = cat.get("channels") or []
                changed = False
                for c in chs:
                    if c.get("channel_id") == ch.get("channel_id"):
                        c["tutorial_url_1"] = url_val
                        changed = True
                if changed:
                    categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
        update_step(cid, "none")
        ch_name = _html.escape(str(ch.get("name") if ch else chid))
        bot.send_message(cid, f"✅ <b>'{ch_name}' চ্যানেলের দেখার নিয়ম ১ লিংক {'আপডেট হয়েছে' if url_val else 'মুছে ফেলা হয়েছে'}!</b>")
        return

    if step.startswith("wait_chtut2_"):
        chid = step.replace("wait_chtut2_", "").strip()
        url_val = "" if text.strip() in ["/none", "/clear", "none"] else text.strip()
        auto_channels_col.update_one({"ch_id": chid}, {"$set": {"tutorial_url_2": url_val}})
        ch = auto_channels_col.find_one({"ch_id": chid})
        if ch:
            for cat in categories_col.find():
                chs = cat.get("channels") or []
                changed = False
                for c in chs:
                    if c.get("channel_id") == ch.get("channel_id"):
                        c["tutorial_url_2"] = url_val
                        changed = True
                if changed:
                    categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
        update_step(cid, "none")
        ch_name = _html.escape(str(ch.get("name") if ch else chid))
        bot.send_message(cid, f"✅ <b>'{ch_name}' চ্যানেলের দেখার নিয়ম ২ লিংক {'আপডেট হয়েছে' if url_val else 'মুছে ফেলা হয়েছে'}!</b>")
        return

    # ── Global Language Tutorial Steps ──
    if step.startswith("wait_globtut_"):
        parts = step[13:].split("_", 1)
        if len(parts) == 2:
            lang, num = parts
            url_val = "" if text.strip().lower() in ["/none", "/clear", "none", "clear", "0"] else text.strip()
            set_lang_tutorial(lang, num, url_val)
            update_step(cid, "none")
            lang_name = LANG_TEXTS.get(lang, {}).get("name", lang)
            m = _mk(); m.add(_btn("🔙 গ্লোবাল ভাষা টিউটোরিয়ালে ফিরুন", "menu_global_langtuts"))
            bot.send_message(cid, f"✅ <b>{lang_name} এর জন্য গ্লোবাল দেখার নিয়ম {num} লিংক {'সেট হয়েছে' if url_val else 'মুছে ফেলা হয়েছে'}!</b>\n\n🔗 <code>{_html.escape(url_val) if url_val else 'মুছে ফেলা হয়েছে'}</code>", reply_markup=m, disable_web_page_preview=True)
            return

    # ── Category Language Tutorial Steps ──
    if step.startswith("wait_cattutlang_"):
        parts = step[16:].rsplit("_", 2)
        if len(parts) == 3:
            cat_id_t, lang, num = parts
            url_val = "" if text.strip().lower() in ["/none", "/clear", "none", "clear", "0"] else text.strip()
            cat = get_category(cat_id_t)
            if cat:
                categories_col.update_one({"_id": cat["_id"]}, {"$set": {f"tutorial_url_{num}_{lang}": url_val}})
            update_step(cid, "none")
            lang_name = LANG_TEXTS.get(lang, {}).get("name", lang)
            c_nm = cat.get('name') if cat else ''
            m = _mk(); m.add(_btn(f"📂 '{c_nm}' ভাষা টিউটোরিয়ালে ফিরুন", f"cat_langtuts_{cat_id_t}"))
            bot.send_message(cid, f"✅ <b>'{_html.escape(str(c_nm))}' ক্যাটাগরির {lang_name} দেখার নিয়ম {num} লিংক {'সেট হয়েছে' if url_val else 'মুছে ফেলা হয়েছে'}!</b>\n\n🔗 <code>{_html.escape(url_val) if url_val else 'মুছে ফেলা হয়েছে'}</code>", reply_markup=m, disable_web_page_preview=True)
            return

    # ── Channel Specific Tutorial Steps ──
    if step.startswith("wait_chtut_"):
        rest_s = step[11:]
        parts_a = rest_s.split("_", 1)
        if len(parts_a) == 2 and "_" in parts_a[1]:
            num_s = parts_a[0]
            cat_id_s, idx_s = parts_a[1].rsplit("_", 1)
            try: idx = int(idx_s)
            except ValueError: return
            url_val = "" if text.strip().lower() in ["/none", "/clear", "none", "clear", "0"] else text.strip()
            cat = get_category(cat_id_s)
            if cat:
                channels = list(cat.get("channels") or [])
                if 0 <= idx < len(channels):
                    channels[idx][f"tutorial_url_{num_s}"] = url_val
                    categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
                    ch_name = channels[idx].get("name", "?")
                    update_step(cid, "none")
                    m = _mk(); m.add(_btn(f"⚙️ '{ch_name}' চ্যানেল সেটিংসে যান", f"chdetail_{cat_id_s}_{idx_s}"))
                    bot.send_message(cid, f"✅ <b>'{_html.escape(str(ch_name))}' চ্যানেলের দেখার নিয়ম {num_s} লিংক {'সেট হয়েছে' if url_val else 'মুছে ফেলা হয়েছে'}!</b>\n\n🔗 <code>{_html.escape(url_val) if url_val else 'মুছে ফেলা হয়েছে'}</code>", reply_markup=m, disable_web_page_preview=True)
                    return

    # ── Category Add Channel by Language Steps ──
    if step.startswith("wait_cataddch_"):
        parts = step[14:].rsplit("_", 2)
        if len(parts) == 3 and "|" in text:
            cat_id_n, lang_n, type_n = parts
            cn, ci = [p.strip() for p in text.split("|", 1)]
            cat = get_category(cat_id_n)
            if cat:
                channels = list(cat.get("channels") or [])
                channels.append({
                    "name": cn,
                    "channel_id": ci,
                    "type": type_n,
                    "lang": lang_n,
                    "status": "on",
                    "tutorial_url_1": "",
                    "tutorial_url_2": ""
                })
                categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
                _ensure_auto_channel_record(cn, ci, ch_type=type_n, lang=lang_n)
                if type_n != "log":
                    _wc_publish(ci, title=cn, category=cat.get("name", ""), channel_type=type_n, lang=lang_n, clear_dismiss=True)
                update_step(cid, "none")
                lang_name = LANG_TEXTS.get(lang_n, {}).get("name", lang_n)
                type_names = {"ad":"📺 Ad","premium":"💎 Premium","log":"💾 Log"}
                m = _mk()
                m.add(_btn(f"📂 {lang_name} চ্যানেল তালিকায় যান", f"catchlist_{cat_id_n}_{lang_n}"))
                bot.send_message(cid, f"✅ <b>{lang_name} {type_names.get(type_n,'?')} চ্যানেল যোগ হয়েছে:</b> <b>{_html.escape(cn)}</b>\n🆔 ID: <code>{_html.escape(ci)}</code>", reply_markup=m)
                return
        elif step.startswith("wait_cataddch_"):
            bot.send_message(cid, "⚠️ সঠিক ফরম্যাট দিন: <code>নাম | চ্যানেল_আইডি</code>\n(যেমন: <code>বাংলা মুভি | -1001234567890</code>)")
            return

    # ── Legacy Category Tutorial Steps ──
    if step.startswith("wait_cattut1_"):
        cat_id = step.replace("wait_cattut1_", "").strip()
        url_val = "" if text.strip().lower() in ["/none", "/clear", "none", "clear", "0"] else text.strip()
        categories_col.update_one({"$or": [{"cat_id": cat_id}, {"_id": cat_id}]}, {"$set": {"tutorial_url_1": url_val}})
        try:
            from bson import ObjectId
            categories_col.update_one({"_id": ObjectId(cat_id)}, {"$set": {"tutorial_url_1": url_val}})
        except: pass
        sync_categories_to_firebase()
        cat = get_category(cat_id)
        update_step(cid, "none")
        cat_name = cat.get("name") if cat else cat_id
        target_id = cat.get("cat_id", cat_id) if cat else cat_id
        m = InlineKeyboardMarkup()
        m.add(InlineKeyboardButton(f"📂 '{cat_name}' ক্যাটাগরি সেটিংসে যান", callback_data=f"view_cat_{target_id}"))
        if url_val:
            bot.send_message(cid, f"✅ <b>'{_html.escape(str(cat_name))}' ক্যাটাগরির দেখার নিয়ম ১ লিংক সেভ হয়েছে!</b>\n\n🔗 <b>লিংক:</b> <code>{_html.escape(url_val)}</code>\n\n💡 <i>এই ক্যাটাগরিতে পোস্ট করার সময় ডাউনলোড ১ এর পাশে এই টিউটোরিয়াল বাটনটি কাজ করবে।</i>", reply_markup=m, disable_web_page_preview=True)
        else:
            bot.send_message(cid, f"🗑️ <b>'{_html.escape(str(cat_name))}' ক্যাটাগরির দেখার নিয়ম ১ লিংক মুছে ফেলা হয়েছে!</b>", reply_markup=m)
        return

    if step.startswith("wait_cattut2_"):
        cat_id = step.replace("wait_cattut2_", "").strip()
        url_val = "" if text.strip().lower() in ["/none", "/clear", "none", "clear", "0"] else text.strip()
        categories_col.update_one({"$or": [{"cat_id": cat_id}, {"_id": cat_id}]}, {"$set": {"tutorial_url_2": url_val}})
        try:
            from bson import ObjectId
            categories_col.update_one({"_id": ObjectId(cat_id)}, {"$set": {"tutorial_url_2": url_val}})
        except: pass
        sync_categories_to_firebase()
        cat = get_category(cat_id)
        update_step(cid, "none")
        cat_name = cat.get("name") if cat else cat_id
        target_id = cat.get("cat_id", cat_id) if cat else cat_id
        m = InlineKeyboardMarkup()
        m.add(InlineKeyboardButton(f"📂 '{cat_name}' ক্যাটাগরি সেটিংসে যান", callback_data=f"view_cat_{target_id}"))
        if url_val:
            bot.send_message(cid, f"✅ <b>'{_html.escape(str(cat_name))}' ক্যাটাগরির দেখার নিয়ম ২ লিংক সেভ হয়েছে!</b>\n\n🔗 <b>লিংক:</b> <code>{_html.escape(url_val)}</code>\n\n💡 <i>এই ক্যাটাগরিতে পোস্ট করার সময় ডাউনলোড ২ এর পাশে এই টিউটোরিয়াল বাটনটি কাজ করবে।</i>", reply_markup=m, disable_web_page_preview=True)
        else:
            bot.send_message(cid, f"🗑️ <b>'{_html.escape(str(cat_name))}' ক্যাটাগরির দেখার নিয়ম ২ লিংক মুছে ফেলা হয়েছে!</b>", reply_markup=m)
        return
        
    # ── Custom Ads Count Step ──
    if step == "wait_custom_ads":
        if text.isdigit() and int(text) > 0:
            update_user(cid, {"pending_web_ads": int(text), "step": "none"})
            bot.send_message(cid, f"✅ অ্যাড সংখ্যা সেট হয়েছে: {text}টি")
            user = get_user(cid)
            _ask_post_options(cid, user, user.get("temp_media_type"), user.get("temp_media_id"))
        else:
            bot.send_message(cid, "⚠️ সঠিক সংখ্যা লিখুন!")
        return

    if step.startswith("wait_broadcast"):
        tgt = step.replace("wait_broadcast_","") if "_" in step else "all"
        update_step(cid,"none"); bot.send_message(cid,"⏳ ব্রডকাস্ট background-এ শুরু হচ্ছে...")
        threading.Thread(target=_broadcast_worker,daemon=True,args=(cid,cid,message.message_id,tgt)).start(); return

    if step=="wait_add_category":
        name = text.strip()
        if name:
            cat_id = str(uuid.uuid4().hex)[:8]
            categories_col.insert_one({"cat_id":cat_id,"name":name,"channels":[],"created_at":datetime.now().isoformat()})
            sync_categories_to_firebase() # ওয়েবসাইটে সিঙ্ক
            update_step(cid,"none")
            bot.send_message(cid, f"✅ <b>ক্যাটাগরি তৈরি হয়েছে!</b>\n📂 নাম: <b>{_html.escape(name)}</b>")
        else: bot.send_message(cid,"⚠️ নাম খালি রাখা যাবে না।")
        return

    if step.startswith("wait_catadd_") and "|" in text:
        rest = step[12:]  
        parts = rest.split("_",1)
        if len(parts)==2:
            ch_type_new = parts[0]; cat_id_new = parts[1]
            cn,ci = [p.strip() for p in text.split("|",1)]
            cat = get_category(cat_id_new)
            if cat:
                channels = list(cat.get("channels") or [])
                channels.append({"name":cn,"channel_id":ci,"type":ch_type_new,"status":"on"})
                categories_col.update_one({"_id":cat["_id"]},{"$set":{"channels":channels}})
                _ensure_auto_channel_record(cn, ci, ch_type=ch_type_new, lang=cat.get("lang") or "en")
                if ch_type_new != "log":
                    _wc_publish(ci, title=cn, category=cat.get("name", ""), channel_type=ch_type_new, lang=cat.get("lang") or "en", clear_dismiss=True)
                update_step(cid,"none")
                type_names = {"ad":"📺 Ad","premium":"💎 Premium","log":"💾 Log"}
                bot.send_message(cid,f"✅ {type_names.get(ch_type_new,'?')} চ্যানেল যোগ হয়েছে: <b>{_html.escape(cn)}</b>")
            else: bot.send_message(cid,"⚠️ ক্যাটাগরি পাওয়া যায়নি।")
        return
    elif step.startswith("wait_catadd_"):
        bot.send_message(cid,"⚠️ ফরম্যাট: <code>নাম | চ্যানেল_আইডি</code>")
        return

    if step == "wait_expire_days":
        try:
            d = int(text.strip())
            if not 7 <= d <= 3650: raise ValueError
        except ValueError:
            bot.send_message(cid, "⚠️ ৭ থেকে ৩৬৫০ এর মধ্যে একটি সংখ্যা লিখুন।"); return
        set_setting("expire_days", d); update_step(cid, "none")
        bot.send_message(cid, f"✅ এখন থেকে পোস্ট <b>{_expire_label(d)}</b> পর অটো-ডিলিট হবে।\n⚙️ সেটিংস → অ্যাডভান্সড → 🗓 পোস্ট অটো-ডিলিট থেকে বদলাতে পারবেন।")
        return

    if step=="wait_schedule_time":
        try:
            dt = datetime.strptime(text.strip(), "%Y-%m-%d %H:%M")
            dt_utc = dt - timedelta(hours=6)
            if dt_utc <= datetime.utcnow():
                bot.send_message(cid,"⚠️ সময়টি ভবিষ্যতে হওয়া উচিত!"); return
            update_user(cid, {"pending_schedule": dt_utc.isoformat(), "step":"none"})
            user2 = get_user(cid)
            mtype_s = user2.get("temp_media_type","")
            mmid_s  = user2.get("temp_media_id","")
            execute_channel_post(cid, user2, mtype_s, mmid_s, scheduled_at=dt_utc.isoformat())
        except ValueError:
            bot.send_message(cid,"⚠️ ফরম্যাট ভুল! সঠিক ফরম্যাট:\n<code>YYYY-MM-DD HH:MM</code>")
        return

    if step.startswith("wait_sched_newtime_"):
        sid = step.replace("wait_sched_newtime_", "").strip()
        try:
            dt = datetime.strptime(text.strip(), "%Y-%m-%d %H:%M")
            dt_utc = dt - timedelta(hours=6)
            if dt_utc <= datetime.utcnow():
                bot.send_message(cid,"⚠️ সময়টি ভবিষ্যতে হওয়া উচিত!"); return
            scheduled_col.update_one({"sched_id": sid}, {"$set": {"scheduled_at": dt_utc.isoformat(), "status": "pending", "time_set": True}})
            update_step(cid, "none")
            m = _mk(); m.add(_btn("⏰ সিডিউল মেনুতে ফিরুন", "menu_schedule"))
            bot.send_message(cid, f"✅ <b>সিডিউল সময় সফলভাবে সেট হয়েছে!</b>\n📅 সময়: <b>{_html.escape(text.strip())}</b>", reply_markup=m)
        except ValueError:
            bot.send_message(cid,"⚠️ ভুল ফরম্যাট! সঠিক ফরম্যাট:\n<code>YYYY-MM-DD HH:MM</code>")
        return

    if step=="wait_add_force_sub":
        if "|" in text:
            pts=[p.strip() for p in text.split("|")]
            if len(pts)>=3:
                force_sub_col.insert_one({"fs_id":str(uuid.uuid4().hex)[:8],"name":pts[0],"channel_id":pts[1],"url":pts[2],"status":"on"})
                update_step(cid,"none"); bot.send_message(cid,f"✅ Force Subscribe চ্যানেল যোগ: <b>{_html.escape(pts[0])}</b>")
            else: bot.send_message(cid,"⚠️ ফরম্যাট: <code>নাম | চ্যানেল_আইডি | লিংক</code>")
        else: bot.send_message(cid,"⚠️ ফরম্যাট: <code>নাম | চ্যানেল_আইডি | লিংক</code>")
        return

    if step in ["wait_add_ad","wait_add_premium","wait_add_log"]:
        if "|" in text:
            cn,ci=[p.strip() for p in text.split("|",1)]; ct=step.split("_")[2]
            auto_channels_col.insert_one({"ch_id":str(uuid.uuid4().hex)[:8],"type":ct,"name":cn,"channel_id":ci,"status":"on"})
            if ct != "log":
                _wc_publish(ci, title=cn, channel_type=ct, clear_dismiss=True)
            update_step(cid,"none"); bot.send_message(cid,f"✅ চ্যানেল যোগ: <b>{_html.escape(cn)}</b>")
        else: bot.send_message(cid,"⚠️ ফরম্যাট: <code>নাম | চ্যানেল_আইডি</code>")
        return

    if step=="wait_custom_btn":
        if "|" in text:
            bn,bl=[p.strip() for p in text.split("|",1)]
            btns=list(user.get("custom_buttons") or []); btns.append({"name":bn,"url":bl,"status":"on"})
            update_user(cid,{"custom_buttons":btns,"step":"none"}); bot.send_message(cid,f"✅ বাটন যোগ: <b>{_html.escape(bn)}</b>")
        else: bot.send_message(cid,"⚠️ ফরম্যাট: <code>নাম | লিংক</code>")
        return

    if step=="wait_ban_user":
        pts=text.strip().split(" ",1); tid=pts[0]; rsn=pts[1] if len(pts)>1 else "এডমিন কর্তৃক ব্যান"
        if tid==str(MAIN_ADMIN_ID): bot.send_message(cid,"⛔ সুপার এডমিন ব্যান করা যাবে না!")
        elif not banned_col.find_one({"chat_id":tid}):
            banned_col.insert_one({"chat_id":tid,"reason":rsn,"banned_at":datetime.now().isoformat()})
            bot.send_message(cid,f"🚫 <code>{_html.escape(tid)}</code> ব্যান হয়েছে!")
        else: bot.send_message(cid,"⚠️ আগেই ব্যান।")
        update_step(cid,"none"); return

    if step=="wait_add_admin":
        tid=text.strip()
        if not admins_col.find_one({"chat_id":tid}):
            admins_col.insert_one({"chat_id":tid,"role":"admin","added_at":datetime.now().isoformat()})
            bot.send_message(cid,f"✅ <code>{_html.escape(tid)}</code> এডমিন হয়েছে!")
            try: bot.send_message(tid,"🎉 আপনাকে এডমিন করা হয়েছে!")
            except: pass
        else: bot.send_message(cid,"⚠️ এই আইডি আগেই এডমিন।")
        update_step(cid,"none"); return

    ts = {"wait_post_header":("post_header","📝 Post Header"),"wait_post_footer":("post_footer","📝 Post Footer"),
          "wait_file_header":("header","📁 File Header"),"wait_file_footer":("footer","📁 File Footer"),
          "wait_saved_title":("saved_title","📝 Save Title")}
    if step in ts and message.text:
        k,lbl=ts[step]; update_user(cid,{k:text,"step":"none"}); bot.send_message(cid,f"✅ <b>{lbl}</b> সেট হয়েছে!"); return

    if step=="wait_autodelete" and text.isdigit():
        v=int(text); update_user(cid,{"auto_delete":v,"step":"none"})
        bot.send_message(cid,f"✅ Auto-Delete <b>{v} মিনিট</b>!" if v>0 else "✅ Auto-Delete <b>বন্ধ</b>!"); return

    if step=="wait_link_repeat" and text.isdigit():
        v=max(1,min(int(text),5)); update_user(cid,{"link_repeat_count":v,"step":"none"})
        bot.send_message(cid,f"✅ লিংক রিপিট <b>{v}x</b>!"); return

    if step=="wait_add_channel":
        if "|" in text:
            n,l=[p.strip() for p in text.split("|",1)]
        else:
            n = "📢 চ্যানেল"
            l = text.strip()
        channels_col.insert_one({"name":n,"url":l})
        update_step(cid,"none"); bot.send_message(cid,f"✅ <b>চ্যানেল যোগ হয়েছে:</b> <b>{_html.escape(n)}</b>\n🔗 <code>{_html.escape(l)}</code>", disable_web_page_preview=True); return

    if step=="wait_add_tutorial":
        if "|" in text:
            n,l=[p.strip() for p in text.split("|",1)]
        else:
            n = "🎥 দেখার নিয়ম"
            l = text.strip()
        tutorials_col.insert_one({"name":n,"url":l})
        update_step(cid,"none"); bot.send_message(cid,f"✅ <b>টিউটোরিয়াল যোগ হয়েছে:</b> <b>{_html.escape(n)}</b>\n🔗 <code>{_html.escape(l)}</code>", disable_web_page_preview=True); return

    if step=="wait_restore" and message.document:
        try:
            bot.send_message(cid,"⏳ রিস্টোর হচ্ছে...")
            fi=bot.get_file(message.document.file_id); data=json.loads(bot.download_file(fi.file_path))
            for col_name,col_obj,key in [("users",users_col,"chat_id"),("files",files_col,"file_key")]:
                for item in data.get(col_name,[]):
                    if isinstance(item, dict) and item.get(key):
                        item = {k: v for k, v in item.items() if k != "_id"}
                        if not col_obj.find_one({key:item.get(key)}): col_obj.insert_one(item)
            for item in data.get("auto_channels", []):
                if isinstance(item, dict):
                    item = {k: v for k, v in item.items() if k != "_id"}
                    if not auto_channels_col.find_one({"channel_id": item.get("channel_id"), "type": item.get("type")}):
                        auto_channels_col.insert_one(item)
            for item in data.get("force_sub", []):
                if isinstance(item, dict):
                    item = {k: v for k, v in item.items() if k != "_id"}
                    if not force_sub_col.find_one({"channel_id": item.get("channel_id")}):
                        force_sub_col.insert_one(item)
            for s_ in data.get("settings",[]):
                if isinstance(s_, dict) and s_.get("key"):
                    s_clean = {k: v for k, v in s_.items() if k != "_id"}
                    settings_col.update_one({"key":s_clean.get("key")},{"$set":s_clean},upsert=True)
            update_step(cid,"none"); bot.send_message(cid,"✅ <b>রিস্টোর সম্পন্ন হয়েছে!</b>")
        except Exception as e: bot.send_message(cid,f"❌ রিস্টোর ব্যর্থ!\n<code>{_html.escape(str(e))}</code>")
        return

    if step=="wait_web_title":
        title = "" if text == "/skip" else text.strip()
        if not title:
            title = (user.get("post_header") or "Untitled Video").strip()
            if not title:
                title = "Untitled Video"
        update_user(cid, {"pending_web_title": title, "post_header": title, "step": "none"})
        user2 = get_user(cid)
        _ask_post_options(cid, user2, user2.get("temp_media_type"), user2.get("temp_media_id"))
        return

    if step == "wait_manual_thumb_url":
        if text == "/skip":
            update_step(cid, "none")
            bot.send_message(cid, "⏩ থাম্বনেইল স্কিপ করা হয়েছে।")
            user2 = get_user(cid)
            _ask_web_title(cid, user2, user2.get("temp_media_type"), user2.get("temp_media_id"))
            return
        
        url_input = text.strip()
        if url_input.startswith("http://") or url_input.startswith("https://"):
            cur_u = get_user(cid)
            mtype = cur_u.get("temp_media_type") or "photo"
            mid_val = cur_u.get("temp_media_id") or url_input
            if not cur_u.get("temp_media_id"):
                mtype = "photo"
                mid_val = url_input
            update_user(cid, {"pending_thumb_url": url_input, "temp_media_type": mtype, "temp_media_id": mid_val, "step": "none"})
            bot.send_message(cid, "✅ ম্যানুয়াল থাম্বনেইল URL সেট করা হয়েছে!")
            _ask_web_title(cid, get_user(cid), mtype, mid_val)
        else:
            bot.send_message(cid, "⚠️ সঠিক ছবির URL দিন (http:// বা https:// দিয়ে শুরু হতে হবে) অথবা <code>/skip</code> লিখুন।")
        return

    if step=="wait_thumbnail":
        if text=="/skip":
            pending_link = user.get("pending_link", "")
            match = re.search(r'[?&]start=([A-Za-z0-9]+)', pending_link)
            orig_file_id = None
            orig_file_type = None
            if match:
                key = match.group(1)
                file_doc = files_col.find_one({"$or": [{"file_key": key}, {"batch_id": key}]})
                if file_doc:
                    orig_file_id = file_doc.get("file_id")
                    orig_file_type = file_doc.get("type")
            if orig_file_id:
                update_user(cid, {
                    "pending_thumb_url": "",
                    "temp_media_id": orig_file_id,
                    "temp_media_type": orig_file_type,
                    "step": "none"
                })
                bot.send_message(cid, "✅ থাম্বনেইল স্কিপ করা হয়েছে।")
                _ask_web_title(cid, get_user(cid), orig_file_type, orig_file_id)
            else:
                update_user(cid,{"step":"none","pending_link":"","pending_short_link":"","pending_thumb_url":"","pending_web_title":"","pending_web_video_id":"","pending_web_post_link":""})
                bot.send_message(cid,"✅ স্কিপ করা হয়েছে।")
            return
        if message.video:
            thumb_caption = message.caption or ""
            if thumb_caption:
                update_user(cid, {"post_header": thumb_caption})
            bot.send_message(cid, "⏳ ভিডিও থাম্বেইল আপলোড হচ্ছে...")
            
            thumb_file_id = None
            if hasattr(message.video, 'thumbnail') and message.video.thumbnail:
                thumb_file_id = message.video.thumbnail.file_id
            elif hasattr(message.video, 'thumb') and message.video.thumb:
                thumb_file_id = message.video.thumb.file_id
                
            thumb_url = ""
            if thumb_file_id:
                thumb_url = upload_photo_to_imgbb(thumb_file_id)
                
            updates = {
                "temp_media_id": message.video.file_id,
                "temp_media_type": "video",
                "pending_thumb_url": thumb_url,
                "last_thumb_file_id": thumb_file_id or ""
            }
            update_user(cid, updates)
            
            if thumb_url:
                bot.send_message(cid, "✅ ভিডিও থাম্বেইল ইমেজ তৈরি হয়েছে।")
                m=InlineKeyboardMarkup()
                m.row(InlineKeyboardButton("✅ Confirm",callback_data="confirm_vid_thumb"),InlineKeyboardButton("❌ বাতিল",callback_data="cancel_vid_thumb"))
                preview = (f"📝 ক্যাপশন সেট: <b>{_html.escape(thumb_caption[:50])}</b>\n\n") if thumb_caption else ""
                bot.send_message(cid, f"{preview}🎥 এই ভিডিওটি পোস্ট করবেন?", reply_markup=m); return
            else:
                m = InlineKeyboardMarkup()
                m.row(
                    InlineKeyboardButton("🔄 রি-আপলোড ImgBB", callback_data="reupload_thumb_imgbb"),
                    InlineKeyboardButton("🔗 ম্যানুয়াল লিংক", callback_data="manual_thumb_url")
                )
                m.row(
                    InlineKeyboardButton("✅ Confirm (থাম্বেইল ছাড়া)", callback_data="confirm_vid_thumb"),
                    InlineKeyboardButton("❌ বাতিল", callback_data="cancel_vid_thumb")
                )
                bot.send_message(cid, "⚠️ ImgBB সার্ভার সমস্যার কারণে থাম্বেইল URL তৈরি হয়নি।\nপুনরায় আপলোড করতে 'রি-আপলোড' চাপুন বা ম্যানুয়ালি লিংক দিন:", reply_markup=m); return
        elif message.photo:
            thumb_caption = message.caption or ""
            if thumb_caption:
                update_user(cid, {"post_header": thumb_caption})
                logger.info(f"Thumbnail caption set for {cid}: {thumb_caption[:50]}")
            bot.send_message(cid, "⏳ থাম্বেইল upload হচ্ছে...")
            photo_file_id = message.photo[-1].file_id
            thumb_url = upload_photo_to_imgbb(photo_file_id)
            updates = {"pending_thumb_url": thumb_url, "last_thumb_file_id": photo_file_id}
            update_user(cid, updates)
            if thumb_url:
                bot.send_message(cid, "✅ থাম্বেইল URL তৈরি হয়েছে।")
                _ask_web_title(cid, get_user(cid), "photo", photo_file_id); return
            else:
                m = InlineKeyboardMarkup()
                m.row(
                    InlineKeyboardButton("🔄 রি-আপলোড ImgBB", callback_data="reupload_thumb_imgbb"),
                    InlineKeyboardButton("🔗 ম্যানুয়াল লিংক", callback_data="manual_thumb_url")
                )
                m.row(
                    InlineKeyboardButton("⏩ স্কিপ / কনটিনিউ", callback_data="continue_no_thumb")
                )
                bot.send_message(cid, "⚠️ ImgBB সার্ভার সমস্যার কারণে থাম্বেইল আপলোড ফেল হয়েছে।\nনিচের অপশন সিলেক্ট করুন:", reply_markup=m); return
        elif message.animation:
            thumb_caption = message.caption or ""
            if thumb_caption:
                update_user(cid, {"post_header": thumb_caption})
            bot.send_message(cid, "⏳ GIF থাম্বনেইল প্রসেস হচ্ছে...")
            anim_fid = message.animation.file_id
            a_thumb_fid = None
            if hasattr(message.animation, 'thumbnail') and message.animation.thumbnail:
                a_thumb_fid = message.animation.thumbnail.file_id
            elif hasattr(message.animation, 'thumb') and message.animation.thumb:
                a_thumb_fid = message.animation.thumb.file_id
            thumb_url = upload_photo_to_imgbb(a_thumb_fid) if a_thumb_fid else ""
            update_user(cid, {
                "temp_media_id": anim_fid,
                "temp_media_type": "animation",
                "pending_thumb_url": thumb_url,
                "last_thumb_file_id": a_thumb_fid or ""
            })
            if thumb_url:
                bot.send_message(cid, "✅ GIF সেট হয়েছে ও ওয়েবসাইটের ইমেজ আপলোড হয়েছে।")
                _ask_web_title(cid, get_user(cid), "animation", anim_fid); return
            else:
                m = InlineKeyboardMarkup()
                m.row(
                    InlineKeyboardButton("🔄 রি-আপলোড ImgBB", callback_data="reupload_thumb_imgbb"),
                    InlineKeyboardButton("🔗 ম্যানুয়াল লিংক", callback_data="manual_thumb_url")
                )
                m.row(
                    InlineKeyboardButton("⏩ স্কিপ / কনটিনিউ", callback_data="continue_no_thumb")
                )
                bot.send_message(cid, "✅ GIF সেট হয়েছে (চ্যানেলে GIF যাবে), তবে ওয়েবসাইটের ইমেজ ImgBB-তে আপলোড হয়নি।\nনিচের অপশন সিলেক্ট করুন:", reply_markup=m); return
        else:
            bot.send_message(cid,"⚠️ ছবি, GIF বা ভিডিও দিন অথবা /skip লিখুন।"); return

    fid=ftype=None
    thumb_id=None
    v_duration=0
    v_file_size=0
    if message.document:
        fid,ftype=message.document.file_id,"document"
        v_file_size = getattr(message.document, 'file_size', 0) or 0
        if hasattr(message.document, 'thumbnail') and message.document.thumbnail:
            thumb_id = message.document.thumbnail.file_id
        elif hasattr(message.document, 'thumb') and message.document.thumb:
            thumb_id = message.document.thumb.file_id
    elif message.video and step!="wait_thumbnail":
        fid,ftype=message.video.file_id,"video"
        v_duration = getattr(message.video, 'duration', 0) or 0
        v_file_size = getattr(message.video, 'file_size', 0) or 0
        if hasattr(message.video, 'thumbnail') and message.video.thumbnail:
            thumb_id = message.video.thumbnail.file_id
        elif hasattr(message.video, 'thumb') and message.video.thumb:
            thumb_id = message.video.thumb.file_id
    elif message.audio:                            fid,ftype=message.audio.file_id,"audio"
    elif message.photo and step!="wait_thumbnail": fid,ftype=message.photo[-1].file_id,"photo"
    elif message.animation and step!="wait_thumbnail":
        fid,ftype=message.animation.file_id,"document"
        if hasattr(message.animation, 'thumbnail') and message.animation.thumbnail:
            thumb_id = message.animation.thumbnail.file_id
        elif hasattr(message.animation, 'thumb') and message.animation.thumb:
            thumb_id = message.animation.thumb.file_id

    if fid:
        if message.caption:
            update_user(cid, {"post_header": message.caption})
        uid=str(uuid.uuid4().hex)[:10]; lch=""; lmid=""
        batch_mode = (step == "wait_batch")
        log_copies = []; auto_thumb_url = ""
        if not batch_mode:
            # সিঙ্গেল আপলোড: আগের মতো সিঙ্ক (থাম্বনেইল/লিংক পরের ধাপেই লাগে)
            log_copies, lch, lmid = _do_log_backups(cid, uid, fid, ftype)
            if thumb_id:
                auto_thumb_url = upload_photo_to_imgbb(thumb_id)

        doc={"file_key":uid,"file_id":fid,"type":ftype,"uploader":cid,"log_chat_id":lch,"log_msg_id":lmid,"log_copies":log_copies,"uploaded_at":datetime.now().isoformat()}
        if thumb_id:
            doc["thumb_file_id"] = thumb_id
        if auto_thumb_url:
            doc["auto_thumb_url"] = auto_thumb_url
        if v_duration:
            doc["duration"] = v_duration
        if v_file_size:
            doc["file_size"] = v_file_size

        if step=="wait_batch":
            doc["batch_id"]=user.get("batch_id"); files_col.insert_one(doc)
            # ব্যাচে স্পিডের জন্য: লগ ব্যাকআপ + ImgBB থাম্বনেইল ব্যাকগ্রাউন্ডে (ইউজারকে অপেক্ষা করতে হয় না)
            _bg_pool.submit(_bg_batch_post_process, cid, uid, fid, ftype, thumb_id)
            cnt=files_col.count_documents({"batch_id":user.get("batch_id")})
            m=InlineKeyboardMarkup(); m.add(InlineKeyboardButton("✅ আপলোড শেষ — Finish",callback_data="finish_batch"))
            bot.send_message(cid,f"✅ <b>#{cnt} ফাইল ব্যাচে যোগ হয়েছে!</b>",reply_markup=m)
        else:
            doc["batch_id"]=""; files_col.insert_one(doc)
            dl=f"https://t.me/{BOT_USERNAME}?start={uid}"; sl=get_short_link(dl)
            update_user(cid,{"step":"wait_thumbnail","pending_link":dl,"pending_short_link":sl,"total_uploads":user.get("total_uploads",0)+1,"pending_thumb_url":"","pending_web_title":"","pending_web_video_id":"","pending_web_post_link":""})
            _inc_stat("uploads")
            m = _build_thumb_prompt_markup()
            bot.send_message(cid,
                f"✅ <b>ফাইল সেভ হয়েছে!</b>\n\n💎 Direct Link:\n<code>{_html.escape(dl)}</code>\n\n📺 Short Link:\n<code>{_html.escape(sl)}</code>\n\n🖼️ থাম্বনেইল (ছবি/GIF/ভিডিও) পাঠান অথবা নিচের বাটন ব্যবহার করুন।",
                disable_web_page_preview=True,
                reply_markup=m
            )

# ══════════════════════════════════════════════════
#  Flask Server
# ══════════════════════════════════════════════════
shortener_bp = Blueprint('shortener', __name__)

PANEL_SECRET = os.environ.get("PANEL_SECRET", "").strip()

def _json_dict():
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}

def require_auth(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if request.method == 'OPTIONS':
            return jsonify({"ok": True}), 200
        if not PANEL_SECRET:
            return jsonify({"error": "PANEL_SECRET is not configured on server"}), 503
        # Support X-Admin-Key header, Authorization Bearer, or ?key= query parameter
        key = request.headers.get("X-Admin-Key", "").strip()
        if not key:
            auth_header = request.headers.get("Authorization", "").strip()
            if auth_header.startswith("Bearer "):
                key = auth_header[7:].strip()
        if not key:
            key = request.args.get("key", "").strip()

        if not key or not hmac.compare_digest(key, PANEL_SECRET):
            return jsonify({"error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return wrapper

@shortener_bp.after_request
def add_cors(response):
    response.headers["Access-Control-Allow-Origin"]  = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Admin-Key, Authorization"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    return response

@shortener_bp.route('/shortener/status', methods=['GET','OPTIONS'])
def home():
    try:
        s = get_stats()
        return jsonify({"status":"running","version":BOT_VERSION,"users":s['total_users'],"files":s['total_files']})
    except Exception as e:
        logger.error(f"status error: {e}")
        return jsonify({"status":"degraded","version":BOT_VERSION}), 500

@shortener_bp.route('/health', methods=['GET','OPTIONS'])
def health():
    return jsonify({"status":"ok","time":datetime.now().isoformat()})

def verify_webapp_init_data(init_data):
    """Telegram Mini App initData-র HMAC যাচাই করে। সফল হলে user_id (str) ফেরত দেয়, নাহলে None।
    initData সাইন হয় Mini App যে বটের (WEBBOT_TOKEN) মাধ্যমে খোলা হয় তার টোকেন দিয়ে।"""
    try:
        if not WEBBOT_TOKEN or not init_data or len(init_data) > 4096:
            return None
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        recv_hash = pairs.pop("hash", "")
        if not recv_hash:
            return None
        check_str = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", WEBBOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check_str.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, recv_hash):
            return None
        auth_date = int(pairs.get("auth_date", "0"))
        age = time.time() - auth_date
        if auth_date <= 0 or age > INITDATA_MAX_AGE or age < -300:
            return None
        uid = json.loads(pairs.get("user", "{}")).get("id")
        return str(uid) if uid else None
    except Exception:
        return None


def _unlock_auth(data):
    """রিকোয়েস্ট থেকে ভেরিফাইড user_id বের করে। (user_id, error_response) ফেরত দেয়।"""
    if not WEBBOT_TOKEN:
        logger.error("WEBBOT_TOKEN env সেট নেই — আনলক API বন্ধ রাখা হয়েছে")
        return None, (jsonify({"error": "সার্ভার কনফিগারেশন অসম্পূর্ণ"}), 503)
    if not BOT_USERNAME or BOT_USERNAME == "YourBotUsername":
        logger.error("BOT_USERNAME env সেট নেই — আনলক API বন্ধ রাখা হয়েছে")
        return None, (jsonify({"error": "সার্ভার কনফিগারেশন অসম্পূর্ণ"}), 503)
    uid = verify_webapp_init_data(str(data.get("init_data") or ""))
    if not uid:
        return None, (jsonify({"error": "অননুমোদিত — টেলিগ্রাম অ্যাপের ভেতর থেকে খুলুন"}), 401)
    if is_banned(uid):
        return None, (jsonify({"error": "অ্যাক্সেস নেই"}), 403)
    return uid, None


@shortener_bp.route('/api/ad_session', methods=['POST', 'OPTIONS'])
def api_ad_session():
    """ধাপ ১: অ্যাড দেখানো শুরুর আগে কল হয়। সার্ভার শুরুর সময় রেকর্ড করে।"""
    if request.method == 'OPTIONS':
        return jsonify({"ok": True}), 200
    try:
        raw_data = request.get_json(force=True, silent=True)
        data = raw_data if isinstance(raw_data, dict) else {}
        uid, err = _unlock_auth(data)
        if err: return err

        file_key = str(data.get("file_key") or "").strip()
        if not _KEY_RE.match(file_key):
            return jsonify({"error": "অবৈধ ফাইল কী"}), 400
        if not files_col.find_one({"$or": [{"file_key": file_key}, {"batch_id": file_key}]}):
            return jsonify({"error": "ফাইল পাওয়া যায়নি"}), 404

        now = datetime.utcnow()
        # রেট লিমিট: প্রতি ইউজার ১ মিনিটে সর্বোচ্চ ৫টি সেশন
        if ad_sessions_col.count_documents({"user_id": uid, "created_at": {"$gte": now - timedelta(seconds=60)}}) >= 5:
            return jsonify({"error": "অনেক বেশি চেষ্টা, কিছুক্ষণ পর আবার করুন"}), 429

        sid = secrets.token_hex(16)
        ad_sessions_col.insert_one({
            "sid": sid, "user_id": uid, "file_key": file_key,
            "used": False, "created_at": now
        })
        return jsonify({"sid": sid, "min_seconds": UNLOCK_MIN_AD_SECONDS}), 200
    except Exception as e:
        logger.error(f"ad_session error: {type(e).__name__}")
        return jsonify({"error": "সার্ভার ত্রুটি"}), 500


@shortener_bp.route('/api/gen_unlock_token', methods=['POST', 'OPTIONS'])
def gen_unlock_token():
    """ধাপ ২: অ্যাড শেষে কল হয়। যাচাইকৃত ইউজারের জন্য ওয়ান-টাইম, ইউজার-বাইন্ডেড টোকেন দেয়।"""
    if request.method == 'OPTIONS':
        return jsonify({"ok": True}), 200
    try:
        raw_data = request.get_json(force=True, silent=True)
        data = raw_data if isinstance(raw_data, dict) else {}
        uid, err = _unlock_auth(data)
        if err: return err

        sid = str(data.get("sid") or "").strip()
        if not _TOKEN_RE.match(sid):
            return jsonify({"error": "অবৈধ সেশন"}), 400

        now = datetime.utcnow()
        # ঘণ্টায় সর্বোচ্চ আনলক লিমিট
        if unlock_tokens_col.count_documents({"user_id": uid, "created_at": {"$gte": now - timedelta(hours=1)}}) >= UNLOCK_MAX_PER_HOUR:
            return jsonify({"error": "ঘণ্টার লিমিট শেষ, পরে আবার চেষ্টা করুন"}), 429

        # অ্যাটমিক: সেশন শুধু একবার, শুধু ওই ইউজারের জন্য, এবং ন্যূনতম অ্যাড-সময় পার হলে
        sess = ad_sessions_col.find_one_and_update(
            {
                "sid": sid, "user_id": uid, "used": False,
                "created_at": {
                    "$lte": now - timedelta(seconds=UNLOCK_MIN_AD_SECONDS),
                    "$gte": now - timedelta(seconds=AD_SESSION_TTL),
                },
            },
            {"$set": {"used": True, "used_at": now}},
            return_document=ReturnDocument.BEFORE,
        )
        if not sess:
            # সেশন আছে কিন্তু খুব তাড়াতাড়ি চাওয়া হয়েছে কিনা আলাদা বার্তা
            early = ad_sessions_col.find_one({"sid": sid, "user_id": uid, "used": False})
            if early:
                return jsonify({"error": "অ্যাড সম্পূর্ণ দেখুন, তারপর আবার চেষ্টা করুন"}), 429
            return jsonify({"error": "সেশন অবৈধ, মেয়াদোত্তীর্ণ বা ব্যবহৃত"}), 403

        token = secrets.token_hex(16)
        unlock_tokens_col.insert_one({
            "token": token,
            "file_key": sess["file_key"],
            "user_id": uid,
            "used": False,
            "created_at": now          # datetime — যাতে TTL ইনডেক্স কাজ করে
        })
        logger.info(f"🔑 Unlock token issued: file_key={sess['file_key']}, user={uid}")
        return jsonify({"token": token, "file_key": sess["file_key"], "bot_username": BOT_USERNAME}), 200
    except Exception as e:
        logger.error(f"gen_unlock_token error: {type(e).__name__}")
        return jsonify({"error": "সার্ভার ত্রুটি"}), 500


# ══════════════════════════════════════════════════
#  Mini App রেফারেল, লাইফ ও গিভওয়ে রিডিম কোড API (/api/ref/*, /api/redeem/*)
# ══════════════════════════════════════════════════
_ref_rate_lock = threading.Lock()
_ref_me_hits = {}
_ref_rate_last_sweep = 0.0
_redeem_hits = {}
_redeem_rate_last_sweep = 0.0


def _allow_ref_me_rate(uid):
    global _ref_rate_last_sweep
    now_mono = time.monotonic()
    cutoff = now_mono - 60.0
    with _ref_rate_lock:
        if now_mono - _ref_rate_last_sweep > 60.0 or len(_ref_me_hits) > 2048:
            stale = [k for k, ts_list in _ref_me_hits.items() if not ts_list or ts_list[-1] <= cutoff]
            for k in stale:
                _ref_me_hits.pop(k, None)
            _ref_rate_last_sweep = now_mono
        hits = [t for t in _ref_me_hits.get(uid, ()) if t > cutoff]
        if len(hits) >= REF_ME_RATE_LIMIT:
            _ref_me_hits[uid] = hits
            return False
        hits.append(now_mono)
        _ref_me_hits[uid] = hits
        return True


def _allow_redeem_rate(uid):
    global _redeem_rate_last_sweep
    now_mono = time.monotonic()
    cutoff = now_mono - 60.0
    with _ref_rate_lock:
        if now_mono - _redeem_rate_last_sweep > 60.0 or len(_redeem_hits) > 2048:
            stale = [k for k, ts_list in _redeem_hits.items() if not ts_list or ts_list[-1] <= cutoff]
            for k in stale:
                _redeem_hits.pop(k, None)
            _redeem_rate_last_sweep = now_mono
        hits = [t for t in _redeem_hits.get(uid, ()) if t > cutoff]
        if len(hits) >= REDEEM_RATE_LIMIT:
            _redeem_hits[uid] = hits
            return False
        hits.append(now_mono)
        _redeem_hits[uid] = hits
        return True


def _as_utc_naive(dt):
    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _dt_to_ms(dt):
    nd = _as_utc_naive(dt)
    if not nd:
        return None
    return int(nd.replace(tzinfo=timezone.utc).timestamp() * 1000)


def _extract_initdata_user_label(data):
    try:
        raw_init = str((data or {}).get("init_data") or "")
        pairs = dict(parse_qsl(raw_init, keep_blank_values=True))
        u = json.loads(pairs.get("user") or "{}")
        if not isinstance(u, dict):
            return ""
        fn = str(u.get("first_name") or "").strip()
        ln = str(u.get("last_name") or "").strip()
        un = str(u.get("username") or "").strip()
        full = (fn + " " + ln).strip()
        if full and un:
            return f"{full} (@{un})"[:80]
        if full:
            return full[:80]
        if un:
            return f"@{un}"[:80]
    except Exception:
        pass
    return ""


def _bd_day_str(dt):
    nd = _as_utc_naive(dt)
    if not nd:
        return ""
    return (nd + timedelta(hours=6)).strftime("%Y-%m-%d")


def _compute_lives_summary(doc, now=None, prune_uid=None):
    """স্থায়ী লাইফ + মেয়াদযুক্ত গিভওয়ে প্যাক লাইফ (ডাটা প্যাকের মতো) হিসাব করে।"""
    now = now or datetime.utcnow()
    perm = max(0, int((doc or {}).get("lives", 0) or 0))
    raw_packs = (doc or {}).get("timed_packs")
    if not isinstance(raw_packs, list):
        raw_packs = []
    active_packs = []
    has_stale = False
    for p in raw_packs:
        if not isinstance(p, dict):
            has_stale = True
            continue
        rem = int(p.get("remaining", 0) or 0)
        exp = _as_utc_naive(p.get("expires_at"))
        if rem <= 0 or exp is None or exp <= now:
            has_stale = True
            continue
        active_packs.append({
            "id": str(p.get("id") or ""),
            "code": str(p.get("code") or ""),
            "remaining": rem,
            "expires_at": exp,
        })
    active_packs.sort(key=lambda x: x["expires_at"])

    if has_stale and prune_uid and _MONGO_VALID:
        try:
            ref_users_col.update_one(
                {"user_id": prune_uid},
                {"$pull": {"timed_packs": {"$or": [{"remaining": {"$lte": 0}}, {"expires_at": {"$lte": now}}]}}},
            )
        except Exception:
            pass

    timed_total = sum(p["remaining"] for p in active_packs)
    packs_out = [
        {
            "code": p["code"],
            "remaining": p["remaining"],
            "expires_at_ms": _dt_to_ms(p["expires_at"]),
            "remaining_seconds": max(0, int((p["expires_at"] - now).total_seconds())),
        }
        for p in active_packs
    ]
    return {
        "lives": perm + timed_total,
        "permanent_lives": perm,
        "timed_lives": timed_total,
        "timed_packs": packs_out,
        "_raw_active": active_packs,
    }


def _ensure_ref_user_doc(uid, referred_by=None):
    doc = ref_users_col.find_one({"user_id": uid})
    if doc is not None:
        return doc
    now = datetime.utcnow()
    insert_doc = {
        "user_id": uid,
        "lives": 0,
        "timed_packs": [],
        "referred_by": referred_by,
        "activated": False,
        "activated_at": None,
        "referred_active": 0,
        "lives_used": 0,
        "created_at": now,
    }
    try:
        ref_users_col.update_one(
            {"user_id": uid},
            {"$setOnInsert": insert_doc},
            upsert=True,
        )
    except DuplicateKeyError:
        pass
    return ref_users_col.find_one({"user_id": uid}) or insert_doc


def _ref_auth(data):
    if not _MONGO_VALID:
        return None, (jsonify({"error": "ডাটাবেস সংযোগ সক্রিয় নয়"}), 503)
    return _unlock_auth(data)


@shortener_bp.route('/api/ref/me', methods=['POST', 'OPTIONS'])
def api_ref_me():
    """ইউজারের রেফারেল লিংক, লাইফ ব্যালেন্স (স্থায়ী + মেয়াদযুক্ত প্যাক) ও রেফারেল স্ট্যাটাস দেয়।"""
    if request.method == 'OPTIONS':
        return jsonify({"ok": True}), 200
    try:
        raw_data = request.get_json(force=True, silent=True)
        data = raw_data if isinstance(raw_data, dict) else {}
        uid, err = _ref_auth(data)
        if err:
            return err

        webbot_user = (WEBBOT_USERNAME or "").strip().lstrip("@")
        if not webbot_user:
            return jsonify({"error": "সার্ভার কনফিগারেশন অসম্পূর্ণ"}), 503

        if not _allow_ref_me_rate(uid):
            return jsonify({"error": "অনেক বেশি চেষ্টা, কিছুক্ষণ পর আবার করুন"}), 429

        doc = ref_users_col.find_one({"user_id": uid})
        if doc is None:
            raw_init = data.get("init_data")
            init_str = raw_init if isinstance(raw_init, str) else ""
            pairs = dict(parse_qsl(init_str, keep_blank_values=True))
            start_param = str(pairs.get("start_param") or "").strip()

            referred_by = None
            m = _REF_PARAM_RE.match(start_param)
            if m:
                cand_ref = m.group(1)
                if (
                    cand_ref != uid
                    and ref_users_col.find_one({"user_id": cand_ref}) is not None
                    and not is_banned(cand_ref)
                ):
                    referred_by = cand_ref
            doc = _ensure_ref_user_doc(uid, referred_by=referred_by)

        summary = _compute_lives_summary(doc, prune_uid=uid)
        referred_pending = int(ref_users_col.count_documents({"referred_by": uid, "activated": False}))
        referral_link = f"https://t.me/{webbot_user}/app?startapp=ref_{uid}"
        return jsonify({
            "ok": True,
            "user_id": uid,
            "lives": summary["lives"],
            "permanent_lives": summary["permanent_lives"],
            "timed_lives": summary["timed_lives"],
            "timed_packs": summary["timed_packs"],
            "referral_link": referral_link,
            "referred_active": int(doc.get("referred_active", 0) or 0),
            "referred_pending": referred_pending,
            "lives_per_referral": int(REF_LIVES_PER_REFERRAL),
        }), 200
    except Exception as e:
        logger.error(f"api_ref_me error: {type(e).__name__}")
        return jsonify({"error": "সার্ভার ত্রুটি"}), 500


@shortener_bp.route('/api/ref/activate', methods=['POST', 'OPTIONS'])
def api_ref_activate():
    """রেফার হয়ে আসা ইউজার প্রথম অ্যাড-আনলক সম্পন্ন করলে একবারই রেফারারকে লাইফ ক্রেডিট দেয়।"""
    if request.method == 'OPTIONS':
        return jsonify({"ok": True}), 200
    try:
        raw_data = request.get_json(force=True, silent=True)
        data = raw_data if isinstance(raw_data, dict) else {}
        uid, err = _ref_auth(data)
        if err:
            return err

        cur = ref_users_col.find_one({"user_id": uid})
        if not cur:
            return jsonify({"ok": True, "activated": False, "lives": 0}), 200

        ref_by = str(cur.get("referred_by") or "").strip()
        if not ref_by or cur.get("activated") is True:
            s = _compute_lives_summary(cur)
            return jsonify({"ok": True, "activated": False, "lives": s["lives"]}), 200

        now = datetime.utcnow()
        created_at = _as_utc_naive(cur.get("created_at"))
        if not isinstance(created_at, datetime) or (now - created_at).total_seconds() < REF_MIN_ACTIVATE_SECONDS:
            s = _compute_lives_summary(cur, now=now)
            return jsonify({"ok": True, "activated": False, "lives": s["lives"]}), 200

        cutoff = now - timedelta(seconds=REF_MIN_ACTIVATE_SECONDS)
        claimed = ref_users_col.find_one_and_update(
            {
                "user_id": uid,
                "activated": False,
                "referred_by": ref_by,
                "created_at": {"$lte": cutoff},
            },
            {"$set": {"activated": True, "activated_at": now}},
            return_document=ReturnDocument.BEFORE,
        )
        if not claimed:
            latest = ref_users_col.find_one({"user_id": uid}) or cur
            s = _compute_lives_summary(latest, now=now)
            return jsonify({"ok": True, "activated": False, "lives": s["lives"]}), 200

        ref_users_col.update_one(
            {"user_id": ref_by},
            {"$inc": {"lives": int(REF_LIVES_PER_REFERRAL), "referred_active": 1}},
        )
        latest = ref_users_col.find_one({"user_id": uid}) or claimed
        s = _compute_lives_summary(latest, now=now)
        return jsonify({
            "ok": True,
            "activated": True,
            "lives": s["lives"],
            "permanent_lives": s["permanent_lives"],
            "timed_lives": s["timed_lives"],
            "timed_packs": s["timed_packs"],
        }), 200
    except Exception as e:
        logger.error(f"api_ref_activate error: {type(e).__name__}")
        return jsonify({"error": "সার্ভার ত্রুটি"}), 500


@shortener_bp.route('/api/ref/use_life', methods=['POST', 'OPTIONS'])
def api_ref_use_life():
    """অ্যাড ছাড়া ১টি ভিডিও দেখার জন্য অ্যাটমিকভাবে ১টি লাইফ খরচ করে (আগে মেয়াদযুক্ত প্যাক লাইফ, তারপর স্থায়ী লাইফ)।"""
    if request.method == 'OPTIONS':
        return jsonify({"ok": True}), 200
    try:
        raw_data = request.get_json(force=True, silent=True)
        data = raw_data if isinstance(raw_data, dict) else {}
        uid, err = _ref_auth(data)
        if err:
            return err

        raw_vid = data.get("video_id")
        if not isinstance(raw_vid, str) or not _REF_VIDEO_ID_RE.match(raw_vid):
            return jsonify({"error": "অবৈধ ভিডিও আইডি"}), 400

        now = datetime.utcnow()
        updated = None
        used_source = None

        # ১ম অগ্রাধিকার: যে গিভওয়ে প্যাকের মেয়াদ সবার আগে শেষ হবে (FIFO — ডাটা প্যাকের মতো)
        for _ in range(5):
            cur = ref_users_col.find_one({"user_id": uid})
            if not cur:
                break
            pre = _compute_lives_summary(cur, now=now)
            if not pre["_raw_active"]:
                break
            target_pack = pre["_raw_active"][0]
            if not target_pack["id"]:
                break
            res = ref_users_col.find_one_and_update(
                {
                    "user_id": uid,
                    "timed_packs": {
                        "$elemMatch": {
                            "id": target_pack["id"],
                            "remaining": {"$gt": 0},
                            "expires_at": {"$gt": now},
                        }
                    },
                },
                {"$inc": {"timed_packs.$.remaining": -1, "lives_used": 1}},
                return_document=ReturnDocument.AFTER,
            )
            if res is not None:
                updated = res
                used_source = f"pack:{target_pack['code']}"
                break

        # ২য় অগ্রাধিকার: স্থায়ী রেফারেল/গিভওয়ে লাইফ
        if updated is None:
            updated = ref_users_col.find_one_and_update(
                {"user_id": uid, "lives": {"$gt": 0}},
                {"$inc": {"lives": -1, "lives_used": 1}},
                return_document=ReturnDocument.AFTER,
            )
            if updated is not None:
                used_source = "permanent"

        if not updated:
            return jsonify({
                "error": "কোনো লাইফ নেই",
                "lives": 0,
                "permanent_lives": 0,
                "timed_lives": 0,
                "timed_packs": [],
            }), 403

        try:
            user_label = _extract_initdata_user_label(data)
            ref_life_log_col.insert_one({
                "user_id": uid,
                "user_name": user_label,
                "video_id": raw_vid,
                "source": used_source or "permanent",
                "at": now,
            })
        except Exception as log_err:
            logger.warning(f"ref_life_log error: {type(log_err).__name__}")

        summary = _compute_lives_summary(updated, now=now, prune_uid=uid)
        return jsonify({
            "ok": True,
            "lives": summary["lives"],
            "permanent_lives": summary["permanent_lives"],
            "timed_lives": summary["timed_lives"],
            "timed_packs": summary["timed_packs"],
            "source": used_source,
        }), 200
    except Exception as e:
        logger.error(f"api_ref_use_life error: {type(e).__name__}")
        return jsonify({"error": "সার্ভার ত্রুটি"}), 500


@shortener_bp.route('/api/ref/redeem', methods=['POST', 'OPTIONS'])
def api_ref_redeem():
    """গিভওয়ে রিডিম কোড যাচাই করে ইউজারকে ফ্রি লাইফ (স্থায়ী বা ডাটা-প্যাকের মতো মেয়াদযুক্ত) দেয়।"""
    if request.method == 'OPTIONS':
        return jsonify({"ok": True}), 200
    try:
        raw_data = request.get_json(force=True, silent=True)
        data = raw_data if isinstance(raw_data, dict) else {}
        uid, err = _ref_auth(data)
        if err:
            return err

        if not _allow_redeem_rate(uid):
            return jsonify({"error": "অনেক বেশি চেষ্টা করা হয়েছে! ১ মিনিট পর আবার চেষ্টা করুন।"}), 429

        code = str(data.get("code") or "").strip().upper()
        if not _REDEEM_CODE_RE.match(code):
            return jsonify({"error": "❌ সঠিক রিডিম কোড লিখুন (অক্ষর/সংখ্যা, ৩-৩২ ক্যারেক্টার)"}), 400

        now = datetime.utcnow()
        code_doc = redeem_codes_col.find_one({"code": code})
        if not code_doc:
            return jsonify({"error": "❌ ভুল রিডিম কোড! কোডটি আবার চেক করুন।"}), 404
        if not code_doc.get("active", True):
            return jsonify({"error": "⛔ এই রিডিম কোডটি বর্তমানে বন্ধ রাখা হয়েছে।"}), 400
        code_exp = _as_utc_naive(code_doc.get("code_expires_at"))
        if code_exp is not None and code_exp <= now:
            return jsonify({"error": "⌛ দুঃখিত! এই রিডিম কোডটির মেয়াদ শেষ হয়ে গেছে।"}), 400
        if int(code_doc.get("used_count", 0) or 0) >= int(code_doc.get("max_uses", 0) or 0):
            return jsonify({"error": "😔 দুঃখিত! এই কোডটির সর্বোচ্চ রিডিম লিমিট শেষ হয়ে গেছে।"}), 400

        # ইউজার রেকর্ড নিশ্চিত করি
        _ensure_ref_user_doc(uid)

        lives_amount = max(1, int(code_doc.get("lives", 1) or 1))
        life_ttl_sec = int(code_doc.get("life_ttl_seconds") or 0)
        pack_exp = (now + timedelta(seconds=life_ttl_sec)) if life_ttl_sec > 0 else None

        # ধাপ ১: অ্যাটমিক ডুপ্লিকেট গার্ড (একই ইউজার কখনোই ২ বার রিডিম করতে পারবে না)
        user_label = _extract_initdata_user_label(data)
        try:
            redeem_claims_col.insert_one({
                "code": code,
                "user_id": uid,
                "user_name": user_label,
                "lives": lives_amount,
                "expires_at": pack_exp,
                "claimed_at": now,
            })
        except DuplicateKeyError:
            return jsonify({"error": "⚠️ আপনি এই কোডটি আগেই রিডিম করেছেন!"}), 409

        # ধাপ ২: অ্যাটমিক কোটা ও মেয়াদ গার্ড
        claimed_code = redeem_codes_col.find_one_and_update(
            {
                "code": code,
                "active": True,
                "$expr": {"$lt": ["$used_count", "$max_uses"]},
                "$or": [
                    {"code_expires_at": None},
                    {"code_expires_at": {"$exists": False}},
                    {"code_expires_at": {"$gt": now}},
                ],
            },
            {"$inc": {"used_count": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if not claimed_code:
            # রোলব্যাক: অন্য কেউ শেষ স্লট নিয়ে নিলে বা কোড এই মুহূর্তে এক্সপায়ার হলে
            try:
                redeem_claims_col.delete_one({"code": code, "user_id": uid})
            except Exception:
                pass
            latest_code = redeem_codes_col.find_one({"code": code}) or {}
            latest_exp = _as_utc_naive(latest_code.get("code_expires_at"))
            if not latest_code.get("active", True):
                return jsonify({"error": "⛔ এই রিডিম কোডটি বর্তমানে বন্ধ রাখা হয়েছে।"}), 400
            if latest_exp is not None and latest_exp <= now:
                return jsonify({"error": "⌛ দুঃখিত! এই রিডিম কোডটির মেয়াদ শেষ হয়ে গেছে।"}), 400
            return jsonify({"error": "😔 দুঃখিত! এই কোডটির সর্বোচ্চ রিডিম লিমিট শেষ হয়ে গেছে।"}), 400

        # ধাপ ৩: ইউজারকে লাইফ ক্রেডিট (ডাটা-প্যাক মোডে মেয়াদযুক্ত প্যাক, নাহলে স্থায়ী লাইফ)
        if pack_exp is not None:
            pack_doc = {
                "id": secrets.token_hex(5),
                "code": code,
                "remaining": lives_amount,
                "expires_at": pack_exp,
                "claimed_at": now,
            }
            updated_user = ref_users_col.find_one_and_update(
                {"user_id": uid},
                {"$push": {"timed_packs": pack_doc}},
                return_document=ReturnDocument.AFTER,
            )
        else:
            updated_user = ref_users_col.find_one_and_update(
                {"user_id": uid},
                {"$inc": {"lives": lives_amount}},
                return_document=ReturnDocument.AFTER,
            )

        summary = _compute_lives_summary(updated_user, now=now, prune_uid=uid)
        return jsonify({
            "ok": True,
            "code": code,
            "added_lives": lives_amount,
            "life_ttl_seconds": life_ttl_sec,
            "life_expires_at_ms": _dt_to_ms(pack_exp),
            "lives": summary["lives"],
            "permanent_lives": summary["permanent_lives"],
            "timed_lives": summary["timed_lives"],
            "timed_packs": summary["timed_packs"],
        }), 200
    except Exception as e:
        logger.error(f"api_ref_redeem error: {type(e).__name__}: {e}")
        return jsonify({"error": "সার্ভার ত্রুটি"}), 500


def _serialize_redeem_code(doc, now=None):
    now = now or datetime.utcnow()
    code_exp = _as_utc_naive(doc.get("code_expires_at"))
    used = int(doc.get("used_count", 0) or 0)
    max_uses = int(doc.get("max_uses", 1) or 1)
    active = bool(doc.get("active", True))

    if not active:
        status = "paused"
    elif code_exp is not None and code_exp <= now:
        status = "expired"
    elif used >= max_uses:
        status = "exhausted"
    else:
        status = "active"

    return {
        "code": str(doc.get("code") or ""),
        "lives": int(doc.get("lives", 1) or 1),
        "max_uses": max_uses,
        "used_count": used,
        "active": active,
        "status": status,
        "note": str(doc.get("note") or ""),
        "code_expires_at_ms": _dt_to_ms(code_exp),
        "life_ttl_seconds": int(doc.get("life_ttl_seconds") or 0),
        "created_at_ms": _dt_to_ms(doc.get("created_at")),
    }


def _generate_unique_redeem_code():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(20):
        cand = "HK" + "".join(secrets.choice(alphabet) for _ in range(6))
        if not redeem_codes_col.find_one({"code": cand}):
            return cand
    return "HK" + secrets.token_hex(4).upper()


@shortener_bp.route('/api/redeem/list', methods=['GET', 'OPTIONS'])
@require_auth
def api_redeem_list():
    if not _MONGO_VALID:
        return jsonify({"error": "ডাটাবেস সংযোগ সক্রিয় নয়"}), 503
    try:
        now = datetime.utcnow()
        docs = list(redeem_codes_col.find({}).sort("created_at", -1).limit(200))
        items = [_serialize_redeem_code(d, now=now) for d in docs]
        stats = {
            "total_codes": len(items),
            "active_codes": sum(1 for x in items if x["status"] == "active"),
            "total_claims": sum(x["used_count"] for x in items),
            "total_lives_given": sum(x["used_count"] * x["lives"] for x in items),
        }
        return jsonify({"ok": True, "items": items, "stats": stats}), 200
    except Exception as e:
        logger.error(f"api_redeem_list error: {e}")
        return jsonify({"error": "রিডিম কোড লোড করা যায়নি"}), 500


@shortener_bp.route('/api/redeem/create', methods=['POST', 'OPTIONS'])
@require_auth
def api_redeem_create():
    if not _MONGO_VALID:
        return jsonify({"error": "ডাটাবেস সংযোগ সক্রিয় নয়"}), 503
    try:
        data = request.get_json(force=True, silent=True) or {}
        raw_code = str(data.get("code") or "").strip().upper()
        code = raw_code if raw_code else _generate_unique_redeem_code()
        if not _REDEEM_CODE_RE.match(code):
            return jsonify({"error": "কোড ৩ থেকে ৩২ অক্ষরের মধ্যে হতে হবে (শুধু ইংরেজি অক্ষর, সংখ্যা, - বা _)"}), 400

        try:
            lives = int(data.get("lives") or 0)
            max_uses = int(data.get("max_uses") or 0)
        except (ValueError, TypeError):
            return jsonify({"error": "লাইফ ও সর্বোচ্চ ইউজার সংখ্যা সঠিকভাবে দিন"}), 400

        if lives < 1 or lives > 1000:
            return jsonify({"error": "প্রতি ইউজার লাইফ ১ থেকে ১০০০-এর মধ্যে হতে হবে"}), 400
        if max_uses < 1 or max_uses > 100000:
            return jsonify({"error": "সর্বোচ্চ ইউজার সংখ্যা ১ থেকে ১০০,০০০-এর মধ্যে হতে হবে"}), 400

        try:
            code_ttl_min = int(float(data.get("code_ttl_minutes") or 0))
        except (ValueError, TypeError):
            code_ttl_min = 0
        try:
            life_ttl_min = int(float(data.get("life_ttl_minutes") or 0))
        except (ValueError, TypeError):
            life_ttl_min = 0

        if code_ttl_min < 0 or code_ttl_min > 525600:
            return jsonify({"error": "কোডের মেয়াদ সঠিক নয়"}), 400
        if life_ttl_min < 0 or life_ttl_min > 525600:
            return jsonify({"error": "লাইফের মেয়াদ সঠিক নয়"}), 400

        note = str(data.get("note") or "").strip()[:80]
        now = datetime.utcnow()
        code_expires_at = (now + timedelta(minutes=code_ttl_min)) if code_ttl_min > 0 else None
        life_ttl_seconds = (life_ttl_min * 60) if life_ttl_min > 0 else 0

        doc = {
            "code": code,
            "lives": lives,
            "max_uses": max_uses,
            "used_count": 0,
            "code_expires_at": code_expires_at,
            "life_ttl_seconds": life_ttl_seconds,
            "active": True,
            "note": note,
            "created_at": now,
        }
        try:
            redeem_codes_col.insert_one(doc)
        except DuplicateKeyError:
            return jsonify({"error": f"'{code}' কোডটি আগেই তৈরি করা আছে! অন্য নাম দিন।"}), 409

        return jsonify({"ok": True, "item": _serialize_redeem_code(doc, now=now)}), 200
    except Exception as e:
        logger.error(f"api_redeem_create error: {e}")
        return jsonify({"error": "রিডিম কোড তৈরি করা যায়নি"}), 500


@shortener_bp.route('/api/redeem/toggle/<code>', methods=['POST', 'OPTIONS'])
@require_auth
def api_redeem_toggle(code):
    if not _MONGO_VALID:
        return jsonify({"error": "ডাটাবেস সংযোগ সক্রিয় নয়"}), 503
    norm = str(code or "").strip().upper()
    if not _REDEEM_CODE_RE.match(norm):
        return jsonify({"error": "অবৈধ কোড"}), 400
    doc = redeem_codes_col.find_one({"code": norm})
    if not doc:
        return jsonify({"error": "কোডটি পাওয়া যায়নি"}), 404
    new_active = not bool(doc.get("active", True))
    updated = redeem_codes_col.find_one_and_update(
        {"code": norm},
        {"$set": {"active": new_active}},
        return_document=ReturnDocument.AFTER,
    )
    return jsonify({"ok": True, "item": _serialize_redeem_code(updated)}), 200


@shortener_bp.route('/api/redeem/delete/<code>', methods=['DELETE', 'OPTIONS'])
@require_auth
def api_redeem_delete(code):
    if not _MONGO_VALID:
        return jsonify({"error": "ডাটাবেস সংযোগ সক্রিয় নয়"}), 503
    norm = str(code or "").strip().upper()
    if not _REDEEM_CODE_RE.match(norm):
        return jsonify({"error": "অবৈধ কোড"}), 400
    res = redeem_codes_col.delete_one({"code": norm})
    if res.deleted_count == 0:
        return jsonify({"error": "কোডটি পাওয়া যায়নি"}), 404
    return jsonify({"ok": True, "code": norm}), 200


@shortener_bp.route('/api/redeem/analytics', methods=['GET', 'OPTIONS'])
@require_auth
def api_redeem_analytics():
    """গিভওয়ে রিডিম কোড ও লাইফ ব্যবহারের সম্পূর্ণ অ্যানালিটিক্স (BDT UTC+6)।"""
    if not _MONGO_VALID:
        return jsonify({"error": "ডাটাবেস সংযোগ সক্রিয় নয়"}), 503
    try:
        now = datetime.utcnow()
        bd_now = now + timedelta(hours=6)
        today_key = bd_now.strftime("%Y-%m-%d")
        yest_key = (bd_now - timedelta(days=1)).strftime("%Y-%m-%d")
        last_7_keys = [(bd_now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(6, -1, -1)]
        last_7_set = set(last_7_keys)

        daily_map = {
            dk: {"day": dk, "label": dk[5:], "claims": 0, "lives_given": 0, "pack_watches": 0, "total_watches": 0}
            for dk in last_7_keys
        }

        codes_docs = list(redeem_codes_col.find({}).sort("created_at", -1).limit(300))
        claims_docs = list(redeem_claims_col.find({}).sort("claimed_at", -1))
        watch_docs = list(ref_life_log_col.find({}).sort("at", -1))

        # সক্রিয় (অব্যবহৃত ও মেয়াদ-বাকি) প্যাক লাইফ হিসাব
        active_by_code = {}
        total_pack_active = 0
        try:
            pack_users = list(ref_users_col.find(
                {"timed_packs.0": {"$exists": True}},
                {"user_id": 1, "timed_packs": 1},
            ))
        except Exception:
            pack_users = list(ref_users_col.find({}))
        for udoc in pack_users:
            tpacks = udoc.get("timed_packs")
            if not isinstance(tpacks, list):
                continue
            for p in tpacks:
                if not isinstance(p, dict):
                    continue
                rem = int(p.get("remaining", 0) or 0)
                exp = _as_utc_naive(p.get("expires_at"))
                if rem > 0 and exp is not None and exp > now:
                    c_code = str(p.get("code") or "")
                    active_by_code[c_code] = active_by_code.get(c_code, 0) + rem
                    total_pack_active += rem

        # রিডিম ক্লেইম অ্যানালিটিক্স
        per_code = {}
        unique_redeemers = set()
        today_claims = 0
        yest_claims = 0
        last_7d_claims = 0
        total_lives_given = 0
        timed_lives_given = 0
        perm_lives_given = 0

        for cl in claims_docs:
            c_code = str(cl.get("code") or "")
            uid = str(cl.get("user_id") or "")
            lv = max(0, int(cl.get("lives", 0) or 0))
            is_timed = cl.get("expires_at") is not None
            dk = _bd_day_str(cl.get("claimed_at"))

            if uid:
                unique_redeemers.add(uid)
            total_lives_given += lv
            if is_timed:
                timed_lives_given += lv
            else:
                perm_lives_given += lv

            if dk == today_key:
                today_claims += 1
            elif dk == yest_key:
                yest_claims += 1
            if dk in last_7_set:
                last_7d_claims += 1
                daily_map[dk]["claims"] += 1
                daily_map[dk]["lives_given"] += lv

            st = per_code.setdefault(c_code, {
                "claims": 0, "lives_given": 0, "timed_given": 0,
                "pack_used": 0, "pack_active": 0, "pack_expired": 0, "usage_pct": 0,
            })
            st["claims"] += 1
            st["lives_given"] += lv
            if is_timed:
                st["timed_given"] += lv

        # লাইফ দিয়ে ভিডিও দেখার লগ অ্যানালিটিক্স
        total_life_watches = len(watch_docs)
        today_watches = 0
        last_7d_watches = 0
        pack_lives_used = 0
        video_stats = {}

        for wl in watch_docs:
            src = str(wl.get("source") or "permanent")
            vid = str(wl.get("video_id") or "")
            uid = str(wl.get("user_id") or "")
            dk = _bd_day_str(wl.get("at"))
            is_pack = src.startswith("pack:")
            pack_code = src[5:] if is_pack else ""

            if is_pack:
                pack_lives_used += 1
                st = per_code.setdefault(pack_code, {
                    "claims": 0, "lives_given": 0, "timed_given": 0,
                    "pack_used": 0, "pack_active": 0, "pack_expired": 0, "usage_pct": 0,
                })
                st["pack_used"] += 1

            if dk == today_key:
                today_watches += 1
            if dk in last_7_set:
                last_7d_watches += 1
                daily_map[dk]["total_watches"] += 1
                if is_pack:
                    daily_map[dk]["pack_watches"] += 1

            if vid:
                vs = video_stats.setdefault(vid, {"video_id": vid, "total_watches": 0, "pack_watches": 0, "_users": set()})
                vs["total_watches"] += 1
                if is_pack:
                    vs["pack_watches"] += 1
                if uid:
                    vs["_users"].add(uid)

        # প্রতিটি কোডের active / expired / usage_pct চূড়ান্ত হিসাব
        for c_code, st in per_code.items():
            act = active_by_code.get(c_code, 0)
            st["pack_active"] = act
            if st["timed_given"] > 0:
                st["pack_expired"] = max(0, st["timed_given"] - st["pack_used"] - act)
                st["usage_pct"] = min(100, round((st["pack_used"] * 100.0) / st["timed_given"]))
            else:
                st["pack_expired"] = 0
                st["usage_pct"] = 0

        pack_lives_expired = max(0, timed_lives_given - pack_lives_used - total_pack_active)
        pack_usage_pct = min(100, round((pack_lives_used * 100.0) / timed_lives_given)) if timed_lives_given > 0 else 0

        top_videos = sorted(
            video_stats.values(),
            key=lambda x: (-x["pack_watches"], -x["total_watches"]),
        )[:8]
        top_videos_out = [
            {
                "video_id": x["video_id"],
                "total_watches": x["total_watches"],
                "pack_watches": x["pack_watches"],
                "unique_users": len(x["_users"]),
            }
            for x in top_videos
        ]

        recent_claims_out = [
            {
                "code": str(cl.get("code") or ""),
                "user_id": str(cl.get("user_id") or ""),
                "user_name": str(cl.get("user_name") or ""),
                "lives": int(cl.get("lives", 0) or 0),
                "claimed_at_ms": _dt_to_ms(cl.get("claimed_at")),
                "expires_at_ms": _dt_to_ms(cl.get("expires_at")),
            }
            for cl in claims_docs[:15]
        ]

        recent_watches_out = [
            {
                "video_id": str(wl.get("video_id") or ""),
                "user_id": str(wl.get("user_id") or ""),
                "user_name": str(wl.get("user_name") or ""),
                "source": str(wl.get("source") or "permanent"),
                "at_ms": _dt_to_ms(wl.get("at")),
            }
            for wl in watch_docs[:15]
        ]

        serialized_codes = [_serialize_redeem_code(d, now=now) for d in codes_docs]
        summary = {
            "total_codes": len(serialized_codes),
            "active_codes": sum(1 for x in serialized_codes if x["status"] == "active"),
            "total_claims": len(claims_docs),
            "today_claims": today_claims,
            "yesterday_claims": yest_claims,
            "last_7d_claims": last_7d_claims,
            "unique_redeemers": len(unique_redeemers),
            "total_lives_given": total_lives_given,
            "timed_lives_given": timed_lives_given,
            "perm_lives_given": perm_lives_given,
            "pack_lives_used": pack_lives_used,
            "pack_lives_active": total_pack_active,
            "pack_lives_expired": pack_lives_expired,
            "pack_usage_pct": pack_usage_pct,
            "total_life_watches": total_life_watches,
            "today_life_watches": today_watches,
            "last_7d_life_watches": last_7d_watches,
        }

        return jsonify({
            "ok": True,
            "summary": summary,
            "daily_7d": [daily_map[dk] for dk in last_7_keys],
            "per_code": per_code,
            "top_videos": top_videos_out,
            "recent_claims": recent_claims_out,
            "recent_watches": recent_watches_out,
        }), 200
    except Exception as e:
        logger.error(f"api_redeem_analytics error: {e}")
        return jsonify({"error": "গিভওয়ে অ্যানালিটিক্স লোড করা যায়নি"}), 500


@shortener_bp.route('/api/redeem/claims/<code>', methods=['GET', 'OPTIONS'])
@require_auth
def api_redeem_code_claims(code):
    """নির্দিষ্ট একটি রিডিম কোড কারা রিডিম করেছে ও কতবার ভিডিও দেখেছে তা দেখায়।"""
    if not _MONGO_VALID:
        return jsonify({"error": "ডাটাবেস সংযোগ সক্রিয় নয়"}), 503
    norm = str(code or "").strip().upper()
    if not _REDEEM_CODE_RE.match(norm):
        return jsonify({"error": "অবৈধ কোড"}), 400
    try:
        claims = list(redeem_claims_col.find({"code": norm}).sort("claimed_at", -1).limit(100))
        pack_src = f"pack:{norm}"
        logs = list(ref_life_log_col.find({"source": pack_src}))
        used_by_user = {}
        for lg in logs:
            u = str(lg.get("user_id") or "")
            if u:
                used_by_user[u] = used_by_user.get(u, 0) + 1

        now = datetime.utcnow()
        out = []
        for cl in claims:
            uid = str(cl.get("user_id") or "")
            exp = _as_utc_naive(cl.get("expires_at"))
            out.append({
                "user_id": uid,
                "user_name": str(cl.get("user_name") or ""),
                "lives": int(cl.get("lives", 0) or 0),
                "used_from_pack": used_by_user.get(uid, 0),
                "is_expired": bool(exp is not None and exp <= now),
                "claimed_at_ms": _dt_to_ms(cl.get("claimed_at")),
                "expires_at_ms": _dt_to_ms(exp),
            })
        return jsonify({"ok": True, "code": norm, "total": len(out), "claims": out}), 200
    except Exception as e:
        logger.error(f"api_redeem_code_claims error for {norm}: {e}")
        return jsonify({"error": "রিডিম তালিকা লোড করা যায়নি"}), 500

_PANEL_HTML_LOCK = threading.Lock()
_PANEL_HTML_CACHE = {}

@shortener_bp.route('/panel')
@shortener_bp.route('/panel.html')
@shortener_bp.route('/admin_panel')
@shortener_bp.route('/admin_panel.html')
@shortener_bp.route('/shortener_panel')
def panel():
    candidates = [
        os.path.join(_BASE_DIR, 'admin_panel.html'),
        os.path.join(os.getcwd(), 'Shortener bot', 'admin_panel.html'),
        os.path.join(os.getcwd(), 'shortener bot', 'admin_panel.html'),
        os.path.join(os.getcwd(), 'admin_panel.html'),
        os.path.join(os.getcwd(), 'static', 'admin_panel.html')
    ]
    for p in candidates:
        if os.path.exists(p):
            try:
                abs_p = os.path.abspath(p)
                st = os.stat(abs_p)
                with _PANEL_HTML_LOCK:
                    entry = _PANEL_HTML_CACHE.get(abs_p)
                    if not entry or entry['mtime_ns'] != st.st_mtime_ns or entry['size'] != st.st_size:
                        with open(abs_p, 'rb') as f:
                            raw = f.read()
                        etag = '"' + hashlib.sha256(raw).hexdigest()[:16] + '"'
                        entry = {
                            'mtime_ns': st.st_mtime_ns,
                            'size': st.st_size,
                            'raw': raw,
                            'gz': gzip.compress(raw, compresslevel=9),
                            'etag': etag,
                        }
                        _PANEL_HTML_CACHE[abs_p] = entry

                cache_ctrl = 'public, max-age=60, must-revalidate'
                inm = (request.headers.get('If-None-Match') or '').strip()
                if inm and (inm == '*' or any((tok.strip()[2:] if tok.strip().startswith('W/') else tok.strip()) == entry['etag'] for tok in inm.split(','))):
                    return Response(b'', status=304, headers={'ETag': entry['etag'], 'Cache-Control': cache_ctrl, 'Vary': 'Accept-Encoding'})

                headers = {
                    'Content-Type': 'text/html; charset=utf-8',
                    'Cache-Control': cache_ctrl,
                    'ETag': entry['etag'],
                    'Vary': 'Accept-Encoding',
                }
                if 'gzip' in (request.headers.get('Accept-Encoding') or '').lower():
                    headers['Content-Encoding'] = 'gzip'
                    return Response(entry['gz'], status=200, headers=headers)
                return Response(entry['raw'], status=200, headers=headers)
            except Exception as e:
                logger.error(f"Error reading admin_panel.html from {p}: {e}")

    return '<h2>admin_panel.html ফাইল পাওয়া যায়নি।</h2>', 404, {'Content-Type': 'text/html; charset=utf-8'}

@shortener_bp.route('/api/stats', methods=['GET','OPTIONS'])
@require_auth
def api_stats():
    try:
        s = get_stats()
        all_pending = list(scheduled_col.find({"status": "pending"}))
        s['pending_scheduled'] = len(all_pending)
        s['pending_scheduled_timed'] = len([x for x in all_pending if not str(x.get('scheduled_at','')).startswith('203') and x.get('time_set') is not False])
        s['pending_scheduled_unscheduled'] = s['pending_scheduled'] - s['pending_scheduled_timed']
        return jsonify(s)
    except Exception as e:
        logger.error(f"api_stats error: {e}")
        return jsonify({"error": str(e)}), 500

@shortener_bp.route('/api/scheduled', methods=['GET','OPTIONS'])
@require_auth
def api_scheduled():
    items = list(scheduled_col.find({}, {"_id":0}).sort("created_at", -1).limit(300))
    for item in items:
        # Determine if real time is set or it's an unscheduled draft from bot
        is_timed = not str(item.get("scheduled_at", "")).startswith("203") and item.get("time_set") is not False
        item["is_time_set"] = is_timed
        if not is_timed and item.get("status") == "pending":
            item["queue_type"] = "unscheduled"
        elif is_timed and item.get("status") == "pending":
            item["queue_type"] = "timed"
        else:
            item["queue_type"] = item.get("status", "done")
    return jsonify(items)

@shortener_bp.route('/api/scheduled/delete/<sched_id>', methods=['DELETE','OPTIONS'])
@require_auth
def api_delete_sched(sched_id):
    result = scheduled_col.delete_one({"sched_id": sched_id})
    return jsonify({"ok": True, "deleted": result.deleted_count})

@shortener_bp.route('/api/scheduled/post_now/<sched_id>', methods=['POST','OPTIONS'])
@require_auth
def api_post_now_sched(sched_id):
    item = scheduled_col.find_one_and_update(
        {"sched_id": sched_id, "status": "pending"},
        {"$set": {"status": "posting", "claimed_at": time.time()}},
        return_document=ReturnDocument.BEFORE
    )
    if not item:
        return jsonify({"ok": False, "error": "সিডিউল পোস্ট পাওয়া যায়নি বা আগেই পোস্ট হয়েছে"}), 404
    try:
        admin_id = item['admin_id']
        user = dict(get_user(admin_id))
        cat_id = item.get("category_id", "")
        mtype  = item['media_type']
        mid_   = item['media_id']
        d_link = item.get('d_link','')
        s_link = item.get('s_link','')
        user["pending_link"] = d_link
        user["pending_short_link"] = s_link
        user["pending_web_title"] = item.get("web_title", "")
        user["pending_thumb_url"] = item.get("thumb_url", "")
        user["pending_web_video_id"] = item.get("web_video_id", "")
        user["pending_web_post_link"] = item.get("web_post_link", "")
        user["pending_web_ads"] = item.get("web_ads", 1)
        if item.get("post_header_override") is not None:
            user["post_header"] = item.get("post_header_override", "")
        is_repost = bool(item.get("is_repost"))

        count = 0
        if cat_id:
            cat = get_category(cat_id)
            if not user.get("pending_web_post_link") and not is_repost:
                user["pending_web_post_link"] = create_web_video_entry(user, cat.get("name", "Others") if cat else "Others", persist_to_user=False)
            count = _post_to_category(cat_id, mtype, mid_, user, d_link, s_link, is_scheduled=True)
        else:
            if not user.get("pending_web_post_link") and not is_repost:
                user["pending_web_post_link"] = create_web_video_entry(user, "Others", persist_to_user=False)
            count = _do_post_all_channels(admin_id, user, mtype, mid_, d_link, s_link, reset_state=False, is_scheduled=True)

        scheduled_col.update_one(
            {"sched_id": sched_id},
            {"$set": {
                "status": "done",
                "posted_at": datetime.now().isoformat(),
                "web_video_id": user.get("pending_web_video_id", ""),
                "web_post_link": user.get("pending_web_post_link", ""),
            }}
        )
        return jsonify({"ok": True, "count": count})
    except Exception as e:
        logger.error(f"api_post_now_sched error: {e}")
        scheduled_col.update_one({"sched_id": sched_id}, {"$set": {"status": "error", "error": str(e)}})
        return jsonify({"ok": False, "error": str(e)}), 500

@shortener_bp.route('/api/scheduled/update_time/<sched_id>', methods=['POST','OPTIONS'])
@require_auth
def api_update_sched_time(sched_id):
    data = _json_dict()
    new_time = str(data.get("scheduled_at") or "").strip()
    if not new_time:
        return jsonify({"ok": False, "error": "নতুন সময় দিন"}), 400
    
    try:
        new_time = new_time.replace("T", " ")
        dt = datetime.strptime(new_time.strip(), "%Y-%m-%d %H:%M")
        dt_utc = dt - timedelta(hours=6) # UTC+6 to UTC
        scheduled_col.update_one({"sched_id": sched_id}, {"$set": {"scheduled_at": dt_utc.isoformat(), "status": "pending", "time_set": True}})
        return jsonify({"ok": True})
    except ValueError:
        return jsonify({"ok": False, "error": "সঠিক ফরম্যাট দিন (YYYY-MM-DD HH:MM)"}), 400

@shortener_bp.route('/api/scheduled/bulk_interval', methods=['POST','OPTIONS'])
@require_auth
def api_bulk_interval_sched():
    data = _json_dict()
    raw_ids = data.get("sched_ids", [])
    sched_ids = [str(x) for x in raw_ids if isinstance(x, (str, int))] if isinstance(raw_ids, list) else []
    start_time_str = str(data.get("start_time") or "").strip()
    raw_im = data.get("interval_minutes")
    try:
        if isinstance(raw_im, bool):
            raise ValueError
        interval_minutes = 360 if raw_im in (None, "") else int(raw_im)
        if interval_minutes < 1:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "সঠিক সময় বিরতি (মিনিট) দিন"}), 400

    if not sched_ids:
        pending_items = list(scheduled_col.find({"status": "pending"}).sort("created_at", 1))
    else:
        pending_items = list(scheduled_col.find({"sched_id": {"$in": sched_ids}}).sort("created_at", 1))

    if not pending_items:
        return jsonify({"ok": False, "error": "কোনো সিডিউল পোস্ট পাওয়া যায়নি"}), 404

    if start_time_str:
        try:
            dt_start_local = datetime.strptime(start_time_str.replace("T", " ").strip(), "%Y-%m-%d %H:%M")
            dt_start_utc = dt_start_local - timedelta(hours=6)
        except ValueError:
            dt_start_utc = datetime.utcnow()
    else:
        dt_start_utc = datetime.utcnow()

    updated_count = 0
    for idx, item in enumerate(pending_items):
        scheduled_dt = dt_start_utc + timedelta(minutes=idx * interval_minutes)
        scheduled_col.update_one(
            {"sched_id": item["sched_id"]},
            {"$set": {"scheduled_at": scheduled_dt.isoformat(), "status": "pending", "time_set": True}}
        )
        updated_count += 1

    return jsonify({"ok": True, "updated_count": updated_count})

@shortener_bp.route('/api/scheduled/bulk_delete', methods=['POST','DELETE','OPTIONS'])
@require_auth
def api_bulk_delete_sched():
    data = _json_dict()
    raw_ids = data.get("sched_ids", [])
    sched_ids = [str(x) for x in raw_ids if isinstance(x, (str, int))] if isinstance(raw_ids, list) else []
    if not sched_ids:
        return jsonify({"ok": False, "error": "কোনো পোস্ট সিলেক্ট করা হয়নি"}), 400
    res = scheduled_col.delete_many({"sched_id": {"$in": sched_ids}})
    return jsonify({"ok": True, "deleted": res.deleted_count})

@shortener_bp.route('/api/categories', methods=['GET','OPTIONS'])
@require_auth
def api_categories():
    cats = get_categories()
    for c in cats:
        c.pop("_id", None)
    return jsonify(cats)

@shortener_bp.route('/api/channels', methods=['GET','OPTIONS'])
@require_auth
def api_channels():
    chs = list(auto_channels_col.find())
    for ch in chs:
        if not ch.get("ch_id"):
            cid2 = str(uuid.uuid4().hex)[:8]
            auto_channels_col.update_one({"_id": ch["_id"]}, {"$set": {"ch_id": cid2}})
            ch["ch_id"] = cid2
        ch.pop("_id", None)
    return jsonify(chs)

@shortener_bp.route('/api/channels/delete/<ch_id>', methods=['DELETE','OPTIONS'])
@require_auth
def api_delete_channel(ch_id):
    ch = get_auto_channel(ch_id)
    if ch:
        auto_channels_col.delete_one({"_id": ch["_id"]})
        if ch.get("channel_id"):
            for cat in categories_col.find():
                chs = [c for c in (cat.get("channels") or []) if c.get("channel_id") != ch.get("channel_id")]
                if len(chs) != len(cat.get("channels") or []):
                    categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
    else:
        auto_channels_col.delete_one({"ch_id": ch_id})
    return jsonify({"ok": True})

@shortener_bp.route('/api/admins', methods=['GET','OPTIONS'])
@require_auth
def api_admins():
    return jsonify(list(admins_col.find({}, {"_id":0})))

@shortener_bp.route('/api/admins/add', methods=['POST','OPTIONS'])
@require_auth
def api_add_admin():
    data = _json_dict()
    chat_id = str(data.get("chat_id") or "").strip()
    if not chat_id:
        return jsonify({"ok": False, "error": "chat_id দিন"}), 400
    if admins_col.find_one({"chat_id": chat_id}):
        return jsonify({"ok": False, "error": "এই আইডি আগেই এডমিন"})
    admins_col.insert_one({"chat_id": chat_id, "role": "admin", "added_at": datetime.now().isoformat()})
    try: bot.send_message(chat_id, "🎉 আপনাকে এডমিন করা হয়েছে!")
    except: pass
    return jsonify({"ok": True})

@shortener_bp.route('/api/admins/delete/<chat_id>', methods=['DELETE','OPTIONS'])
@require_auth
def api_delete_admin(chat_id):
    if str(chat_id) == str(MAIN_ADMIN_ID):
        return jsonify({"ok": False, "error": "Super Admin সরানা যাবে না"}), 403
    admins_col.delete_one({"chat_id": str(chat_id)})
    return jsonify({"ok": True})

@shortener_bp.route('/api/users', methods=['GET','OPTIONS'])
@require_auth
def api_users():
    try:
        limit = max(1, min(int(request.args.get("limit") or 50), 500))
    except ValueError:
        limit = 50
    search = request.args.get("q","").strip()
    query = {}
    if search:
        query = {"chat_id": {"$regex": re.escape(search)}}
    items = list(users_col.find(query, {"_id":0}).sort("last_active",-1).limit(limit))
    return jsonify(items)

@shortener_bp.route('/api/users/ban', methods=['POST','OPTIONS'])
@require_auth
def api_ban_user():
    data = _json_dict()
    chat_id = str(data.get("chat_id") or "").strip()
    reason = str(data.get("reason") or "প্যানেল থেকে ব্যান")
    if not chat_id or chat_id == str(MAIN_ADMIN_ID):
        return jsonify({"ok": False, "error": "অবৈধ অনুরোধ"}), 400
    if not banned_col.find_one({"chat_id": chat_id}):
        banned_col.insert_one({"chat_id": chat_id, "reason": reason, "banned_at": datetime.now().isoformat()})
    return jsonify({"ok": True})

@shortener_bp.route('/api/files', methods=['GET','OPTIONS'])
@require_auth
def api_files():
    try:
        limit = max(1, min(int(request.args.get("limit") or 50), 500))
    except ValueError:
        limit = 50
    search = request.args.get("q","").strip()
    query = {}
    if search:
        query = {"file_key": {"$regex": re.escape(search)}}
    items = list(files_col.find(query, {"_id":0}).sort("uploaded_at",-1).limit(limit))
    return jsonify(items)

@shortener_bp.route('/api/forcesub', methods=['GET','OPTIONS'])
@require_auth
def api_forcesub():
    return jsonify(list(force_sub_col.find({}, {"_id":0})))

@shortener_bp.route('/api/forcesub/toggle/<fs_id>', methods=['POST','OPTIONS'])
@require_auth
def api_toggle_forcesub(fs_id):
    fs = force_sub_col.find_one({"fs_id": fs_id})
    if not fs:
        return jsonify({"ok": False}), 404
    new_status = "off" if fs.get("status") == "on" else "on"
    force_sub_col.update_one({"fs_id": fs_id}, {"$set": {"status": new_status}})
    return jsonify({"ok": True, "status": new_status})

@shortener_bp.route('/api/forcesub/delete/<fs_id>', methods=['DELETE','OPTIONS'])
@require_auth
def api_delete_forcesub(fs_id):
    force_sub_col.delete_one({"fs_id": fs_id})
    return jsonify({"ok": True})

@shortener_bp.route('/api/settings', methods=['GET','POST','OPTIONS'])
@require_auth
def api_settings():
    if request.method == 'POST':
        data = _json_dict()
        key = data.get("key","")
        value = data.get("value", 0)
        if isinstance(key, str) and key.strip():
            key = key.strip()
            set_setting(key, value)
            return jsonify({"ok": True, "key": key, "value": value})
        return jsonify({"ok": False, "error": "key দিন"}), 400
    keys = ['protect_content','short_link_on','force_sub_on','schedule_silent_mode','direct_silent_mode','auto_gif_mode','auto_gif_duration','btn_download','btn_download_1','btn_download_2','btn_share','btn_tutorial']
    return jsonify({k: get_setting(k, 0) for k in keys})

@shortener_bp.route('/api/files/delete/<file_key>', methods=['DELETE','OPTIONS'])
@require_auth
def api_delete_file(file_key):
    files_col.delete_one({"file_key": file_key})
    return jsonify({"ok": True})

@shortener_bp.route('/api/channels/add', methods=['POST','OPTIONS'])
@require_auth
def api_add_channel():
    data = _json_dict()
    name = str(data.get("name") or "").strip()
    channel_id = str(data.get("channel_id") or "").strip()
    type_ = str(data.get("type") or "ad").strip()
    lang = str(data.get("lang") or "en").strip()
    tutorial_url_1 = str(data.get("tutorial_url_1") or "").strip()
    tutorial_url_2 = str(data.get("tutorial_url_2") or "").strip()
    if not name or not channel_id:
        return jsonify({"ok": False, "error": "নাম এবং আইডি দিন"}), 400
    ch_id = str(uuid.uuid4().hex)[:8]
    auto_channels_col.insert_one({
        "ch_id": ch_id,
        "type": type_,
        "name": name,
        "channel_id": channel_id,
        "lang": lang if lang in LANG_TEXTS else "en",
        "tutorial_url_1": tutorial_url_1,
        "tutorial_url_2": tutorial_url_2,
        "status": "on"
    })
    if type_ != "log":
        _wc_publish(channel_id, title=name, channel_type=type_, lang=lang if lang in LANG_TEXTS else "en", clear_dismiss=True)
    return jsonify({"ok": True})

@shortener_bp.route('/api/channels/update/<ch_id>', methods=['POST','OPTIONS'])
@require_auth
def api_update_channel(ch_id):
    data = _json_dict()
    ch = get_auto_channel(ch_id)
    if not ch:
        return jsonify({"ok": False, "error": "চ্যানেল পাওয়া যায়নি"}), 404
    
    update_fields = {}
    if "name" in data: update_fields["name"] = str(data["name"] or "").strip()
    if "channel_id" in data: update_fields["channel_id"] = str(data["channel_id"] or "").strip()
    if "type" in data: update_fields["type"] = str(data["type"] or "").strip()
    if "lang" in data:
        l_val = str(data["lang"] or "").strip()
        update_fields["lang"] = l_val if l_val in LANG_TEXTS else "en"
    if "tutorial_url_1" in data: update_fields["tutorial_url_1"] = str(data["tutorial_url_1"] or "").strip()
    if "tutorial_url_2" in data: update_fields["tutorial_url_2"] = str(data["tutorial_url_2"] or "").strip()
    if "status" in data: update_fields["status"] = str(data["status"] or "").strip()

    if update_fields:
        auto_channels_col.update_one({"_id": ch["_id"]}, {"$set": update_fields})
        # Sync updates to any category channel lists
        ch_key = _norm_ch_key(ch.get("channel_id"))
        for cat in categories_col.find():
            chs = cat.get("channels") or []
            changed = False
            for c in chs:
                if _norm_ch_key(c.get("channel_id")) == ch_key:
                    for k, v in update_fields.items():
                        c[k] = v
                    changed = True
            if changed:
                categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": chs}})
    return jsonify({"ok": True})

@shortener_bp.route('/api/categories/add', methods=['POST','OPTIONS'])
@require_auth
def api_add_category():
    data = _json_dict()
    name = str(data.get("name") or "").strip()
    lang = str(data.get("lang") or "en").strip()
    tutorial_url_1 = str(data.get("tutorial_url_1") or "").strip()
    tutorial_url_2 = str(data.get("tutorial_url_2") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "নাম দিন"}), 400
    cat_id = str(uuid.uuid4().hex)[:8]
    categories_col.insert_one({
        "cat_id": cat_id,
        "name": name,
        "lang": lang if lang in LANG_TEXTS else "en",
        "tutorial_url_1": tutorial_url_1,
        "tutorial_url_2": tutorial_url_2,
        "channels": [],
        "created_at": datetime.now().isoformat()
    })
    sync_categories_to_firebase()
    return jsonify({"ok": True})

@shortener_bp.route('/api/lang_tutorials', methods=['GET','OPTIONS'])
@require_auth
def api_get_lang_tutorials():
    return jsonify({
        "bn_1": get_lang_tutorial("bn", 1),
        "bn_2": get_lang_tutorial("bn", 2),
        "hi_1": get_lang_tutorial("hi", 1),
        "hi_2": get_lang_tutorial("hi", 2),
        "en_1": get_lang_tutorial("en", 1),
        "en_2": get_lang_tutorial("en", 2),
    })

@shortener_bp.route('/api/lang_tutorials', methods=['POST','OPTIONS'])
@require_auth
def api_set_lang_tutorials():
    data = _json_dict()
    for lang in ["bn", "hi", "en"]:
        for num in [1, 2]:
            k = f"{lang}_{num}"
            if k in data:
                set_lang_tutorial(lang, num, str(data[k] or "").strip())
    return jsonify({"ok": True})

@shortener_bp.route('/api/categories/update/<cat_id>', methods=['POST','OPTIONS'])
@require_auth
def api_update_category(cat_id):
    data = _json_dict()
    cat = get_category(cat_id)
    if not cat:
        return jsonify({"ok": False, "error": "ক্যাটাগরি পাওয়া যায়নি"}), 404
    
    update_fields = {}
    if "name" in data: update_fields["name"] = str(data["name"] or "").strip()
    if "lang" in data:
        l_val = str(data["lang"] or "").strip()
        update_fields["lang"] = l_val if l_val in LANG_TEXTS else "en"
    if "tutorial_url_1" in data: update_fields["tutorial_url_1"] = str(data["tutorial_url_1"] or "").strip()
    if "tutorial_url_2" in data: update_fields["tutorial_url_2"] = str(data["tutorial_url_2"] or "").strip()

    for l in ["bn", "hi", "en"]:
        for n in [1, 2]:
            k = f"tutorial_url_{n}_{l}"
            if k in data:
                update_fields[k] = str(data[k] or "").strip()

    if "channels" in data and isinstance(data["channels"], list):
        update_fields["channels"] = [c for c in data["channels"] if isinstance(c, dict)]

    if update_fields:
        categories_col.update_one({"_id": cat["_id"]}, {"$set": update_fields})
        sync_categories_to_firebase()
        if "channels" in update_fields:
            c_name = update_fields.get("name") or cat.get("name") or ""
            for ch in update_fields["channels"]:
                if ch.get("type") != "log" and ch.get("channel_id"):
                    _wc_publish(ch.get("channel_id"), title=ch.get("name") or "", category=c_name,
                                channel_type=ch.get("type") or "ad", lang=ch.get("lang") or "en", clear_dismiss=True)
    return jsonify({"ok": True})

@shortener_bp.route('/api/categories/delete/<cat_id>', methods=['DELETE','OPTIONS'])
@require_auth
def api_delete_category(cat_id):
    cat = get_category(cat_id)
    if cat:
        categories_col.delete_one({"_id": cat["_id"]})
    else:
        categories_col.delete_one({"cat_id": cat_id})
    sync_categories_to_firebase()
    return jsonify({"ok": True})

@shortener_bp.route('/api/categories/update_channels/<cat_id>', methods=['POST','OPTIONS'])
@require_auth
def api_update_category_channels(cat_id):
    data = _json_dict()
    raw_chs = data.get("channels", [])
    channels = [c for c in raw_chs if isinstance(c, dict)] if isinstance(raw_chs, list) else []
    cat = get_category(cat_id)
    if cat:
        categories_col.update_one({"_id": cat["_id"]}, {"$set": {"channels": channels}})
        c_name = cat.get("name") or ""
        for ch in channels:
            if ch.get("type") != "log" and ch.get("channel_id"):
                _wc_publish(ch.get("channel_id"), title=ch.get("name") or "", category=c_name,
                            channel_type=ch.get("type") or "ad", lang=ch.get("lang") or "en", clear_dismiss=True)
    else:
        categories_col.update_one({"cat_id": cat_id}, {"$set": {"channels": channels}})
    return jsonify({"ok": True})

@shortener_bp.route('/api/forcesub/add', methods=['POST','OPTIONS'])
@require_auth
def api_add_forcesub():
    data = _json_dict()
    name = str(data.get("name") or "").strip()
    channel_id = str(data.get("channel_id") or "").strip()
    url = str(data.get("url") or "").strip()
    if not name or not channel_id or not url:
        return jsonify({"ok": False, "error": "সব তথ্য পূরণ করুন"}), 400
    fs_id = str(uuid.uuid4().hex)[:8]
    force_sub_col.insert_one({
        "fs_id": fs_id,
        "name": name,
        "channel_id": channel_id,
        "url": url,
        "status": "on"
    })
    return jsonify({"ok": True})


@shortener_bp.route('/api/repost/videos', methods=['GET', 'OPTIONS'])
@require_auth
def api_repost_videos():
    q = str(request.args.get("q") or "").strip().lower()
    cat_f = str(request.args.get("cat") or "").strip()
    sort_by = str(request.args.get("sort") or "newest").strip().lower()
    refresh = str(request.args.get("refresh") or "") in ("1", "true", "yes")
    try:
        limit = max(1, min(int(request.args.get("limit") or 120), 500))
    except ValueError:
        limit = 120

    items = _fetch_firebase_videos_list(force_refresh=refresh)
    if cat_f and cat_f != "__ALL__":
        items = [x for x in items if x["category"] == cat_f]
    if q:
        items = [x for x in items if q in x["title"].lower() or q in x["category"].lower() or q in x["video_id"].lower()]

    if sort_by == "oldest":
        items.sort(key=lambda x: (x["timestamp"], x["video_id"]))
    elif sort_by == "views":
        items.sort(key=lambda x: (x["views"], x["likes"]), reverse=True)
    else:
        items.sort(key=lambda x: (x["timestamp"], x["video_id"]), reverse=True)

    return jsonify({"ok": True, "total": len(items), "videos": items[:limit]})


@shortener_bp.route('/api/repost/execute', methods=['POST', 'OPTIONS'])
@require_auth
def api_repost_execute():
    data = _json_dict()
    video_id = str(data.get("video_id") or "").strip()
    mode = str(data.get("mode") or "now").strip().lower()
    category_id = str(data.get("category_id") or "").strip()
    scheduled_at = str(data.get("scheduled_at") or "").strip()
    custom_title = data.get("custom_title")
    fallback_video = {
        "title": data.get("title") or "",
        "category": data.get("category") or "Others",
        "thumb": data.get("thumb") or "",
        "url": data.get("url") or "",
        "watchAds": data.get("watchAds") or 1,
    } if data.get("url") or data.get("title") else None

    if not video_id:
        return jsonify({"ok": False, "error": "video_id প্রয়োজন"}), 400

    try:
        res = _execute_old_video_repost(
            admin_id=str(MAIN_ADMIN_ID),
            video_id=video_id,
            mode=mode,
            category_id=category_id,
            scheduled_at_bd=scheduled_at,
            custom_title=custom_title if isinstance(custom_title, str) else None,
            fallback_video=fallback_video,
        )
        return jsonify(res), (200 if res.get("ok") else 400)
    except Exception as e:
        logger.error(f"api_repost_execute error [{video_id}]: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500

def run_bot():
    if not BOT_TOKEN or BOT_TOKEN == "DUMMY_TOKEN":
        logger.error("❌ SHORTENER_BOT_TOKEN or BOT_TOKEN is not set in environment variables! Polling aborted.")
        return
    logger.info(f"🚀 Shortener Bot Polling started (v{BOT_VERSION})...")
    try:
        bot.remove_webhook()
    except Exception as e:
        logger.warning(f"Shortener Bot remove_webhook warning: {e}")
    while True:
        try:
            bot.polling(none_stop=True, timeout=60, long_polling_timeout=60, allowed_updates=ALLOWED_UPDATES)
        except Exception as e:
            logger.error(f"Shortener Bot Polling error: {e}")
            time.sleep(5)
