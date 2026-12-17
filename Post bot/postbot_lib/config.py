from __future__ import annotations

import os

POST_BOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_bot_token() -> str:
    """Read dedicated POST_BOT_TOKEN only so it never conflicts with Shortener/Web/Approve bots."""
    return (os.environ.get("POST_BOT_TOKEN") or "").strip()


def get_telegram_api() -> str:
    return f"https://api.telegram.org/bot{get_bot_token()}"


def _parse_int_list(raw: str) -> list[int]:
    out: list[int] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            val = int(part)
            if val > 0 and val not in out:
                out.append(val)
    return out


def get_admin_ids() -> list[int]:
    """
    Resolve authorized admin IDs:
    - If POST_BOT_ADMIN_IDS or POST_BOT_ADMIN_ID is explicitly set, use those.
    - Otherwise reuse existing project env vars (ADMIN_ID, MAIN_ADMIN_ID, SUPER_ADMIN_IDS)
      so no extra admin env var is required on Render.
    - Falls back to the project's default MAIN_ADMIN_ID if none are configured.
    """
    explicit = _parse_int_list(
        ",".join(
            filter(
                None,
                [
                    os.environ.get("POST_BOT_ADMIN_IDS", "").strip(),
                    os.environ.get("POST_BOT_ADMIN_ID", "").strip(),
                ],
            )
        )
    )
    if explicit:
        return explicit

    combined: list[int] = []
    for env_name in ("ADMIN_ID", "MAIN_ADMIN_ID", "SUPER_ADMIN_IDS"):
        for uid in _parse_int_list(os.environ.get(env_name, "")):
            if uid not in combined:
                combined.append(uid)

    if not combined:
        combined = [5991854507]
    return combined


# Static snapshots (kept for backwards compatibility; helpers above always stay fresh)
BOT_TOKEN = get_bot_token()
TELEGRAM_API = get_telegram_api()
ADMIN_IDS = get_admin_ids()
ADMIN_ID = ADMIN_IDS[0]

# Shared MongoDB URL (same Render env var as Shortener Bot & Approve Bot, isolated collections)
MONGO_URL = (os.environ.get("MONGO_URL") or "").strip()
MONGO_DB_NAME = (os.environ.get("POST_BOT_MONGO_DB") or "telegram_bot_db").strip() or "telegram_bot_db"

# Local SQLite fallback path (used only when MONGO_URL is not configured)
_default_sqlite = os.path.join(POST_BOT_DIR, "post_bot_data.db")
SQLITE_PATH = (os.environ.get("POST_BOT_SQLITE_PATH") or _default_sqlite).strip() or _default_sqlite
