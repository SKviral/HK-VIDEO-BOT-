"""
Post Bot — Unified Server Module
================================
Multi-channel Link + Media poster & interval scheduler bot.
- Uses shared MONGO_URL with isolated `postbot_*` collections (channels & settings
  stay completely separate from Shortener Bot and Approve Bot).
- Uses dedicated POST_BOT_TOKEN (never conflicts with other bots).
- Automatically reuses MAIN_ADMIN_ID / SUPER_ADMIN_IDS (or optional POST_BOT_ADMIN_ID).
- Exposes `postbot_bp` (Flask Blueprint) and `run_bot()` (polling + scheduler) for `main.py`.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
import traceback

from flask import Blueprint, jsonify

POST_BOT_DIR = os.path.dirname(os.path.abspath(__file__))
if POST_BOT_DIR not in sys.path:
    sys.path.insert(0, POST_BOT_DIR)

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from postbot_lib import config, db, telegram_api
from postbot_lib.handlers import handle_update, process_due_schedules

if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
logger = logging.getLogger("PostBot")

postbot_bp = Blueprint("postbot", __name__)

_scheduler_started = False
_scheduler_lock = threading.Lock()


def _scheduler_loop() -> None:
    """Check due scheduled posts every 30 seconds in the background."""
    logger.info("⏰ Post Bot background scheduler loop active (every 30s).")
    while True:
        try:
            summary = process_due_schedules()
            if summary.get("count"):
                logger.info(f"📅 Post Bot scheduler posted: {summary}")
        except Exception:
            logger.error("Post Bot scheduler error:\n%s", traceback.format_exc())
        time.sleep(30)


def _start_scheduler_once() -> None:
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True
        threading.Thread(target=_scheduler_loop, daemon=True, name="PostBotScheduler").start()


@postbot_bp.route("/postbot/health", methods=["GET"])
def postbot_health():
    return jsonify({
        "status": "ok",
        "bot": "post_bot",
        "configured": bool(config.get_bot_token()),
        "storage": "mongodb" if db.USING_MONGO else "sqlite",
    })


@postbot_bp.route("/postbot/cron", methods=["GET", "POST"])
def postbot_cron():
    if not config.get_bot_token():
        return jsonify({"ok": False, "error": "POST_BOT_TOKEN not configured"}), 503
    try:
        db.init_db()
        summary = process_due_schedules()
        return jsonify(summary)
    except Exception:
        logger.error("Post Bot cron error:\n%s", traceback.format_exc())
        return jsonify({"ok": False, "error": "cron failed"}), 500


def run_bot() -> None:
    """Entry point called by main.py inside a daemon thread (or standalone)."""
    token = config.get_bot_token()
    if not token:
        logger.warning("⚠️ POST_BOT_TOKEN is not set. Post Bot skipped.")
        return

    db.init_db()
    logger.info(
        f"🚀 Starting Post Bot (admins={config.get_admin_ids()}, storage={'mongodb' if db.USING_MONGO else 'sqlite'})..."
    )

    # Clear any old webhook (e.g. from previous Vercel/standalone deploy) so polling works cleanly
    try:
        telegram_api.delete_webhook(drop_pending_updates=False)
    except Exception as e:
        logger.warning(f"⚠️ Post Bot deleteWebhook warning: {e}")

    _start_scheduler_once()

    offset = None
    allowed_updates = ["message", "callback_query", "my_chat_member"]
    logger.info("✅ Post Bot polling started.")

    while True:
        try:
            resp = telegram_api.get_updates(
                offset=offset,
                timeout=30,
                allowed_updates=allowed_updates,
            )
            if not resp.get("ok"):
                err_code = resp.get("error_code")
                desc = str(resp.get("description") or "unknown error")
                if err_code == 409:
                    logger.warning(
                        "⚠️ Post Bot 409 Conflict (আরেকটি ইনস্ট্যান্স পোলিং করছে — ৫ সেকেন্ড পর আবার চেষ্টা হবে)"
                    )
                    time.sleep(5)
                elif err_code == 401:
                    logger.error("❌ Post Bot 401 Unauthorized — POST_BOT_TOKEN চেক করুন!")
                    time.sleep(30)
                else:
                    logger.warning(f"⚠️ Post Bot getUpdates failed ({err_code}): {desc}")
                    time.sleep(4)
                continue

            updates = resp.get("result") or []
            for upd in updates:
                upd_id = upd.get("update_id")
                if upd_id is not None:
                    offset = max(offset or 0, int(upd_id) + 1)
                try:
                    handle_update(upd)
                except Exception:
                    logger.error("Post Bot update handler error:\n%s", traceback.format_exc())
        except Exception:
            logger.error("Post Bot polling loop error:\n%s", traceback.format_exc())
            time.sleep(5)


if __name__ == "__main__":
    run_bot()
