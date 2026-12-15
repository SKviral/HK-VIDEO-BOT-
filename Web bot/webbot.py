import os
import re
import html
import time
import threading
import requests
import telebot
import logging
from urllib.parse import quote
from flask import Blueprint

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))
    load_dotenv()
except ImportError:
    pass

# ══════════════════════════════════════════════════
#  লগিং
# ══════════════════════════════════════════════════
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
        handlers=[logging.FileHandler("webbot.log", encoding="utf-8"), logging.StreamHandler()]
    )
logger = logging.getLogger(__name__)

# ══════════════════════════════════════════════════
#  কনফিগারেশন
# ══════════════════════════════════════════════════
WEBBOT_TOKEN     = (os.environ.get("WEBBOT_TOKEN") or "").strip()
WEBBOT_USERNAME  = (os.environ.get("WEBBOT_USERNAME", "StreamXVideoBot") or "StreamXVideoBot").strip().lstrip("@") or "StreamXVideoBot"
FIREBASE_DB_URL  = (os.environ.get("FIREBASE_DB_URL", "https://telegram-bot-ca2a6-default-rtdb.firebaseio.com/") or "").strip()
TELEGRAM_CHANNEL_ID = (os.environ.get("TELEGRAM_CHANNEL_ID", "@yourchannel") or "").strip()
MAIN_ADMIN_ID    = (os.environ.get("MAIN_ADMIN_ID", "5991854507") or "5991854507").strip()

_STARTAPP_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

webbot = telebot.TeleBot(WEBBOT_TOKEN or "0:DUMMY_TOKEN", parse_mode="HTML")
webbot_bp = Blueprint('webbot', __name__)

# ══════════════════════════════════════════════════
#  Flask Web Routes (HTML Serving)
# ══════════════════════════════════════════════════

@webbot_bp.route('/')
@webbot_bp.route('/index.html')
def index():
    """ভিডিও পোর্টাল ওয়েব পেজ সার্ভ করে"""
    candidates = [
        os.path.join(_BASE_DIR, 'video.html'),
        'Web bot/video.html',
        'web bot/video.html',
        'video.html',
        '../video.html',
    ]
    for p in candidates:
        if os.path.exists(p):
            with open(p, encoding='utf-8') as f:
                headers = {
                    'Content-Type': 'text/html; charset=utf-8',
                    'Cache-Control': 'no-store, no-cache, must-revalidate, post-check=0, pre-check=0, max-age=0',
                    'Pragma': 'no-cache',
                    'Expires': '0'
                }
                return f.read(), 200, headers
    return '<h2>video.html ফাইলটি পাওয়া যায়নি।</h2>', 404

@webbot_bp.route('/admin')
@webbot_bp.route('/admin.html')
def admin():
    """ভিডিও পোর্টাল এডমিন পেজ সার্ভ করে"""
    candidates = [
        os.path.join(_BASE_DIR, 'video_admin.html'),
        'Web bot/video_admin.html',
        'web bot/video_admin.html',
        'video_admin.html',
        '../video_admin.html',
    ]
    for p in candidates:
        if os.path.exists(p):
            with open(p, encoding='utf-8') as f:
                headers = {
                    'Content-Type': 'text/html; charset=utf-8',
                    'Cache-Control': 'no-store, no-cache, must-revalidate, post-check=0, pre-check=0, max-age=0',
                    'Pragma': 'no-cache',
                    'Expires': '0'
                }
                return f.read(), 200, headers
    return '<h2>video_admin.html ফাইলটি পাওয়া যায়নি।</h2>', 404

# ══════════════════════════════════════════════════
#  টেলিগ্রাম বট কমান্ড হ্যান্ডলার
# ══════════════════════════════════════════════════

@webbot.message_handler(commands=['start'])
def handle_start(message):
    cid = str(message.chat.id)
    text = message.text or ""
    pts = text.split()
    
    markup = telebot.types.InlineKeyboardMarkup()
    
    try:
        if len(pts) > 1 and _STARTAPP_RE.match(pts[1]):
            # স্টার্টাপ প্যারামিটার আছে (ভিডিও আইডি)
            video_id = pts[1]
            web_app_url = f"https://t.me/{WEBBOT_USERNAME}/app?startapp={video_id}"
            markup.add(telebot.types.InlineKeyboardButton("🎬 Watch Video Portal", url=web_app_url))
            
            webbot.send_message(
                cid,
                "👋 <b>StreamX প্রিমিয়াম ভিডিও পোর্টালে স্বাগতম!</b>\n\n"
                "আপনার কাঙ্ক্ষিত ভিডিওটি দেখতে নিচের বোতামে ক্লিক করুন।",
                reply_markup=markup
            )
        else:
            # সাধারণ স্টার্ট
            web_app_url = f"https://t.me/{WEBBOT_USERNAME}/app"
            markup.add(telebot.types.InlineKeyboardButton("🎬 Open Video Portal", url=web_app_url))
            
            webbot.send_message(
                cid,
                "👋 <b>StreamX প্রিমিয়াম ভিডিও পোর্টালে স্বাগতম!</b>\n\n"
                "আমাদের ভিডিও পোর্টাল ওপেন করতে নিচের বোতামে ক্লিক করুন এবং নতুন নতুন ভিডিও ও কালেকশন উপভোগ করুন।",
                reply_markup=markup
            )
    except Exception as e:
        logger.error(f"Error in /start handler for chat {cid}: {e}")

def _safe_int(val):
    try:
        return int(val or 0)
    except (ValueError, TypeError):
        return 0

@webbot.message_handler(commands=['stats'])
def handle_stats(message):
    cid = str(message.chat.id)
    # চেক করুন যে রিকোয়েস্টকারী এডমিন কি না
    if cid != str(MAIN_ADMIN_ID):
        try:
            webbot.send_message(cid, "⛔ এডমিন অ্যাক্সেস প্রয়োজন!")
        except Exception as e:
            logger.error(f"Failed to send unauthorized reply to {cid}: {e}")
        return
        
    if not FIREBASE_DB_URL:
        try:
            webbot.send_message(cid, "❌ FIREBASE_DB_URL কনফিগার করা নেই!")
        except Exception as e:
            logger.error(f"Failed to send config error to {cid}: {e}")
        return

    try:
        webbot.send_message(cid, "⏳ ফায়ারবেস থেকে লাইভ স্ট্যাটস সংগ্রহ করা হচ্ছে...")
    except Exception as e:
        logger.error(f"Failed to send loading message to {cid}: {e}")
        return
    
    try:
        clean_db_url = FIREBASE_DB_URL.rstrip('/')
        # fetch videos
        resp_vids = requests.get(f"{clean_db_url}/videos.json", timeout=10)
        resp_vids.raise_for_status()
        r_vids = resp_vids.json()
        if isinstance(r_vids, dict):
            vid_items = [v for v in r_vids.values() if isinstance(v, dict)]
        elif isinstance(r_vids, list):
            vid_items = [v for v in r_vids if isinstance(v, dict)]
        else:
            vid_items = []

        vids_count = len(vid_items)
        views_count = sum(_safe_int(v.get('views', 0)) for v in vid_items)
        likes_count = sum(_safe_int(v.get('likes', 0)) for v in vid_items)
        
        # fetch online users
        resp_users = requests.get(f"{clean_db_url}/online_users.json", timeout=10)
        resp_users.raise_for_status()
        r_users = resp_users.json()
        if isinstance(r_users, dict):
            users_count = len(r_users)
        elif isinstance(r_users, list):
            users_count = sum(1 for u in r_users if u is not None)
        else:
            users_count = 0

        # fetch daily analytics summary (BD time UTC+6)
        from datetime import datetime, timedelta, timezone
        bd_now = datetime.now(timezone(timedelta(hours=6)))
        r_sum = {}
        try:
            resp_sum = requests.get(f"{clean_db_url}/analytics/summary.json", timeout=10)
            if resp_sum.ok and isinstance(resp_sum.json(), dict):
                r_sum = resp_sum.json()
        except Exception as ae:
            logger.warning(f"Analytics summary fetch skipped: {ae}")

        def _day_stat(days_ago, field):
            dk = (bd_now - timedelta(days=days_ago)).strftime("%Y-%m-%d")
            d = r_sum.get(dk)
            return _safe_int(d.get(field, 0)) if isinstance(d, dict) else 0

        v_today = _day_stat(0, "views")
        v_yest  = _day_stat(1, "views")
        v_day2  = _day_stat(2, "views")
        v_7d    = sum(_day_stat(i, "views") for i in range(7))
        v_30d   = sum(_day_stat(i, "views") for i in range(30))

        m_today = max(_day_stat(0, "unique_members"), users_count)
        m_yest  = _day_stat(1, "unique_members")
        m_7d    = m_today + sum(_day_stat(i, "unique_members") for i in range(1, 7))
        p_today = max(_day_stat(0, "peak_live"), users_count)
        
        msg = (
            f"📊 <b>Web Portal অ্যানালিটিক্স রিপোর্ট</b>\n"
            f"{'─'*26}\n"
            f"🟢 বর্তমানে লাইভ আছে : <b>{users_count}</b> জন (আজ পিক: <b>{p_today}</b>)\n"
            f"👥 আজ মোট লাইভ এসেছিল : <b>{m_today}</b> জন\n"
            f"⏮️ গতকাল লাইভ এসেছিল : <b>{m_yest}</b> জন\n"
            f"📆 গত ৭ দিনে মেম্বার ভিজিট : <b>{m_7d}</b> জন\n"
            f"{'─'*26}\n"
            f"👁️ আজকের ভিউ : <b>{v_today}</b>\n"
            f"📅 গতকালের ভিউ : <b>{v_yest}</b>\n"
            f"🗓️ তার আগের দিনের ভিউ : <b>{v_day2}</b>\n"
            f"📊 গত ৭ দিনের ভিউ : <b>{v_7d}</b>\n"
            f"📈 গত ৩০ দিনের ভিউ : <b>{v_30d}</b>\n"
            f"🌐 সর্বমোট ভিউ : <b>{views_count}</b>\n"
            f"{'─'*26}\n"
            f"🎬 মোট ভিডিও : <b>{vids_count}</b> টি | 👍 লাইক : <b>{likes_count}</b> টি"
        )
        webbot.send_message(cid, msg)
    except Exception as e:
        logger.error(f"Error fetching stats: {e}")
        try:
            webbot.send_message(cid, f"❌ ডেটা লোড করতে সমস্যা হয়েছে।\n<code>{html.escape(str(e))}</code>")
        except Exception as send_err:
            logger.error(f"Failed to send error message to {cid}: {send_err}")

# ══════════════════════════════════════════════════
#  চ্যানেল অটো-পোস্ট ওয়ার্কার (Firebase Polling)
# ══════════════════════════════════════════════════

def auto_post_worker():
    logger.info("📡 Auto-post worker thread started...")
    
    if not TELEGRAM_CHANNEL_ID or TELEGRAM_CHANNEL_ID == "@yourchannel" or not FIREBASE_DB_URL:
        logger.warning("⚠️ Channel ID is set to default or not configured. Auto-post disabled.")
        return

    posted_in_session = set()
        
    while True:
        try:
            # প্রতি ১৫ সেকেন্ড পর পর ডাটাবেজ চেক করবে
            time.sleep(15)
            
            clean_db_url = FIREBASE_DB_URL.rstrip('/')
            r = requests.get(f"{clean_db_url}/videos.json", timeout=10)
            if r.status_code != 200:
                continue
                
            videos = r.json() or {}
            if isinstance(videos, dict):
                entries = videos.items()
            elif isinstance(videos, list):
                entries = [(str(idx), item) for idx, item in enumerate(videos) if item is not None]
            else:
                continue
            
            for vid_id, v in entries:
                if not isinstance(v, dict):
                    continue
                vid_key = str(vid_id)
                # যদি ভিডিওটি এখনো চ্যানেলে পোস্ট করা না হয়ে থাকে
                if not v.get("posted") and vid_key not in posted_in_session:
                    raw_title = str(v.get("title") or "No Title")
                    raw_category = str(v.get("category") or "Others")
                    title = html.escape(raw_title)
                    category = html.escape(raw_category)
                    thumb = str(v.get("thumb") or "").strip()
                    
                    # চ্যানেলে পাঠানোর মেসেজ ফরম্যাট
                    caption = (
                        f"🎬 <b>{title}</b>\n\n"
                        f"📂 Category: <b>{category}</b>\n"
                        f"👁️ Views: 0\n\n"
                        f"👉 Watch now inside Telegram! 👇"
                    )
                    
                    # টেলিগ্রাম মিনি অ্যাপ ওপেন লিংক
                    if _STARTAPP_RE.match(vid_key):
                        web_app_url = f"https://t.me/{WEBBOT_USERNAME}/app?startapp={vid_key}"
                    else:
                        web_app_url = f"https://t.me/{WEBBOT_USERNAME}/app"
                    
                    markup = telebot.types.InlineKeyboardMarkup()
                    markup.add(telebot.types.InlineKeyboardButton("🎬 Watch Video", url=web_app_url))
                    
                    msg = None
                    try:
                        if thumb and (thumb.startswith("http://") or thumb.startswith("https://")):
                            msg = webbot.send_photo(TELEGRAM_CHANNEL_ID, thumb, caption=caption, reply_markup=markup)
                        else:
                            msg = webbot.send_message(TELEGRAM_CHANNEL_ID, caption, reply_markup=markup)
                    except Exception as pe:
                        logger.error(f"Send photo failed, attempting text fallback: {pe}")
                        try:
                            msg = webbot.send_message(TELEGRAM_CHANNEL_ID, caption, reply_markup=markup)
                        except Exception as pe2:
                            logger.error(f"Fallback message post failed: {pe2}")
                            
                    if msg:
                        posted_in_session.add(vid_key)
                        # Firebase-এ স্ট্যাটাস পোস্ট আপডেট করা
                        patch_url = f"{clean_db_url}/videos/{quote(vid_key, safe='')}.json"
                        patch_data = {"posted": True, "channel_message_id": msg.message_id}
                        try:
                            pr = requests.patch(patch_url, json=patch_data, timeout=10)
                            if pr.ok:
                                logger.info(f"✅ Video '{raw_title}' ({vid_key}) successfully auto-posted to channel.")
                            else:
                                logger.error(f"⚠️ Video '{raw_title}' ({vid_key}) posted to channel, but Firebase patch failed (HTTP {pr.status_code}).")
                        except Exception as patch_err:
                            logger.error(f"⚠️ Video '{raw_title}' ({vid_key}) posted to channel, but Firebase patch request failed: {patch_err}")
                        
        except Exception as e:
            logger.error(f"Error in auto post worker: {e}")

# ══════════════════════════════════════════════════
#  বট রানার ফাংশন
# ══════════════════════════════════════════════════

def run_bot():
    if not WEBBOT_TOKEN or WEBBOT_TOKEN in ("DUMMY_TOKEN", "0:DUMMY_TOKEN"):
        logger.error("❌ WEBBOT_TOKEN is not set in environment variables! Polling aborted.")
        return
    logger.info("🚀 Web Bot Polling started...")
    # অটো-পোস্টার থ্রেড নিষ্ক্রিয় করা হয়েছে (ইউজারের অনুরোধে)
    # threading.Thread(target=auto_post_worker, daemon=True).start()
    
    while True:
        try:
            webbot.polling(none_stop=True, timeout=60, long_polling_timeout=60)
        except Exception as e:
            logger.error(f"Web Bot Polling error: {e}")
            time.sleep(5)
