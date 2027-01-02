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

_MEDIA_ICONS = {
    "photo": "🖼️ ছবি",
    "animation": "🎞️ GIF",
    "video": "🎬 ভিডিও",
    "text": "📝 টেক্সট",
}
_QUALITY_LABELS = {
    db.QUALITY_HIGH: "🔥 High",
    db.QUALITY_MEDIUM: "⚡ Medium",
    db.QUALITY_LOW: "🌿 Low",
}
_QUALITY_ICONS = {
    db.QUALITY_HIGH: "🔥",
    db.QUALITY_MEDIUM: "⚡",
    db.QUALITY_LOW: "🌿",
}
_QUEUE_PAGE_SIZE = 5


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


def _cat_display(cat_name: str) -> str:
    return f"{db.DEFAULT_CATEGORY} (ডিফল্ট)" if cat_name == db.DEFAULT_CATEGORY else cat_name


def _quality_label(quality: str) -> str:
    return _QUALITY_LABELS.get(db.norm_quality(quality), "⚡ Medium")


def _quality_icon(quality: str) -> str:
    return _QUALITY_ICONS.get(db.norm_quality(quality), "⚡")


def _resolve_category(cat_id: int) -> tuple[int, Optional[str]]:
    cid_i = int(cat_id or 0)
    if cid_i == 0:
        return 0, db.DEFAULT_CATEGORY
    cat = db.get_category_by_id(cid_i)
    if not cat:
        return 0, None
    return int(cat["id"]), cat["name"]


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
        [{"text": "📊 পোস্ট অ্যানালিটিক্স", "callback_data": "analytics_menu", "style": "success"},
         {"text": "🎛️ পোস্ট ফিল্টার", "callback_data": "pf_menu", "style": "primary"}],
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
        "   - '📁 ক্যাটাগরি' থেকে একটি ক্যাটাগরিতে একাধিক চ্যানেল যুক্ত করতে পারবে\n"
        "   - '⏰ শিডিউল পোস্ট' → ক্যাটাগরি → High / Medium / Low কোয়ালিটি সিলেক্ট করে পোস্ট কিউ ও আলাদা টাইমে অটো পোস্ট চালু/বন্ধ করতে পারবে\n"
        "   - '📥 কিউ ম্যানেজার' থেকে সব কিউ পোস্ট দেখা, প্রিভিউ, সবার আগে আনা ও ডিলিট করা যাবে\n"
        "   - '🎛️ পোস্ট ফিল্টার' থেকে নির্দিষ্ট চ্যানেলের জন্য পুরোনো হেডার/ফুটার ও টেক্সট/লিংক বদলে নতুনটা সেট করা যাবে\n"
        "   - '📊 পোস্ট অ্যানালিটিক্স' থেকে আজ, গতকাল, ৭ দিন, ৩০ দিন ও মোট সফল পোস্টের হিসাব দেখা যাবে\n\n"
        "মেনু থেকে অর্ডার, সাইলেন্ট মোড, ক্যাটাগরি, শিডিউল, কিউ, পোস্ট ফিল্টার, অ্যানালিটিক্স, চ্যানেল, হেডার ও ফুটার ম্যানেজ করতে পারো।"
    )


def _normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _build_flexible_pattern(target: str) -> str:
    """Build a whitespace-tolerant regex matching `target` even if Telegram copy-paste altered spacing/blank lines."""
    lines = _normalize_newlines(target).strip().split("\n")
    parts = []
    for ln in lines:
        s = ln.strip()
        if s:
            tokens = [re.escape(tok) for tok in s.split()]
            parts.append(r"[ \t]+".join(tokens))
    if not parts:
        return ""
    return r"[ \t]*\n+[ \t]*".join(parts)


def _strip_block_smart(body: str, target: str, position: str = "any") -> tuple[str, bool]:
    """Remove `target` header/footer block from `body` tolerating minor spacing/newline differences."""
    clean_target = _normalize_newlines(target).strip()
    if not clean_target or not body:
        return body, False

    pat = _build_flexible_pattern(clean_target)
    if not pat:
        return body, False

    if position == "start":
        m = re.match(r"^\s*" + pat + r"(?:[ \t]*\n+|[ \t]*$)", body)
        if m:
            return body[m.end():].lstrip("\n "), True
        if clean_target in body:
            return body.replace(clean_target, "", 1).strip(), True
        new_body, cnt = re.subn(pat, "", body, count=1)
        return (new_body.strip(), True) if cnt else (body, False)

    if position == "end":
        m = re.search(r"(?:^|\n+[ \t]*)" + pat + r"\s*$", body)
        if m:
            return body[:m.start()].rstrip("\n "), True
        idx = body.rfind(clean_target)
        if idx != -1:
            return (body[:idx] + body[idx + len(clean_target):]).strip(), True
        matches = list(re.finditer(pat, body))
        if matches:
            last = matches[-1]
            return (body[:last.start()] + body[last.end():]).strip(), True
        return body, False

    if clean_target in body:
        return body.replace(clean_target, "").strip(), True
    new_body, cnt = re.subn(pat, "", body)
    return (new_body.strip(), True) if cnt else (body, False)


def build_caption(link: str, settings: dict = None, channel_id: Optional[str] = None) -> str:
    s = settings if settings is not None else db.get_settings()
    global_header = (s.get("header") or "").strip()
    global_footer = (s.get("footer") or "").strip()
    body = _normalize_newlines(link or "").strip()

    flt = db.get_channel_filter(str(channel_id)) if channel_id else None
    if not flt or not flt.get("enabled") or not db.has_filter_rules(flt):
        parts = [p for p in [global_header, body, global_footer] if p]
        return "\n\n".join(parts)

    old_h = (flt.get("old_header") or "").strip()
    new_h = (flt.get("new_header") or "").strip()
    old_f = (flt.get("old_footer") or "").strip()
    new_f = (flt.get("new_footer") or "").strip()

    # 1. Remove old header / old footer from the forwarded post caption
    if old_h:
        body, _ = _strip_block_smart(body, old_h, position="start")
    if old_f:
        body, _ = _strip_block_smart(body, old_f, position="end")

    # 2. Apply custom find->replace rules on the middle body (protects new header/footer)
    for rule in flt.get("replace_rules") or []:
        old_s = (rule.get("old") or "").strip()
        new_s = (rule.get("new") or "").strip()
        if not old_s:
            continue
        if old_s in body:
            body = body.replace(old_s, new_s)
        else:
            pat = _build_flexible_pattern(old_s)
            if pat:
                body = re.sub(pat, lambda _: new_s, body)

    body = re.sub(r"\n{3,}", "\n\n", body).strip()

    # 3. Prefer channel's configured header/footer over global header/footer when header/footer filter is set
    final_header = new_h if (old_h or new_h) else global_header
    final_footer = new_f if (old_f or new_f) else global_footer

    parts = [p for p in [final_header, body, final_footer] if p]
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(parts)).strip()


def send_single_post(
    channel_id: str,
    file_id: Optional[str],
    link: str,
    media_type: str,
    settings: dict = None,
    apply_filter: bool = True,
) -> dict:
    s = settings if settings is not None else db.get_settings()
    caption = build_caption(link or "", settings=s, channel_id=str(channel_id) if apply_filter else None)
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


def _publish_scheduled_to_category(
    category: str,
    file_id: Optional[str],
    link: str,
    media_type: str,
    settings: dict = None,
) -> tuple[int, list[str], int]:
    """Broadcast a scheduled post to ALL channels inside `category`. Returns (sent, failed_names, total_channels)."""
    channels = db.list_channels(category=category)
    if not channels:
        return 0, [], 0
    s = settings if settings is not None else db.get_settings()
    sent, failed = 0, []
    for ch in channels:
        result = send_single_post(ch["chat_id"], file_id, link, media_type, settings=s)
        ok = bool(result.get("ok"))
        db.record_post_event(ch["chat_id"], source="scheduled", media_type=media_type, ok=ok)
        if ok:
            sent += 1
        else:
            logger.warning(
                f"PostBot scheduled post failed for channel {ch['chat_id']} [{category}]: {result.get('description') or result}"
            )
            failed.append(resolve_channel_name(ch))
    return sent, failed, len(channels)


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
    """Called by background scheduler or /postbot/cron to publish 1 queued post per due (category, quality) to all its channels."""
    with _cron_lock:
        db.recover_stale_processing_posts(600)
        due = db.get_due_schedules()
        settings = db.get_settings()
        silent = settings.get("silent_mode", "off") == "on"
        processed = []
        for sched in due:
            cat = sched.get("category") or db.DEFAULT_CATEGORY
            qual = db.norm_quality(sched.get("quality"))
            channels = db.list_channels(category=cat)
            if not channels:
                continue
            post = db.claim_next_scheduled_post(cat, qual)
            if not post:
                continue
            mtype = post.get("media_type") or "photo"
            sent, failed, total_ch = _publish_scheduled_to_category(
                cat,
                post.get("file_id"),
                post.get("link") or "",
                mtype,
                settings=settings,
            )
            ok = sent > 0
            db.mark_scheduled_post_done(post["id"], cat, qual, ok=ok, is_manual=False)
            processed.append(
                {
                    "category": cat,
                    "quality": qual,
                    "post_id": post["id"],
                    "sent_channels": sent,
                    "total_channels": total_ch,
                    "ok": ok,
                    "silent": silent,
                }
            )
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

    filters_map = db.list_channel_filters()
    grouped = {}
    for c in channels:
        cat = c.get("category") or db.DEFAULT_CATEGORY
        grouped.setdefault(cat, []).append(c)

    blocks = []
    for cat, items in grouped.items():
        lines = [f"📁 {_cat_display(cat)} ({len(items)}টি চ্যানেল):"]
        for c in items:
            name = resolve_channel_name(c)
            flt = filters_map.get(c["chat_id"])
            tag = ""
            if flt and db.has_filter_rules(flt):
                tag = " [🎛️ ফিল্টার চালু]" if flt.get("enabled") else " [🎛️ ফিল্টার বন্ধ]"
            lines.append(f"  • 📢 {name}{tag}")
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


def _all_categories_with_default() -> list[dict]:
    return [{"id": 0, "name": db.DEFAULT_CATEGORY}] + db.list_categories()


def show_categories_menu(chat_id) -> None:
    categories = db.list_categories()
    all_channels = db.list_channels()
    ch_counts = {}
    for ch in all_channels:
        cat = ch.get("category") or db.DEFAULT_CATEGORY
        ch_counts[cat] = ch_counts.get(cat, 0) + 1
    q_counts = db.count_pending_scheduled_posts()

    lines = ["📁 ক্যাটাগরি ম্যানেজার\n"]
    lines.append("যেকোনো ক্যাটাগরিতে ক্লিক করে ওই ক্যাটাগরির চ্যানেল যোগ/পরিবর্তন এবং High / Medium / Low কিউ ম্যানেজ করতে পারবে:\n")

    rows = []
    for cat in _all_categories_with_default():
        cname = cat["name"]
        cid = int(cat["id"])
        ch_n = ch_counts.get(cname, 0)
        q_n = q_counts.get(cname, 0)
        lines.append(f"• 📁 {_cat_display(cname)} — 📢 {ch_n} চ্যানেল | 📦 {q_n} কিউ")
        rows.append([
            {
                "text": f"📁 {_cat_display(cname)} (📢 {ch_n} | 📦 {q_n})",
                "callback_data": f"cq_cat:{cid}",
                "style": "primary",
            }
        ])

    rows.append([{"text": "➕ নতুন ক্যাটাগরি যোগ", "callback_data": "add_category", "style": "success"}])
    if categories:
        rows.append([{"text": "➖ ক্যাটাগরি মুছুন", "callback_data": "delete_category_menu", "style": "danger"}])
    rows.append([{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}])

    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_category_channels_manager(chat_id, cat_id: int) -> None:
    resolved_id, cat_name = _resolve_category(cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।", reply_markup=build_main_menu())
        return

    all_channels = db.list_channels()
    filters_map = db.list_channel_filters()
    in_cat = [c for c in all_channels if (c.get("category") or db.DEFAULT_CATEGORY) == cat_name]
    others = [c for c in all_channels if (c.get("category") or db.DEFAULT_CATEGORY) != cat_name]

    lines = [
        f"📢 চ্যানেল ম্যানেজ — 📁 {_cat_display(cat_name)}\n",
        f"✅ এই ক্যাটাগরিতে যুক্ত চ্যানেল: {len(in_cat)} টি",
        "ℹ️ প্রতিটি চ্যানেল শুধু ১টি ক্যাটাগরিতে থাকে। নিচে যেকোনো চ্যানেলে ক্লিক করলে সেটি এই ক্যাটাগরিতে যুক্ত/সরে যাবে:\n",
    ]
    if in_cat:
        for c in in_cat:
            flt = filters_map.get(c["chat_id"])
            ftag = " (🎛️ ফিল্টার)" if (flt and flt.get("enabled") and db.has_filter_rules(flt)) else ""
            lines.append(f"  ✅ {resolve_channel_name(c)}{ftag}")
    else:
        lines.append("  (এখনো কোনো চ্যানেল যুক্ত নেই)")

    rows = []
    for c in in_cat:
        cname = resolve_channel_name(c)
        rows.append([
            {
                "text": f"✅ {cname}",
                "callback_data": f"cat_ch_tog:{resolved_id}:{c['chat_id']}",
                "style": "success",
            }
        ])
    for c in others:
        cname = resolve_channel_name(c)
        other_cat = _cat_display(c.get("category") or db.DEFAULT_CATEGORY)
        rows.append([
            {
                "text": f"⬜ {cname} ({other_cat})",
                "callback_data": f"cat_ch_tog:{resolved_id}:{c['chat_id']}",
                "style": "primary",
            }
        ])

    rows.append([{"text": "➕ নতুন চ্যানেল ID যোগ করো", "callback_data": f"cat_ch_add:{resolved_id}", "style": "success"}])
    rows.append([
        {"text": "🔙 ক্যাটাগরি ড্যাশবোর্ড", "callback_data": f"cq_cat:{resolved_id}", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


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


_POSTBOT_RECENT_DETECT: dict[str, float] = {}


def handle_my_chat_member(mcm: dict) -> None:
    """Auto-notify admin(s) when the bot is promoted to admin in a channel (isolated from other bots)."""
    admin_ids = get_admin_ids()
    if not admin_ids:
        return
    chat = mcm.get("chat") or {}
    if chat.get("type") != "channel":
        return

    old_status = (mcm.get("old_chat_member") or {}).get("status")
    new_status = (mcm.get("new_chat_member") or {}).get("status")
    if new_status != "administrator":
        return

    ch_id = str(chat["id"])
    already_saved = any(str(c.get("chat_id")) == ch_id for c in (db.list_channels() or []))
    if old_status == "administrator" and already_saved:
        return
    now_ts = time.time()
    if old_status == "administrator" and (now_ts - _POSTBOT_RECENT_DETECT.get(ch_id, 0) < 30):
        return
    _POSTBOT_RECENT_DETECT[ch_id] = now_ts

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


# ---------- schedule & quality queue menus (Category -> High / Medium / Low) ----------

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


def _format_duration_bn(total_seconds: float) -> str:
    """Format a queue runway duration cleanly in Bengali (e.g., '45 মিনিট', '12 ঘন্টা', '1 দিন', '2 দিন 6 ঘন্টা')."""
    secs = max(0.0, float(total_seconds))
    if secs < 60:
        return "১ মিনিটের কম"
    total_mins = max(1, int(round(secs / 60.0)))
    if total_mins < 60:
        return f"{total_mins} মিনিট"
    total_hours, rem_mins = divmod(total_mins, 60)
    if total_hours < 24:
        return f"{total_hours} ঘন্টা {rem_mins} মিনিট" if rem_mins else f"{total_hours} ঘন্টা"
    days, rem_hours = divmod(total_hours, 24)
    if rem_mins >= 30:
        rem_hours += 1
        if rem_hours == 24:
            days += 1
            rem_hours = 0
    return f"{days} দিন {rem_hours} ঘন্টা" if rem_hours else f"{days} দিন"


def _compute_queue_runway(pending_cnt: int, sched: Optional[dict]) -> Optional[dict]:
    """Calculate how long `pending_cnt` queued posts will last at `sched`'s interval and exact finish time."""
    if pending_cnt <= 0 or not sched:
        return None
    interval_mins = int(sched.get("interval_minutes") or 0)
    if interval_mins < 1:
        return None
    interval_sec = interval_mins * 60
    is_active = bool(sched.get("is_active"))
    now = time.time()

    if is_active:
        next_run = sched.get("next_run_at")
        first_wait = max(0.0, float(next_run) - now) if next_run else 0.0
        remaining_sec = first_wait + max(0, pending_cnt - 1) * interval_sec
        finish_ts = now + remaining_sec
        finish_str = db.get_local_now(finish_ts).strftime("%d %b, %I:%M %p")
        return {
            "is_active": True,
            "seconds": remaining_sec,
            "duration_txt": _format_duration_bn(remaining_sec),
            "finish_ts": finish_ts,
            "finish_str": finish_str,
        }

    total_sec = pending_cnt * interval_sec
    return {
        "is_active": False,
        "seconds": total_sec,
        "duration_txt": _format_duration_bn(total_sec),
        "finish_ts": None,
        "finish_str": None,
    }


def _format_runway_line(pending_cnt: int, sched: Optional[dict]) -> str:
    if pending_cnt <= 0:
        return "কিউ খালি"
    rw = _compute_queue_runway(pending_cnt, sched)
    if not rw:
        return "টাইম সেট করা হয়নি"
    if rw["is_active"]:
        return f"{rw['duration_txt']} (শেষ: {rw['finish_str']})"
    return f"{rw['duration_txt']} চলবে (বিরতিতে ⏸️)"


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


def show_schedule_menu(chat_id) -> None:
    all_cats = _all_categories_with_default()
    all_channels = db.list_channels()
    ch_counts: dict[str, int] = {}
    for ch in all_channels:
        c = ch.get("category") or db.DEFAULT_CATEGORY
        ch_counts[c] = ch_counts.get(c, 0) + 1

    q_counts = db.count_pending_scheduled_posts()
    all_scheds = db.list_all_category_schedules()
    scheds_by_cat: dict[str, list] = {}
    for s in all_scheds:
        scheds_by_cat.setdefault(s["category"], []).append(s)

    rows = []
    for cat in all_cats:
        cname = cat["name"]
        cid = int(cat["id"])
        ch_n = ch_counts.get(cname, 0)
        q_n = q_counts.get(cname, 0)
        c_scheds = scheds_by_cat.get(cname, [])
        active_icons = "".join(
            _quality_icon(s["quality"])
            for s in sorted(c_scheds, key=lambda x: db.QUALITIES.index(x["quality"]) if x["quality"] in db.QUALITIES else 9)
            if s.get("is_active")
        )
        if active_icons:
            status_part = f"{active_icons} ▶️"
            style = "success"
        elif c_scheds:
            status_part = "বিরতি ⏸️"
            style = "primary"
        else:
            status_part = "বন্ধ"
            style = "primary"
        label = f"📁 {_cat_display(cname)} (📢{ch_n} | 📦{q_n} | {status_part})"
        rows.append([{"text": label, "callback_data": f"cq_cat:{cid}", "style": style}])

    rows.append([{"text": "➕ নতুন ক্যাটাগরি যোগ", "callback_data": "add_category", "style": "success"}])
    rows.append([
        {"text": "📥 কিউ ম্যানেজার", "callback_data": "queue_manager", "style": "primary"},
        {"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(
        chat_id,
        "⏰ শিডিউল পোস্ট — ক্যাটাগরি সিলেক্ট করো\n\n"
        "প্রতিটি ক্যাটাগরিতে একাধিক চ্যানেল যোগ করে 🔥 High / ⚡ Medium / 🌿 Low কোয়ালিটি অনুযায়ী আলাদা কিউ ও অটো পোস্ট চালাতে পারবে:",
        reply_markup=inline_keyboard(rows),
    )


def show_category_quality_hub(chat_id, cat_id: int) -> None:
    resolved_id, cat_name = _resolve_category(cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।", reply_markup=build_main_menu())
        return

    channels = db.list_channels(category=cat_name)
    q_by_qual = db.count_pending_by_quality(cat_name)
    sched_map = db.get_category_schedules_map(cat_name)

    total_q = sum(q_by_qual.values())
    ch_names = [resolve_channel_name(c) for c in channels]
    if ch_names:
        ch_preview = ", ".join(ch_names[:5]) + (f" (+{len(ch_names) - 5}টি)" if len(ch_names) > 5 else "")
    else:
        ch_preview = "কোনো চ্যানেল নেই — নিচ থেকে চ্যানেল যোগ করো"

    lines = [
        f"⏰ শিডিউল ও কিউ — 📁 {_cat_display(cat_name)}\n",
        f"📢 যুক্ত চ্যানেল ({len(channels)} টি): {ch_preview}",
        f"📦 মোট কিউ পোস্ট: {total_q} টি\n",
        "কোয়ালিটি সিলেক্ট করো (পোস্ট কিউ করা, টাইম সেট ও অটো পোস্ট অন/অফ করার জন্য):",
    ]

    rows = []
    for qual in db.QUALITIES:
        cnt = q_by_qual.get(qual, 0)
        sc = sched_map.get(qual)
        qlbl = _quality_label(qual)
        if sc:
            icon = "▶️" if sc["is_active"] else "⏸️"
            eta = _format_eta(sc.get("next_run_at"), sc["is_active"]) if cnt > 0 else "খালি"
            rw = _compute_queue_runway(cnt, sc)
            rw_part = f" | ⏳ {rw['duration_txt']}" if rw else ""
            meta = f"{cnt}টি | {format_interval(sc['interval_minutes'])} {icon}"
            if cnt > 0 and sc["is_active"]:
                end_part = f" (শেষ: {rw['finish_str']})" if rw else ""
                lines.append(f"• {qlbl}: {cnt}টি ({eta}{rw_part}{end_part})")
            elif cnt > 0:
                lines.append(f"• {qlbl}: {cnt}টি (বিরতিতে ⏸️{rw_part})")
            style = "success" if sc["is_active"] else "primary"
        else:
            meta = f"{cnt}টি | টাইম নেই"
            if cnt > 0:
                lines.append(f"• {qlbl}: {cnt}টি (টাইম সেট নেই)")
            style = "primary"
        rows.append([{"text": f"{qlbl} ({meta})", "callback_data": f"cq_q:{resolved_id}:{qual}", "style": style}])

    rows.append([{"text": f"📢 চ্যানেল ম্যানেজ ({len(channels)}টি)", "callback_data": f"cat_chs:{resolved_id}", "style": "primary"}])
    if sched_map:
        rows.append([
            {"text": "▶️ সব কোয়ালিটি চালু", "callback_data": f"cq_all_on:{resolved_id}", "style": "success"},
            {"text": "⏸️ সব কোয়ালিটি বিরতি", "callback_data": f"cq_all_off:{resolved_id}", "style": "danger"},
        ])
    rows.append([
        {"text": "🔙 ক্যাটাগরি লিস্ট", "callback_data": "schedule_menu", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_quality_schedule_dashboard(chat_id, cat_id: int, quality: str) -> None:
    resolved_id, cat_name = _resolve_category(cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_schedule_menu(chat_id)
        return

    qual = db.norm_quality(quality)
    channels = db.list_channels(category=cat_name)
    sched = db.get_category_schedule(cat_name, qual)
    pending_cnt = db.count_pending_scheduled_posts(category=cat_name, quality=qual)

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

    warn_ch = (
        "\n⚠️ এই ক্যাটাগরিতে এখনো কোনো চ্যানেল নেই — অটো পোস্ট চালানোর আগে চ্যানেল যোগ করো।"
        if not channels
        else ""
    )

    runway_txt = _format_runway_line(pending_cnt, sched)
    text = (
        f"⏰ কিউ ও শিডিউল ড্যাশবোর্ড\n\n"
        f"📁 ক্যাটাগরি: {_cat_display(cat_name)} (📢 {len(channels)} টি চ্যানেল)\n"
        f"🎯 কোয়ালিটি: {_quality_label(qual)}\n"
        f"📥 কিউতে থাকা পোস্ট: {pending_cnt} টি\n"
        f"⏱️ ইন্টারভাল টাইম: {interval_txt}\n"
        f"📌 স্ট্যাটাস: {status_txt}\n"
        f"🕒 পরবর্তী পোস্ট: {eta_txt}\n"
        f"⏳ কিউ চলবে: {runway_txt}"
        f"{warn_ch}\n\n"
        "এই কোয়ালিটি চালু করলে নির্দিষ্ট সময় পরপর কিউয়ের পোস্টগুলো এই ক্যাটাগরির সব চ্যানেলে অটোমেটিক পোস্ট হবে।"
    )
    rows = [
        [{"text": "📥 পোস্ট যোগ করো (কিউ মোড)", "callback_data": f"cq_add:{resolved_id}:{qual}", "style": "success"}],
        [{"text": "⏱️ টাইম সেট করো", "callback_data": f"cq_time:{resolved_id}:{qual}", "style": "primary"}],
        [{"text": toggle_btn_text, "callback_data": f"cq_tog:{resolved_id}:{qual}", "style": toggle_btn_style}],
    ]
    if pending_cnt > 0:
        rows.append([{"text": f"📋 কিউ পোস্ট দেখো ও ম্যানেজ ({pending_cnt})", "callback_data": f"cq_qv:{resolved_id}:{qual}:0", "style": "primary"}])
        rows.append([{"text": f"🚀 এখনই ১টা পোস্ট করো ({len(channels)} চ্যানেলে)", "callback_data": f"cq_now:{resolved_id}:{qual}", "style": "primary"}])
        rows.append([{"text": "🗑️ এই কোয়ালিটির কিউ খালি করো", "callback_data": f"cq_ca:{resolved_id}:{qual}", "style": "danger"}])
    rows.append([{"text": f"📢 চ্যানেল ম্যানেজ ({len(channels)}টি)", "callback_data": f"cat_chs:{resolved_id}", "style": "primary"}])
    rows.append([
        {"text": "🔙 কোয়ালিটি লিস্ট", "callback_data": f"cq_cat:{resolved_id}", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, text, reply_markup=inline_keyboard(rows))


def show_schedule_time_picker(chat_id, cat_id: int, quality: str) -> None:
    resolved_id, cat_name = _resolve_category(cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_schedule_menu(chat_id)
        return
    qual = db.norm_quality(quality)
    rows = [
        [{"text": "১৫ মিনিট", "callback_data": f"cq_st:15:{resolved_id}:{qual}", "style": "primary"},
         {"text": "৩০ মিনিট", "callback_data": f"cq_st:30:{resolved_id}:{qual}", "style": "primary"}],
        [{"text": "১ ঘন্টা", "callback_data": f"cq_st:60:{resolved_id}:{qual}", "style": "primary"},
         {"text": "২ ঘন্টা", "callback_data": f"cq_st:120:{resolved_id}:{qual}", "style": "primary"}],
        [{"text": "৩ ঘন্টা", "callback_data": f"cq_st:180:{resolved_id}:{qual}", "style": "primary"},
         {"text": "৬ ঘন্টা", "callback_data": f"cq_st:360:{resolved_id}:{qual}", "style": "primary"}],
        [{"text": "✏️ নিজের মতো টাইম লিখো", "callback_data": f"cq_ct:{resolved_id}:{qual}", "style": "success"}],
        [{"text": "🔙 ফিরে যাও", "callback_data": f"cq_q:{resolved_id}:{qual}", "style": "primary"}],
    ]
    send_message(
        chat_id,
        f"⏱️ 📁 {_cat_display(cat_name)} | 🎯 {_quality_label(qual)}\n"
        "কত সময় পরপর এই ক্যাটাগরির সব চ্যানেলে অটোমেটিক পোস্ট যাবে তা সিলেক্ট করো:",
        reply_markup=inline_keyboard(rows),
    )


def queue_mode_keyboard(cat_id: int, quality: str) -> dict:
    qual = db.norm_quality(quality)
    return inline_keyboard([
        [{"text": "⏱️ টাইম সেট করো", "callback_data": f"cq_time:{cat_id}:{qual}", "style": "primary"}],
        [{"text": "✅ পোস্ট যোগ শেষ (ড্যাশবোর্ড)", "callback_data": f"cq_done:{cat_id}:{qual}", "style": "success"}],
    ])


def show_header_footer(chat_id) -> None:
    s = db.get_settings()
    header = s.get("header") or "(খালি)"
    footer = s.get("footer") or "(খালি)"
    send_message(chat_id, f"হেডার:\n{header}\n\nফুটার:\n{footer}")


# ---------- analytics & queue manager views ----------

def show_analytics_dashboard(chat_id) -> None:
    stats = db.get_analytics_summary()
    counts = db.count_pending_scheduled_posts()
    schedules = db.list_all_category_schedules()

    total_q = sum(counts.values())
    q_cats = sum(1 for v in counts.values() if v > 0)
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

    runway_lines = []
    for sc in schedules:
        c_name = sc["category"]
        q_name = sc["quality"]
        q_cnt = db.count_pending_scheduled_posts(category=c_name, quality=q_name)
        if q_cnt > 0:
            rw = _compute_queue_runway(q_cnt, sc)
            if rw:
                if rw["is_active"]:
                    runway_lines.append(
                        f"   • {_quality_icon(q_name)} {_cat_display(c_name)} ({q_name.title()}): "
                        f"{q_cnt}টি → ⏳ {rw['duration_txt']} (শেষ: {rw['finish_str']})"
                    )
                else:
                    runway_lines.append(
                        f"   • {_quality_icon(q_name)} {_cat_display(c_name)} ({q_name.title()}): "
                        f"{q_cnt}টি → ⏳ {rw['duration_txt']} (বিরতি ⏸️)"
                    )
    runway_block = ("\n⏳ কিউ শেষ হওয়ার হিসাব:\n" + "\n".join(runway_lines[:10])) if runway_lines else ""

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
        f"   • কিউতে আছে: {total_q} টি পোস্ট ({q_cats} টি ক্যাটাগরিতে)\n"
        f"   • কোয়ালিটি শিডিউল চালু: {active_sched} টি | বিরতিতে: {paused_sched} টি"
        f"{runway_block}"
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
    channels = db.list_channels()
    ch_map = {c["chat_id"]: c for c in channels}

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
        name = resolve_channel_name(ch_map.get(cid, cid))
        cat_lbl = _cat_display((ch_map.get(cid) or {}).get("category") or db.DEFAULT_CATEGORY) if cid in ch_map else ""
        cat_tag = f" [📁 {cat_lbl}]" if cat_lbl else ""
        tot = st.get("total_ok", 0)
        tod = st.get("today_ok", 0)
        d7 = st.get("last_7d_ok", 0)
        lines.append(f"{idx}. 📢 {name}{cat_tag}\n   ✅ মোট: {tot} | 🟢 আজ: {tod} | 📆 ৭ দিন: {d7}")

    if len(all_cids) > 25:
        lines.append(f"\n… এবং আরও {len(all_cids) - 25} টি চ্যানেল")

    kb = inline_keyboard([
        [{"text": "📊 মূল অ্যানালিটিক্স", "callback_data": "analytics_menu", "style": "success"},
         {"text": "📥 কিউ ম্যানেজার", "callback_data": "queue_manager", "style": "primary"}],
        [{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}],
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=kb)


def show_queue_manager(chat_id) -> None:
    all_cats = _all_categories_with_default()
    all_channels = db.list_channels()
    ch_counts: dict[str, int] = {}
    for ch in all_channels:
        c = ch.get("category") or db.DEFAULT_CATEGORY
        ch_counts[c] = ch_counts.get(c, 0) + 1

    q_counts = db.count_pending_scheduled_posts()
    all_scheds = db.list_all_category_schedules()
    scheds_by_cat: dict[str, list] = {}
    for s in all_scheds:
        scheds_by_cat.setdefault(s["category"], []).append(s)

    total_q = sum(q_counts.values())
    q_cats = sum(1 for v in q_counts.values() if v > 0)
    active_cnt = sum(1 for sc in all_scheds if sc.get("is_active"))
    paused_cnt = sum(1 for sc in all_scheds if not sc.get("is_active"))

    lines = [
        "📥 কিউ ম্যানেজার (ক্যাটাগরি ও কোয়ালিটি)\n",
        f"📦 মোট কিউতে থাকা পোস্ট: {total_q} টি ({q_cats}/{len(all_cats)} ক্যাটাগরিতে)",
        f"⚙️ কোয়ালিটি শিডিউল: ▶️ চালু {active_cnt} টি | ⏸️ বিরতি {paused_cnt} টি\n",
        "ক্যাটাগরি সিলেক্ট করে 🔥 High / ⚡ Medium / 🌿 Low কিউ দেখতে ও ম্যানেজ করতে পারো:",
    ]

    # Sort categories with pending posts first
    ordered = sorted(all_cats, key=lambda c: (-q_counts.get(c["name"], 0), c["id"]))
    rows = []
    for cat in ordered:
        cname = cat["name"]
        cid = int(cat["id"])
        ch_n = ch_counts.get(cname, 0)
        cnt = q_counts.get(cname, 0)
        by_q = db.count_pending_by_quality(cname)
        c_scheds = scheds_by_cat.get(cname, [])
        active_icons = "".join(
            _quality_icon(s["quality"])
            for s in sorted(c_scheds, key=lambda x: db.QUALITIES.index(x["quality"]) if x["quality"] in db.QUALITIES else 9)
            if s.get("is_active")
        )
        if cnt > 0 or active_icons:
            q_detail = f"🔥{by_q['high']} ⚡{by_q['medium']} 🌿{by_q['low']}"
            act_txt = f" ({active_icons} ▶️)" if active_icons else " (⏸️)"
            lines.append(f"• 📁 {_cat_display(cname)} [📢{ch_n}]: {q_detail}{act_txt}")
            sc_by_q = {s["quality"]: s for s in c_scheds}
            for qual in db.QUALITIES:
                q_cnt = by_q.get(qual, 0)
                if q_cnt <= 0:
                    continue
                rw = _compute_queue_runway(q_cnt, sc_by_q.get(qual))
                if rw and rw["is_active"]:
                    lines.append(f"   └ {_quality_label(qual)}: {q_cnt}টি → ⏳ {rw['duration_txt']} (শেষ: {rw['finish_str']})")
                elif rw:
                    lines.append(f"   └ {_quality_label(qual)}: {q_cnt}টি → ⏳ {rw['duration_txt']} (বিরতি ⏸️)")
        status_tag = f"{active_icons} ▶️" if active_icons else "⏸️"
        style = "success" if (cnt > 0 and active_icons) else "primary"
        rows.append([
            {
                "text": f"📁 {_cat_display(cname)} (📢{ch_n} | 📦{cnt} | {status_tag})",
                "callback_data": f"cq_cat:{cid}",
                "style": style,
            }
        ])

    rows.append([{"text": "➕ নতুন ক্যাটাগরি যোগ", "callback_data": "add_category", "style": "success"}])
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


def show_quality_queue_page(chat_id, cat_id: int, quality: str, page: int = 0) -> None:
    resolved_id, cat_name = _resolve_category(cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_queue_manager(chat_id)
        return

    qual = db.norm_quality(quality)
    channels = db.list_channels(category=cat_name)
    total = db.count_pending_scheduled_posts(category=cat_name, quality=qual)
    sched = db.get_category_schedule(cat_name, qual)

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
        db.list_pending_scheduled_posts(cat_name, quality=qual, limit=_QUEUE_PAGE_SIZE, offset=offset)
        if total > 0
        else []
    )

    runway_txt = _format_runway_line(total, sched)
    lines = [
        f"📥 কিউ লিস্ট — 📁 {_cat_display(cat_name)}\n",
        f"🎯 কোয়ালিটি: {_quality_label(qual)} | 📢 চ্যানেল: {len(channels)} টি",
        f"📦 মোট কিউ পোস্ট: {total} টি (পৃষ্ঠা {page + 1}/{total_pages})",
        f"⏱️ ইন্টারভাল: {interval_txt} | স্ট্যাটাস: {status_txt}",
        f"🕒 পরবর্তী পোস্ট: {eta_txt}",
        f"⏳ কিউ চলবে: {runway_txt}\n",
    ]

    rows = []
    if not items:
        lines.append("এই কোয়ালিটির কিউ বর্তমানে খালি। নিচের বাটন থেকে নতুন পোস্ট যোগ করতে পারো।")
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
                nav_row.append({"text": "◀️ আগে", "callback_data": f"cq_qv:{resolved_id}:{qual}:{page - 1}", "style": "primary"})
            nav_row.append({"text": f"{page + 1}/{total_pages}", "callback_data": f"cq_qv:{resolved_id}:{qual}:{page}", "style": "primary"})
            if page + 1 < total_pages:
                nav_row.append({"text": "পরে ▶️", "callback_data": f"cq_qv:{resolved_id}:{qual}:{page + 1}", "style": "primary"})
            rows.append(nav_row)

    rows.append([
        {"text": "📥 পোস্ট যোগ করো", "callback_data": f"cq_add:{resolved_id}:{qual}", "style": "success"},
        {"text": "⏱️ টাইম সেট", "callback_data": f"cq_time:{resolved_id}:{qual}", "style": "primary"},
    ])
    ctrl_row = [{"text": toggle_txt, "callback_data": f"cq_tog:{resolved_id}:{qual}", "style": toggle_style}]
    if total > 0:
        ctrl_row.append({"text": "🚀 পরেরটা পোস্ট করো", "callback_data": f"cq_now:{resolved_id}:{qual}", "style": "success"})
    rows.append(ctrl_row)
    if total > 0:
        rows.append([{"text": f"🗑️ এই কোয়ালিটির সব মুছুন ({total}টি)", "callback_data": f"cq_ca:{resolved_id}:{qual}", "style": "danger"}])
    rows.append([
        {"text": "🔙 ড্যাশবোর্ড", "callback_data": f"cq_q:{resolved_id}:{qual}", "style": "primary"},
        {"text": "🎯 কোয়ালিটি লিস্ট", "callback_data": f"cq_cat:{resolved_id}", "style": "primary"},
    ])

    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_queue_item_detail(chat_id, post_id: int, page: int = 0) -> None:
    post = db.get_scheduled_post_by_id(post_id)
    if not post or post.get("status") != "pending":
        send_message(chat_id, "এই পোস্টটি আর কিউতে নেই (হয়তো আগেই পোস্ট বা ডিলিট হয়ে গেছে)।", reply_markup=build_main_menu())
        return

    cat_name = post.get("category") or db.DEFAULT_CATEGORY
    qual = db.norm_quality(post.get("quality"))
    cat_id = db.get_category_id(cat_name)
    ch_cnt = len(db.list_channels(category=cat_name))
    m_icon = _MEDIA_ICONS.get(post.get("media_type") or "photo", "📎 মিডিয়া")
    prio = int(post.get("priority") or 0)
    prio_txt = "হ্যাঁ ⭐ (সবার আগে যাবে)" if prio > 0 else "সাধারণ (সিরিয়াল অনুযায়ী)"
    created_ts = post.get("created_at")
    created_str = db.get_local_now(created_ts).strftime("%d %b %Y, %I:%M %p") if created_ts else "অজানা"
    link_txt = (post.get("link") or "(খালি)")[:500]

    text = (
        f"📌 কিউ পোস্ট বিস্তারিত (#{post['id']})\n\n"
        f"📁 ক্যাটাগরি: {_cat_display(cat_name)} (📢 {ch_cnt} চ্যানেল)\n"
        f"🎯 কোয়ালিটি: {_quality_label(qual)}\n"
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
        [{"text": "🔙 কিউ লিস্ট", "callback_data": f"cq_qv:{cat_id}:{qual}:{page}", "style": "primary"}],
    ])
    send_message(chat_id, text, reply_markup=kb)


# ---------- per-channel post filter views ----------

def _filter_summary_badge(flt: Optional[dict]) -> tuple[str, str]:
    """Return (short_status_text, button_style) for channel list."""
    if not flt or not db.has_filter_rules(flt):
        return "⚪ সেট নেই", "primary"
    tags = []
    if (flt.get("old_header") or "").strip() or (flt.get("new_header") or "").strip():
        tags.append("হেডার")
    if (flt.get("old_footer") or "").strip() or (flt.get("new_footer") or "").strip():
        tags.append("ফুটার")
    if flt.get("replace_rules"):
        tags.append(f"{len(flt['replace_rules'])} রুল")
    detail = "/".join(tags)
    if flt.get("enabled"):
        return f"🟢 চালু ({detail})", "success"
    return f"🔴 বন্ধ ({detail})", "primary"


def _channel_short_label(ch: dict, name_counts: dict[str, int]) -> str:
    cname = resolve_channel_name(ch)
    if name_counts.get(cname, 0) > 1:
        cid = str(ch["chat_id"])
        return f"{cname} ({cid[-6:]})"
    return cname


def _channel_filter_mark(flt: Optional[dict]) -> tuple[str, str]:
    """Return (prefix_mark, button_style) clearly marking filtered vs normal channels."""
    if not flt or not db.has_filter_rules(flt):
        return "⚪", "primary"
    if flt.get("enabled"):
        return "✅ 🎛️", "success"
    return "⏸️ 🎛️", "primary"


def show_post_filter_menu(chat_id) -> None:
    channels = db.list_channels()
    if not channels:
        send_message(
            chat_id,
            "🎛️ পোস্ট ফিল্টার\n\nকোনো চ্যানেল যোগ করা নেই। আগে মেনু থেকে চ্যানেল যোগ করো।",
            reply_markup=build_main_menu(),
        )
        return

    filters_map = db.list_channel_filters()

    by_cat: dict[str, list[dict]] = {}
    total_filtered = 0
    total_active = 0
    for ch in channels:
        cat_name = db.norm_category(ch.get("category"))
        by_cat.setdefault(cat_name, []).append(ch)
        flt = filters_map.get(ch["chat_id"])
        if flt and db.has_filter_rules(flt):
            total_filtered += 1
            if flt.get("enabled"):
                total_active += 1

    paused_cnt = total_filtered - total_active
    normal_cnt = len(channels) - total_filtered

    lines = [
        "🎛️ পোস্ট ফিল্টার\n",
        f"🟢 ফিল্টার চালু: {total_active} টি | ⏸️ বন্ধ: {paused_cnt} টি | ⚪ নরমাল: {normal_cnt} টি\n",
        "যেকোনো ক্যাটাগরি সিলেক্ট করে ওই ক্যাটাগরির নির্দিষ্ট চ্যানেল বেছে ফিল্টার সেট করো।",
        "ℹ️ ফিল্টার শুধু তোমার সিলেক্ট করা নির্দিষ্ট চ্যানেলেই কাজ করবে — বাকি চ্যানেলগুলো নরমাল থাকবে:",
    ]

    rows = []
    if total_filtered > 0:
        rows.append([
            {
                "text": f"⭐ ফিল্টার যুক্ত চ্যানেলসমূহ ({total_filtered}টি)",
                "callback_data": "pf_active",
                "style": "success",
            }
        ])

    ordered_cats = _all_categories_with_default()
    seen_names = set()
    for cat in ordered_cats:
        cname = cat["name"]
        seen_names.add(cname)
        cat_chs = by_cat.get(cname) or []
        if not cat_chs:
            continue
        cid = int(cat["id"])
        f_cnt = sum(
            1 for c in cat_chs
            if (filters_map.get(c["chat_id"]) and db.has_filter_rules(filters_map.get(c["chat_id"])))
        )
        act_cnt = sum(
            1 for c in cat_chs
            if (filters_map.get(c["chat_id"]) and filters_map[c["chat_id"]].get("enabled") and db.has_filter_rules(filters_map[c["chat_id"]]))
        )
        if f_cnt > 0:
            btn_txt = f"📁 {_cat_display(cname)} — 📢 {len(cat_chs)} | 🎛️ {f_cnt}"
            style = "success" if act_cnt > 0 else "primary"
        else:
            btn_txt = f"📁 {_cat_display(cname)} — 📢 {len(cat_chs)}"
            style = "primary"
        rows.append([{"text": btn_txt, "callback_data": f"pf_cat:{cid}", "style": style}])

    for cname, cat_chs in by_cat.items():
        if cname in seen_names or not cat_chs:
            continue
        cid = db.get_category_id(cname)
        f_cnt = sum(
            1 for c in cat_chs
            if (filters_map.get(c["chat_id"]) and db.has_filter_rules(filters_map.get(c["chat_id"])))
        )
        btn_txt = f"📁 {_cat_display(cname)} — 📢 {len(cat_chs)}" + (f" | 🎛️ {f_cnt}" if f_cnt else "")
        rows.append([{"text": btn_txt, "callback_data": f"pf_cat:{cid}", "style": "success" if f_cnt else "primary"}])

    rows.append([{"text": "🔙 মেইন মেনু", "callback_data": "main_menu", "style": "primary"}])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_post_filter_category_channels(chat_id, cat_id: int) -> None:
    resolved_id, cat_name = _resolve_category(cat_id)
    if not cat_name:
        send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_post_filter_menu(chat_id)
        return

    cat_channels = db.list_channels(category=cat_name)
    if not cat_channels:
        send_message(
            chat_id,
            f"📁 {_cat_display(cat_name)} ক্যাটাগরিতে এখনো কোনো চ্যানেল যোগ করা নেই।",
        )
        show_post_filter_menu(chat_id)
        return

    filters_map = db.list_channel_filters()
    name_counts: dict[str, int] = {}
    for ch in cat_channels:
        nm = resolve_channel_name(ch)
        name_counts[nm] = name_counts.get(nm, 0) + 1

    f_cnt = sum(
        1 for c in cat_channels
        if (filters_map.get(c["chat_id"]) and db.has_filter_rules(filters_map.get(c["chat_id"])))
    )

    lines = [
        f"🎛️ পোস্ট ফিল্টার — 📁 {_cat_display(cat_name)}\n",
        f"📢 চ্যানেল: {len(cat_channels)} টি | 🎛️ ফিল্টার যুক্ত: {f_cnt} টি\n",
        "যেকোনো নির্দিষ্ট চ্যানেলে ক্লিক করে শুধু ওই চ্যানেলের ফিল্টার সেট বা এডিট করো",
        "(✅ 🎛️ = ফিল্টার চালু | ⏸️ 🎛️ = বন্ধ | ⚪ = নরমাল):",
    ]

    rows = []
    for ch in cat_channels:
        cid = ch["chat_id"]
        label = _channel_short_label(ch, name_counts)
        flt = filters_map.get(cid)
        mark, style = _channel_filter_mark(flt)
        if flt and db.has_filter_rules(flt):
            suffix = " (চালু)" if flt.get("enabled") else " (বন্ধ)"
        else:
            suffix = ""
        rows.append([
            {
                "text": f"{mark} {label}{suffix}",
                "callback_data": f"pf_ch:{cid}",
                "style": style,
            }
        ])

    rows.append([
        {"text": "🔙 সব ক্যাটাগরি", "callback_data": "pf_menu", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_post_filter_active_channels(chat_id) -> None:
    channels = db.list_channels()
    filters_map = db.list_channel_filters()
    name_counts: dict[str, int] = {}
    for ch in channels:
        nm = resolve_channel_name(ch)
        name_counts[nm] = name_counts.get(nm, 0) + 1

    filtered = []
    for ch in channels:
        flt = filters_map.get(ch["chat_id"])
        if flt and db.has_filter_rules(flt):
            filtered.append((ch, flt))

    if not filtered:
        send_message(chat_id, "এখনো কোনো চ্যানেলে পোস্ট ফিল্টার যোগ করা হয়নি। ক্যাটাগরি থেকে নির্দিষ্ট চ্যানেল সিলেক্ট করো।")
        show_post_filter_menu(chat_id)
        return

    lines = [
        f"⭐ ফিল্টার যুক্ত চ্যানেলসমূহ ({len(filtered)} টি)\n",
        "শুধুমাত্র নিচের চ্যানেলগুলোতে কাস্টম পোস্ট ফিল্টার যুক্ত আছে (বাকি সব চ্যানেল নরমাল):",
    ]
    rows = []
    for ch, flt in filtered:
        cid = ch["chat_id"]
        label = _channel_short_label(ch, name_counts)
        cat_lbl = _cat_display(ch.get("category") or db.DEFAULT_CATEGORY)
        badge, style = _filter_summary_badge(flt)
        mark, _ = _channel_filter_mark(flt)
        lines.append(f"• {mark} {label} (📁 {cat_lbl}) — {badge}")
        rows.append([
            {
                "text": f"{mark} {label} — {badge}",
                "callback_data": f"pf_ch:{cid}",
                "style": style,
            }
        ])

    rows.append([
        {"text": "🔙 সব ক্যাটাগরি", "callback_data": "pf_menu", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_post_filter_copy_picker(chat_id, src_channel_id: str) -> None:
    src_flt = db.get_channel_filter(src_channel_id)
    if not src_flt or not db.has_filter_rules(src_flt):
        send_message(chat_id, "কপি করার মতো কোনো ফিল্টার রুল সেট করা নেই।")
        show_channel_post_filter_hub(chat_id, src_channel_id)
        return

    channels = db.list_channels()
    filters_map = db.list_channel_filters()
    name_counts: dict[str, int] = {}
    for ch in channels:
        nm = resolve_channel_name(ch)
        name_counts[nm] = name_counts.get(nm, 0) + 1

    targets = [ch for ch in channels if str(ch["chat_id"]) != str(src_channel_id)]
    if not targets:
        send_message(chat_id, "কপি করার মতো অন্য কোনো চ্যানেল যোগ করা নেই।")
        show_channel_post_filter_hub(chat_id, src_channel_id)
        return

    src_name = resolve_channel_name(src_channel_id)
    lines = [
        f"📋 ফিল্টার কপি — 📢 {src_name} থেকে\n",
        "এই ফিল্টারটি আর কোন নির্দিষ্ট চ্যানেলে বসাতে চাও তা সিলেক্ট করো (শুধু সিলেক্ট করা চ্যানেলেই বসবে):",
    ]
    rows = []
    for ch in targets:
        cid = ch["chat_id"]
        label = _channel_short_label(ch, name_counts)
        mark, _ = _channel_filter_mark(filters_map.get(cid))
        rows.append([
            {
                "text": f"{mark} {label}",
                "callback_data": f"pf_cp:{src_channel_id}:{cid}",
                "style": "primary",
            }
        ])
    rows.append([
        {"text": "🔙 ফিল্টার হাব", "callback_data": f"pf_ch:{src_channel_id}", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_channel_post_filter_hub(chat_id, channel_id: str) -> None:
    ch = db.get_channel(channel_id)
    ch_name = resolve_channel_name(ch if ch else channel_id)
    ch_cat = db.norm_category(ch.get("category") if ch else None)
    ch_cat_id = db.get_category_id(ch_cat)
    flt = db.get_channel_filter(channel_id)
    has_rules = db.has_filter_rules(flt)
    enabled = bool(flt.get("enabled")) if flt else False

    if not has_rules:
        status_txt = "ডিফল্ট (নরমাল পোস্ট) ⚪"
    else:
        status_txt = "চালু 🟢 (ডিরেক্ট ও শিডিউল দুই পোস্টেই কাজ করবে)" if enabled else "বন্ধ 🔴 (সাময়িক বিরতি — নরমাল পোস্ট যাবে)"

    old_h = (flt.get("old_header") or "").strip() if flt else ""
    new_h = (flt.get("new_header") or "").strip() if flt else ""
    old_f = (flt.get("old_footer") or "").strip() if flt else ""
    new_f = (flt.get("new_footer") or "").strip() if flt else ""
    rules = (flt.get("replace_rules") or []) if flt else []

    h_state = "সেট আছে ✅" if (old_h or new_h) else "সেট নেই"
    f_state = "সেট আছে ✅" if (old_f or new_f) else "সেট নেই"

    lines = [
        f"🎛️ পোস্ট ফিল্টার — 📢 {ch_name}\n",
        f"🆔 চ্যানেল ID: {channel_id}",
        "🎯 প্রযোজ্য: শুধুমাত্র এই চ্যানেলে (ক্যাটাগরির অন্য চ্যানেলে নয়)",
        f"📌 স্ট্যাটাস: {status_txt}\n",
        f"📌 হেডার বদল: {h_state}",
    ]
    if old_h or new_h:
        lines.append(f"   • পুরোনো: {_truncate(old_h, 45) if old_h else '(বাদ দেওয়া হবে না)'}")
        lines.append(f"   • নতুন: {_truncate(new_h, 45) if new_h else '(শুধু পুরোনো রিমুভ)'}")

    lines.append(f"📎 ফুটার বদল: {f_state}")
    if old_f or new_f:
        lines.append(f"   • পুরোনো: {_truncate(old_f, 45) if old_f else '(বাদ দেওয়া হবে না)'}")
        lines.append(f"   • নতুন: {_truncate(new_f, 45) if new_f else '(শুধু পুরোনো রিমুভ)'}")

    lines.append(f"🔁 টেক্সট/লিংক বদল রুল: {len(rules)} টি")

    rows = [
        [{"text": "✏️ হেডার/ফুটার বদল", "callback_data": f"pf_hf:{channel_id}", "style": "success"}],
        [{"text": f"🔁 টেক্সট/লিংক বদল ({len(rules)})", "callback_data": f"pf_rr:{channel_id}", "style": "primary"}],
    ]
    if has_rules:
        tog_txt = "⏸️ ফিল্টার বন্ধ করো" if enabled else "▶️ ফিল্টার চালু করো"
        tog_style = "danger" if enabled else "success"
        rows.append([
            {"text": tog_txt, "callback_data": f"pf_tog:{channel_id}", "style": tog_style},
            {"text": "🧪 টেস্ট প্রিভিউ", "callback_data": f"pf_test:{channel_id}", "style": "primary"},
        ])
        rows.append([
            {"text": "📋 অন্য চ্যানেলে কপি", "callback_data": f"pf_copy:{channel_id}", "style": "primary"},
            {"text": "🗑️ ফিল্টার সরান", "callback_data": f"pf_clr:{channel_id}", "style": "danger"},
        ])

    rows.append([
        {"text": f"🔙 📁 {_truncate(_cat_display(ch_cat), 16)}", "callback_data": f"pf_cat:{ch_cat_id}", "style": "primary"},
        {"text": "🎛️ সব ক্যাটাগরি", "callback_data": "pf_menu", "style": "primary"},
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def show_channel_hf_filter(chat_id, channel_id: str) -> None:
    ch_name = resolve_channel_name(channel_id)
    flt = db.get_channel_filter(channel_id) or {}
    old_h = (flt.get("old_header") or "").strip()
    new_h = (flt.get("new_header") or "").strip()
    old_f = (flt.get("old_footer") or "").strip()
    new_f = (flt.get("new_footer") or "").strip()

    text = (
        f"✏️ হেডার/ফুটার বদল — 📢 {ch_name}\n\n"
        f"📌 পুরোনো হেডার (বাদ যাবে):\n{old_h or '(সেট করা হয়নি)'}\n\n"
        f"✨ নতুন হেডার (বসবে):\n{new_h or ('(রিমুভ মোড)' if old_h else '(সেট করা হয়নি)')}\n\n"
        "━━━━━━━━━━━━━━\n\n"
        f"📎 পুরোনো ফুটার (বাদ যাবে):\n{old_f or '(সেট করা হয়নি)'}\n\n"
        f"✨ নতুন ফুটার (বসবে):\n{new_f or ('(রিমুভ মোড)' if old_f else '(সেট করা হয়নি)')}"
    )

    rows = [
        [{"text": "📌 হেডার বদল সেট করো", "callback_data": f"pf_sh:{channel_id}", "style": "success"}],
        [{"text": "📎 ফুটার বদল সেট করো", "callback_data": f"pf_sf:{channel_id}", "style": "success"}],
    ]
    del_row = []
    if old_h or new_h:
        del_row.append({"text": "🗑️ হেডার বদল মুছুন", "callback_data": f"pf_dh:{channel_id}", "style": "danger"})
    if old_f or new_f:
        del_row.append({"text": "🗑️ ফুটার বদল মুছুন", "callback_data": f"pf_df:{channel_id}", "style": "danger"})
    if del_row:
        rows.append(del_row)
    rows.append([
        {"text": "🔙 ফিল্টার হাব", "callback_data": f"pf_ch:{channel_id}", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, text, reply_markup=inline_keyboard(rows))


def show_channel_replace_rules(chat_id, channel_id: str) -> None:
    ch_name = resolve_channel_name(channel_id)
    flt = db.get_channel_filter(channel_id) or {}
    rules = flt.get("replace_rules") or []

    lines = [
        f"🔁 টেক্সট/লিংক বদল — 📢 {ch_name}\n",
        "পোস্টের ভেতরের যেকোনো নির্দিষ্ট টেক্সট, @username বা লিংক অটোমেটিক বদলে নতুনটা বসাতে রুল যোগ করো:\n",
    ]
    rows = [
        [{"text": "➕ নতুন টেক্সট/লিংক বদল যোগ", "callback_data": f"pf_radd:{channel_id}", "style": "success"}]
    ]
    if not rules:
        lines.append("এখনো কোনো টেক্সট/লিংক বদল রুল যোগ করা হয়নি।")
    else:
        for idx, r in enumerate(rules, start=1):
            old_t = _truncate(r["old"], 28)
            new_t = _truncate(r["new"], 28) if r["new"] else "(রিমুভ)"
            lines.append(f"{idx}. {old_t}\n   ➜ {new_t}")
            rows.append([
                {
                    "text": f"🗑️ #{idx}: {_truncate(r['old'], 22)} ➜ {_truncate(r['new'], 16) if r['new'] else 'রিমুভ'}",
                    "callback_data": f"pf_rdel:{channel_id}:{r['id']}",
                    "style": "danger",
                }
            ])

    rows.append([
        {"text": "🔙 ফিল্টার হাব", "callback_data": f"pf_ch:{channel_id}", "style": "primary"},
        {"text": "🏠 মেইন মেনু", "callback_data": "main_menu", "style": "primary"},
    ])
    send_message(chat_id, "\n".join(lines), reply_markup=inline_keyboard(rows))


def _clear_schedule_pending(chat_id) -> None:
    db.set_pending(
        chat_id,
        state=None,
        selected_category=None,
        schedule_channel_id=None,
        schedule_category=None,
        schedule_quality=None,
        filter_channel_id=None,
        filter_temp_old=None,
    )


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

    answer_callback_query(cq_id)

    if data == "main_menu":
        _clear_schedule_pending(chat_id)
        s = db.get_settings()
        send_message(chat_id, help_text(s), reply_markup=build_main_menu(s))

    elif data == "add_channel":
        show_add_channel_category_picker(chat_id)

    elif data.startswith("pick_add_cat:"):
        raw_id = data.split(":", 1)[1]
        cat_id = _safe_int(raw_id) or 0
        _, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।", reply_markup=build_main_menu())
            return
        db.set_pending(chat_id, state="awaiting_channel_add", selected_category=cat_name)
        send_message(
            chat_id,
            f"ক্যাটাগরি: 📁 {_cat_display(cat_name)}\n\n"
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
        _clear_schedule_pending(chat_id)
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
            f"যে ক্যাটাগরি মুছে ফেলতে চাও তা সিলেক্ট করো\n"
            f"(ওই ক্যাটাগরির চ্যানেল ও কিউ পোস্টগুলো নিরাপদে '{db.DEFAULT_CATEGORY}' ক্যাটাগরিতে চলে যাবে):",
            reply_markup=inline_keyboard(rows),
        )

    elif data.startswith("del_cat:"):
        cat_id = _safe_int(data.split(":", 1)[1])
        removed = db.remove_category(cat_id) if cat_id is not None else None
        if removed:
            extra = []
            if removed["moved_channels"] > 0:
                extra.append(f"📢 {removed['moved_channels']}টি চ্যানেল")
            if removed["moved_posts"] > 0:
                extra.append(f"📦 {removed['moved_posts']}টি কিউ পোস্ট")
            moved_txt = f"\n({' ও '.join(extra)} নিরাপদে '{db.DEFAULT_CATEGORY}'-এ সরানো হয়েছে)" if extra else ""
            send_message(chat_id, f"ক্যাটাগরি মুছে ফেলা হয়েছে: 📁 {removed['name']} ✅{moved_txt}")
        else:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
        show_categories_menu(chat_id)

    # ---------- per-category channel manager ----------
    elif data.startswith("cat_chs:"):
        cat_id = _safe_int(data.split(":", 1)[1]) or 0
        _clear_schedule_pending(chat_id)
        show_category_channels_manager(chat_id, cat_id)

    elif data.startswith("cat_ch_tog:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        ch_id = parts[2]
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        ch = db.get_channel(ch_id)
        if not ch:
            send_message(chat_id, "চ্যানেল পাওয়া যায়নি।")
            show_category_channels_manager(chat_id, resolved_id)
            return
        cur_cat = ch.get("category") or db.DEFAULT_CATEGORY
        ch_name = resolve_channel_name(ch)
        if cur_cat == cat_name:
            if resolved_id == 0:
                send_message(
                    chat_id,
                    f"ℹ️ 📢 {ch_name} আগে থেকেই '{db.DEFAULT_CATEGORY}'-এ আছে। অন্য ক্যাটাগরিতে নিতে চাইলে সেই ক্যাটাগরি থেকে সিলেক্ট করো।",
                )
            else:
                db.set_channel_category(ch_id, db.DEFAULT_CATEGORY)
                send_message(chat_id, f"🔄 📢 {ch_name} → 📁 {_cat_display(db.DEFAULT_CATEGORY)}-এ সরানো হয়েছে।")
        else:
            db.set_channel_category(ch_id, cat_name)
            send_message(chat_id, f"✅ 📢 {ch_name} এখন 📁 {_cat_display(cat_name)} ক্যাটাগরিতে যুক্ত হয়েছে!")
        show_category_channels_manager(chat_id, resolved_id)

    elif data.startswith("cat_ch_add:"):
        cat_id = _safe_int(data.split(":", 1)[1]) or 0
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        db.set_pending(chat_id, state="awaiting_channel_add", selected_category=cat_name)
        send_message(
            chat_id,
            f"ক্যাটাগরি: 📁 {_cat_display(cat_name)}\n\n"
            "নতুন চ্যানেলের numeric ID পাঠাও (যেমন -1001234567890)।\n"
            "বটকে ওই চ্যানেলে অবশ্যই admin বানাতে হবে।",
        )

    # ---------- auto-detected channel save callbacks ----------
    elif data.startswith("auto_save_ch:"):
        ch_id = data.split(":", 1)[1]
        show_auto_save_category_picker(chat_id, ch_id)

    elif data.startswith("auto_cat:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        _, raw_cat_id, ch_id = parts
        cat_id = _safe_int(raw_cat_id) or 0
        _, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।", reply_markup=build_main_menu())
            return

        detected = db.get_detected_channel(ch_id)
        title = (detected.get("title", "") if detected else "") or get_chat_title(ch_id)
        db.add_channel(ch_id, title=title, category=cat_name)
        db.delete_detected_channel(ch_id)
        send_message(
            chat_id,
            f"চ্যানেল সেভ হয়েছে ✅\n"
            f"📢 নাম: {title or ch_id}\n"
            f"📁 ক্যাটাগরি: {_cat_display(cat_name)}",
            reply_markup=build_main_menu(),
        )

    elif data.startswith("auto_ignore_ch:"):
        ch_id = data.split(":", 1)[1]
        db.delete_detected_channel(ch_id)
        send_message(chat_id, "ঠিক আছে, চ্যানেলটি সেভ করা হয়নি।")

    # ---------- Category x Quality schedule & queue callbacks ----------
    elif data == "schedule_menu":
        _clear_schedule_pending(chat_id)
        show_schedule_menu(chat_id)

    elif data.startswith("cq_cat:"):
        cat_id = _safe_int(data.split(":", 1)[1]) or 0
        _clear_schedule_pending(chat_id)
        show_category_quality_hub(chat_id, cat_id)

    elif data.startswith("cq_all_on:"):
        cat_id = _safe_int(data.split(":", 1)[1]) or 0
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        cnt = db.set_all_category_schedules_active(True, category=cat_name)
        send_message(chat_id, f"▶️ 📁 {_cat_display(cat_name)}-এর {cnt}টি কোয়ালিটি শিডিউল চালু করা হয়েছে ✅")
        show_category_quality_hub(chat_id, resolved_id)

    elif data.startswith("cq_all_off:"):
        cat_id = _safe_int(data.split(":", 1)[1]) or 0
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        cnt = db.set_all_category_schedules_active(False, category=cat_name)
        send_message(chat_id, f"⏸️ 📁 {_cat_display(cat_name)}-এর {cnt}টি কোয়ালিটি শিডিউল বিরতিতে রাখা হয়েছে।")
        show_category_quality_hub(chat_id, resolved_id)

    elif data.startswith("cq_q:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        _clear_schedule_pending(chat_id)
        show_quality_schedule_dashboard(chat_id, cat_id, qual)

    elif data.startswith("cq_done:"):
        parts = data.split(":", 2)
        cat_id = _safe_int(parts[1]) if len(parts) >= 2 else 0
        qual = db.norm_quality(parts[2]) if len(parts) >= 3 else db.DEFAULT_QUALITY
        db.set_pending(
            chat_id,
            state=None,
            schedule_channel_id=None,
            schedule_category=None,
            schedule_quality=None,
            link=None,
            file_id=None,
            media_type=None,
        )
        show_quality_schedule_dashboard(chat_id, cat_id or 0, qual)

    elif data.startswith("cq_add:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            show_schedule_menu(chat_id)
            return
        ch_cnt = len(db.list_channels(category=cat_name))
        db.set_pending(
            chat_id,
            state="schedule_queue",
            schedule_channel_id=None,
            schedule_category=cat_name,
            schedule_quality=qual,
            link=None,
            file_id=None,
            media_type=None,
        )
        send_message(
            chat_id,
            f"📥 শিডিউল কিউ মোড চালু হয়েছে!\n"
            f"📁 ক্যাটাগরি: {_cat_display(cat_name)} (📢 {ch_cnt} চ্যানেল)\n"
            f"🎯 কোয়ালিটি: {_quality_label(qual)}\n\n"
            "এখন একটার পর একটা যত খুশি পোস্ট পাঠাও (১০০-১৫০টাও পাঠাতে পারো):\n"
            "• ছবি/GIF/ভিডিও-এর সাথে ক্যাপশনে লিংক দিলে সাথে সাথে কিউতে সেভ হবে\n"
            "• অথবা লিংক ও মিডিয়া আলাদা করে পাঠালেও কিউতে সেভ হবে\n\n"
            "পোস্ট পাঠানো শেষ হলে নিচের বাটনে ক্লিক করো:",
            reply_markup=queue_mode_keyboard(resolved_id, qual),
        )

    elif data.startswith("cq_time:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        _clear_schedule_pending(chat_id)
        show_schedule_time_picker(chat_id, cat_id, qual)

    elif data.startswith("cq_st:"):
        parts = data.split(":", 3)
        if len(parts) != 4:
            return
        mins = _safe_int(parts[1])
        cat_id = _safe_int(parts[2]) or 0
        qual = db.norm_quality(parts[3])
        if not mins or mins < 1:
            return
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        db.set_category_schedule_interval(cat_name, qual, mins, activate=True)
        send_message(
            chat_id,
            f"⏱️ টাইম সেট ও চালু হয়েছে ✅\n"
            f"📁 ক্যাটাগরি: {_cat_display(cat_name)}\n"
            f"🎯 কোয়ালিটি: {_quality_label(qual)}\n"
            f"এখন থেকে প্রতি {format_interval(mins)} পরপর এই ক্যাটাগরির সব চ্যানেলে ১টি করে পোস্ট অটোমেটিক যাবে।",
        )
        show_quality_schedule_dashboard(chat_id, resolved_id, qual)

    elif data.startswith("cq_ct:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        db.set_pending(
            chat_id,
            state="awaiting_schedule_time",
            schedule_channel_id=None,
            schedule_category=cat_name,
            schedule_quality=qual,
        )
        send_message(
            chat_id,
            f"⏱️ 📁 {_cat_display(cat_name)} | 🎯 {_quality_label(qual)}\n"
            "এর জন্য ইন্টারভাল টাইম লিখো:\n"
            "উদাহরণ: `45m` (৪৫ মিনিট), `1h` (১ ঘন্টা), `2h` (২ ঘন্টা), অথবা শুধু মিনিট সংখ্যা যেমন `90`।",
        )

    elif data.startswith("cq_tog:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        new_active = db.toggle_category_schedule(cat_name, qual)
        msg = (
            f"▶️ 📁 {_cat_display(cat_name)} ({_quality_label(qual)}) — অটো পোস্ট চালু করা হয়েছে ✅"
            if new_active
            else f"⏸️ 📁 {_cat_display(cat_name)} ({_quality_label(qual)}) — অটো পোস্ট বন্ধ করা হয়েছে।"
        )
        send_message(chat_id, msg)
        show_quality_schedule_dashboard(chat_id, resolved_id, qual)

    elif data.startswith("cq_now:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        channels = db.list_channels(category=cat_name)
        if not channels:
            send_message(chat_id, f"⚠️ 📁 {_cat_display(cat_name)} ক্যাটাগরিতে কোনো চ্যানেল যোগ করা নেই! আগে চ্যানেল যোগ করো।")
            show_quality_schedule_dashboard(chat_id, resolved_id, qual)
            return
        post = db.claim_next_scheduled_post(cat_name, qual)
        if not post:
            send_message(chat_id, f"🎯 {_quality_label(qual)} কোয়ালিটির কিউতে কোনো পোস্ট নেই।")
        else:
            mtype = post.get("media_type") or "photo"
            sent, failed, total_ch = _publish_scheduled_to_category(
                cat_name, post.get("file_id"), post.get("link") or "", mtype
            )
            ok = sent > 0
            db.mark_scheduled_post_done(post["id"], cat_name, qual, ok=ok, is_manual=True)
            if ok:
                msg = f"🚀 ১টি পোস্ট ({_quality_label(qual)}) এখনই 📁 {_cat_display(cat_name)}-এর {sent}/{total_ch} চ্যানেলে পাঠানো হয়েছে ✅"
                if failed:
                    msg += f"\nব্যর্থ: {', '.join(failed)}"
                send_message(chat_id, msg)
            else:
                send_message(chat_id, f"❌ পোস্ট পাঠাতে ব্যর্থ হয়েছে (📁 {_cat_display(cat_name)})।")
        show_quality_schedule_dashboard(chat_id, resolved_id, qual)

    elif data.startswith("cq_qv:"):
        parts = data.split(":", 3)
        if len(parts) < 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        page = _safe_int(parts[3]) if len(parts) >= 4 else 0
        _clear_schedule_pending(chat_id)
        show_quality_queue_page(chat_id, cat_id, qual, page or 0)

    elif data.startswith("cq_ca:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        cnt = db.count_pending_scheduled_posts(category=cat_name, quality=qual)
        if cnt <= 0:
            send_message(chat_id, f"📁 {_cat_display(cat_name)} | 🎯 {_quality_label(qual)}-এর কিউ আগেই খালি আছে।")
            show_quality_queue_page(chat_id, resolved_id, qual, 0)
            return
        kb = inline_keyboard([
            [{"text": f"✅ হ্যাঁ, {cnt}টি পোস্ট মুছুন", "callback_data": f"cq_cy:{resolved_id}:{qual}", "style": "danger"},
             {"text": "❌ বাতিল", "callback_data": f"cq_qv:{resolved_id}:{qual}:0", "style": "primary"}],
        ])
        send_message(
            chat_id,
            f"⚠️ নিশ্চিত তো?\n\n📁 ক্যাটাগরি: {_cat_display(cat_name)}\n🎯 কোয়ালিটি: {_quality_label(qual)}\n\n"
            f"এই কোয়ালিটির কিউতে থাকা সব {cnt}টি পোস্ট স্থায়ীভাবে মুছে যাবে! (অন্যান্য কোয়ালিটির পোস্ট অক্ষত থাকবে)",
            reply_markup=kb,
        )

    elif data.startswith("cq_cy:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        cat_id = _safe_int(parts[1]) or 0
        qual = db.norm_quality(parts[2])
        resolved_id, cat_name = _resolve_category(cat_id)
        if not cat_name:
            send_message(chat_id, "ক্যাটাগরি পাওয়া যায়নি।")
            return
        deleted = db.clear_scheduled_posts(cat_name, quality=qual)
        send_message(chat_id, f"🗑️ 📁 {_cat_display(cat_name)} ({_quality_label(qual)})-এর {deleted}টি কিউ পোস্ট মুছে ফেলা হয়েছে ✅")
        show_quality_queue_page(chat_id, resolved_id, qual, 0)

    # ---------- backwards-compatible handlers for older inline messages in chat ----------
    elif data.startswith(("sc_ch:", "sched_ch:", "sc_cat:", "sc_qv:", "q_view:", "sched_add:", "sc_add:")):
        parts = data.split(":")
        ch_id = parts[1] if len(parts) >= 2 else ""
        ch = db.get_channel(ch_id) if ch_id else None
        cat_name = (ch.get("category") if ch else None) or db.DEFAULT_CATEGORY
        cat_id = db.get_category_id(cat_name)
        _clear_schedule_pending(chat_id)
        show_category_quality_hub(chat_id, cat_id)

    # ---------- per-channel post filter callbacks ----------
    elif data in ("pf_menu", "pf_add_pick"):
        _clear_schedule_pending(chat_id)
        show_post_filter_menu(chat_id)

    elif data == "pf_active":
        _clear_schedule_pending(chat_id)
        show_post_filter_active_channels(chat_id)

    elif data.startswith("pf_cat:"):
        cat_id = _safe_int(data.split(":", 1)[1]) or 0
        _clear_schedule_pending(chat_id)
        show_post_filter_category_channels(chat_id, cat_id)

    elif data.startswith("pf_copy:"):
        src_id = data.split(":", 1)[1]
        _clear_schedule_pending(chat_id)
        show_post_filter_copy_picker(chat_id, src_id)

    elif data.startswith("pf_cp:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        src_id, dst_id = parts[1], parts[2]
        src_flt = db.get_channel_filter(src_id)
        if not src_flt or not db.has_filter_rules(src_flt):
            send_message(chat_id, "কপি করার মতো ফিল্টার রুল পাওয়া যায়নি।")
            show_post_filter_menu(chat_id)
            return
        db.upsert_channel_filter(
            dst_id,
            enabled=True,
            old_header=src_flt.get("old_header") or "",
            new_header=src_flt.get("new_header") or "",
            old_footer=src_flt.get("old_footer") or "",
            new_footer=src_flt.get("new_footer") or "",
            replace_rules=[dict(r) for r in (src_flt.get("replace_rules") or [])],
        )
        src_name = resolve_channel_name(src_id)
        dst_name = resolve_channel_name(dst_id)
        send_message(chat_id, f"✅ 📢 {src_name}-এর ফিল্টার শুধু 📢 {dst_name}-এ কপি ও চালু হয়েছে!")
        show_channel_post_filter_hub(chat_id, dst_id)

    elif data.startswith("pf_ch:"):
        ch_id = data.split(":", 1)[1]
        _clear_schedule_pending(chat_id)
        show_channel_post_filter_hub(chat_id, ch_id)

    elif data.startswith("pf_hf:"):
        ch_id = data.split(":", 1)[1]
        _clear_schedule_pending(chat_id)
        show_channel_hf_filter(chat_id, ch_id)

    elif data.startswith("pf_rr:"):
        ch_id = data.split(":", 1)[1]
        _clear_schedule_pending(chat_id)
        show_channel_replace_rules(chat_id, ch_id)

    elif data.startswith("pf_tog:"):
        ch_id = data.split(":", 1)[1]
        new_en = db.toggle_channel_filter(ch_id)
        ch_name = resolve_channel_name(ch_id)
        msg = (
            f"🟢 📢 {ch_name}-এর পোস্ট ফিল্টার চালু করা হয়েছে ✅"
            if new_en
            else f"🔴 📢 {ch_name}-এর পোস্ট ফিল্টার বন্ধ করা হয়েছে।"
        )
        send_message(chat_id, msg)
        show_channel_post_filter_hub(chat_id, ch_id)

    elif data.startswith("pf_sh:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(chat_id, state="awaiting_pf_old_header", filter_channel_id=ch_id, filter_temp_old=None)
        send_message(
            chat_id,
            f"📌 হেডার বদল (ধাপ ১/২) — 📢 {ch_name}\n\n"
            "আপনার ফরওয়ার্ড করা পোস্টের যে পুরোনো হেডার রিমুভ করতে চান, সেটি হুবহু কপি করে পাঠান।\n"
            "(কোনো পুরোনো হেডার বাদ না দিয়ে শুধু নতুন হেডার বসাতে চাইলে 'skip' লিখুন)",
            reply_markup=inline_keyboard([[{"text": "❌ বাতিল", "callback_data": f"pf_ch:{ch_id}", "style": "danger"}]]),
        )

    elif data.startswith("pf_sf:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(chat_id, state="awaiting_pf_old_footer", filter_channel_id=ch_id, filter_temp_old=None)
        send_message(
            chat_id,
            f"📎 ফুটার বদল (ধাপ ১/২) — 📢 {ch_name}\n\n"
            "আপনার ফরওয়ার্ড করা পোস্টের যে পুরোনো ফুটার রিমুভ করতে চান, সেটি হুবহু কপি করে পাঠান।\n"
            "(কোনো পুরোনো ফুটার বাদ না দিয়ে শুধু নতুন ফুটার বসাতে চাইলে 'skip' লিখুন)",
            reply_markup=inline_keyboard([[{"text": "❌ বাতিল", "callback_data": f"pf_ch:{ch_id}", "style": "danger"}]]),
        )

    elif data.startswith("pf_dh:"):
        ch_id = data.split(":", 1)[1]
        db.upsert_channel_filter(ch_id, old_header="", new_header="")
        send_message(chat_id, "🗑️ এই চ্যানেলের হেডার বদল রুল মুছে ফেলা হয়েছে ✅")
        show_channel_hf_filter(chat_id, ch_id)

    elif data.startswith("pf_df:"):
        ch_id = data.split(":", 1)[1]
        db.upsert_channel_filter(ch_id, old_footer="", new_footer="")
        send_message(chat_id, "🗑️ এই চ্যানেলের ফুটার বদল রুল মুছে ফেলা হয়েছে ✅")
        show_channel_hf_filter(chat_id, ch_id)

    elif data.startswith("pf_radd:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(chat_id, state="awaiting_pf_rule_old", filter_channel_id=ch_id, filter_temp_old=None)
        send_message(
            chat_id,
            f"🔁 টেক্সট/লিংক বদল (ধাপ ১/২) — 📢 {ch_name}\n\n"
            "পোস্টের ভেতরের যে আগের টেক্সট বা লিংক বদলাতে চান, সেটি পাঠান:",
            reply_markup=inline_keyboard([[{"text": "❌ বাতিল", "callback_data": f"pf_rr:{ch_id}", "style": "danger"}]]),
        )

    elif data.startswith("pf_rdel:"):
        parts = data.split(":", 2)
        if len(parts) != 3:
            return
        ch_id = parts[1]
        rid = _safe_int(parts[2])
        if rid is not None and db.remove_channel_replace_rule(ch_id, rid):
            send_message(chat_id, "🗑️ বদল রুলটি মুছে ফেলা হয়েছে ✅")
        else:
            send_message(chat_id, "রুলটি পাওয়া যায়নি।")
        show_channel_replace_rules(chat_id, ch_id)

    elif data.startswith("pf_test:"):
        ch_id = data.split(":", 1)[1]
        ch_name = resolve_channel_name(ch_id)
        db.set_pending(chat_id, state="awaiting_pf_test", filter_channel_id=ch_id, filter_temp_old=None)
        send_message(
            chat_id,
            f"🧪 টেস্ট প্রিভিউ — 📢 {ch_name}\n\n"
            "একটি স্যাম্পল পোস্ট ফরওয়ার্ড করুন অথবা ক্যাপশন টেক্সট পাঠান — এই চ্যানেলে পোস্টটি ঠিক কেমন দেখাবে তা আমি দেখিয়ে দেব:",
            reply_markup=inline_keyboard([[{"text": "❌ বাতিল", "callback_data": f"pf_ch:{ch_id}", "style": "danger"}]]),
        )

    elif data.startswith("pf_clr:"):
        ch_id = data.split(":", 1)[1]
        ch = db.get_channel(ch_id)
        ch_name = resolve_channel_name(ch if ch else ch_id)
        ch_cat = db.norm_category(ch.get("category") if ch else None)
        ch_cat_id = db.get_category_id(ch_cat)
        db.clear_channel_filter(ch_id)
        send_message(
            chat_id,
            f"🗑️ 📢 {ch_name} থেকে পোস্ট ফিল্টার সরানো হয়েছে — এখন এই চ্যানেলে সাধারণভাবে (নরমাল) পোস্ট যাবে ✅",
        )
        show_post_filter_category_channels(chat_id, ch_cat_id)

    # ---------- analytics & queue manager callbacks ----------
    elif data == "analytics_menu":
        _clear_schedule_pending(chat_id)
        show_analytics_dashboard(chat_id)

    elif data == "analytics_days":
        show_analytics_7days(chat_id)

    elif data == "analytics_channels":
        show_analytics_channels(chat_id)

    elif data == "queue_manager":
        _clear_schedule_pending(chat_id)
        show_queue_manager(chat_id)

    elif data == "q_all_on":
        cnt = db.set_all_category_schedules_active(True)
        send_message(chat_id, f"▶️ মোট {cnt}টি কোয়ালিটি শিডিউল চালু করা হয়েছে ✅")
        show_queue_manager(chat_id)

    elif data == "q_all_off":
        cnt = db.set_all_category_schedules_active(False)
        send_message(chat_id, f"⏸️ মোট {cnt}টি কোয়ালিটি শিডিউল বিরতিতে রাখা হয়েছে।")
        show_queue_manager(chat_id)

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
        send_single_post(
            chat_id,
            post.get("file_id"),
            post.get("link") or "",
            post.get("media_type") or "photo",
            apply_filter=False,
        )
        show_queue_item_detail(chat_id, post_id, page or 0)

    elif data.startswith("q_send:"):
        parts = data.split(":", 2)
        post_id = _safe_int(parts[1]) if len(parts) >= 2 else None
        page = _safe_int(parts[2]) if len(parts) >= 3 else 0
        peek = db.get_scheduled_post_by_id(post_id) if post_id is not None else None
        if not peek or peek.get("status") != "pending":
            send_message(chat_id, "এই পোস্টটি আর কিউতে নেই (হয়তো আগেই পোস্ট হয়ে গেছে)।")
            show_queue_manager(chat_id)
            return
        cat_name = peek.get("category") or db.DEFAULT_CATEGORY
        qual = db.norm_quality(peek.get("quality"))
        cat_id = db.get_category_id(cat_name)
        if not db.list_channels(category=cat_name):
            send_message(chat_id, f"⚠️ 📁 {_cat_display(cat_name)} ক্যাটাগরিতে কোনো চ্যানেল নেই! আগে চ্যানেল যোগ করো।")
            show_quality_queue_page(chat_id, cat_id, qual, page or 0)
            return
        post = db.claim_scheduled_post_by_id(post_id)
        if not post:
            send_message(chat_id, "এই পোস্টটি আর কিউতে নেই।")
            show_quality_queue_page(chat_id, cat_id, qual, page or 0)
            return
        mtype = post.get("media_type") or "photo"
        sent, failed, total_ch = _publish_scheduled_to_category(
            cat_name, post.get("file_id"), post.get("link") or "", mtype
        )
        ok = sent > 0
        db.mark_scheduled_post_done(post["id"], cat_name, qual, ok=ok, is_manual=True)
        if ok:
            msg = f"🚀 পোস্ট #{post['id']} এখনই 📁 {_cat_display(cat_name)}-এর {sent}/{total_ch} চ্যানেলে পাঠানো হয়েছে ✅"
            if failed:
                msg += f"\nব্যর্থ: {', '.join(failed)}"
            send_message(chat_id, msg)
        else:
            send_message(chat_id, f"❌ পোস্ট #{post['id']} পাঠাতে ব্যর্থ হয়েছে (📁 {_cat_display(cat_name)})।")
        show_quality_queue_page(chat_id, cat_id, qual, page or 0)

    elif data.startswith("q_top:"):
        parts = data.split(":", 2)
        post_id = _safe_int(parts[1]) if len(parts) >= 2 else None
        moved = db.move_scheduled_post_to_top(post_id) if post_id is not None else None
        if not moved:
            send_message(chat_id, "এই পোস্টটি আর কিউতে নেই।")
            show_queue_manager(chat_id)
            return
        cat_name = moved.get("category") or db.DEFAULT_CATEGORY
        qual = db.norm_quality(moved.get("quality"))
        cat_id = db.get_category_id(cat_name)
        send_message(chat_id, f"⬆️ পোস্ট #{moved['id']} ({_cat_display(cat_name)} | {_quality_label(qual)}) সবার আগে আনা হয়েছে ⭐")
        show_quality_queue_page(chat_id, cat_id, qual, 0)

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
        qual = db.norm_quality(deleted.get("quality"))
        cat_id = db.get_category_id(cat_name)
        send_message(chat_id, f"🗑️ কিউ পোস্ট #{deleted['id']} মুছে ফেলা হয়েছে ✅")
        show_quality_queue_page(chat_id, cat_id, qual, page or 0)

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
    cat_name = (pending.get("schedule_category") or "").strip()
    if not cat_name:
        _clear_schedule_pending(chat_id)
        send_message(
            chat_id,
            "ক্যাটাগরি সিলেক্ট করা নেই। আবার শিডিউল পোস্ট থেকে ক্যাটাগরি ও কোয়ালিটি সিলেক্ট করো।",
            reply_markup=build_main_menu(),
        )
        return

    qual = db.norm_quality(pending.get("schedule_quality"))
    cat_id = db.get_category_id(cat_name)
    cat_lbl = _cat_display(cat_name)
    q_lbl = _quality_label(qual)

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

    kb = queue_mode_keyboard(cat_id, qual)

    # Case 1: Media with caption -> queue immediately in 1 step
    if file_id and caption:
        cnt = db.add_scheduled_post(cat_name, qual, file_id, media_type, caption)
        db.set_pending(chat_id, link=None, file_id=None, media_type=None)
        send_message(
            chat_id,
            f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📁 {cat_lbl} | 🎯 {q_lbl}",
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
            cnt = db.add_scheduled_post(cat_name, qual, file_id, media_type, link)
            db.set_pending(chat_id, link=None, file_id=None, media_type=None)
            send_message(
                chat_id,
                f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📁 {cat_lbl} | 🎯 {q_lbl}",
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
            cnt = db.add_scheduled_post(cat_name, qual, saved_fid, saved_mtype, text)
            db.set_pending(chat_id, link=None, file_id=None, media_type=None)
            send_message(
                chat_id,
                f"✅ কিউতে সেভ হয়েছে (মোট: {cnt}টি) | 📁 {cat_lbl} | 🎯 {q_lbl}",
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
        _clear_schedule_pending(chat_id)
        s = db.get_settings()
        send_message(chat_id, help_text(s), reply_markup=build_main_menu(s))
        return

    if text.startswith("/stats") or text.startswith("/analytics"):
        _clear_schedule_pending(chat_id)
        show_analytics_dashboard(chat_id)
        return

    if text.startswith("/queue"):
        _clear_schedule_pending(chat_id)
        show_queue_manager(chat_id)
        return

    if text.startswith("/filter"):
        _clear_schedule_pending(chat_id)
        show_post_filter_menu(chat_id)
        return

    pending = db.get_pending(chat_id)
    state = pending.get("state") if pending else None

    # ---------- menu-driven text replies ----------
    if state == "awaiting_category_add" and text:
        cat_name = text.strip()
        created = db.add_category(cat_name)
        db.set_pending(chat_id, state=None)
        if not created:
            send_message(chat_id, "সঠিক ক্যাটাগরির নাম লিখো।")
            return
        if created.get("existed"):
            send_message(chat_id, f"ℹ️ 📁 {_cat_display(created['name'])} ক্যাটাগরি আগে থেকেই আছে।")
        else:
            send_message(chat_id, f"ক্যাটাগরি যোগ হয়েছে: 📁 {created['name']} ✅")
        show_category_quality_hub(chat_id, created["id"])
        return

    if state == "awaiting_channel_add" and text:
        ch_id = text.strip()
        cat_name = (pending.get("selected_category") if pending else None) or db.DEFAULT_CATEGORY
        title = get_chat_title(ch_id)
        db.add_channel(ch_id, title=title, category=cat_name)
        db.set_pending(chat_id, state=None, selected_category=None)
        cat_id = db.get_category_id(cat_name)
        send_message(
            chat_id,
            f"চ্যানেল যোগ হয়েছে ✅\n📢 নাম: {title or ch_id}\n📁 ক্যাটাগরি: {_cat_display(cat_name)}",
        )
        show_category_channels_manager(chat_id, cat_id)
        return

    if state == "awaiting_channel_remove" and text:
        ch_id = text.strip()
        ch_name = resolve_channel_name(ch_id)
        db.remove_channel(ch_id)
        db.set_pending(chat_id, state=None)
        send_message(chat_id, f"চ্যানেল বাদ দেওয়া হয়েছে: 📢 {ch_name}", reply_markup=build_main_menu())
        return

    if state == "awaiting_schedule_time" and text:
        cat_name = (pending.get("schedule_category") if pending else None) or db.DEFAULT_CATEGORY
        qual = db.norm_quality(pending.get("schedule_quality") if pending else None)
        mins = parse_interval_minutes(text)
        if not mins:
            send_message(chat_id, "সঠিক টাইম লিখো (যেমন: 30m, 1h, 2h বা 90)।")
            return
        cat_id = db.get_category_id(cat_name)
        db.set_category_schedule_interval(cat_name, qual, mins, activate=True)
        _clear_schedule_pending(chat_id)
        send_message(
            chat_id,
            f"⏱️ টাইম সেট ও চালু হয়েছে ✅\n"
            f"📁 ক্যাটাগরি: {_cat_display(cat_name)}\n"
            f"🎯 কোয়ালিটি: {_quality_label(qual)}\n"
            f"এখন থেকে প্রতি {format_interval(mins)} পরপর এই ক্যাটাগরির সব চ্যানেলে ১টি করে পোস্ট অটোমেটিক যাবে।",
        )
        show_quality_schedule_dashboard(chat_id, cat_id, qual)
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

    # ---------- per-channel post filter text flows ----------
    if state == "awaiting_pf_old_header":
        raw_in = (text or message.get("caption") or "").strip()
        ch_id = pending.get("filter_channel_id") if pending else None
        if not ch_id:
            _clear_schedule_pending(chat_id)
            send_message(chat_id, "চ্যানেল সিলেক্ট করা নেই।", reply_markup=build_main_menu())
            return
        if not raw_in:
            send_message(chat_id, "পুরোনো হেডারের টেক্সট পাঠান (অথবা 'skip' লিখুন)।")
            return
        old_val = "" if raw_in.lower() in ("skip", "বাদ", "none") else raw_in
        db.set_pending(chat_id, state="awaiting_pf_new_header", filter_channel_id=ch_id, filter_temp_old=old_val)
        ch_name = resolve_channel_name(ch_id)
        send_message(
            chat_id,
            f"📌 হেডার বদল (ধাপ ২/২) — 📢 {ch_name}\n\n"
            "এখন এই চ্যানেলের জন্য নতুন হেডার পাঠান (টেক্সট ও লিংকসহ)।\n"
            "(কোনো নতুন হেডার না বসিয়ে শুধু পুরোনো হেডার রিমুভ করতে চাইলে 'remove' লিখুন)",
            reply_markup=inline_keyboard([[{"text": "❌ বাতিল", "callback_data": f"pf_ch:{ch_id}", "style": "danger"}]]),
        )
        return

    if state == "awaiting_pf_new_header":
        raw_in = (text or message.get("caption") or "").strip()
        ch_id = pending.get("filter_channel_id") if pending else None
        if not ch_id:
            _clear_schedule_pending(chat_id)
            send_message(chat_id, "চ্যানেল সিলেক্ট করা নেই।", reply_markup=build_main_menu())
            return
        if not raw_in:
            send_message(chat_id, "নতুন হেডারের টেক্সট পাঠান (অথবা 'remove' লিখুন)।")
            return
        old_val = (pending.get("filter_temp_old") or "") if pending else ""
        new_val = "" if raw_in.lower() in ("remove", "none", "খালি") else raw_in
        db.upsert_channel_filter(ch_id, old_header=old_val, new_header=new_val, enabled=True)
        _clear_schedule_pending(chat_id)
        ch_name = resolve_channel_name(ch_id)
        send_message(chat_id, f"✅ 📢 {ch_name}-এর জন্য হেডার বদল সেভ ও চালু হয়েছে!")
        show_channel_hf_filter(chat_id, ch_id)
        return

    if state == "awaiting_pf_old_footer":
        raw_in = (text or message.get("caption") or "").strip()
        ch_id = pending.get("filter_channel_id") if pending else None
        if not ch_id:
            _clear_schedule_pending(chat_id)
            send_message(chat_id, "চ্যানেল সিলেক্ট করা নেই।", reply_markup=build_main_menu())
            return
        if not raw_in:
            send_message(chat_id, "পুরোনো ফুটারের টেক্সট পাঠান (অথবা 'skip' লিখুন)।")
            return
        old_val = "" if raw_in.lower() in ("skip", "বাদ", "none") else raw_in
        db.set_pending(chat_id, state="awaiting_pf_new_footer", filter_channel_id=ch_id, filter_temp_old=old_val)
        ch_name = resolve_channel_name(ch_id)
        send_message(
            chat_id,
            f"📎 ফুটার বদল (ধাপ ২/২) — 📢 {ch_name}\n\n"
            "এখন এই চ্যানেলের জন্য নতুন ফুটার পাঠান (টেক্সট ও লিংকসহ)।\n"
            "(কোনো নতুন ফুটার না বসিয়ে শুধু পুরোনো ফুটার রিমুভ করতে চাইলে 'remove' লিখুন)",
            reply_markup=inline_keyboard([[{"text": "❌ বাতিল", "callback_data": f"pf_ch:{ch_id}", "style": "danger"}]]),
        )
        return

    if state == "awaiting_pf_new_footer":
        raw_in = (text or message.get("caption") or "").strip()
        ch_id = pending.get("filter_channel_id") if pending else None
        if not ch_id:
            _clear_schedule_pending(chat_id)
            send_message(chat_id, "চ্যানেল সিলেক্ট করা নেই।", reply_markup=build_main_menu())
            return
        if not raw_in:
            send_message(chat_id, "নতুন ফুটারের টেক্সট পাঠান (অথবা 'remove' লিখুন)।")
            return
        old_val = (pending.get("filter_temp_old") or "") if pending else ""
        new_val = "" if raw_in.lower() in ("remove", "none", "খালি") else raw_in
        db.upsert_channel_filter(ch_id, old_footer=old_val, new_footer=new_val, enabled=True)
        _clear_schedule_pending(chat_id)
        ch_name = resolve_channel_name(ch_id)
        send_message(chat_id, f"✅ 📢 {ch_name}-এর জন্য ফুটার বদল সেভ ও চালু হয়েছে!")
        show_channel_hf_filter(chat_id, ch_id)
        return

    if state == "awaiting_pf_rule_old":
        raw_in = (text or message.get("caption") or "").strip()
        ch_id = pending.get("filter_channel_id") if pending else None
        if not ch_id:
            _clear_schedule_pending(chat_id)
            send_message(chat_id, "চ্যানেল সিলেক্ট করা নেই।", reply_markup=build_main_menu())
            return
        if not raw_in:
            send_message(chat_id, "আগের যে টেক্সট বা লিংক বদলাতে চান, সেটি পাঠান।")
            return
        db.set_pending(chat_id, state="awaiting_pf_rule_new", filter_channel_id=ch_id, filter_temp_old=raw_in)
        ch_name = resolve_channel_name(ch_id)
        send_message(
            chat_id,
            f"🔁 টেক্সট/লিংক বদল (ধাপ ২/২) — 📢 {ch_name}\n\n"
            "এর জায়গায় নতুন টেক্সট বা লিংক কী বসবে তা পাঠান:\n"
            "(শুধু মুছে ফেলতে চাইলে 'remove' লিখুন)",
            reply_markup=inline_keyboard([[{"text": "❌ বাতিল", "callback_data": f"pf_rr:{ch_id}", "style": "danger"}]]),
        )
        return

    if state == "awaiting_pf_rule_new":
        raw_in = (text or message.get("caption") or "").strip()
        ch_id = pending.get("filter_channel_id") if pending else None
        old_val = (pending.get("filter_temp_old") or "").strip() if pending else ""
        if not ch_id or not old_val:
            _clear_schedule_pending(chat_id)
            send_message(chat_id, "তথ্য পাওয়া যায়নি, আবার চেষ্টা করুন।", reply_markup=build_main_menu())
            return
        if not raw_in:
            send_message(chat_id, "নতুন টেক্সট বা লিংক পাঠান (অথবা 'remove' লিখুন)।")
            return
        new_val = "" if raw_in.lower() in ("remove", "none", "খালি") else raw_in
        db.add_channel_replace_rule(ch_id, old_val, new_val)
        _clear_schedule_pending(chat_id)
        send_message(chat_id, "✅ নতুন টেক্সট/লিংক বদল রুল যুক্ত হয়েছে!")
        show_channel_replace_rules(chat_id, ch_id)
        return

    if state == "awaiting_pf_test":
        sample = (text or message.get("caption") or "").strip()
        ch_id = pending.get("filter_channel_id") if pending else None
        if not ch_id:
            _clear_schedule_pending(chat_id)
            send_message(chat_id, "চ্যানেল সিলেক্ট করা নেই।", reply_markup=build_main_menu())
            return
        if not sample:
            send_message(chat_id, "স্যাম্পল ক্যাপশন বা টেক্সটসহ পোস্ট পাঠান।")
            return
        _clear_schedule_pending(chat_id)
        ch_name = resolve_channel_name(ch_id)
        preview_out = build_caption(sample, channel_id=ch_id)
        send_message(
            chat_id,
            f"🧪 টেস্ট রেজাল্ট — 📢 {ch_name}\n"
            "━━━━━━━━━━━━━━\n"
            f"{preview_out or '(খালি)'}",
        )
        show_channel_post_filter_hub(chat_id, ch_id)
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
