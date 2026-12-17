import os
import re
import sys
import time
import threading
import logging
import requests
import importlib.util
from flask import Flask, jsonify

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# Load environment variables from .env file for local development if available
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, ".env"))
    load_dotenv()
except ImportError:
    pass

# Thread placeholders for dynamic status tracking in health check
shortener_thread = None
web_thread = None
approve_thread = None
post_thread = None
bot_states = {
    "shortener_bot": "disabled",
    "web_bot": "disabled",
    "approve_bot": "disabled",
    "post_bot": "disabled",
}

# ══════════════════════════════════════════════════
#  লগিং সেটিংস
# ══════════════════════════════════════════════════
_TOKEN_LOG_RE = re.compile(r"(bot)?\d{6,}:[A-Za-z0-9_-]{30,}")


class _TokenRedactFilter(logging.Filter):
    def filter(self, record):
        try:
            record.msg = _TOKEN_LOG_RE.sub("<token-redacted>", str(record.getMessage()))
            record.args = ()
        except Exception:
            pass
        return True


_log_handlers = [
    logging.FileHandler(os.path.join(BASE_DIR, "main.log"), encoding="utf-8"),
    logging.StreamHandler(),
]
for _h in _log_handlers:
    _h.addFilter(_TokenRedactFilter())

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=_log_handlers
)
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

logger.info("🎬 Initializing Unified Server for Shortener Bot, Web Bot, Approve Bot & Post Bot...")

# ══════════════════════════════════════════════════
#  ডাইনামিক মডিউল ইমপোর্ট (ফোল্ডার নেমে স্পেস থাকার কারণে)
# ══════════════════════════════════════════════════

def load_module_from_path(module_name, file_paths):
    """স্পেসযুক্ত ডিরেক্টরি থেকে পাইথন ফাইল ইমপোর্ট করার জন্য (মাল্টিপল পাথ সাপোর্টসহ)"""
    if isinstance(file_paths, str):
        file_paths = [file_paths]
        
    selected_path = None
    for p in file_paths:
        cand = p if os.path.isabs(p) else os.path.join(BASE_DIR, p)
        if os.path.isfile(cand):
            selected_path = os.path.abspath(cand)
            break
        if os.path.isfile(p):
            selected_path = os.path.abspath(p)
            break
            
    if not selected_path:
        logger.error(f"❌ Failed to find module {module_name} in any of these paths: {file_paths}")
        return None
        
    try:
        spec = importlib.util.spec_from_file_location(module_name, selected_path)
        if spec is None or spec.loader is None:
            logger.error(f"❌ Invalid module spec for {module_name} at {selected_path}")
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        logger.info(f"✅ Successfully loaded module: {module_name} from {selected_path}")
        return module
    except Exception as e:
        sys.modules.pop(module_name, None)
        logger.exception(f"❌ Failed to load module {module_name} from {selected_path}: {e}")
        return None

# 🎨 সব বটের বাটন রঙিন করা (Telegram Bot API "style": primary/success/danger)
try:
    import button_colors
    button_colors.apply()
except Exception as _e:
    logger.warning(f"⚠️ Colorful buttons not enabled: {_e}")

# Shortener Bot, Web Bot, Approve Bot এবং Post Bot মডিউল লোড করা
shortenerbot = load_module_from_path("shortenerbot", ["Shortener bot/shortenerbot.py", "shortener bot/shortenerbot.py"])
webbot = load_module_from_path("webbot", ["Web bot/webbot.py", "web bot/webbot.py"])
approvebot = load_module_from_path("approvebot", [
    "APPROVE/telegram_bot.py",
    "approve/telegram_bot.py",
    "Approve/telegram_bot.py",
    "APPROVE BOT/telegram_bot.py",
    "APPROVE BOT/bot.py",
    "APPROVE/bot.py",
    "approve/bot.py",
    "Approve/bot.py"
])
postbot = load_module_from_path("postbot", [
    "Post bot/postbot.py",
    "POST BOT/postbot.py",
    "post bot/postbot.py",
    "Post Bot/postbot.py",
])

if not any((shortenerbot, webbot, approvebot, postbot)):
    logger.critical("❌ None of the bot modules could be loaded. Exiting.")
    sys.exit(1)

if shortenerbot is None:
    bot_states["shortener_bot"] = "failed"
if webbot is None:
    bot_states["web_bot"] = "failed"

# ══════════════════════════════════════════════════
#  Flask অ্যাপ কনফিগারেশন এবং ব্লুপ্রিন্ট রেজিস্ট্রেশন
# ══════════════════════════════════════════════════

app = Flask(__name__)

# সব বটের Flask রাউটগুলোকে একটি সিঙ্গেল অ্যাপে রেজিস্টার করা
if shortenerbot and hasattr(shortenerbot, "shortener_bp"):
    app.register_blueprint(shortenerbot.shortener_bp)
if webbot and hasattr(webbot, "webbot_bp"):
    app.register_blueprint(webbot.webbot_bp)
if postbot and hasattr(postbot, "postbot_bp"):
    app.register_blueprint(postbot.postbot_bp)

# রুট লেভেল হেলথ চেক রাউট
def _get_bot_status(name, thread):
    if thread is not None:
        return "running" if thread.is_alive() else "stopped"
    return bot_states.get(name, "disabled")

@app.route('/global_health', methods=['GET'])
def global_health():
    status_shortener = _get_bot_status("shortener_bot", shortener_thread)
    status_web = _get_bot_status("web_bot", web_thread)
    status_approve = _get_bot_status("approve_bot", approve_thread)
    status_post = _get_bot_status("post_bot", post_thread)
    statuses = (status_shortener, status_web, status_approve, status_post)
    
    is_healthy = any(s == "running" for s in statuses) and not any(s in ("stopped", "failed") for s in statuses)
    
    return jsonify({
        "status": "healthy" if is_healthy else "degraded",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "bots": {
            "shortener_bot": status_shortener,
            "web_bot": status_web,
            "approve_bot": status_approve,
            "post_bot": status_post
        }
    })

# ══════════════════════════════════════════════════
#  রেন্ডার কিপ-অ্যালাইভ (Render Keep-Alive)
# ══════════════════════════════════════════════════

try:
    PORT = int(os.environ.get('PORT') or 8080)
except ValueError:
    logger.warning("⚠️ Invalid PORT env value; falling back to 8080.")
    PORT = 8080

def keep_alive_worker():
    """রেন্ডার ফ্রি হোস্টিং স্লিপিং এড়াতে প্রতি ১০ মিনিটে সেলফ-পিং করবে"""
    time.sleep(20) # সার্ভার বুট হওয়ার জন্য অপেক্ষা
    
    # রেন্ডার স্বয়ংক্রিয়ভাবে RENDER_EXTERNAL_URL ভেরিয়েবল প্রদান করে
    external_url = (os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
    ping_url = f"{external_url}/global_health" if external_url else f"http://localhost:{PORT}/global_health"
    
    logger.info(f"🔄 Keep-Alive ping worker active. Target: {ping_url}")
    
    while True:
        try:
            # ১০ মিনিট (৬০০ সেকেন্ড) পর পর পিং করবে
            r = requests.get(ping_url, timeout=10)
            if r.status_code == 200:
                logger.info("💓 Self keep-alive ping sent successfully.")
            else:
                logger.warning(f"⚠️ Self-ping status code: {r.status_code}")
        except Exception as e:
            logger.warning(f"⚠️ Self keep-alive ping failed: {e}")
        time.sleep(600)

# ══════════════════════════════════════════════════
#  মেন রানার
# ══════════════════════════════════════════════════

def _run_bot_safely(label, target_fn):
    try:
        target_fn()
    except Exception as e:
        logger.exception(f"❌ {label} polling thread crashed: {e}")

if __name__ == "__main__":
    logger.info("🤖 Starting Telegram Bot polling threads...")
    
    shortener_token = (os.environ.get("SHORTENER_BOT_TOKEN") or os.environ.get("BOT_TOKEN") or "").strip()
    web_token = (os.environ.get("WEBBOT_TOKEN") or "").strip()
    approve_token = (os.environ.get("APPROVE_BOT_TOKEN") or "").strip()
    post_token = (os.environ.get("POST_BOT_TOKEN") or "").strip()

    # ১. শর্টনার বটের পোলিং থ্রেড চালু করা
    if shortener_token:
        if shortenerbot and hasattr(shortenerbot, "run_bot"):
            shortener_thread = threading.Thread(
                target=_run_bot_safely, args=("Shortener Bot", shortenerbot.run_bot), daemon=True
            )
            shortener_thread.start()
            bot_states["shortener_bot"] = "running"
            logger.info("👉 Shortener Bot thread started.")
        else:
            bot_states["shortener_bot"] = "failed"
            logger.error("❌ Shortener Bot token is set, but module failed to load!")
    else:
        logger.warning("⚠️ SHORTENER_BOT_TOKEN / BOT_TOKEN is not set!")
    
    # ২. ওয়েব বটের পোলিং থ্রেড চালু করা (টোকেন থাকলে এবং তা ভিন্ন হলে)
    if web_token and web_token != shortener_token:
        if webbot and hasattr(webbot, "run_bot"):
            web_thread = threading.Thread(
                target=_run_bot_safely, args=("Web Bot", webbot.run_bot), daemon=True
            )
            web_thread.start()
            bot_states["web_bot"] = "running"
            logger.info("👉 Web Bot thread started.")
        else:
            bot_states["web_bot"] = "failed"
            logger.error("❌ Web Bot token is set, but module failed to load!")
    else:
        logger.info("ℹ️ Web Bot token is not configured or same as Shortener Bot. Separate polling skipped.")
    
    # ৩. অ্যাপ্রুভ বটের পোলিং থ্রেড চালু করা (টোকেন থাকলে এবং তা ভিন্ন হলে)
    if approve_token and approve_token != shortener_token and approve_token != web_token:
        if approvebot and hasattr(approvebot, "run_bot"):
            approve_thread = threading.Thread(
                target=_run_bot_safely, args=("Approve Bot", approvebot.run_bot), daemon=True
            )
            approve_thread.start()
            bot_states["approve_bot"] = "running"
            logger.info("👉 Approve Bot thread started.")
        else:
            bot_states["approve_bot"] = "failed"
            logger.error("❌ Approve Bot token is set, but module failed to load!")
    else:
        logger.info("ℹ️ Approve Bot token is not configured or same as Shortener/Web Bot. Separate polling skipped.")
    
    # ৪. পোস্ট বটের পোলিং + শিডিউলার থ্রেড চালু করা (টোকেন থাকলে এবং তা ভিন্ন হলে)
    if post_token and post_token not in (shortener_token, web_token, approve_token):
        if postbot and hasattr(postbot, "run_bot"):
            post_thread = threading.Thread(
                target=_run_bot_safely, args=("Post Bot", postbot.run_bot), daemon=True
            )
            post_thread.start()
            bot_states["post_bot"] = "running"
            logger.info("👉 Post Bot thread started.")
        else:
            bot_states["post_bot"] = "failed"
            logger.error("❌ Post Bot token is set, but module failed to load!")
    else:
        logger.info("ℹ️ Post Bot token is not configured or same as another bot. Separate polling skipped.")
    
    # ৫. সেলফ কিপ-অ্যালাইভ থ্রেড চালু করা
    threading.Thread(target=keep_alive_worker, daemon=True).start()
    
    # ৬. Flask ওয়েব সার্ভার চালু করা ( Render এর রিকোয়েস্ট এক্সেপ্ট করার জন্য)
    logger.info(f"🚀 Starting Unified Flask server on port {PORT}...")
    app.run(host='0.0.0.0', port=PORT, debug=False)
