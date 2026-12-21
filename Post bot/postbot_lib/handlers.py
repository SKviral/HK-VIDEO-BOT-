from __future__ import annotations

import logging
import math
import re
import threading
import time
from datetime import datetime
from typing import Optional

from postbot_lib.config import get_admin_ids
from postbot_lib import db
from postbot_lib.telegram_api import (
    send_message,
    send_photo,
    send_animation,
    send_video,
    get_chat_title,
    answer_callback_query,
    inline_keyboard,
)

logger = logging.getLogger("PostBot")

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_cron_lock = threading.Lock()


def is_admin(user_id) -> bool:
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    return uid in get_admin_ids()


def _safe_int(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def get_order_mode() -> str:
    return db.get_setting("order_mode", "link_first")


def order_label(mode: str) -> str:
    return "মিডিয়া ➜ লিংক" if mode == "media_first" else "লিংক ➜ মিডিয়া"


def is_silent_mode() -> bool:
    return db.get_setting("silent_mode", "off") == "on"


def silent_label(enabled: bool) -> str:
    return "চালু 🔕" if enabled else "বন্ধ 🔔"


def format_interval(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} মিনিট"
    hours, rem = divmod(minutes, 60)
    if rem == 0:
        return f"{hours} ঘন্টা"
    return f"{hours} ঘন্টা {rem} মিনিট"


def parse_interval_minutes(raw: str) -> Optional[int]:
    """Parse user input like '60', '30m', '2h', '1.5h', '২ ঘন্টা', '৪৫ মিনিট' into integer minutes."""
    s = raw.strip().lower().translate(_BN_DIGITS)
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours|ঘন্টা|ঘণ্টা|m|min|mins|minute|minutes|মিনিট)?$", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2) or "m"
    if unit in ("h", "hr", "hrs", "hour", "hours", "ঘন্টা", "ঘণ্টা"):
        mins = int(round(val * 60))
    else:
        mins = int(round(val))
    return mins if mins >= 1 else None


def build_main_menu(settings: dict = None) -> dict:
    s = settings if settings is not None else db.get_settings()
    mode = s.get("order_mode", "link_first")
    silent = s.get("silent_mode", "off") == "on"
    total_q = db.count_total_pending_scheduled_posts()
    q_label = f"📥 কিউ ম্যানেজার ({total_q})" if total_q > 0 else "📥 কিউ ম্যানেজার"
    return inline_keyboard([
        [{"text": "➕ চ্যানেল যোগ", "callback_data": "add_channel", "style": "success"},
         {"text": "➖ চ্যানেল বাদ", "callback_data": "remove_channel", "style": "danger"}],
        [{"text": "📋 চ্যানেল লিস্ট", "callback_data": "list_channels", "style": "primary"},
         {"text": "📁 ক্যাটাগরি", "callback_data": "manage_categories", "style": "primary"}],
        [{"text": "⏰ শিডিউল পোস্ট", "callback_data": "schedule_menu", "style": "success"},
         {"text": q_label, "callback_data": "queue_manager", "style": "primary"}],
        [{"text": "📊 পোস্ট অ্যানালিটিক্স", "callback_data": "analytics_menu", "style": "success"}],
        [{"text": "✏️ হেডার সেট", "callback_data": "set_header", "style": "primary"},
         {"text": "✏️ ফুটার সেট", "callback_data": "set_footer", "style": "primary"}],
        [{"text": "👁 হেডার/ফুটার দেখাও", "callback_data": "view_hf", "style": "success"}],
        [{"text": f"🔄 অর্ডার: {order_label(mode)}", "callback_data": "toggle_order", "style": "primary"}],
        [{"text": f"🔕 সাইলেন্ট মোড: {silent_label(silent)}", "callback_data": "toggle_silent",
          "style": "success" if silent else "danger"}],
        [{"text": "❓ সাহায্য", "callback_data": "help", "style": "primary"}],
    ])


VIDEO_CONFIRM = inline_keyboard([
    [{"text": "✅ পোস্ট করো", "callback_data": "confirm_video", "style": "success"},
     {"text": "❌ বাতিল", "callback_data": "cancel_video", "style": "danger"}],
])


def help_text(settings: dict = None) -> str:
    s = settings if settings is not None else db.get_settings()
    mode = s.get("order_mode", "link_first")
    silent = s.get("silent_mode", "off") == "on"
    if mode == "link_first":
        steps = "১. আগে লিংক পাঠাও\n২. তারপর ছবি, GIF অথবা ভিডিও পাঠাও"
    else:
        steps = "১. আগে ছবি, GIF অথবা ভিডিও পাঠাও\n২. তারপর লিংক পাঠাও"
    return (
        f"বর্তমান মোড: {order_label(mode)}\n"
        f"সাইলেন্ট মোড: {silent_label(silent)}\n\n"
        "ব্যবহার:\n" + steps + "\n"
        "   - ক্যাটাগরি যোগ করা থাকলে পোস্ট করার আগে ক্যাটাগরি সিলেক্ট করতে পারবে\n"
        "   - '⏰ শিডিউল পোস্ট' থেকে নির্দিষ্ট চ্যানেলে অনেকগুলো পোস্ট কিউ করে টাইম পরপর অটো পোস্ট করতে পারবে\n"
        "   - '📥 কিউ ম্যানেজার' থেকে সব কিউ পোস্ট দেখা, প্রিভিউ, সবার আগে আনা ও ডিলিট করা যাবে\n"
        "   - '📊 পোস্ট অ্যানালিটিক্স' থেকে আজ, গতকাল, ৭ দিন, ৩০ দিন ও মোট সফল পোস্টের হিসাব দেখা যাবে\n\n"
        "মেনু থেকে অর্ডার, সাইলেন্ট মোড, ক্যাটাগরি, শিডিউল, কিউ, অ্যানালিটিক্স, চ্যানেল, হেডার ও ফুটার ম্যানেজ করতে পারো।"
    )


def build_caption(link: str, settings: dict = None) -> str:
    s = settings if settings is not None else db.get_settings()
    header = s.get("header", "")
    footer = s.get("footer", "")
    parts = [p for p in [header, link, footer] if p]
    return "\n\n".join(parts)


def send_single_post(channel_id: str, file_id: Optional[str], link: str, media_type: str, settings: dict = None) -> dict:
    s = settings if settings is not None else db.get_settings()
    caption = build_caption(link or "", settings=s)
    silent = s.get("silent_mode", "off") == "on"
    if media_type == "text" or not file_id:
        return send_message(channel_id, caption, disable_notification=silent)
    sender = {"photo": send_photo, "animation": send_animation, "video": send_video}.get(media_type)
    if not sender:
        return send_message(channel_id, caption, disable_notification=silent)
    return sender(channel_id, file_id, caption, disable_notification=silent)


def resolve_channel_name(channel_or_id) -> str:
    """Return the channel's title, fetching and caching it via Telegram getChat if missing."""
    if isinstance(channel_or_id, dict):
        cid = str(channel_or_id["chat_id"])
        title = (channel_or_id.get("title") or "").strip()
    else:
        cid = str(channel_or_id)
        row = db.get_channel(cid)
        title = (row.get("title") or "").strip() if row else ""

    if not title:
        fetched = get_chat_title(cid)
        if fetched:
            db.update_channel_title(cid, fetched)
            title = fetched

    return title or cid


def post_to_channels(admin_chat_id, file_id: str, link: str, media_type: str, category: Optional[str] = None) -> None:
    channels = db.list_channels(category=category)
    if not channels:
        if category:
            send_message(admin_chat_id, f"📁 {category} ক্যাটাগরিতে কোনো চ্যানেল যোগ করা নেই।")
        else:
            send_message(admin_chat_id, "কোনো চ্যানেল যোগ করা নেই। মেনু থেকে চ্যানেল যোগ করো।")
        return

    settings = db.get_settings()
    silent = settings.get("silent_mode", "off") == "on"
    sent, failed = 0, []
    for ch in channels:
        result = send_single_post(ch["chat_id"], file_id, link, media_type, settings=settings)
        ok = bool(result.get("ok"))
        db.record_post_event(ch["chat_id"], source="direct", media_type=media_type, ok=ok)
        if ok:
            sent += 1
        else:
            logger.warning(
                f"PostBot failed to post to channel {ch['chat_id']}: {result.get('description') or result}"
            )
            failed.append(resolve_channel_name(ch))

    cat_part = f" (📁 {category})" if category else ""
    silent_part = " [সাইলেন্ট 🔕]" if silent else ""
    summary = f"পোস্ট করা হয়েছে {sent} চ্যানেলে{cat_part}{silent_part} ✅"
    if failed:
        summary += f"\nব্যর্থ: {', '.join(failed)}"
    send_message(admin_chat_id, summary)


def process_due_schedules() -> dict:
    """Called by background scheduler or /postbot/cron to publish 1 queued post per due (channel, category)."""
    with _cron_lock:
        db.recover_stale_processing_posts(600)
        due = db.get_due_schedules()
        settings = db.get_settings()
        silent = settings.get("silent_mode", "off") == "on"
        processed = []
        for sched in due:
            ch_id = sched["channel_id"]
            cat = sched.get("category") or db.DEFAULT_CATEGORY
            post = db.claim_next_scheduled_post(ch_id, category=cat)
            if not post:
                continue
            mtype = post.get("media_type") or "photo"
            result = send_single_post(
                ch_id,
                post.get("file_id"),
                post.get("link") or "",
                mtype,
                settings=settings,
            )
            ok = bool(result.get("ok"))
            db.record_post_event(ch_id, source="scheduled", media_type=mtype, ok=ok)
            if not ok:
                logger.warning(
                    f"PostBot scheduled post #{post['id']} failed for channel {ch_id} [{cat}]: {result.get('description') or result}"
                )
            db.mark_scheduled_post_done(post["id"], ch_id, ok=ok, category=cat, is_manual=False)
            processed.append({"channel_id": ch_id, "category": cat, "post_id": post["id"], "ok": ok, "silent": silent})
        return {"ok": True, "count": len(processed), "silent": silent, "processed": processed}


def build_post_category_keyboard() -> dict:
    categories = db.list_categories()
    all_channels = db.list_channels()
    counts = {}
    for ch in all_channels:
        cat = ch.get("category") or db.DEFAULT_CATEGORY
        counts[cat] = counts.get(cat, 0) + 1

    rows = [
        [{"text": f"📢 সব চ্যানেলে পোস্ট করো ({len(all_channels)})", "callback_data": "post_cat:all", "style": "success"}]
    ]
    for cat in categories:
        cnt = counts.get(cat["name"], 0)
        rows.append([{"text": f"📁 {cat['name']} ({cnt})", "callback_data": f"post_cat:{cat['id']}", "style": "primary"}])

    default_cnt = counts.get(db.DEFAULT_CATEGORY, 0)
    if default_cnt > 0:
        rows.append([{"text": f"📁 {db.DEFAULT_CATEGORY} ({default_cnt})", "callback_data": "post_cat:0", "style": "primary"}])

    rows.append([{"text": "❌ বাতিল", "callback_data": "cancel_video", "style": "danger"}])
    return inline_keyboard(rows)


def finalize_post(chat_id, link: str, file_id: str, media_type: str) -> None:
    """Both link and media are known — ask category if categories exist, otherwise post/confirm."""
    categories = db.list_categories()
    if categories:
        prompt = "কোন ক্যাটাগরিতে ভিডিও পোস্ট করবো?" if media_type == "video" else "কোন ক্যাটাগরিতে পোস্ট করবো?"
        send_message(chat_id, prompt, reply_markup=build_post_category_keyboard())
        return

    if media_type == "video":
        send_message(chat_id, "ভিডিও থাম্বেইল হিসেবে পোস্ট করবো?", reply_markup=VIDEO_CONFIRM)
    else:
        post_to_channels(chat_id, file_id, link, media_type)
        db.clear_pending(chat_id)


def show_channels(chat_id) -> None:
    channels = db.list_channels()
    if not channels:
        send_message(chat_id, "কোনো চ্যানেল যোগ করা হয়নি।")
        return

    grouped = {}
    for c in channels:
        cat = c.get("category") or db.DEFAULT_CATEGORY
        grouped.setdefault(cat, []).append(c)

    blocks = []
    for cat, items in grouped.items():
        lines = [f"📁 {cat}:"]
        for c in items:
            name = resolve_channel_name(c)
            lines.append(f"  • 📢 {name}")
        blocks.append("\n".join(lines))

    send_message(chat_id, "যুক্ত চ্যানেলসমূহ:\n\n" + "\n\n".join(blocks))


def show_remove_channel_menu(chat_id) -> None:
    channels = db.list_channels()
    if not channels:
        send_message(chat_id, "বাদ দেওয়ার মতো কোনো চ্যানেল যোগ করা নেই।", reply_markup=build_main_menu())
        return

    rows = []
    for c in channels:
        name = resolve_channel_name(c)
        rows.append([{"text": f"🗑️ {name}", "callback_data": f"rm_ch:{c['chat_id']}", "style": "danger"}])
    rows.append([{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}])
    send_message(chat_id, "যে চ্যানেলটি বাদ দিতে চাও তা সিলেক্ট করো:", reply_markup=inline_keyboard(rows))


def show_categories_menu(chat_id) -> None:
    categories = db.list_categories()
    all_channels = db.list_channels()
    counts = {}
    for ch in all_channels:
        cat = ch.get("category") or db.DEFAULT_CATEGORY
        counts[cat] = counts.get(cat, 0) + 1

    if categories:
        lines = [f"📁 {c['name']} ({counts.get(c['name'], 0)}টি চ্যানেল)" for c in categories]
        text = "ক্যাটাগরি লিস্ট:\n" + "\n".join(lines)
    else:
        text = "এখনো কোনো ক্যাটাগরি তৈরি করা হয়নি।"

    default_cnt = counts.get(db.DEFAULT_CATEGORY, 0)
    if default_cnt > 0:
        text += f"\n\n📁 {db.DEFAULT_CATEGORY}: {default_cnt}টি চ্যানেল"

    rows = [
        [{"text": "➕ চ্যানেল ক্যাটাগরি যোগ", "callback_data": "add_category", "style": "success"}],
        [{"text": "🏷️ শিডিউল ক্যাটাগরি যোগ (চ্যানেল অনুযায়ী)", "callback_data": "sc_new_pick", "style": "success"}],
    ]
    if categories:
        rows.append([{"text": "➖ ক্যাটাগরি মুছুন", "callback_data": "delete_category_menu", "style": "danger"}])
    rows.append([{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}])

    send_message(chat_id, text, reply_markup=inline_keyboard(rows))


def show_add_channel_category_picker(chat_id) -> None:
    categories = db.list_categories()
    rows = []
    for cat in categories:
        rows.append([{"text": f"📁 {cat['name']}", "callback_data": f"pick_add_cat:{cat['id']}", "style": "primary"}])
    rows.append([{"text": f"📁 {db.DEFAULT_CATEGORY} (ক্যাটাগরি ছাড়া)", "callback_data": "pick_add_cat:0", "style": "primary"}])
    rows.append([{"text": "➕ নতুন ক্যাটাগরি তৈরি", "callback_data": "add_category", "style": "success"}])
    rows.append([{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}])

    send_message(chat_id, "নতুন চ্যানেলটি কোন ক্যাটাগরিতে যোগ করতে চাও?", reply_markup=inline_keyboard(rows))


def show_auto_save_category_picker(chat_id, ch_id: str) -> None:
    detected = db.get_detected_channel(ch_id)
    title = detected.get("title") if detected else ""
    label = f"{title} ({ch_id})" if title else ch_id

    categories = db.list_categories()
    rows = []
    for cat in categories:
        rows.append([{"text": f"📁 {cat['name']}", "callback_data": f"auto_cat:{cat['id']}:{ch_id}", "style": "primary"}])
    rows.append([{"text": f"📁 {db.DEFAULT_CATEGORY} (ক্যাটাগরি ছাড়া)", "callback_data": f"auto_cat:0:{ch_id}", "style": "primary"}])
    rows.append([{"text": "❌ বাতিল", "callback_data": f"auto_ignore_ch:{ch_id}", "style": "danger"}])

    send_message(
        chat_id,
        f"চ্যানেলটি ({label}) কোন ক্যাটাগরিতে সেভ করতে চাও?",
        reply_markup=inline_keyboard(rows),
    )


def handle_my_chat_member(mcm: dict) -> None:
    """Auto-notify admin(s) when the bot is promoted to admin in a channel."""
    admin_ids = get_admin_ids()
    if not admin_ids:
        return
    chat = mcm.get("chat") or {}
    if chat.get("type") != "channel":
        return

    old_status = (mcm.get("old_chat_member") or {}).get("status")
    new_status = (mcm.get("new_chat_member") or {}).get("status")
    if new_status != "administrator" or old_status == "administrator":
        return

    ch_id = str(chat["id"])
    title = chat.get("title") or ""
    db.save_detected_channel(ch_id, title)

    kb = inline_keyboard([
        [{"text": "✅ সেভ করো", "callback_data": f"auto_save_ch:{ch_id}", "style": "success"},
         {"text": "❌ বাদ দাও", "callback_data": f"auto_ignore_ch:{ch_id}", "style": "danger"}],
    ])
    for admin_id in admin_ids:
        send_message(
            admin_id,
            f"📢 আমাকে নতুন একটি চ্যানেলে Admin করা হয়েছে!\n\n"
            f"📌 নাম: {title or '(নাম নেই)'}\n"
            f"🆔 ID: {ch_id}\n\n"
            "আপনি কি এই চ্যানেলটি বটে সেভ করতে চান?",
            reply_markup=kb,
        )


def _cat_display(cat_name: str) -> str:
    return f"{db.DEFAULT_CATEGORY} (ডিফল্ট)" if cat_name == db.DEFAULT_CATEGORY else cat_name


def _resolve_sched_cat(channel_id: str, cat_id: int) -> tuple[int, Optional[str]]:
    cid_i = int(cat_id or 0)
    if cid_i == 0:
        return 0, db.DEFAULT_CATEGORY
    cat = db.get_schedule_category_by_id(cid_i)
    if not cat or str(cat.get("channel_id")) != str(channel_id):
        return 0, None
    return int(cat["id"]), cat["name"]


def show_add_sched_cat_channel_picker(chat_id) -> None:
    channels = db.list_channels()
    if not channels:
        send_message(chat_id, "কোনো চ্যানেল যোগ করা নেই। আগে মেনু থেকে চ্যানেল যোগ করো।", reply_markup=build_main_menu())
        return

    rows = []
    for ch in channels:
        cid = ch["chat_id"]
        cname = resolve_channel_name(ch)
        custom_cnt = len(db.list_schedule_categories(cid))
        rows.append([{"text": f"📢 {cname} ({custom_cnt + 1}টি ক্যাটাগরি)", "callback_data": f"sc_new:{cid}", "style": "primary"}])
    rows.append([
        {"text": "🔙 শিডিউল মেনু", "callback_data": "schedule_menu", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(
        chat_id,
        "🏷️ কোন চ্যানেলের জন্য নতুন শিডিউল ক্যাটাগরি যোগ করতে চাও তা সিলেক্ট করো:",
        reply_markup=inline_keyboard(rows),
    )


def show_schedule_menu(chat_id) -> None:
    channels = db.list_channels()
    if not channels:
        send_message(chat_id, "কোনো চ্যানেল যোগ করা নেই। আগে মেনু থেকে চ্যানেল যোগ করো।", reply_markup=build_main_menu())
        return

    all_scheds = db.list_all_schedules()
    counts = db.count_pending_scheduled_posts()
    scheds_by_ch: dict[str, list] = {}
    for s in all_scheds:
        scheds_by_ch.setdefault(s["channel_id"], []).append(s)

    rows = []
    for ch in channels:
        cid = ch["chat_id"]
        cname = resolve_channel_name(ch)
        cnt = counts.get(cid, 0)
        ch_scheds = scheds_by_ch.get(cid, [])
        active_c = sum(1 for sc in ch_scheds if sc.get("is_active"))
        total_cats = 1 + len(db.list_schedule_categories(cid))
        if active_c > 0:
            info = f"{cnt}টি | {active_c}/{total_cats} চালু ▶️"
            btn_style = "success"
        elif ch_scheds:
            info = f"{cnt}টি | সব বিরতি ⏸️"
            btn_style = "primary"
        else:
            info = f"{cnt}টি | {total_cats} ক্যাটাগরি"
            btn_style = "primary"
        label = f"📢 {cname} ({info})"
        rows.append([{"text": label, "callback_data": f"sc_ch:{cid}", "style": btn_style}])

    rows.append([{"text": "➕ নতুন শিডিউল ক্যাটাগরি যোগ", "callback_data": "sc_new_pick", "style": "success"}])
    rows.append([
        {"text": "📥 কিউ ম্যানেজার", "callback_data": "queue_manager", "style": "primary"},
        {"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(
        chat_id,
        "⏰ শিডিউল পোস্ট — যে চ্যানেলে শিডিউল পোস্ট বা ক্যাটাগরি ম্যানেজ করতে চাও তা সিলেক্ট করো:",
        reply_markup=inline_keyboard(rows),
    )


def show_channel_schedule_categories(chat_id, channel_id: str) -> None:
    ch_name = resolve_channel_name(channel_id)
    custom_cats = db.list_schedule_categories(channel_id)
    counts_by_cat = db.count_pending_by_category(channel_id)
    sched_map = db.get_channel_schedules_map(channel_id)

    all_cats = [{"id": 0, "name": db.DEFAULT_CATEGORY}] + custom_cats
    total_q = sum(counts_by_cat.values())
    active_cnt = sum(1 for sc in sched_map.values() if sc.get("is_active"))
    paused_cnt = sum(1 for sc in sched_map.values() if not sc.get("is_active"))

    lines = [
        f"⏰ শিডিউল ক্যাটাগরি — 📢 {ch_name}\n",
        f"📦 মোট কিউ পোস্ট: {total_q} টি",
        f"🏷️ মোট ক্যাটাগরি: {len(all_cats)} টি (▶️ চালু: {active_cnt} | ⏸️ বিরতি: {paused_cnt})\n",
        "পোস্ট যোগ, টাইম সেট বা অটো পোস্ট অন/অফ করতে নিচ থেকে ক্যাটাগরি সিলেক্ট করো:",
    ]

    rows = []
    for cat in all_cats:
        cname = cat["name"]
        cid_num = int(cat["id"])
        cnt = counts_by_cat.get(cname, 0)
        sc = sched_map.get(cname)
        if sc:
            icon = "▶️" if sc["is_active"] else "⏸️"
            eta = _format_eta(sc.get("next_run_at"), sc["is_active"]) if cnt > 0 else "খালি"
            meta = f"{cnt}টি | {format_interval(sc['interval_minutes'])} {icon}"
            if cnt > 0 and sc["is_active"]:
                lines.append(f"• 🏷️ {_cat_display(cname)}: {cnt}টি ({eta})")
            elif cnt > 0:
                lines.append(f"• 🏷️ {_cat_display(cname)}: {cnt}টি (বিরতিতে ⏸️)")
            style = "success" if sc["is_active"] else "primary"
        else:
            meta = f"{cnt}টি | টাইম নেই"
            if cnt > 0:
                lines.append(f"• 🏷️ {_cat_display(cname)}: {cnt}টি (টাইম সেট নেই)")
            style = "primary"
        rows.append([{"text": f"🏷️ {_cat_display(cname)} ({meta})", "callback_data": f"sc_cat:{channel_id}:{cid_num}", "style": style}])

    cat_ctrl = [{"text": "➕ নতুন ক্যাটাগরি যোগ", "callback_data": f"sc_new:{channel_id}", "style": "success"}]
    if custom_cats:
        cat_ctrl.append({"text": "➖ ক্যাটাগরি মুছুন", "callback_data": f"sc_delm:{channel_id}", "style": "danger"})
    rows.append(cat_ctrl)

    if sched_map:
        rows.append([
            {"text": "▶️ সব চালু", "callback_data": f"sc_all_on:{channel_id}", "style": "success"},
            {"text": "⏸️ সব বিরতি", "callback_data": f"sc_all_off:{channel_id}", "style": "danger"},
        ])

    rows.append([
        {"text": "🔙 চ্যানেল লিস্ট", "callback_data": "schedule_menu", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_channel_schedule_dashboard(chat_id, channel_id: str, cat_id: int = 0) -> None:
    resolved_id, cat_name = _resolve_sched_cat(channel_id, cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_channel_schedule_categories(chat_id, channel_id)
        return

    sched = db.get_channel_schedule(channel_id, category=cat_name)
    pending_cnt = db.count_pending_scheduled_posts(channel_id, category=cat_name)
    ch_name = resolve_channel_name(channel_id)

    if sched:
        interval_txt = format_interval(sched["interval_minutes"])
        is_active = bool(sched["is_active"])
        status_txt = "চালু ✅" if is_active else "বিরতি ⏸️"
        eta_txt = _format_eta(sched.get("next_run_at"), is_active) if pending_cnt > 0 else "কিউ খালি"
        toggle_btn_text = "⏸️ অটো পোস্ট বন্ধ করো" if is_active else "▶️ অটো পোস্ট চালু করো"
        toggle_btn_style = "danger" if is_active else "success"
    else:
        interval_txt = "সেট করা হয়নি"
        status_txt = "বন্ধ ⏸️"
        eta_txt = "টাইম সেট নেই"
        toggle_btn_text = "▶️ চালু করো (ডিফল্ট ১ ঘন্টা)"
        toggle_btn_style = "success"

    text = (
        f"⏰ শিডিউল ড্যাশবোর্ড\n\n"
        f"📢 চ্যানেল: {ch_name}\n"
        f"🏷️ ক্যাটাগরি: {_cat_display(cat_name)}\n"
        f"📥 কিউতে থাকা পোস্ট: {pending_cnt} টি\n"
        f"⏱️ ইন্টারভাল টাইম: {interval_txt}\n"
        f"📌 স্ট্যাটাস: {status_txt}\n"
        f"🕒 পরবর্তী পোস্ট: {eta_txt}\n\n"
        "এই ক্যাটাগরিতে আলাদা করে পোস্ট যোগ, টাইম সেট এবং নিজের ইচ্ছামতো অটো পোস্ট অন/অফ করতে পারো।"
    )
    rows = [
        [{"text": "📥 পোস্ট যোগ করো (কিউ মোড)", "callback_data": f"sc_add:{channel_id}:{resolved_id}", "style": "success"}],
        [{"text": "⏱️ টাইম সেট করো", "callback_data": f"sc_time:{channel_id}:{resolved_id}", "style": "primary"}],
        [{"text": toggle_btn_text, "callback_data": f"sc_tog:{channel_id}:{resolved_id}", "style": toggle_btn_style}],
    ]
    if pending_cnt > 0:
        rows.append([{"text": f"📋 কিউ পোস্ট দেখো ও ম্যানেজ ({pending_cnt})", "callback_data": f"sc_qv:{channel_id}:{resolved_id}:0", "style": "primary"}])
        rows.append([{"text": "🚀 এখনই ১টা পোস্ট করো", "callback_data": f"sc_now:{channel_id}:{resolved_id}", "style": "primary"}])
        rows.append([{"text": "🗑️ এই ক্যাটাগরির কিউ খালি করো", "callback_data": f"sc_ca:{channel_id}:{resolved_id}", "style": "danger"}])
    rows.append([
        {"text": "🔙 ক্যাটাগরি লিস্ট", "callback_data": f"sc_ch:{channel_id}", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, text, reply_markup=inline_keyboard(rows))


def show_schedule_time_picker(chat_id, channel_id: str, cat_id: int = 0) -> None:
    resolved_id, cat_name = _resolve_sched_cat(channel_id, cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_channel_schedule_categories(chat_id, channel_id)
        return
    ch_name = resolve_channel_name(channel_id)
    rows = [
        [{"text": "১৫ মিনিট", "callback_data": f"sc_st:15:{channel_id}:{resolved_id}", "style": "primary"},
         {"text": "৩০ মিনিট", "callback_data": f"sc_st:30:{channel_id}:{resolved_id}", "style": "primary"}],
        [{"text": "১ ঘন্টা", "callback_data": f"sc_st:60:{channel_id}:{resolved_id}", "style": "primary"},
         {"text": "২ ঘন্টা", "callback_data": f"sc_st:120:{channel_id}:{resolved_id}", "style": "primary"}],
        [{"text": "৩ ঘন্টা", "callback_data": f"sc_st:180:{channel_id}:{resolved_id}", "style": "primary"},
         {"text": "৬ ঘন্টা", "callback_data": f"sc_st:360:{channel_id}:{resolved_id}", "style": "primary"}],
        [{"text": "✏️ নিজের মতো টাইম লিখো", "callback_data": f"sc_ct:{channel_id}:{resolved_id}", "style": "success"}],
        [{"text": "🔙 ফিরে যাও", "callback_data": f"sc_cat:{channel_id}:{resolved_id}", "style": "primary"}],
    ]
    send_message(
        chat_id,
        f"⏱️ 📢 {ch_name} | 🏷️ {_cat_display(cat_name)}\nকত সময় পরপর অটোমেটিক পোস্ট যাবে তা সিলেক্ট করো:",
        reply_markup=inline_keyboard(rows),
    )


def queue_mode_keyboard(channel_id: str, cat_id: int = 0) -> dict:
    return inline_keyboard([
        [{"text": "⏱️ টাইম সেট করো", "callback_data": f"sc_time:{channel_id}:{cat_id}", "style": "primary"}],
        [{"text": "✅ পোস্ট যোগ শেষ (ড্যাশবোর্ড)", "callback_data": f"sc_done:{channel_id}:{cat_id}", "style": "success"}],
    ])


def show_header_footer(chat_id) -> None:
    s = db.get_settings()
    header = s.get("header") or "(খালি)"
    footer = s.get("footer") or "(খালি)"
    send_message(chat_id, f"হেডার:\n{header}\n\nফুটার:\n{footer}")


# ---------- analytics & queue manager views ----------

_MEDIA_ICONS = {
    "photo": "🖼️ ছবি",
    "animation": "🎞️ GIF",
    "video": "🎬 ভিডিও",
    "text": "📝 টেক্সট",
}
_QUEUE_PAGE_SIZE = 5


def _short_date_label(date_key: str) -> str:
    try:
        dt = datetime.strptime(date_key, "%Y-%m-%d")
        return dt.strftime("%d %b")
    except Exception:
        return date_key


def _format_eta(target_ts: Optional[float], is_active: bool) -> str:
    if not is_active:
        return "বিরতিতে ⏸️"
    if not target_ts:
        return "শিগগিরই"
    diff = int(round(target_ts - time.time()))
    if diff <= 30:
        return "শিগগিরই"
    mins = max(1, (diff + 30) // 60)
    if mins < 60:
        return f"~{mins} মিনিট পর"
    hours, rem = divmod(mins, 60)
    if hours < 24:
        return f"~{hours} ঘন্টা {rem} মি." if rem else f"~{hours} ঘন্টা পর"
    days, rem_h = divmod(hours, 24)
    return f"~{days} দিন {rem_h} ঘ." if rem_h else f"~{days} দিন পর"


def _truncate(text: str, limit: int = 38) -> str:
    clean = " ".join((text or "").split())
    if not clean:
        return "(ক্যাপশন/লিংক নেই)"
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _bar(value: int, max_val: int, width: int = 8) -> str:
    if max_val <= 0 or value <= 0:
        return "░" * width
    filled = max(1, int(round((value / max_val) * width)))
    filled = min(width, filled)
    return ("▓" * filled) + ("░" * (width - filled))


def show_analytics_dashboard(chat_id) -> None:
    stats = db.get_analytics_summary()
    counts = db.count_pending_scheduled_posts()
    schedules = db.list_all_schedules()

    total_q = sum(counts.values())
    q_channels = sum(1 for v in counts.values() if v > 0)
    active_sched = sum(1 for sc in schedules if sc.get("is_active"))
    paused_sched = sum(1 for sc in schedules if not sc.get("is_active"))

    today_lbl = _short_date_label(stats["today_key"])
    yest_lbl = _short_date_label(stats["yesterday_key"])
    media = stats["media"]

    fail_line = f"\n   • ❌ ব্যর্থ পোস্ট: {stats['total_fail']} টি" if stats["total_fail"] > 0 else ""
    today_sub = (
        f" (⚡{stats['today_direct_ok']} | ⏰{stats['today_scheduled_ok']})"
        if stats["today_ok"] > 0
        else ""
    )

    text = (
        "📊 পোস্ট অ্যানালিটিক্স ড্যাশবোর্ড\n\n"
        f"✅ সর্বমোট সফল পোস্ট: {stats['total_ok']} টি\n"
        f"   • ⚡ ডিরেক্ট পোস্ট: {stats['total_direct_ok']} টি\n"
        f"   • ⏰ শিডিউল পোস্ট: {stats['total_scheduled_ok']} টি"
        f"{fail_line}\n\n"
        "📅 সময়ভিত্তিক সফল পোস্ট (BD সময়):\n"
        f"   • 🟢 আজ ({today_lbl}): {stats['today_ok']} টি{today_sub}\n"
        f"   • 🔵 গতকাল ({yest_lbl}): {stats['yesterday_ok']} টি\n"
        f"   • 📆 গত ৭ দিন: {stats['last_7d_ok']} টি\n"
        f"   • 🗓️ গত ৩০ দিন: {stats['last_30d_ok']} টি\n\n"
        "🎬 মিডিয়া ধরন (মোট সফল):\n"
        f"   🖼️ ছবি: {media['photo']} | 🎞️ GIF: {media['animation']} | 🎬 ভিডিও: {media['video']}"
        + (f" | 📝 টেক্সট: {media['text']}" if media.get("text") else "")
        + "\n\n"
        "📥 বর্তমান কিউ স্ট্যাটাস:\n"
        f"   • কিউতে আছে: {total_q} টি পোস্ট ({q_channels} টি চ্যানেলে)\n"
        f"   • শিডিউল চালু: {active_sched} টি | বিরতিতে: {paused_sched} টি"
    )

    q_btn = f"📥 কিউ ম্যানেজার ({total_q})" if total_q > 0 else "📥 কিউ ম্যানেজার"
    kb = inline_keyboard([
        [{"text": "📅 গত ৭ দিনের দিনভিত্তিক", "callback_data": "analytics_days", "style": "primary"},
         {"text": "📢 চ্যানেল-ভিত্তিক", "callback_data": "analytics_channels", "style": "primary"}],
        [{"text": q_btn, "callback_data": "queue_manager", "style": "success"},
         {"text": "🔄 রিফ্রেশ", "callback_data": "analytics_menu", "style": "primary"}],
        [{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}],
    ])
    send_message(chat_id, text, reply_markup=kb)


def show_analytics_7days(chat_id) -> None:
    stats = db.get_analytics_summary()
    days = stats["daily_7d"]
    max_ok = max((d["ok"] for d in days), default=0)

    lines = ["📅 গত ৭ দিনের সফল পোস্ট (দিনভিত্তিক)\n"]
    for idx, d in enumerate(days):
        if idx == 0:
            tag = f"আজ ({_short_date_label(d['date_key'])})"
        elif idx == 1:
            tag = f"গতকাল ({_short_date_label(d['date_key'])})"
        else:
            tag = _short_date_label(d["date_key"])
        bar = _bar(d["ok"], max_ok)
        sub = f" [⚡{d['direct_ok']}|⏰{d['scheduled_ok']}]" if d["ok"] > 0 else ""
        lines.append(f"{bar}  {tag}: {d['ok']} টি{sub}")

    avg = stats["last_7d_ok"] / 7.0
    lines.append(f"\n📊 ৭ দিনের মোট: {stats['last_7d_ok']} টি (দৈনিক গড়: {avg:.1f} টি)")
    lines.append(f"🗓️ গত ৩০ দিনের মোট: {stats['last_30d_ok']} টি")

    kb = inline_keyboard([
        [{"text": "📊 মূল অ্যানালিটিক্স", "callback_data": "analytics_menu", "style": "success"},
         {"text": "📢 চ্যানেল-ভিত্তিক", "callback_data": "analytics_channels", "style": "primary"}],
        [{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}],
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=kb)


def show_analytics_channels(chat_id) -> None:
    ch_stats = db.get_channel_analytics()
    counts = db.count_pending_scheduled_posts()
    channels = db.list_channels()

    stats_map = {item["channel_id"]: item for item in ch_stats}
    all_cids = list(stats_map.keys())
    for ch in channels:
        if ch["chat_id"] not in stats_map:
            all_cids.append(ch["chat_id"])

    if not all_cids:
        send_message(
            chat_id,
            "📢 এখনো কোনো চ্যানেল বা পোস্টের ডেটা নেই।",
            reply_markup=inline_keyboard([
                [{"text": "📊 মূল অ্যানালিটিক্স", "callback_data": "analytics_menu", "style": "primary"}],
                [{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}],
            ]),
        )
        return

    lines = ["📢 চ্যানেল-ভিত্তিক পোস্ট অ্যানালিটিক্স\n"]
    for idx, cid in enumerate(all_cids[:25], start=1):
        st = stats_map.get(cid) or {}
        name = resolve_channel_name(cid)
        tot = st.get("total_ok", 0)
        tod = st.get("today_ok", 0)
        d7 = st.get("last_7d_ok", 0)
        q_cnt = counts.get(cid, 0)
        lines.append(f"{idx}. 📢 {name}\n   ✅ মোট: {tot} | 🟢 আজ: {tod} | 📆 ৭ দিন: {d7} | 📥 কিউ: {q_cnt}")

    if len(all_cids) > 25:
        lines.append(f"\n… এবং আরও {len(all_cids) - 25} টি চ্যানেল")

    kb = inline_keyboard([
        [{"text": "📊 মূল অ্যানালিটিক্স", "callback_data": "analytics_menu", "style": "success"},
         {"text": "📥 কিউ ম্যানেজার", "callback_data": "queue_manager", "style": "primary"}],
        [{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}],
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=kb)


def show_queue_manager(chat_id) -> None:
    channels = db.list_channels()
    counts = db.count_pending_scheduled_posts()
    all_scheds = db.list_all_schedules()
    scheds_by_ch: dict[str, list] = {}
    for s in all_scheds:
        scheds_by_ch.setdefault(s["channel_id"], []).append(s)

    ch_map = {c["chat_id"]: c for c in channels}
    ordered_cids = [c["chat_id"] for c in channels]
    for cid in counts:
        if cid not in ch_map:
            ordered_cids.append(cid)

    if not ordered_cids:
        send_message(
            chat_id,
            "📥 কিউ ম্যানেজার\n\nকোনো চ্যানেল যোগ করা নেই। আগে মেনু থেকে চ্যানেল যোগ করো।",
            reply_markup=build_main_menu(),
        )
        return

    ordered_cids.sort(key=lambda cid: (-counts.get(cid, 0), resolve_channel_name(ch_map.get(cid, cid)).lower()))

    total_q = sum(counts.values())
    q_ch = sum(1 for v in counts.values() if v > 0)
    active_cnt = sum(1 for sc in all_scheds if sc.get("is_active"))
    paused_cnt = sum(1 for sc in all_scheds if not sc.get("is_active"))

    lines = [
        "📥 কিউ ম্যানেজার (সব চ্যানেল ও ক্যাটাগরি)\n",
        f"📦 মোট কিউতে থাকা পোস্ট: {total_q} টি ({q_ch}/{len(ordered_cids)} চ্যানেলে)",
        f"⚙️ শিডিউল ক্যাটাগরি: ▶️ চালু {active_cnt} টি | ⏸️ বিরতি {paused_cnt} টি\n",
        "চ্যানেল সিলেক্ট করে ক্যাটাগরি অনুযায়ী কিউ পোস্ট দেখতে ও ম্যানেজ করতে পারো:",
    ]

    rows = []
    for cid in ordered_cids:
        cname = resolve_channel_name(ch_map.get(cid, cid))
        cnt = counts.get(cid, 0)
        ch_scheds = scheds_by_ch.get(cid, [])
        active_c = sum(1 for sc in ch_scheds if sc.get("is_active"))
        total_cats = 1 + len(db.list_schedule_categories(cid))
        if active_c > 0:
            meta = f"{cnt}টি | {active_c}/{total_cats} চালু ▶️"
            lines.append(f"• 📢 {cname}: {cnt}টি ({active_c}টি ক্যাটাগরি চালু ▶️)")
            style = "success" if cnt > 0 else "primary"
        elif ch_scheds:
            meta = f"{cnt}টি | সব বিরতি ⏸️"
            if cnt > 0:
                lines.append(f"• 📢 {cname}: {cnt}টি (সব বিরতিতে ⏸️)")
            style = "primary"
        else:
            meta = f"{cnt}টি | {total_cats} ক্যাটাগরি"
            if cnt > 0:
                lines.append(f"• 📢 {cname}: {cnt}টি (টাইম সেট নেই)")
            style = "primary"
        rows.append([{"text": f"📢 {cname} ({meta})", "callback_data": f"sc_ch:{cid}", "style": style}])

    rows.append([{"text": "➕ নতুন শিডিউল ক্যাটাগরি যোগ", "callback_data": "sc_new_pick", "style": "success"}])
    if all_scheds:
        rows.append([
            {"text": "▶️ সব শিডিউল চালু", "callback_data": "q_all_on", "style": "success"},
            {"text": "⏸️ সব শিডিউল বিরতি", "callback_data": "q_all_off", "style": "danger"},
        ])
    rows.append([
        {"text": "📊 অ্যানালিটিক্স", "callback_data": "analytics_menu", "style": "primary"},
        {"text": "🔄 রিফ্রেশ", "callback_data": "queue_manager", "style": "primary"},
    ])
    rows.append([{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}])

    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_channel_queue_page(chat_id, channel_id: str, page: int = 0, cat_id: int = 0) -> None:
    resolved_id, cat_name = _resolve_sched_cat(channel_id, cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_channel_schedule_categories(chat_id, channel_id)
        return

    ch_name = resolve_channel_name(channel_id)
    total = db.count_pending_scheduled_posts(channel_id, category=cat_name)
    sched = db.get_channel_schedule(channel_id, category=cat_name)

    if sched:
        interval_txt = format_interval(sched["interval_minutes"])
        is_active = bool(sched["is_active"])
        status_txt = "চালু ▶️" if is_active else "বিরতি ⏸️"
        eta_txt = _format_eta(sched.get("next_run_at"), is_active) if total > 0 else "কিউ খালি"
        toggle_txt = "⏸️ বিরতি দাও" if is_active else "▶️ চালু করো"
        toggle_style = "danger" if is_active else "success"
    else:
        interval_txt = "সেট নেই"
        is_active = False
        status_txt = "বন্ধ ⏸️"
        eta_txt = "টাইম সেট নেই"
        toggle_txt = "▶️ চালু (১ ঘন্টা)"
        toggle_style = "success"

    total_pages = max(1, math.ceil(total / _QUEUE_PAGE_SIZE)) if total > 0 else 1
    page = max(0, min(int(page), total_pages - 1))
    offset = page * _QUEUE_PAGE_SIZE
    items = (
        db.list_pending_scheduled_posts(channel_id, limit=_QUEUE_PAGE_SIZE, offset=offset, category=cat_name)
        if total > 0
        else []
    )

    lines = [
        f"📥 কিউ ম্যানেজার — 📢 {ch_name}\n",
        f"🏷️ ক্যাটাগরি: {_cat_display(cat_name)}",
        f"📦 মোট কিউ পোস্ট: {total} টি (পৃষ্ঠা {page + 1}/{total_pages})",
        f"⏱️ ইন্টারভাল: {interval_txt} | স্ট্যাটাস: {status_txt}",
        f"🕒 পরবর্তী পোস্ট: {eta_txt}\n",
    ]

    rows = []
    if not items:
        lines.append("এই ক্যাটাগরির কিউ বর্তমানে খালি। নিচের বাটন থেকে নতুন পোস্ট যোগ করতে পারো।")
    else:
        lines.append("কোনো পোস্ট প্রিভিউ, এখনই পোস্ট, সবার আগে আনা বা মুছতে নিচে ক্লিক করো:\n")
        base_next = (sched.get("next_run_at") or time.time()) if sched else None
        interval_sec = (int(sched["interval_minutes"]) * 60) if sched else 0
        for idx, item in enumerate(items):
            pos = offset + idx + 1
            m_icon = _MEDIA_ICONS.get(item.get("media_type") or "photo", "📎 মিডিয়া")
            prio_tag = " ⭐" if int(item.get("priority") or 0) > 0 else ""
            preview = _truncate(item.get("link") or "", 42)
            eta_part = ""
            if is_active and base_next is not None:
                est_ts = max(time.time(), base_next) + (pos - 1) * interval_sec
                eta_part = f" • {_format_eta(est_ts, True)}"
            lines.append(f"#{pos}{prio_tag} [{m_icon}]{eta_part}\n   🔗 {preview}")
            btn_label = f"#{pos}{prio_tag} {m_icon} — {_truncate(item.get('link') or '', 24)}"
            rows.append([{"text": btn_label, "callback_data": f"q_item:{item['id']}:{page}", "style": "primary"}])

        if total_pages > 1:
            nav_row = []
            if page > 0:
                nav_row.append({"text": "◀️ আগে", "callback_data": f"sc_qv:{channel_id}:{resolved_id}:{page - 1}", "style": "primary"})
            nav_row.append({"text": f"{page + 1}/{total_pages}", "callback_data": f"sc_qv:{channel_id}:{resolved_id}:{page}", "style": "primary"})
            if page + 1 < total_pages:
                nav_row.append({"text": "পরে ▶️", "callback_data": f"sc_qv:{channel_id}:{resolved_id}:{page + 1}", "style": "primary"})
            rows.append(nav_row)

    rows.append([
        {"text": "📥 পোস্ট যোগ করো", "callback_data": f"sc_add:{channel_id}:{resolved_id}", "style": "success"},
        {"text": "⏱️ টাইম সেট", "callback_data": f"sc_time:{channel_id}:{resolved_id}", "style": "primary"},
    ])
    ctrl_row = [{"text": toggle_txt, "callback_data": f"sc_tog:{channel_id}:{resolved_id}", "style": toggle_style}]
    if total > 0:
        ctrl_row.append({"text": "🚀 পরেরটা পোস্ট করো", "callback_data": f"sc_now:{channel_id}:{resolved_id}", "style": "success"})
    rows.append(ctrl_row)
    if total > 0:
        rows.append([{"text": f"🗑️ এই ক্যাটাগরির সব মুছুন ({total}টি)", "callback_data": f"sc_ca:{channel_id}:{resolved_id}", "style": "danger"}])
    rows.append([
        {"text": "🔙 ড্যাশবোর্ড", "callback_data": f"sc_cat:{channel_id}:{resolved_id}", "style": "primary"},
        {"text": "🏷️ ক্যাটাগরি লিস্ট", "callback_data": f"sc_ch:{channel_id}", "style": "primary"},
    ])

    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_queue_item_detail(chat_id, post_id: int, page: int = 0) -> None:
    post = db.get_scheduled_post_by_id(post_id)
    if not post or post.get("status") != "pending":
        send_message(chat_id, "এই পোস্টটি আর কিউতে নেই (হয়তো আগেই পোস্ট বা ডিলিট হয়ে গেছে)।", reply_markup=build_main_menu())
        return

    ch_id = post["channel_id"]
    ch_name = resolve_channel_name(ch_id)
    cat_name = post.get("category") or db.DEFAULT_CATEGORY
    cat_id = db.get_schedule_category_id(ch_id, cat_name)
    m_icon = _MEDIA_ICONS.get(post.get("media_type") or "photo", "📎 মিডিয়া")
    prio = int(post.get("priority") or 0)
    prio_txt = "হ্যাঁ ⭐ (সবার আগে যাবে)" if prio > 0 else "সাধারণ (সিরিয়াল অনুযায়ী)"
    created_ts = post.get("created_at")
    created_str = db.get_local_now(created_ts).strftime("%d %b %Y, %I:%M %p") if created_ts else "অজানা"
    link_txt = (post.get("link") or "(খালি)")[:500]

    text = (
        f"📌 কিউ পোস্ট বিস্তারিত (#{post['id']})\n\n"
        f"📢 চ্যানেল: {ch_name}\n"
        f"🏷️ ক্যাটাগরি: {_cat_display(cat_name)}\n"
        f"🎬 মিডিয়া: {m_icon}\n"
        f"⭐ অগ্রাধিকার: {prio_txt}\n"
        f"🕒 যোগ করা হয়েছে: {created_str}\n\n"
        f"🔗 লিংক/ক্যাপশন:\n{link_txt}"
    )
    kb = inline_keyboard([
        [{"text": "👁️ প্রিভিউ দেখো", "callback_data": f"q_prev:{post_id}:{page}", "style": "primary"},
         {"text": "🚀 এখনই পোস্ট করো", "callback_data": f"q_send:{post_id}:{page}", "style": "success"}],
        [{"text": "⬆️ সবার আগে আনো", "callback_data": f"q_top:{post_id}:{page}", "style": "primary"},
         {"text": "🗑️ এই পোস্ট মুছুন", "callback_data": f"q_del:{post_id}:{page}", "style": "danger"}],
        [{"text": "🔙 কিউ লিস্ট", "callback_data": f"sc_qv:{ch_id}:{cat_id}:{page}", "style": "primary"}],
    ])
    send_message(chat_id, text, reply_markup=kb)


def handle_callback(cq: dict) -> None:
    msg_obj = cq.get("message")
    if not msg_obj or not msg_obj.get("chat"):
        return
    chat_id = msg_obj["chat"]["id"]
    from_id = (cq.get("from") or {}).get("id")
    data = cq.get("data", "")
    cq_id = cq["id"]

    if not is_admin(from_id):
        answer_callback_query(cq_id, "এই বটটি ব্যক্তিগত ব্যবহারের জন্য।")
        return

    answer_callback_query(cq_id)  # stop the button's loading spinner

    if data == "main_menu":
        db.set_pending(chat_id, state=None, selected_category=None, schedule_channel_id=None, schedule_category=None)
        s = db.get_settings()
        send_message(chat_id, help_text(s), reply_markup=build_main_menu(s))

    elif data == "add_channel":
        show_add_channel_category_picker(chat_id)

    elif data.startswith("pick_add_cat:"):
        raw_id = data.split(":", 1)[1]
        if raw_id == "0":
            cat_name = db.DEFAULT_CATEGORY
        else:
            cat_id = _safe_int(raw_id)
            cat = db.get_category_by_id(cat_id) if cat_id is not None else None
            if not cat:
                send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।", reply_markup=build_main_menu())
                return
            cat_name = cat["name"]
        db.set_pending(chat_id, state="awaiting_channel_add", selected_category=cat_name)
        send_message(
            chat_id,
            f"ক্যাটাগরি: 📁 {cat_name}\n\n"
            "এখন চ্যানেলের numeric ID পাঠাও (যেমন -1001234567890)।\n"
            "বটকে ওই চ্যানেলে অবশ্যই admin বানাতে হবে।",
        )

    elif data == "remove_channel":
        show_remove_channel_menu(chat_id)

    elif data.startswith("rm_ch:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        db.remove_channel(ch_id)
        send_message(chat_id, f"চ্যানেল বাদ দেওয়া হয়েছে: 📢 {ch_name} ✅", reply_markup=build_main_menu())

    elif data == "list_channels":
        show_channels(chat_id)

    elif data == "manage_categories":
        show_categories_menu(chat_id)

    elif data == "add_category":
        db.set_pending(chat_id, state="awaiting_category_add")
        send_message(chat_id, "নতুন ক্যাটাগরির নাম পাঠাও (যেমন: মুভি, নাটক, নিউজ)।")

    elif data == "delete_category_menu":
        categories = db.list_categories()
        if not categories:
            send_message(chat_id, "মুছে ফেলার মতো কোনো ক্যাটাগরি নেই।", reply_markup=build_main_menu())
            return
        rows = [
            [{"text": f"🗑️ {c['name']}", "callback_data": f"del_cat:{c['id']}", "style": "danger"}]
            for c in categories
        ]
        rows.append([{"text": "🔙 ফিরে যাও", "callback_data": "manage_categories", "style": "primary"}])
        send_message(
            chat_id,
            "যে ক্যাটাগরি মুছে ফেলতে চাও তা সিলেক্ট করো (ওই ক্যাটাগরির চ্যানেলগুলো 'সাধারণ'-এ চলে যাবে):",
            reply_markup=inline_keyboard(rows),
        )

    elif data.startswith("del_cat:"):
        cat_id = _safe_int(data.split(":", 1)[1])
        deleted_name = db.remove_category(cat_id) if cat_id is not None else None
        if deleted_name:
            send_message(chat_id, f"ক্যাটাগরি মুছে ফেলা হয়েছে: 📁 {deleted_name} ✅")
        else:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_categories_menu(chat_id)

    # ---------- auto-detected channel save callbacks ----------
    elif data.startswith("auto_save_ch:"):
        ch_id = data.split(":", 1)[1]
        show_auto_save_category_picker(chat_id, ch_id)

    elif data.startswith("auto_cat:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        _, raw_cat_id, ch_id = parts
        if raw_cat_id == "0":
            cat_name = db.DEFAULT_CATEGORY
        else:
            cat_id = _safe_int(raw_cat_id)
            cat = db.get_category_by_id(cat_id) if cat_id is not None else None
            if not cat:
                send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।", reply_markup=build_main_menu())
                return
            cat_name = cat["name"]

        detected = db.get_detected_channel(ch_id)
        title = (detected.get("title", "") if detected else "") or get_chat_title(ch_id)
        db.add_channel(ch_id, title=title, category=cat_name)
        db.delete_detected_channel(ch_id)
        send_message(
            chat_id,
            f"চ্যানেল সেভ হয়েছে ✅\n"
            f"📢 নাম: {title or ch_id}\n"
            f"📁 ক্যাটাগরি: {cat_name}",
            reply_markup=build_main_menu(),
        )

    elif data.startswith("auto_ignore_ch:"):
        ch_id = data.split(":", 1)[1]
        db.delete_detected_channel(ch_id)
        send_message(chat_id, "ঠিক আছে, চ্যানেলটি সেভ করা হয়নি।")

    # ---------- schedule & schedule-category callbacks ----------
    elif data == "schedule_menu":
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_schedule_menu(chat_id)

    elif data == "sc_new_pick":
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_add_sched_cat_channel_picker(chat_id)

    elif data.startswith("sc_new:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(chat_id, state="awaiting_sched_category_add", schedule_channel_id=ch_id, schedule_category=None)
        send_message(
            chat_id,
            f"📢 চ্যানেল: {ch_name}\n\n"
            "এই চ্যানেলের জন্য নতুন শিডিউল ক্যাটাগরির নাম পাঠাও (যেমন: মুভি, নাটক, ভাইরাল, নাইট পোস্ট):",
        )

    elif data.startswith("sc_delm:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        custom_cats = db.list_schedule_categories(ch_id)
        if not custom_cats:
            send_message(chat_id, f"📢 {ch_name}-এ মুছে ফেলার মতো কোনো কাস্টম ক্যাটাগরি নেই।")
            show_channel_schedule_categories(chat_id, ch_id)
            return
        rows = [
            [{"text": f"🗑️ {c['name']}", "callback_data": f"sc_del:{c['id']}", "style": "danger"}]
            for c in custom_cats
        ]
        rows.append([{"text": "🔙 ফিরে যাও", "callback_data": f"sc_ch:{ch_id}", "style": "primary"}])
        send_message(
            chat_id,
            f"📢 {ch_name} — যে শিডিউল ক্যাটাগরি মুছতে চাও তা সিলেক্ট করো\n"
            f"(ওই ক্যাটাগরিতে থাকা কিউ পোস্টগুলো নিরাপদে '{db.DEFAULT_CATEGORY}' ক্যাটাগরিতে চলে যাবে):",
            reply_markup=inline_keyboard(rows),
        )

    elif data.startswith("sc_del:"):
        cat_id = _safe_int(data.split(":", 1)[1])
        removed = db.remove_schedule_category(cat_id) if cat_id is not None else None
        if not removed:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।", reply_markup=build_main_menu())
            return
        moved_note = (
            f"\n📦 {removed['moved_posts']}টি কিউ পোস্ট নিরাপদে '{db.DEFAULT_CATEGORY}' ক্যাটাগরিতে সরানো হয়েছে।"
            if removed["moved_posts"] > 0
            else ""
        )
        send_message(chat_id, f"🗑️ শিডিউল ক্যাটাগরি মুছে ফেলা হয়েছে: 🏷️ {removed['name']} ✅{moved_note}")
        show_channel_schedule_categories(chat_id, removed["channel_id"])

    elif data.startswith("sc_all_on:"):
        ch_id = data.split(":", 1)[1]
        cnt = db.set_all_schedules_active(True, channel_id=ch_id)
        send_message(chat_id, f"▶️ এই চ্যানেলের {cnt}টি শিডিউল ক্যাটাগরি চালু করা হয়েছে ✅")
        show_channel_schedule_categories(chat_id, ch_id)

    elif data.startswith("sc_all_off:"):
        ch_id = data.split(":", 1)[1]
        cnt = db.set_all_schedules_active(False, channel_id=ch_id)
        send_message(chat_id, f"⏸️ এই চ্যানেলের {cnt}টি শিডিউল ক্যাটাগরি বিরতিতে রাখা হয়েছে।")
        show_channel_schedule_categories(chat_id, ch_id)

    elif data.startswith("sc_ch:") or data.startswith("sched_ch:"):
        ch_id = data.split(":", 1)[1]
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_channel_schedule_categories(chat_id, ch_id)

    elif data.startswith("sc_cat:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        ch_id = parts[1]
        cat_id = _safe_int(parts[2]) or 0
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_channel_schedule_dashboard(chat_id, ch_id, cat_id)

    elif data.startswith("sc_done:") or data.startswith("sched_done:"):
        parts = data.split(":", 2)
        ch_id = parts[1]
        cat_id = _safe_int(parts[2]) if len(parts) >= 3 else 0
        db.set_pending(
            chat_id,
            state=None,
            schedule_channel_id=None,
            schedule_category=None,
            link=None,
            file_id=None,
            media_type=None,
        )
        show_channel_schedule_dashboard(chat_id, ch_id, cat_id or 0)

    elif data.startswith("sc_add:") or data.startswith("sched_add:"):
        parts = data.split(":", 2)
        ch_id = parts[1]
        raw_cat_id = _safe_int(parts[2]) if len(parts) >= 3 else 0
        resolved_id, cat_name = _resolve_sched_cat(ch_id, raw_cat_id or 0)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            show_channel_schedule_categories(chat_id, ch_id)
            return
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(
            chat_id,
            state="schedule_queue",
            schedule_channel_id=ch_id,
            schedule_category=cat_name,
            link=None,
            file_id=None,
            media_type=None,
        )
        send_message(
            chat_id,
            f"📥 শিডিউল কিউ মোড চালু হয়েছে!\n"
            f"📢 চ্যানেল: {ch_name}\n"
            f"🏷️ ক্যাটাগরি: {_cat_display(cat_name)}\n\n"
            "এখন একটার পর একটা যত খুশি পোস্ট পাঠাও (১০০-১৫০টাও পাঠাতে পারো):\n"
            "• ছবি/GIF/ভিডিও-এর সাথে ক্যাপশনে লিংক দিলে সাথে সাথে কিউতে সেভ হবে\n"
            "• অথবা লিংক ও মিডিয়া আলাদা করে পাঠালেও কিউতে সেভ হবে\n\n"
            "পোস্ট পাঠানো শেষ হলে নিচের বাটনে ক্লিক করো:",
            reply_markup=queue_mode_keyboard(ch_id, resolved_id),
        )

    elif data.startswith("sc_time:") or data.startswith("sched_time:"):
        parts = data.split(":", 2)
        ch_id = parts[1]
        cat_id = _safe_int(parts[2]) if len(parts) >= 3 else 0
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_schedule_time_picker(chat_id, ch_id, cat_id or 0)

    elif data.startswith("sc_st:") or data.startswith("sched_set_t:"):
        parts = data.split(":", 3)
        if len(parts) < 3:
            return
        mins = _safe_int(parts[1])
        ch_id = parts[2]
        raw_cat_id = _safe_int(parts[3]) if len(parts) >= 4 else 0
        if not mins or mins < 1:
            return
        resolved_id, cat_name = _resolve_sched_cat(ch_id, raw_cat_id or 0)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            show_channel_schedule_categories(chat_id, ch_id)
            return
        ch_name = resolve_channel_name(ch_id)
        db.set_channel_schedule_interval(ch_id, mins, activate=True, category=cat_name)
        send_message(
            chat_id,
            f"⏱️ টাইম সেট হয়েছে ✅\n"
            f"📢 চ্যানেল: {ch_name}\n"
            f"🏷️ ক্যাটাগরি: {_cat_display(cat_name)}\n"
            f"এখন থেকে প্রতি {format_interval(mins)} পরপর ১টি করে পোস্ট অটোমেটিক যাবে।",
        )
        show_channel_schedule_dashboard(chat_id, ch_id, resolved_id)

    elif data.startswith("sc_ct:") or data.startswith("sched_custom_t:"):
        parts = data.split(":", 2)
        ch_id = parts[1]
        raw_cat_id = _safe_int(parts[2]) if len(parts) >= 3 else 0
        resolved_id, cat_name = _resolve_sched_cat(ch_id, raw_cat_id or 0)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            show_channel_schedule_categories(chat_id, ch_id)
            return
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(chat_id, state="awaiting_schedule_time", schedule_channel_id=ch_id, schedule_category=cat_name)
        send_message(
            chat_id,
            f"⏱️ 📢 {ch_name} | 🏷️ {_cat_display(cat_name)}\n"
            "এর জন্য ইন্টারভাল টাইম লিখো:\n"
            "উদাহরণ: `45m` (৪৫ মিনিট), `1h` (১ ঘন্টা), `2h` (২ ঘন্টা), অথবা শুধু মিনিট সংখ্যা যেমন `90`।",
        )

    elif data.startswith("sc_tog:") or data.startswith("sched_toggle:"):
        parts = data.split(":", 2)
        ch_id = parts[1]
        raw_cat_id = _safe_int(parts[2]) if len(parts) >= 3 else 0
        resolved_id, cat_name = _resolve_sched_cat(ch_id, raw_cat_id or 0)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            show_channel_schedule_categories(chat_id, ch_id)
            return
        new_active = db.toggle_channel_schedule(ch_id, category=cat_name)
        msg = (
            f"▶️ 🏷️ {_cat_display(cat_name)} — অটো পোস্ট চালু করা হয়েছে ✅"
            if new_active
            else f"⏸️ 🏷️ {_cat_display(cat_name)} — অটো পোস্ট বিরতিতে রাখা হয়েছে।"
        )
        send_message(chat_id, msg)
        show_channel_schedule_dashboard(chat_id, ch_id, resolved_id)

    elif data.startswith("sc_now:") or data.startswith("sched_post_now:"):
        parts = data.split(":", 2)
        ch_id = parts[1]
        raw_cat_id = _safe_int(parts[2]) if len(parts) >= 3 else 0
        resolved_id, cat_name = _resolve_sched_cat(ch_id, raw_cat_id or 0)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            show_channel_schedule_categories(chat_id, ch_id)
            return
        ch_name = resolve_channel_name(ch_id)
        post = db.claim_next_scheduled_post(ch_id, category=cat_name)
        if not post:
            send_message(chat_id, f"🏷️ {_cat_display(cat_name)} ক্যাটাগরির কিউতে কোনো পোস্ট নেই।")
        else:
            mtype = post.get("media_type") or "photo"
            result = send_single_post(ch_id, post.get("file_id"), post.get("link") or "", mtype)
            ok = bool(result.get("ok"))
            db.record_post_event(ch_id, source="scheduled", media_type=mtype, ok=ok)
            db.mark_scheduled_post_done(post["id"], ch_id, ok=ok, category=cat_name, is_manual=True)
            if ok:
                send_message(chat_id, f"🚀 ১টি পোস্ট এখনই {ch_name} ({_cat_display(cat_name)})-এ পাঠানো হয়েছে ✅")
            else:
                send_message(chat_id, f"❌ পোস্ট পাঠাতে ব্যর্থ হয়েছে ({ch_name})।")
        show_channel_schedule_dashboard(chat_id, ch_id, resolved_id)

    elif data.startswith("sched_clear:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        deleted = db.clear_scheduled_posts(ch_id, category=db.DEFAULT_CATEGORY)
        send_message(chat_id, f"🗑️ {ch_name} ({_cat_display(db.DEFAULT_CATEGORY)})-এর {deleted}টি কিউ পোস্ট মুছে ফেলা হয়েছে।")
        show_channel_schedule_dashboard(chat_id, ch_id, 0)

    # ---------- analytics & queue manager callbacks ----------
    elif data == "analytics_menu":
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_analytics_dashboard(chat_id)

    elif data == "analytics_days":
        show_analytics_7days(chat_id)

    elif data == "analytics_channels":
        show_analytics_channels(chat_id)

    elif data == "queue_manager":
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_queue_manager(chat_id)

    elif data == "q_all_on":
        cnt = db.set_all_schedules_active(True)
        send_message(chat_id, f"▶️ মোট {cnt}টি শিডিউল ক্যাটাগরি চালু করা হয়েছে ✅")
        show_queue_manager(chat_id)

    elif data == "q_all_off":
        cnt = db.set_all_schedules_active(False)
        send_message(chat_id, f"⏸️ মোট {cnt}টি শিডিউল ক্যাটাগরি বিরতিতে রাখা হয়েছে।")
        show_queue_manager(chat_id)

    elif data.startswith("sc_qv:"):
        parts = data.split(":", 3)
        if len(parts) < 3:
            return
        ch_id = parts[1]
        cat_id = _safe_int(parts[2]) or 0
        page = _safe_int(parts[3]) if len(parts) >= 4 else 0
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_channel_queue_page(chat_id, ch_id, page or 0, cat_id=cat_id)

    elif data.startswith("q_view:"):
        parts = data.split(":", 2)
        if len(parts) < 2:
            return
        ch_id = parts[1]
        page = _safe_int(parts[2]) if len(parts) >= 3 else 0
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        show_channel_queue_page(chat_id, ch_id, page or 0, cat_id=0)

    elif data.startswith("q_item:"):
        parts = data.split(":", 2)
        post_id = _safe_int(parts[1]) if len(parts) >= 2 else None
        page = _safe_int(parts[2]) if len(parts) >= 3 else 0
        if post_id is not None:
            show_queue_item_detail(chat_id, post_id, page or 0)

    elif data.startswith("q_prev:"):
        parts = data.split(":", 2)
        post_id = _safe_int(parts[1]) if len(parts) >= 2 else None
        page = _safe_int(parts[2]) if len(parts) >= 3 else 0
        post = db.get_scheduled_post_by_id(post_id) if post_id is not None else None
        if not post or post.get("status") != "pending":
            send_message(chat_id, "এই পোস্টটি আর কিউতে নেই।")
            return
        send_single_post(chat_id, post.get("file_id"), post.get("link") or "", post.get("media_type") or "photo")
        show_queue_item_detail(chat_id, post_id, page or 0)

    elif data.startswith("q_send:"):
        parts = data.split(":", 2)
        post_id = _safe_int(parts[1]) if len(parts) >= 2 else None
        page = _safe_int(parts[2]) if len(parts) >= 3 else 0
        post = db.claim_scheduled_post_by_id(post_id) if post_id is not None else None
        if not post:
            send_message(chat_id, "এই পোস্টটি আর কিউতে নেই (হয়তো আগেই পোস্ট হয়ে গেছে)।")
            show_queue_manager(chat_id)
            return
        ch_id = post["channel_id"]
        cat_name = post.get("category") or db.DEFAULT_CATEGORY
        cat_id = db.get_schedule_category_id(ch_id, cat_name)
        ch_name = resolve_channel_name(ch_id)
        mtype = post.get("media_type") or "photo"
        result = send_single_post(ch_id, post.get("file_id"), post.get("link") or "", mtype)
        ok = bool(result.get("ok"))
        db.record_post_event(ch_id, source="scheduled", media_type=mtype, ok=ok)
        db.mark_scheduled_post_done(post["id"], ch_id, ok=ok, category=cat_name, is_manual=True)
        if ok:
            send_message(chat_id, f"🚀 পোস্ট #{post['id']} এখনই {ch_name} ({_cat_display(cat_name)})-এ পাঠানো হয়েছে ✅")
        else:
            send_message(chat_id, f"❌ পোস্ট #{post['id']} পাঠাতে ব্যর্থ হয়েছে ({ch_name})।")
        show_channel_queue_page(chat_id, ch_id, page or 0, cat_id=cat_id)

    elif data.startswith("q_top:"):
        parts = data.split(":", 2)
        post_id = _safe_int(parts[1]) if len(parts) >= 2 else None
        moved = db.move_scheduled_post_to_top(post_id) if post_id is not None else None
        if not moved:
            send_message(chat_id, "এই পোস্টটি আর কিউতে নেই।")
            show_queue_manager(chat_id)
            return
        cat_name = moved.get("category") or db.DEFAULT_CATEGORY
        cat_id = db.get_schedule_category_id(moved["channel_id"], cat_name)
        send_message(chat_id, f"⬆️ পোস্ট #{moved['id']} ({_cat_display(cat_name)}) সবার আগে আনা হয়েছে ⭐")
        show_channel_queue_page(chat_id, moved["channel_id"], 0, cat_id=cat_id)

    elif data.startswith("q_del:"):
        parts = data.split(":", 2)
        post_id = _safe_int(parts[1]) if len(parts) >= 2 else None
        page = _safe_int(parts[2]) if len(parts) >= 3 else 0
        deleted = db.delete_scheduled_post_by_id(post_id) if post_id is not None else None
        if not deleted:
            send_message(chat_id, "এই পোস্টটি আর কিউতে নেই।")
            show_queue_manager(chat_id)
            return
        cat_name = deleted.get("category") or db.DEFAULT_CATEGORY
        cat_id = db.get_schedule_category_id(deleted["channel_id"], cat_name)
        send_message(chat_id, f"🗑️ কিউ পোস্ট #{deleted['id']} মুছে ফেলা হয়েছে ✅")
        show_channel_queue_page(chat_id, deleted["channel_id"], page or 0, cat_id=cat_id)

    elif data.startswith("sc_ca:") or data.startswith("q_clear_ask:"):
        parts = data.split(":", 2)
        ch_id = parts[1]
        raw_cat_id = _safe_int(parts[2]) if len(parts) >= 3 else 0
        resolved_id, cat_name = _resolve_sched_cat(ch_id, raw_cat_id or 0)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            show_channel_schedule_categories(chat_id, ch_id)
            return
        ch_name = resolve_channel_name(ch_id)
        cnt = db.count_pending_scheduled_posts(ch_id, category=cat_name)
        if cnt <= 0:
            send_message(chat_id, f"📢 {ch_name} | 🏷️ {_cat_display(cat_name)}-এর কিউ আগেই খালি আছে।")
            show_channel_queue_page(chat_id, ch_id, 0, cat_id=resolved_id)
            return
        kb = inline_keyboard([
            [{"text": f"✅ হ্যাঁ, {cnt}টি পোস্ট মুছুন", "callback_data": f"sc_cy:{ch_id}:{resolved_id}", "style": "danger"},
             {"text": "❌ বাতিল", "callback_data": f"sc_qv:{ch_id}:{resolved_id}:0", "style": "primary"}],
        ])
        send_message(
            chat_id,
            f"⚠️ নিশ্চিত তো?\n\n📢 {ch_name}\n🏷️ ক্যাটাগরি: {_cat_display(cat_name)}\n\n"
            f"এই ক্যাটাগরির কিউতে থাকা সব {cnt}টি পোস্ট স্থায়ীভাবে মুছে যাবে! (অন্যান্য ক্যাটাগরির পোস্ট অক্ষত থাকবে)",
            reply_markup=kb,
        )

    elif data.startswith("sc_cy:") or data.startswith("q_clear_yes:"):
        parts = data.split(":", 2)
        ch_id = parts[1]
        raw_cat_id = _safe_int(parts[2]) if len(parts) >= 3 else 0
        resolved_id, cat_name = _resolve_sched_cat(ch_id, raw_cat_id or 0)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            show_channel_schedule_categories(chat_id, ch_id)
            return
        ch_name = resolve_channel_name(ch_id)
        deleted = db.clear_scheduled_posts(ch_id, category=cat_name)
        send_message(chat_id, f"🗑️ {ch_name} ({_cat_display(cat_name)})-এর {deleted}টি কিউ পোস্ট মুছে ফেলা হয়েছে ✅")
        show_channel_queue_page(chat_id, ch_id, 0, cat_id=resolved_id)

    # ---------- other settings ----------
    elif data == "set_header":
        db.set_pending(chat_id, state="awaiting_header")
        send_message(chat_id, "নতুন হেডার টেক্সট পাঠাও।")

    elif data == "set_footer":
        db.set_pending(chat_id, state="awaiting_footer")
        send_message(chat_id, "নতুন ফুটার টেক্সট পাঠাও।")

    elif data == "view_hf":
        show_header_footer(chat_id)

    elif data == "toggle_order":
        current = get_order_mode()
        new_mode = "media_first" if current == "link_first" else "link_first"
        db.set_setting("order_mode", new_mode)
        db.clear_pending(chat_id)
        send_message(
            chat_id,
            f"অর্ডার পরিবর্তন হয়েছে ✅\nএখন থেকে: {order_label(new_mode)}",
            reply_markup=build_main_menu(),
        )

    elif data == "toggle_silent":
        new_silent = not is_silent_mode()
        db.set_setting("silent_mode", "on" if new_silent else "off")
        status_msg = (
            "সাইলেন্ট মোড চালু হয়েছে 🔕\nএখন থেকে চ্যানেলে পোস্ট করলে কোনো নোটিফিকেশন সাউন্ড যাবে না।"
            if new_silent
            else "সাইলেন্ট মোড বন্ধ করা হয়েছে 🔔\nএখন থেকে চ্যানেলে সাধারণভাবে নোটিফিকেশনসহ পোস্ট যাবে।"
        )
        send_message(chat_id, status_msg, reply_markup=build_main_menu())

    elif data == "help":
        s = db.get_settings()
        send_message(chat_id, help_text(s), reply_markup=build_main_menu(s))

    elif data == "confirm_video":
        pending = db.get_pending(chat_id)
        if pending and pending.get("file_id") and pending.get("link"):
            post_to_channels(chat_id, pending["file_id"], pending["link"], "video")
            db.clear_pending(chat_id)
        else:
            send_message(chat_id, "কিছু পাওয়া যায়নি, আবার প্রথম থেকে পাঠাও।")

    elif data.startswith("post_cat:"):
        target = data.split(":", 1)[1]
        pending = db.get_pending(chat_id)
        if not (pending and pending.get("file_id") and pending.get("link") and pending.get("media_type")):
            send_message(chat_id, "কিছু পাওয়া যায়নি, আবার প্রথম থেকে পাঠাও।")
            return

        if target == "all":
            category = None
        elif target == "0":
            category = db.DEFAULT_CATEGORY
        else:
            cat_id = _safe_int(target)
            cat = db.get_category_by_id(cat_id) if cat_id is not None else None
            if not cat:
                send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
                return
            category = cat["name"]

        post_to_channels(chat_id, pending["file_id"], pending["link"], pending["media_type"], category=category)
        db.clear_pending(chat_id)

    elif data == "cancel_video":
        db.clear_pending(chat_id)
        send_message(chat_id, "বাতিল করা হয়েছে।")


def handle_schedule_queue_message(chat_id, message: dict, pending: dict, mode: str) -> None:
    ch_id = pending.get("schedule_channel_id")
    if not ch_id:
        db.set_pending(chat_id, state=None, schedule_category=None)
        send_message(
            chat_id,
            "চ্যানেল সিলেক্ট করা নেই। আবার শিডিউল পোস্ট থেকে চ্যানেল সিলেক্ট করো।",
            reply_markup=build_main_menu(),
        )
        return

    cat_name = (pending.get("schedule_category") or "").strip() or db.DEFAULT_CATEGORY
    cat_id = db.get_schedule_category_id(ch_id, cat_name)
    cat_lbl = _cat_display(cat_name)
    ch_name = resolve_channel_name(ch_id)
    text = (message.get("text") or "").strip()
    caption = (message.get("caption") or "").strip()
    photo = message.get("photo")
    animation = message.get("animation")
    video = message.get("video")

    file_id, media_type = None, None
    if photo:
        file_id, media_type = photo[-1]["file_id"], "photo"
    elif animation:
        file_id, media_type = animation["file_id"], "animation"
    elif video:
        file_id, media_type = video["file_id"], "video"

    kb = queue_mode_keyboard(ch_id, cat_id)

    # Case 1: Media with caption -> queue immediately in 1 step
    if file_id and caption:
        cnt = db.add_scheduled_post(ch_id, file_id, media_type, caption, category=cat_name)
        db.set_pending(chat_id, link=None, file_id=None, media_type=None)
        send_message(
            chat_id,
            f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📢 {ch_name} | 🏷️ {cat_lbl}",
            reply_markup=kb,
        )
        return

    # Case 2: Media without caption
    if file_id:
        if mode == "link_first":
            link = pending.get("link")
            if not link:
                send_message(
                    chat_id,
                    "আগে লিংক পাঠাও (অথবা মিডিয়ার ক্যাপশনে লিংক দিয়ে পাঠাও)।",
                    reply_markup=kb,
                )
                return
            cnt = db.add_scheduled_post(ch_id, file_id, media_type, link, category=cat_name)
            db.set_pending(chat_id, link=None, file_id=None, media_type=None)
            send_message(
                chat_id,
                f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📢 {ch_name} | 🏷️ {cat_lbl}",
                reply_markup=kb,
            )
        else:  # media_first
            db.set_pending(chat_id, file_id=file_id, media_type=media_type, link=None)
            send_message(chat_id, "মিডিয়া সেভ হয়েছে। এখন লিংক পাঠাও।", reply_markup=kb)
        return

    # Case 3: Text message
    if text:
        if mode == "link_first":
            db.set_pending(chat_id, link=text, file_id=None, media_type=None)
            send_message(
                chat_id,
                "লিংক সেভ হয়েছে। এখন ছবি, GIF অথবা ভিডিও পাঠাও।",
                reply_markup=kb,
            )
        else:  # media_first
            saved_fid = pending.get("file_id")
            saved_mtype = pending.get("media_type")
            if not saved_fid:
                send_message(
                    chat_id,
                    "আগে ছবি, GIF অথবা ভিডিও পাঠাও, তারপর লিংক দাও।",
                    reply_markup=kb,
                )
                return
            cnt = db.add_scheduled_post(ch_id, saved_fid, saved_mtype, text, category=cat_name)
            db.set_pending(chat_id, link=None, file_id=None, media_type=None)
            send_message(
                chat_id,
                f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📢 {ch_name} | 🏷️ {cat_lbl}",
                reply_markup=kb,
            )


def handle_link_first_text(chat_id, text: str) -> None:
    db.set_pending(chat_id, link=text.strip(), file_id=None, media_type=None, state=None)
    send_message(chat_id, "লিংক সেভ হয়েছে। এখন ছবি, GIF অথবা ভিডিও পাঠাও।")


def handle_media_first_text(chat_id, text: str, pending: dict) -> None:
    file_id = pending.get("file_id") if pending else None
    media_type = pending.get("media_type") if pending else None
    if not file_id:
        send_message(chat_id, "আগে ছবি, GIF অথবা ভিডিও পাঠাও, তারপর লিংক দাও।", reply_markup=build_main_menu())
        return
    link = text.strip()
    db.set_pending(chat_id, link=link)
    finalize_post(chat_id, link, file_id, media_type)


def handle_media(chat_id, file_id: str, media_type: str, pending: dict, mode: str) -> None:
    if mode == "link_first":
        link = pending.get("link") if pending else None
        if not link:
            send_message(chat_id, "আগে একটি লিংক পাঠাও, তারপর ছবি/GIF/ভিডিও দাও।", reply_markup=build_main_menu())
            return
        db.set_pending(chat_id, file_id=file_id, media_type=media_type)
        finalize_post(chat_id, link, file_id, media_type)
    else:  # media_first
        db.set_pending(chat_id, file_id=file_id, media_type=media_type, link=None, state=None)
        send_message(chat_id, "মিডিয়া সেভ হয়েছে। এখন লিংক পাঠাও।")


def handle_update(update: dict) -> None:
    if "my_chat_member" in update:
        handle_my_chat_member(update["my_chat_member"])
        return

    if "callback_query" in update:
        handle_callback(update["callback_query"])
        return

    message = update.get("message")
    if not message:
        return

    chat_id = message["chat"]["id"]

    if not is_admin(chat_id):
        send_message(chat_id, "এই বটটি ব্যক্তিগত ব্যবহারের জন্য।")
        return

    text = message.get("text", "")

    if text.startswith("/start"):
        db.set_pending(chat_id, state=None, selected_category=None, schedule_channel_id=None, schedule_category=None)
        s = db.get_settings()
        send_message(chat_id, help_text(s), reply_markup=build_main_menu(s))
        return

    if text.startswith("/stats") or text.startswith("/analytics"):
        db.set_pending(chat_id, state=None, selected_category=None, schedule_channel_id=None, schedule_category=None)
        show_analytics_dashboard(chat_id)
        return

    if text.startswith("/queue"):
        db.set_pending(chat_id, state=None, selected_category=None, schedule_channel_id=None, schedule_category=None)
        show_queue_manager(chat_id)
        return

    pending = db.get_pending(chat_id)
    state = pending.get("state") if pending else None

    # ---------- menu-driven text replies ----------
    if state == "awaiting_category_add" and text:
        cat_name = text.strip()
        db.add_category(cat_name)
        db.set_pending(chat_id, state=None)
        send_message(chat_id, f"ক্যাটাগরি যোগ হয়েছে: 📁 {cat_name} ✅")
        show_categories_menu(chat_id)
        return

    if state == "awaiting_channel_add" and text:
        ch_id = text.strip()
        cat_name = (pending.get("selected_category") if pending else None) or db.DEFAULT_CATEGORY
        title = get_chat_title(ch_id)
        db.add_channel(ch_id, title=title, category=cat_name)
        db.set_pending(chat_id, state=None, selected_category=None)
        send_message(
            chat_id,
            f"চ্যানেল যোগ হয়েছে ✅\n📢 নাম: {title or ch_id}\n📁 ক্যাটাগরি: {cat_name}",
            reply_markup=build_main_menu(),
        )
        return

    if state == "awaiting_channel_remove" and text:
        ch_id = text.strip()
        ch_name = resolve_channel_name(ch_id)
        db.remove_channel(ch_id)
        db.set_pending(chat_id, state=None)
        send_message(chat_id, f"চ্যানেল বাদ দেওয়া হয়েছে: 📢 {ch_name}", reply_markup=build_main_menu())
        return

    if state == "awaiting_sched_category_add" and text:
        ch_id = pending.get("schedule_channel_id") if pending else None
        if not ch_id:
            db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
            send_message(chat_id, "চ্যানেল সিলেক্ট করা নেই। আবার চেষ্টা করো।", reply_markup=build_main_menu())
            return
        cat_name = text.strip()
        created = db.add_schedule_category(ch_id, cat_name)
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        if not created:
            send_message(chat_id, "সঠিক ক্যাটাগরির নাম লিখো।")
            return
        ch_name = resolve_channel_name(ch_id)
        if created.get("existed"):
            send_message(chat_id, f"ℹ️ 📢 {ch_name}-এ 🏷️ {_cat_display(created['name'])} ক্যাটাগরি আগে থেকেই আছে।")
        else:
            send_message(chat_id, f"✅ নতুন শিডিউল ক্যাটাগরি যোগ হয়েছে!\n📢 চ্যানেল: {ch_name}\n🏷️ ক্যাটাগরি: {created['name']}")
        show_channel_schedule_dashboard(chat_id, ch_id, created["id"])
        return

    if state == "awaiting_schedule_time" and text:
        ch_id = pending.get("schedule_channel_id") if pending else None
        cat_name = (pending.get("schedule_category") if pending else None) or db.DEFAULT_CATEGORY
        mins = parse_interval_minutes(text)
        if not mins or not ch_id:
            send_message(chat_id, "সঠিক টাইম লিখো (যেমন: 30m, 1h, 2h বা 90)।")
            return
        ch_name = resolve_channel_name(ch_id)
        cat_id = db.get_schedule_category_id(ch_id, cat_name)
        db.set_channel_schedule_interval(ch_id, mins, activate=True, category=cat_name)
        db.set_pending(chat_id, state=None, schedule_channel_id=None, schedule_category=None)
        send_message(
            chat_id,
            f"⏱️ টাইম সেট হয়েছে ✅\n"
            f"📢 চ্যানেল: {ch_name}\n"
            f"🏷️ ক্যাটাগরি: {_cat_display(cat_name)}\n"
            f"এখন থেকে প্রতি {format_interval(mins)} পরপর ১টি করে পোস্ট অটোমেটিক যাবে।",
        )
        show_channel_schedule_dashboard(chat_id, ch_id, cat_id)
        return

    if state == "awaiting_header" and text:
        db.set_setting("header", text.strip())
        db.set_pending(chat_id, state=None)
        send_message(chat_id, "হেডার সেট হয়েছে ✅", reply_markup=build_main_menu())
        return

    if state == "awaiting_footer" and text:
        db.set_setting("footer", text.strip())
        db.set_pending(chat_id, state=None)
        send_message(chat_id, "ফুটার সেট হয়েছে ✅", reply_markup=build_main_menu())
        return

    mode = get_order_mode()

    # ---------- bulk schedule queue mode ----------
    if state == "schedule_queue":
        handle_schedule_queue_message(chat_id, message, pending or {}, mode)
        return

    # ---------- link / media, in whichever order the current mode expects ----------
    if text:
        if mode == "link_first":
            handle_link_first_text(chat_id, text)
        else:
            handle_media_first_text(chat_id, text, pending or {})
        return

    photo = message.get("photo")
    animation = message.get("animation")
    video = message.get("video")

    if photo:
        handle_media(chat_id, photo[-1]["file_id"], "photo", pending or {}, mode)
        return

    if animation:
        handle_media(chat_id, animation["file_id"], "animation", pending or {}, mode)
        return

    if video:
        handle_media(chat_id, video["file_id"], "video", pending or {}, mode)
        return
