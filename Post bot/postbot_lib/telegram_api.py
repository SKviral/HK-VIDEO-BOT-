from __future__ import annotations

import logging
import re
import threading
import requests

from postbot_lib.config import get_bot_token, get_telegram_api

logger = logging.getLogger("PostBot")
_local = threading.local()
_TOKEN_RE = re.compile(r"(bot)?\d{6,}:[A-Za-z0-9_-]{30,}")


def _redact(text) -> str:
    return _TOKEN_RE.sub("<token-redacted>", str(text))


def _session() -> requests.Session:
    sess = getattr(_local, "session", None)
    if sess is None:
        sess = requests.Session()
        _local.session = sess
    return sess


def _post(method: str, payload: dict, timeout: int = 15) -> dict:
    api = get_telegram_api()
    try:
        r = _session().post(f"{api}/{method}", json=payload, timeout=timeout)
        data = r.json()
        if not isinstance(data, dict):
            return {"ok": False, "description": "Invalid non-JSON response"}
        return data
    except Exception as e:
        err = _redact(e)
        logger.warning(f"PostBot Telegram {method} error: {err}")
        return {"ok": False, "description": err}


def send_message(chat_id, text: str, reply_markup: dict = None, disable_notification: bool = False) -> dict:
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": False,
        "disable_notification": disable_notification,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    result = _post("sendMessage", payload, timeout=15)
    if not result.get("ok"):
        logger.warning(
            f"PostBot sendMessage FAILED: {result.get('description') or result} | token_len={len(get_bot_token())}"
        )
    return result


def send_photo(chat_id, file_id: str, caption: str, disable_notification: bool = False) -> dict:
    return _post(
        "sendPhoto",
        {
            "chat_id": chat_id,
            "photo": file_id,
            "caption": caption,
            "disable_notification": disable_notification,
        },
        timeout=20,
    )


def send_animation(chat_id, file_id: str, caption: str, disable_notification: bool = False) -> dict:
    return _post(
        "sendAnimation",
        {
            "chat_id": chat_id,
            "animation": file_id,
            "caption": caption,
            "disable_notification": disable_notification,
        },
        timeout=20,
    )


def send_video(chat_id, file_id: str, caption: str, disable_notification: bool = False) -> dict:
    return _post(
        "sendVideo",
        {
            "chat_id": chat_id,
            "video": file_id,
            "caption": caption,
            "disable_notification": disable_notification,
        },
        timeout=25,
    )


def get_chat_title(chat_id) -> str:
    data = _post("getChat", {"chat_id": chat_id}, timeout=8)
    if data.get("ok"):
        chat = data.get("result") or {}
        return (chat.get("title") or chat.get("username") or "").strip()
    return ""


def answer_callback_query(callback_query_id: str, text: str = None) -> None:
    payload = {"callback_query_id": callback_query_id}
    if text:
        payload["text"] = text
    _post("answerCallbackQuery", payload, timeout=8)


def set_webhook(url: str) -> dict:
    data = _post(
        "setWebhook",
        {
            "url": url,
            "allowed_updates": ["message", "callback_query", "my_chat_member"],
        },
        timeout=12,
    )
    logger.info(f"PostBot setWebhook: {data}")
    return data


def delete_webhook(drop_pending_updates: bool = False) -> dict:
    data = _post(
        "deleteWebhook",
        {"drop_pending_updates": bool(drop_pending_updates)},
        timeout=12,
    )
    logger.info(f"PostBot deleteWebhook: {data}")
    return data


def get_updates(offset: int = None, timeout: int = 30, allowed_updates: list = None) -> dict:
    payload = {
        "timeout": int(timeout),
        "allowed_updates": allowed_updates or ["message", "callback_query", "my_chat_member"],
    }
    if offset is not None:
        payload["offset"] = int(offset)
    return _post("getUpdates", payload, timeout=int(timeout) + 10)


def inline_keyboard(rows: list) -> dict:
    """rows: list of lists of {'text': ..., 'callback_data': ...}"""
    return {"inline_keyboard": rows}
