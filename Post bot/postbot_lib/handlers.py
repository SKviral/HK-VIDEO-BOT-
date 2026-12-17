from __future__ import annotations

import logging
import re
import threading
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
    return inline_keyboard([
        [{"text": "➕ চ্যানেল যোগ", "callback_data": "add_channel", "style": "success"},
         {"text": "➖ চ্যানেল বাদ", "callback_data": "remove_channel", "style": "danger"}],
        [{"text": "📋 চ্যানেল লিস্ট", "callback_data": "list_channels", "style": "primary"},
         {"text": "📁 ক্যাটাগরি", "callback_data": "manage_categories", "style": "primary"}],
        [{"text": "⏰ শিডিউল পোস্ট", "callback_data": "schedule_menu", "style": "success"}],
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
        "   - '⏰ শিডিউল পোস্ট' থেকে নির্দিষ্ট চ্যানেলে অনেকগুলো পোস্ট কিউ করে টাইম পরপর অটো পোস্ট করতে পারবে\n\n"
        "মেনু থেকে অর্ডার, সাইলেন্ট মোড, ক্যাটাগরি, শিডিউল, চ্যানেল, হেডার ও ফুটার ম্যানেজ করতে পারো।"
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
        if result.get("ok"):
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
    """Called by background scheduler or /postbot/cron to publish 1 queued post per due channel."""
    with _cron_lock:
        due = db.get_due_schedules()
        settings = db.get_settings()
        silent = settings.get("silent_mode", "off") == "on"
        processed = []
        for sched in due:
            ch_id = sched["channel_id"]
            post = db.claim_next_scheduled_post(ch_id)
            if not post:
                continue
            result = send_single_post(
                ch_id,
                post.get("file_id"),
                post.get("link") or "",
                post.get("media_type") or "photo",
                settings=settings,
            )
            ok = bool(result.get("ok"))
            if not ok:
                logger.warning(
                    f"PostBot scheduled post #{post['id']} failed for channel {ch_id}: {result.get('description') or result}"
                )
            db.mark_scheduled_post_done(post["id"], ch_id, ok=ok)
            processed.append({"channel_id": ch_id, "post_id": post["id"], "ok": ok, "silent": silent})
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
        [{"text": "➕ নতুন ক্যাটাগরি যোগ", "callback_data": "add_category", "style": "success"}],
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


def show_schedule_menu(chat_id) -> None:
    channels = db.list_channels()
    if not channels:
        send_message(chat_id, "কোনো চ্যানেল যোগ করা নেই। আগে মেনু থেকে চ্যানেল যোগ করো।", reply_markup=build_main_menu())
        return

    schedules = db.list_channel_schedules()
    counts = db.count_pending_scheduled_posts()
    rows = []
    for ch in channels:
        cid = ch["chat_id"]
        cname = resolve_channel_name(ch)
        cnt = counts.get(cid, 0)
        sched = schedules.get(cid)
        if sched:
            status_icon = "▶️" if sched["is_active"] else "⏸️"
            info = f"{cnt}টি | {format_interval(sched['interval_minutes'])} {status_icon}"
            btn_style = "success" if sched["is_active"] else "primary"
        else:
            info = f"{cnt}টি | টাইম সেট নেই"
            btn_style = "primary"
        label = f"📢 {cname} ({info})"
        rows.append([{"text": label, "callback_data": f"sched_ch:{cid}", "style": btn_style}])

    rows.append([{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}])
    send_message(
        chat_id,
        "⏰ শিডিউল পোস্ট — যে চ্যানেলে শিডিউল পোস্ট করতে চাও তা সিলেক্ট করো:",
        reply_markup=inline_keyboard(rows),
    )


def show_channel_schedule_dashboard(chat_id, channel_id: str) -> None:
    sched = db.get_channel_schedule(channel_id)
    pending_cnt = db.count_pending_scheduled_posts(channel_id)
    ch_name = resolve_channel_name(channel_id)

    if sched:
        interval_txt = format_interval(sched["interval_minutes"])
        status_txt = "চালু ✅" if sched["is_active"] else "বিরতি ⏸️"
        toggle_btn_text = "⏸️ বিরতি দাও" if sched["is_active"] else "▶️ চালু করো"
        toggle_btn_style = "danger" if sched["is_active"] else "success"
    else:
        interval_txt = "সেট করা হয়নি"
        status_txt = "বন্ধ ⏸️"
        toggle_btn_text = "▶️ চালু করো (ডিফল্ট ১ ঘন্টা)"
        toggle_btn_style = "success"

    text = (
        f"⏰ শিডিউল ড্যাশবোর্ড\n\n"
        f"📢 চ্যানেল: {ch_name}\n"
        f"📥 কিউতে থাকা পোস্ট: {pending_cnt} টি\n"
        f"⏱️ ইন্টারভাল টাইম: {interval_txt}\n"
        f"📌 স্ট্যাটাস: {status_txt}\n\n"
        "তুমি আগে পোস্ট যোগ করে পরে টাইম সেট করতে পারো, অথবা আগে টাইম সেট করে পরে পোস্ট যোগ করতে পারো।"
    )
    rows = [
        [{"text": "📥 পোস্ট যোগ করো (কিউ মোড)", "callback_data": f"sched_add:{channel_id}", "style": "success"}],
        [{"text": "⏱️ টাইম সেট করো", "callback_data": f"sched_time:{channel_id}", "style": "primary"}],
        [{"text": toggle_btn_text, "callback_data": f"sched_toggle:{channel_id}", "style": toggle_btn_style}],
    ]
    if pending_cnt > 0:
        rows.append([{"text": "🚀 এখনই ১টা পোস্ট করো", "callback_data": f"sched_post_now:{channel_id}", "style": "primary"}])
        rows.append([{"text": "🗑️ কিউ খালি করো", "callback_data": f"sched_clear:{channel_id}", "style": "danger"}])
    rows.append([
        {"text": "🔙 চ্যানেল লিস্ট", "callback_data": "schedule_menu", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, text, reply_markup=inline_keyboard(rows))


def show_schedule_time_picker(chat_id, channel_id: str) -> None:
    ch_name = resolve_channel_name(channel_id)
    rows = [
        [{"text": "১৫ মিনিট", "callback_data": f"sched_set_t:15:{channel_id}", "style": "primary"},
         {"text": "৩০ মিনিট", "callback_data": f"sched_set_t:30:{channel_id}", "style": "primary"}],
        [{"text": "১ ঘন্টা", "callback_data": f"sched_set_t:60:{channel_id}", "style": "primary"},
         {"text": "২ ঘন্টা", "callback_data": f"sched_set_t:120:{channel_id}", "style": "primary"}],
        [{"text": "৩ ঘন্টা", "callback_data": f"sched_set_t:180:{channel_id}", "style": "primary"},
         {"text": "৬ ঘন্টা", "callback_data": f"sched_set_t:360:{channel_id}", "style": "primary"}],
        [{"text": "✏️ নিজের মতো টাইম লিখো", "callback_data": f"sched_custom_t:{channel_id}", "style": "success"}],
        [{"text": "🔙 ফিরে যাও", "callback_data": f"sched_ch:{channel_id}", "style": "primary"}],
    ]
    send_message(
        chat_id,
        f"⏱️ {ch_name}-এ কত সময় পরপর অটোমেটিক পোস্ট যাবে তা সিলেক্ট করো:",
        reply_markup=inline_keyboard(rows),
    )


def queue_mode_keyboard(channel_id: str) -> dict:
    return inline_keyboard([
        [{"text": "⏱️ টাইম সেট করো", "callback_data": f"sched_time:{channel_id}", "style": "primary"}],
        [{"text": "✅ পোস্ট যোগ শেষ (ড্যাশবোর্ড)", "callback_data": f"sched_done:{channel_id}", "style": "success"}],
    ])


def show_header_footer(chat_id) -> None:
    s = db.get_settings()
    header = s.get("header") or "(খালি)"
    footer = s.get("footer") or "(খালি)"
    send_message(chat_id, f"হেডার:\n{header}\n\nফুটার:\n{footer}")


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
        db.set_pending(chat_id, state=None, selected_category=None, schedule_channel_id=None)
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

    # ---------- schedule callbacks ----------
    elif data == "schedule_menu":
        db.set_pending(chat_id, state=None, schedule_channel_id=None)
        show_schedule_menu(chat_id)

    elif data.startswith("sched_ch:"):
        ch_id = data.split(":", 1)[1]
        db.set_pending(chat_id, state=None, schedule_channel_id=None)
        show_channel_schedule_dashboard(chat_id, ch_id)

    elif data.startswith("sched_done:"):
        ch_id = data.split(":", 1)[1]
        db.set_pending(chat_id, state=None, schedule_channel_id=None, link=None, file_id=None, media_type=None)
        show_channel_schedule_dashboard(chat_id, ch_id)

    elif data.startswith("sched_add:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(chat_id, state="schedule_queue", schedule_channel_id=ch_id, link=None, file_id=None, media_type=None)
        send_message(
            chat_id,
            f"📥 শিডিউল কিউ মোড চালু হয়েছে!\n📢 চ্যানেল: {ch_name}\n\n"
            "এখন একটার পর একটা যত খুশি পোস্ট পাঠাও (১০০-১৫০টাও পাঠাতে পারো):\n"
            "• ছবি/GIF/ভিডিও-এর সাথে ক্যাপশনে লিংক দিলে সাথে সাথে কিউতে সেভ হবে\n"
            "• অথবা লিংক ও মিডিয়া আলাদা করে পাঠালেও কিউতে সেভ হবে\n\n"
            "পোস্ট পাঠানো শেষ হলে নিচের বাটনে ক্লিক করো:",
            reply_markup=queue_mode_keyboard(ch_id),
        )

    elif data.startswith("sched_time:"):
        ch_id = data.split(":", 1)[1]
        db.set_pending(chat_id, state=None, schedule_channel_id=None)
        show_schedule_time_picker(chat_id, ch_id)

    elif data.startswith("sched_set_t:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        _, mins_str, ch_id = parts
        mins = _safe_int(mins_str)
        if not mins or mins < 1:
            return
        ch_name = resolve_channel_name(ch_id)
        db.set_channel_schedule_interval(ch_id, mins, activate=True)
        send_message(
            chat_id,
            f"⏱️ টাইম সেট হয়েছে ✅\n📢 চ্যানেল: {ch_name}\nএখন থেকে প্রতি {format_interval(mins)} পরপর ১টি করে পোস্ট অটোমেটিক যাবে।",
        )
        show_channel_schedule_dashboard(chat_id, ch_id)

    elif data.startswith("sched_custom_t:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(chat_id, state="awaiting_schedule_time", schedule_channel_id=ch_id)
        send_message(
            chat_id,
            f"⏱️ {ch_name}-এর জন্য ইন্টারভাল টাইম লিখো:\n"
            "উদাহরণ: `45m` (৪৫ মিনিট), `1h` (১ ঘন্টা), `2h` (২ ঘন্টা), অথবা শুধু মিনিট সংখ্যা যেমন `90`।",
        )

    elif data.startswith("sched_toggle:"):
        ch_id = data.split(":", 1)[1]
        new_active = db.toggle_channel_schedule(ch_id)
        msg = "▶️ শিডিউল চালু করা হয়েছে ✅" if new_active else "⏸️ শিডিউল বিরতিতে রাখা হয়েছে।"
        send_message(chat_id, msg)
        show_channel_schedule_dashboard(chat_id, ch_id)

    elif data.startswith("sched_post_now:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        post = db.claim_next_scheduled_post(ch_id)
        if not post:
            send_message(chat_id, "এই চ্যানেলের কিউতে কোনো পোস্ট নেই।")
        else:
            result = send_single_post(ch_id, post.get("file_id"), post.get("link") or "", post.get("media_type") or "photo")
            ok = bool(result.get("ok"))
            db.mark_scheduled_post_done(post["id"], ch_id, ok=ok)
            if ok:
                send_message(chat_id, f"🚀 ১টি শিডিউল পোস্ট এখনই {ch_name}-এ পাঠানো হয়েছে ✅")
            else:
                send_message(chat_id, f"❌ পোস্ট পাঠাতে ব্যর্থ হয়েছে ({ch_name})।")
        show_channel_schedule_dashboard(chat_id, ch_id)

    elif data.startswith("sched_clear:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        deleted = db.clear_scheduled_posts(ch_id)
        send_message(chat_id, f"🗑️ {ch_name}-এর {deleted}টি কিউ পোস্ট মুছে ফেলা হয়েছে।")
        show_channel_schedule_dashboard(chat_id, ch_id)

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
        db.set_pending(chat_id, state=None)
        send_message(
            chat_id,
            "চ্যানেল সিলেক্ট করা নেই। আবার শিডিউল পোস্ট থেকে চ্যানেল সিলেক্ট করো।",
            reply_markup=build_main_menu(),
        )
        return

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

    # Case 1: Media with caption -> queue immediately in 1 step
    if file_id and caption:
        cnt = db.add_scheduled_post(ch_id, file_id, media_type, caption)
        db.set_pending(chat_id, link=None, file_id=None, media_type=None)
        send_message(
            chat_id,
            f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📢 {ch_name}",
            reply_markup=queue_mode_keyboard(ch_id),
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
                    reply_markup=queue_mode_keyboard(ch_id),
                )
                return
            cnt = db.add_scheduled_post(ch_id, file_id, media_type, link)
            db.set_pending(chat_id, link=None, file_id=None, media_type=None)
            send_message(
                chat_id,
                f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📢 {ch_name}",
                reply_markup=queue_mode_keyboard(ch_id),
            )
        else:  # media_first
            db.set_pending(chat_id, file_id=file_id, media_type=media_type, link=None)
            send_message(chat_id, "মিডিয়া সেভ হয়েছে। এখন লিংক পাঠাও।", reply_markup=queue_mode_keyboard(ch_id))
        return

    # Case 3: Text message
    if text:
        if mode == "link_first":
            db.set_pending(chat_id, link=text, file_id=None, media_type=None)
            send_message(
                chat_id,
                "লিংক সেভ হয়েছে। এখন ছবি, GIF অথবা ভিডিও পাঠাও।",
                reply_markup=queue_mode_keyboard(ch_id),
            )
        else:  # media_first
            saved_fid = pending.get("file_id")
            saved_mtype = pending.get("media_type")
            if not saved_fid:
                send_message(
                    chat_id,
                    "আগে ছবি, GIF অথবা ভিডিও পাঠাও, তারপর লিংক দাও।",
                    reply_markup=queue_mode_keyboard(ch_id),
                )
                return
            cnt = db.add_scheduled_post(ch_id, saved_fid, saved_mtype, text)
            db.set_pending(chat_id, link=None, file_id=None, media_type=None)
            send_message(
                chat_id,
                f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📢 {ch_name}",
                reply_markup=queue_mode_keyboard(ch_id),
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
        db.set_pending(chat_id, state=None, selected_category=None, schedule_channel_id=None)
        s = db.get_settings()
        send_message(chat_id, help_text(s), reply_markup=build_main_menu(s))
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

    if state == "awaiting_schedule_time" and text:
        ch_id = pending.get("schedule_channel_id") if pending else None
        mins = parse_interval_minutes(text)
        if not mins or not ch_id:
            send_message(chat_id, "সঠিক টাইম লিখো (যেমন: 30m, 1h, 2h বা 90)।")
            return
        ch_name = resolve_channel_name(ch_id)
        db.set_channel_schedule_interval(ch_id, mins, activate=True)
        db.set_pending(chat_id, state=None, schedule_channel_id=None)
        send_message(
            chat_id,
            f"⏱️ টাইম সেট হয়েছে ✅\n📢 চ্যানেল: {ch_name}\nএখন থেকে প্রতি {format_interval(mins)} পরপর ১টি করে পোস্ট অটোমেটিক যাবে।",
        )
        show_channel_schedule_dashboard(chat_id, ch_id)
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
