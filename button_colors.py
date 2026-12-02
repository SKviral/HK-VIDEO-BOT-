"""
🎨 Telegram Colorful Buttons (Bot API `style` field)
=====================================================
Telegram Bot API এখন বাটনে রঙ সাপোর্ট করে:
    "primary" → 🔵 নীল   (সাধারণ / মেনু অ্যাকশন)
    "success" → 🟢 সবুজ  (কনফার্ম / যোগ / ডাউনলোড / চালু)
    "danger"  → 🔴 লাল   (বাতিল / মুছুন / ব্যান / বন্ধ)

এই মডিউল pyTelegramBotAPI (telebot) এবং python-telegram-bot — দুই লাইব্রেরির
InlineKeyboardButton / KeyboardButton এর `to_dict()` কে র‍্যাপ করে, বাটনের টেক্সট
(ইমোজি + কিওয়ার্ড) দেখে অটোমেটিক রঙ বসিয়ে দেয়। ফলে কোনো বটের হ্যান্ডলার,
callback_data বা বাটন টেক্সট পরিবর্তন করতে হয় না।

ম্যানুয়ালি রঙ দিতে চাইলে:
    telebot : btn = InlineKeyboardButton("..", callback_data=".."); btn.style = "danger"
    PTB     : InlineKeyboardButton("..", callback_data="..", api_kwargs={"style": "danger"})
রঙ বন্ধ রাখতে চাইলে style = "" দিন, অথবা env এ BUTTON_COLORS=off সেট করুন।
"""

import os
import re
import inspect
import logging
from collections.abc import Mapping
from functools import wraps

logger = logging.getLogger(__name__)

VALID_STYLES = ("primary", "success", "danger")

# ── নেভিগেশন বাটন (ডিফল্ট/নিউট্রাল রঙেই থাকবে যাতে রঙিন বাটনগুলো আলাদা দেখায়) ──
_NAV_PREFIX = ("🔙", "⬅️", "↩️")
_NAV_EXACT = {"◀️", "▶️", "⬅️", "➡️", "«", "»", "‹", "›"}
_NAV_WORDS = ("ব্যাক", "ফিরুন", "Back")
_NAV_WORD_RE = re.compile(
    r"(?:^|[^\w\u0980-\u09FF])(?:" + "|".join(re.escape(w) for w in _NAV_WORDS) + r")(?:$|[^\w\u0980-\u09FF])"
)

# ── স্ট্যাটাস আইকন (সবচেয়ে বেশি অগ্রাধিকার) ──
_STATUS_OFF = ("🔴",)
_STATUS_ON = ("🟢",)

# ── লাল (danger) ──
_DANGER_MARKS = ("❌", "🗑", "🚫", "⛔", "🛑", "⏸", "✖")
_DANGER_WORDS = (
    "বাতিল", "মুছুন", "মুছে", "ডিলিট", "সরিয়ে", "বন্ধ করুন", "ব্যান",
    "Cancel", "Delete", "Remove", "Ban", "Stop",
)

# ── সবুজ (success) ──
_SUCCESS_MARKS = ("✅", "➕", "🔓", "📥", "🚀", "💾", "⬇️", "▶️", "✔")
_SUCCESS_WORDS = (
    "যোগ", "একসেপ্ট", "ডাউনলোড", "চালু করুন", "Join", "Finish", "Confirm",
    "Download", "Save", "Accept", "Approve", "সেভ", "পোস্ট করো", "পোস্ট করুন",
)


def detect_style(text):
    """বাটনের টেক্সট দেখে রঙ নির্ধারণ করে। None = ডিফল্ট রঙ।"""
    if not text or not isinstance(text, str):
        return None
    t = text.strip()
    if not t:
        return None
    # ডিভাইডার / নন-অ্যাকশন বাটন
    if set(t) <= set("─━—-_=·• "):
        return None
    # পেজ নম্বর (যেমন 1/3)
    if all(c.isdigit() or c in "/ " for c in t):
        return None
    # নেভিগেশন
    if t in _NAV_EXACT or t.startswith(_NAV_PREFIX) or _NAV_WORD_RE.search(t):
        return None
    # স্ট্যাটাস টগল (🟢/🔴)
    if any(m in t for m in _STATUS_OFF):
        return "danger"
    if any(m in t for m in _STATUS_ON):
        return "success"
    # অ্যাকশন অনুযায়ী
    if any(m in t for m in _DANGER_MARKS) or any(w in t for w in _DANGER_WORDS):
        return "danger"
    if any(m in t for m in _SUCCESS_MARKS) or any(w in t for w in _SUCCESS_WORDS):
        return "success"
    return "primary"


def _apply_style(btn, data):
    """to_dict() এর আউটপুটে style যোগ করে (আগে থেকে থাকলে হাত দেয় না)।"""
    try:
        if not isinstance(data, dict):
            return data
        if "style" in data and data["style"] is not None:
            if data["style"] not in VALID_STYLES:
                data = dict(data)
                data.pop("style", None)
            return data
        api_kw = getattr(btn, "api_kwargs", None)
        if isinstance(api_kw, Mapping) and "style" in api_kw and api_kw["style"] is not None:
            if api_kw["style"] in VALID_STYLES:
                data = dict(data)
                data["style"] = api_kw["style"]
            return data
        manual = getattr(btn, "style", None)
        if manual is not None:
            if manual in VALID_STYLES:
                data = dict(data)
                data["style"] = manual
            return data
        if os.environ.get("BUTTON_COLORS", "on").strip().lower() in ("0", "off", "false", "no"):
            return data
        style = detect_style(data.get("text"))
        if style:
            data = dict(data)
            data["style"] = style
    except Exception as e:  # কখনোই বাটন পাঠানো আটকাবে না
        logger.debug(f"button_colors: style apply failed: {e}")
    return data


def _wrap(cls):
    if cls is None or cls.__dict__.get("_hk_colored", False):
        return False
    original = getattr(cls, "to_dict", None)
    if original is None:
        return False

    orig_init = getattr(cls, "__init__", None)
    if callable(orig_init):
        try:
            params = inspect.signature(orig_init).parameters
            has_style = "style" in params
            has_api_kwargs = "api_kwargs" in params
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (ValueError, TypeError):
            has_style = has_api_kwargs = has_var_kw = True

        @wraps(orig_init)
        def __init__(self, *args, **kwargs):
            if has_api_kwargs:
                if has_style:
                    ak = kwargs.get("api_kwargs")
                    if isinstance(ak, Mapping) and "style" in ak:
                        new_ak = dict(ak)
                        ak_style = new_ak.pop("style")
                        kwargs["api_kwargs"] = new_ak or None
                        if "style" not in kwargs and ak_style is not None:
                            kwargs["style"] = ak_style
                elif "style" in kwargs:
                    style_val = kwargs.pop("style")
                    if style_val is not None:
                        new_ak = dict(kwargs.get("api_kwargs") or {})
                        new_ak.setdefault("style", style_val)
                        kwargs["api_kwargs"] = new_ak
                orig_init(self, *args, **kwargs)
            elif not has_style and not has_var_kw and "style" in kwargs:
                style_val = kwargs.pop("style")
                orig_init(self, *args, **kwargs)
                if style_val is not None:
                    try:
                        self.style = style_val
                    except Exception:
                        pass
            else:
                orig_init(self, *args, **kwargs)

        cls.__init__ = __init__

    @wraps(original)
    def to_dict(self, *args, **kwargs):
        return _apply_style(self, original(self, *args, **kwargs))

    cls.to_dict = to_dict
    try:
        cls._hk_colored = True
    except Exception:
        pass
    return True


_applied = False
_patched_libs = set()


def apply():
    """সব লাইব্রেরিতে রঙিন বাটন চালু করে। একাধিকবার কল করলেও সমস্যা নেই।"""
    global _applied
    if os.environ.get("BUTTON_COLORS", "on").strip().lower() in ("0", "off", "false", "no"):
        if not _applied:
            logger.info("🎨 Colorful buttons disabled via BUTTON_COLORS env")
            _applied = True
        return
    if "telebot" in _patched_libs and "ptb" in _patched_libs:
        return

    patched = []
    # pyTelegramBotAPI (Shortener bot, Web bot)
    if "telebot" not in _patched_libs:
        try:
            from telebot import types as tb_types
            for name in ("InlineKeyboardButton", "KeyboardButton"):
                if _wrap(getattr(tb_types, name, None)):
                    patched.append(f"telebot.{name}")
            _patched_libs.add("telebot")
        except Exception as e:
            logger.debug(f"button_colors: telebot not patched: {e}")

    # python-telegram-bot (Approve bot)
    if "ptb" not in _patched_libs:
        try:
            import telegram as ptb
            for name in ("InlineKeyboardButton", "KeyboardButton"):
                if _wrap(getattr(ptb, name, None)):
                    patched.append(f"ptb.{name}")
            _patched_libs.add("ptb")
        except Exception as e:
            logger.debug(f"button_colors: python-telegram-bot not patched: {e}")

    _applied = bool(_patched_libs)
    if patched:
        logger.info(f"🎨 Colorful buttons enabled: {', '.join(patched)}")
