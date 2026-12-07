# Comprehensive Codebase Audit & Fix Report

**Workspace:** `bot vs` (Unified Telegram Bots & Mini App Video Portal)  
**Branch:** `audit-fixes` (all minimal, safe bug and security fixes left uncommitted in the working tree for owner review; zero files deleted)  
**Audit Coverage:** 100% of Python, HTML, CSS, JavaScript, and configuration files across all 5 sub-projects + cross-project integration & adversarial diff verification.

---

## 1. Repository Map & Audit Overview

### 1.1 Sub-Project Inventory

| # | Sub-Project Folder | Entry / Core Files | Tech Stack | How It Is Deployed | Status on `audit-fixes` |
|---|---|---|---|---|---|
| 1 | **`./` (Root Launcher & Shared Patch)** | `main.py`, `button_colors.py`, `requirements.txt`, `.gitignore` | Python 3.10+, `Flask==3.0.2`, `requests==2.31.0`, `python-dotenv==1.0.1`, `tzdata>=2024.1` | Primary unified entrypoint (`python main.py` on Render Web Service, `PORT` default `8080`). Dynamically loads the 3 active bots, applies colored-button monkey-patches, mounts Flask blueprints, and runs polling + keep-alive daemon threads. | **Active — Audited, Fixed & Verified** |
| 2 | **`APPROVE BOT/`** | `telegram_bot.py` (~3,386 lines), `requirements.txt`, `README.md`, *(data: `bot_data.db`)* | `python-telegram-bot==21.6` (async), `APScheduler==3.10.4`, `pymongo==4.6.1`, `dnspython==2.5.0`, `sqlite3` (WAL fallback) | Loaded by `main.py` in a background thread (`approvebot.run_bot`) when `APPROVE_BOT_TOKEN` is set, or run standalone via `python "APPROVE BOT/telegram_bot.py"`. Uses MongoDB (`telegram_bot_db.approve_*`) or local SQLite (`bot_data.db`). | **Active — Audited, Fixed & Verified** (`bot_data.db` untouched byte-for-byte) |
| 3 | **`Shortener bot/`** *(with space)* | `shortenerbot.py` (~5,077 lines), `admin_panel.html` (~2,008 lines), `requirements.txt` | `pyTelegramBotAPI==4.15.4` (`TeleBot`, 8 threads), `Flask==3.0.2` (`shortener_bp`), `pymongo==4.6.1`, `dnspython==2.5.0`, `requests==2.31.0`, `python-dotenv==1.0.1`, `tzdata>=2024.1`, Vanilla JS SPA | Loaded by `main.py`: mounts `shortener_bp` (`/panel`, `/health`, `/shortener/status`, and 26 `/api/*` routes including Mini App HMAC unlock endpoints), runs 4 background worker threads, and starts `shortenerbot.run_bot` when `SHORTENER_BOT_TOKEN` / `BOT_TOKEN` is set. | **Active — Audited, Fixed & Verified** |
| 4 | **`shortener_bot/`** *(with underscore)* | `config/settings.py`, `models/{database,category,file,scheduled,user}.py`, `utils/helpers.py` (7 `.py` files) | Python dataclasses, `pymongo`, `requests`, `pyTelegramBotAPI` (`telebot.types`) | **Not deployed / Orphaned partial refactor.** Nothing in `main.py` or any other folder imports it; lacks `__init__.py`, bot handlers, workers, Flask routes, and a `run_bot()` entry point. | **Inactive / Orphan — Audited, Fixed & Verified** |
| 5 | **`Web bot/`** | `webbot.py` (~315 lines), `video.html` (~2,200+ lines), `video_admin.html` (~1,200+ lines) | `Flask==3.0.2` (`webbot_bp`), `pyTelegramBotAPI==4.15.4`, `requests==2.31.0`, Firebase RTDB Compat JS `9.6.10`, Telegram WebApp SDK, Adsgram & Monetag SDKs | Loaded by `main.py`: mounts `webbot_bp` (`/` -> `video.html` Mini App, `/admin` -> `video_admin.html` StreamX Admin Console) and runs `webbot.run_bot` when `WEBBOT_TOKEN` is set and distinct from Shortener Bot. | **Active — Audited, Fixed & Verified** |

### 1.2 Adversarial Verification Summary
Every modified file was audited against a pristine baseline snapshot using `git diff --no-index`, bytecode-compiled with `python -m py_compile`, syntax-checked for all inline HTML `<script>` blocks via `node --check`, and tested by two independent adversarial verifiers (`verifier-web` and `verifier-core`). During review, the verifiers caught and verified fixes for **8 edge-case regressions/gaps** before final sign-off:
- **`shortener_bot/` (4 issues caught & resolved)**:
  1. Premature assignment of `self._db` before `_create_indexes()` in `models/database.py` (breaking double-checked locking for concurrent threads if index creation failed or stalled) -> fixed by passing a local `db_obj` to `_create_indexes(db_obj)` and publishing `self._client` / `self._db` only after success.
  2. Missing empty-token short-circuit and unredacted URL-encoded `quote(token)` in `utils/helpers.py:get_short_link()` warning logs -> fixed by returning early on blank tokens and scrubbing both raw and URL-encoded tokens.
  3. Empty/whitespace `share_text` creating a broken `https://t.me/share/url?url=&text=` button in `utils/helpers.py:build_post_markup()` -> fixed with a non-empty `share_text.strip()` check.
  4. `AttributeError` / `ValueError` in `models/scheduled.py:ScheduledPostModel.create()` when passed a `datetime` object or non-ISO string -> fixed via `_normalize_scheduled_at()`.
- **`Shortener bot/` (4 issues caught & resolved)**:
  1. Expired Telegram callback timeout (`query is too old` after >10s of Firebase + multi-channel posting) inside `sched_postnow_`'s `try:` block overwriting `status="done"` with `status="error"` -> fixed by moving `bot.answer_callback_query()` (in its own `try/except`) and menu refresh outside the `status="error"` handler.
  2. Substring check `"203" in str(scheduled_at)` in `execute_channel_post()` marking real timestamps containing `"203"` (such as `.120345` microseconds) as `time_set=False` -> fixed to `str(scheduled_at).startswith("203")`.
  3. Unredacted `MONGO_URL` user/password credentials in PyMongo `MongoClient` / index startup error logs -> fixed via `_scrub_mongo_err()` (even when passwords contain `@`).
  4. Space-separated naive UTC timestamps (`"YYYY-MM-DD HH:MM:SS"`) returning `Invalid Date` (`NaN`) on Safari / iOS Telegram WebView when `'Z'` was appended in `admin_panel.html:_toUtcDate()` and `fd()` -> fixed by normalizing `' '` to `'T'` first.

---

## 2. Detailed Sub-Project Audit Reports

---

### 2.1 `./` — Root Unified Launcher & Button Patch (`main.py`, `button_colors.py`, `requirements.txt`, `.gitignore`)

#### 1. Bugs Found and Fixed
1. **`main.py` (lines 11–21, 50, 72–86) — CWD-dependent `.env`, `main.log`, and module loading**:
   - **What was wrong**: `load_dotenv()`, `FileHandler("main.log")`, and `load_module_from_path()` relied on the current working directory (`os.getcwd()`). Launching `python /path/to/main.py` from outside the repo root failed to find sub-modules and exited immediately.
   - **What changed**: Added `BASE_DIR = os.path.dirname(os.path.abspath(__file__))` at module startup, added `BASE_DIR` to `sys.path`, loaded `BASE_DIR/.env` (with CWD fallback), anchored `main.log` to `BASE_DIR`, and resolved sub-module paths against `BASE_DIR` (with CWD fallback) using absolute file paths.
2. **`main.py` (lines 36–63) — Windows UTF-8 logging crash & missing early token redaction**:
   - **What was wrong**: `logging.FileHandler("main.log")` lacked `encoding="utf-8"`, risking `UnicodeEncodeError` on Windows (`cp1252`) when logging Bengali text or emojis (`🎬`, `🚀`). Furthermore, bot-token log redaction only ran after `APPROVE BOT/telegram_bot.py` loaded last, leaving earlier startup logs unredacted.
   - **What changed**: Added `encoding="utf-8"`, attached `_TokenRedactFilter` to root handlers before importing any sub-project, and lowered noisy `httpx`/`httpcore` loggers (which log full Bot API URLs containing tokens at `INFO` level) to `WARNING`.
3. **`main.py` (lines 87–104, 127–146, 223–265) — Single bot failure killing the entire server (`sys.exit(1)`)**:
   - **What was wrong**: Any missing file or import exception in a single bot called `sys.exit(1)`, taking down all working bots and the web portal, and left half-initialized entries in `sys.modules`.
   - **What changed**: Cleaned up `sys.modules` on failed `exec_module`, logged full tracebacks, and returned `None` so surviving bots and blueprints still start (`sys.exit(1)` only runs if *all three* bots fail to load).
4. **`main.py` (lines 27–31, 131–134, 149–171, 223–265) — `/global_health` permanently stuck in `"degraded"`**:
   - **What was wrong**: When `WEBBOT_TOKEN` or `APPROVE_BOT_TOKEN` was intentionally omitted or shared (a supported setup), its thread stayed `None`, causing `/global_health` to report `"stopped"` and `"status": "degraded"` forever.
   - **What changed**: Tracked explicit per-bot states (`"running"`, `"disabled"`, `"stopped"`, `"failed"`). `/global_health` now reports `"healthy"` whenever at least one bot is `"running"` and no configured bot has `"stopped"` or `"failed"`.
5. **`main.py` (lines 177–190, 209–265) — Empty `PORT=""` crash, double-slash keep-alive URL, and silent daemon thread crashes**:
   - **What was wrong**: `int(os.environ.get('PORT', 8080))` crashed with `ValueError` if `PORT=""`; a trailing `/` in `RENDER_EXTERNAL_URL` produced `//global_health` (`404`); and uncaught exceptions in daemon threads bypassed `main.log`.
   - **What changed**: Safely parsed `PORT` with fallback to `8080`, stripped trailing `/` on `RENDER_EXTERNAL_URL`, `.strip()`ed token env vars, wrapped bot threads in `_run_bot_safely()` to log uncaught tracebacks, and fixed misleading log text when `APPROVE_BOT_TOKEN` matches `WEBBOT_TOKEN`.
6. **`button_colors.py` (lines 34–37, 72) — Backup buttons misclassified as "Back" navigation**:
   - **What was wrong**: Substring check `any(w in t for w in ("ব্যাক", "ফিরুন", "Back"))` ran before `_SUCCESS_MARKS` (`💾`, `📥`) and matched `"ব্যাক"` inside `"ব্যাকআপ"` and `"Back"` inside `"Backup"`, stripping green `"success"` styling from all Backup/Restore buttons across both `Shortener bot` and `APPROVE BOT`.
   - **What changed**: Replaced raw substring matching with word-boundary regex `_NAV_WORD_RE` across Latin and Bengali script ranges so `"ব্যাক"` / `"Back"` matches standalone navigation words without matching `"ব্যাকআপ"` / `"Backup"`.
7. **`button_colors.py` (lines 87–220) — Cross-library `style` / `api_kwargs` / frozen `__slots__` monkey-patch bugs**:
   - **What was wrong**: Passing `style=...` directly to `InlineKeyboardButton` raised `TypeError` on `pyTelegramBotAPI==4.15.4` and `python-telegram-bot==21.6`, while setting `btn.style = ...` on PTB v20+ raised `AttributeError` (frozen `__slots__`), and passing `api_kwargs={"style": ...}` on newer Bot-API-9.4-native PTB 22.x+ raises `ValueError`. `_apply_style` also mutated dictionaries in place, and `apply()` set `_applied = True` globally even if one library was imported later.
   - **What changed**: Wrapped `__init__` via `inspect.signature` to bridge `style=` and `api_kwargs` cleanly across old and new versions of both libraries without violating PTB frozen `__slots__`, copied `data = dict(data)` before adding `"style"`, checked `cls.__dict__.get("_hk_colored")`, and tracked patched libraries individually.
8. **Root `requirements.txt` (line 9) — Missing `tzdata` dependency**:
   - **What was wrong**: `Shortener bot/shortenerbot.py` uses `zoneinfo.ZoneInfo("Asia/Dhaka")`, which raises `ZoneInfoNotFoundError` on Windows and minimal Linux containers without `tzdata`.
   - **What changed**: Added `tzdata>=2024.1`.
9. **`.gitignore` (lines 7–22) — Missing backup, SQLite journal, virtualenv, and `.env.*` patterns**:
   - **What was wrong**: Omitted `backup.json`, `backup_*`, `*.bak`, `*.db-journal`, `*.sqlite*`, `*.pyo`, `venv/`, `.venv/`, and `.env.*`.
   - **What changed**: Added those ignore patterns while whitelisting `!.env.example`.

#### 2. Bugs Found but NOT Fixed
- **Gunicorn WSGI vs `python main.py` startup model (`main.py:215–272`)**: Bot polling threads start inside `if __name__ == "__main__":` and Flask runs via `app.run()`. Running `gunicorn main:app` would skip `__main__` and start zero bots, while moving polling threads to module import level under multi-worker Gunicorn (`--workers > 1`) would spawn duplicate pollers and trigger Telegram `409 Conflict` errors. **Owner decision**: Keep Render's Start Command as `python main.py` for now, or migrate bots to Telegram Webhooks before switching to Gunicorn.
- **Exact version pins with upstream CVEs (`requirements.txt:2–3`)**: `pymongo==4.6.1` and `requests==2.31.0` were kept at their exact pins to avoid unapproved lockfile drift across sub-projects. **Owner decision**: Approve bumping to `pymongo>=4.6.3,<5` and `requests>=2.32.3` across all `requirements.txt` files.
- **Polling-loop health illusion**: `shortenerbot.run_bot` and `webbot.run_bot` wrap `polling()` in `while True: try ... except: sleep(5)`, keeping `thread.is_alive() == True` even if Telegram rejects an invalid token with `401 Unauthorized`.

#### 3. Security Risks
- **Bot token exposure in logs (Mitigated)**: Root log handlers now scrub Telegram bot tokens before any sub-project imports, and `httpx`/`httpcore` URL logging is suppressed to `WARNING`.
- **Public `/global_health` endpoint**: Intentionally unauthenticated for Render health checks and UptimeRobot; leaks only high-level bot states (`running`/`disabled`/`stopped`/`failed`) and server time.
- **Untracked secrets/DB files on disk**: Never run `git add -f` on `.env`, `*.log`, or `APPROVE BOT/bot_data.db`.

#### 4. Update & Improvement Tips
- **Render Free-Tier Keep-Alive Reality**: Render spins down free Web Services after 15 minutes without *inbound external* HTTP requests (`http://localhost:{PORT}` self-pings when `RENDER_EXTERNAL_URL` is unset do not prevent spin-down). Pair `RENDER_EXTERNAL_URL` with a free external monitor (such as UptimeRobot pinging `/global_health` every 10–14 minutes). Note that Render gives 750 free instance-hours/month total — 1 unified service (~720–744h/mo) fits for free, whereas 2+ services will run out of free hours mid-month.
- **Log Rotation**: Switch `FileHandler` to `RotatingFileHandler(..., maxBytes=5_000_000, backupCount=3, encoding="utf-8")` on long-running VPS setups so `main.log` cannot fill the disk.
- **Create `.env.example`**: Commit a template listing all 18 environment variables (with blank placeholders) for easy redeployment.

---

### 2.2 `APPROVE BOT/` — Multi-Channel Auto-Accept Request Bot (`telegram_bot.py`, `requirements.txt`, `README.md`)

#### 1. Bugs Found and Fixed
1. **`APPROVE BOT/requirements.txt` (lines 1–4) & `telegram_bot.py` (lines 34–37, 158) — Missing `dnspython` for MongoDB Atlas & hard `pymongo` import crash**:
   - **What was wrong**: `APPROVE BOT/requirements.txt` included `pymongo==4.6.1` without `dnspython`, causing standalone deployments with `mongodb+srv://` Atlas URLs to fail with `ConfigurationError` and silently downgrade to ephemeral SQLite. Unconditional `from pymongo import MongoClient` also crashed SQLite-only setups without `pymongo`.
   - **What changed**: Added `dnspython==2.5.0` to `APPROVE BOT/requirements.txt` and guarded `MongoClient` import with `try/except ImportError`.
2. **`telegram_bot.py` (lines 91–100) — Leaked 0-byte `APPROVE BOT/bot.log` file descriptor under `main.py`**:
   - **What was wrong**: `logging.basicConfig(handlers=[FileHandler(LOG_FILE), ...])` was a no-op when imported by `main.py`, yet Python still evaluated `FileHandler(LOG_FILE)`, creating an empty log file and leaking an open file handle.
   - **What changed**: Guarded `logging.basicConfig(...)` behind `if not logging.getLogger().handlers:`.
3. **`telegram_bot.py` (lines 188–202, 272–285) — Unclosed SQLite connections (`database is locked`) & missing 5-column schema migration**:
   - **What was wrong**: `with sqlite3.connect(DB_PATH) as conn:` commits/rolls back on exit *without* closing `conn`, leaking open SQLite handles across 21 call sites with default `check_same_thread=True` and a 5s lock timeout. In addition, the live `bot_data.db` on disk used an older 11-column `channels` table while `init_db()` only migrated `category` and missed `welcome_buttons`, `request_msg_enabled`, `request_msg`, `request_photo`, and `request_buttons` (`OperationalError: no such column`).
   - **What changed**: Added `_AutoCloseConnection(sqlite3.Connection)` so `with get_db() as conn:` closes connections immediately on exit, configured `timeout=30`, `check_same_thread=False`, and `PRAGMA busy_timeout=30000`, and added idempotent `ALTER TABLE` migrations for all 6 newer `channels` columns.
4. **`telegram_bot.py` (lines 1807–2684, 3164–3168) — Double `q.answer()` crash breaking 17 admin callback actions & `Message is not modified` errors**:
   - **What was wrong**: `handle_callback` unconditionally called `await q.answer()` on its first line, consuming the callback query ID. When 17 branches (`backup:download`, `stats:export:`, `ch:toggle_*`, `ch:clear_*`, `ch:newlink:`, `admin:remove:`, `hold:bulk_ask`, and super-admin checks) called `await q.answer(...)` a second time, PTB raised `BadRequest: Query is too old...`, aborting backup downloads, suppressing alert popups, and preventing toggle UI refreshes. Clicking Refresh when stats hadn't changed also raised `BadRequest: Message is not modified`.
   - **What changed**: Replaced eager `q.answer()` with a single-shot `_ans(text, show_alert)` helper (with a `finally:` fallback if unanswered), suppressed `Message is not modified` errors, and moved the `is_super_admin` check before `q.answer()` in `handle_restore_confirm`.
5. **`telegram_bot.py` (lines 520–554, 697–772, 2488–2517) — Dropped repeat join requests in MongoDB & empty 0-row CSV exports**:
   - **What was wrong**: MongoDB `log_request()` matched `{"channel_id": ..., "user_id": ..., "requested_at": {"$exists": True}}` with `$setOnInsert`, causing all repeat join requests by the same user to be ignored (and leaving `accepted_at` null on instant accepts). Meanwhile, `stats:export:` queried SQLite `get_db()` even when `USING_MONGO=True`, exporting empty CSV files in MongoDB mode.
   - **What changed**: Keyed MongoDB `log_request` upserts on `(channel_id, user_id, requested_at)` (setting `accepted_at` on instant accepts), added `USING_MONGO` (`requests_col`) support to `stats:export:`, and separated ISO vs SQLite date strings in `get_stats()`.
6. **`telegram_bot.py` (lines 890–1025, 2652–2657, 3135–3148, 3249–3266) — Backup/restore bugs (same-second overwrite, Windows space URI, cross-engine restore, `auto_backup_job` abort)**:
   - **What was wrong**: `make_backup()` used 1-second timestamps (overwriting backups on rapid calls), omitted `settings_col` and `default=str` in JSON backups, failed on file paths containing spaces (`file:{path}?mode=ro` without URI encoding), allowed `.db` uploads to overwrite local SQLite while `USING_MONGO=True`, and aborted `auto_backup_job` for all remaining super-admins if the first admin in `ADMIN_IDS` blocked the bot.
   - **What changed**: Added microsecond collision suffixes, included `settings_col` + `default=str`, used `Path(file_path).resolve().as_uri() + "?mode=ro"`, enforced matching `.json`/`.db` backup formats for the active DB engine, and isolated per-admin `send_document` errors in `auto_backup_job`.
7. **`telegram_bot.py` (lines 107, 1041–1045, 1271–1295, 1369–1371, 1517–1535, 1598–1803, 1807–2419, 2688–3092) — HTML parse crashes / menu lockouts, `t.me/` button URL crashes, `USER_STATES` leaks, and `delay=0` flood-wait drops**:
   - **What was wrong**: Unescaped category names/links/poll options and broken custom HTML in `request_msg`/`welcome_msg` crashed `ParseMode.HTML` and locked admins out of message settings menus; raw Markdown `**...**` appeared inside HTML messages; `t.me/...` button URLs without `https://` failed Telegram validation; `❌ বাতিল` (Cancel) buttons left stale `USER_STATES[uid]` active; `admin_only` crashed on `channel_post` updates; and `delay=0` join requests that hit `RetryAfter` flood-waits were dropped instead of queued.
   - **What changed**: Added `_safe_edit_preview()` fallback, escaped dynamic strings with `esc()`, replaced `**...**` with `<b>...</b>`, normalized `t.me/...` -> `https://t.me/...`, extended `_TOKEN_RE` for `%3A`-encoded tokens, capped broadcast category `callback_data` safely within 64 bytes, cleared `USER_STATES` on cancel/menu navigation, guarded `None` users/channels, and queued `delay=0` requests on `RetryAfter` / transient `TelegramError`.
8. **`telegram_bot.py` (lines 3269–3386) & `README.md` (lines 172, 191) — `AsyncIOScheduler` startup race & daemon-thread crash recovery**:
   - **What was wrong**: `scheduler.start()` ran before `app.run_polling()` initialized the bot/loop, never shut down cleanly, and `run_bot()` permanently died if cold-boot `Application.initialize()` hit a temporary DNS/network error inside `main.py`'s background thread. `README.md` also misnamed `SUPER_ADMIN_IDS` as `ADMIN_IDS`.
   - **What changed**: Moved `AsyncIOScheduler` start/shutdown into `ApplicationBuilder.post_init` / `post_stop` (bound to the running loop), fixed env var error logs, added a 10s transient-error retry loop in `run_bot()` (exiting immediately on missing token or `InvalidToken`), and updated `README.md`.

#### 2. Bugs Found but NOT Fixed
- **Hardcoded fallback super-admin ID `7756038841` + `MAIN_ADMIN_ID` append (`telegram_bot.py:68–82`)**: When `SUPER_ADMIN_IDS` is unset, `ADMIN_IDS` defaults to `[7756038841]`; if `MAIN_ADMIN_ID` (e.g., `5991854507`) is set, it is *appended* (`[7756038841, 5991854507]`). Left unchanged so existing owner `7756038841` (present in `bot_data.db`) is not locked out. **Owner decision**: Explicitly set `SUPER_ADMIN_IDS` in Render to your exact Telegram User ID(s) only, then confirm removing the hardcoded `7756038841` fallback.
- **Live `APPROVE BOT/bot_data.db` file in workspace**: Left completely untouched (`61,440` bytes), but contains 6 registered channels with live join-request invite links and 52 user records. **Owner decision**: Move production `.db` backups outside the workspace and never force-commit `bot_data.db`.
- **Unbounded `approve_join_requests` retention**: Join request logs are kept indefinitely for 6-month unique-traffic statistics. **Owner decision**: Decide whether to keep full history or add a 185-day TTL index to save MongoDB Atlas free-tier space.

#### 3. Security Risks
- **Private channel invite links inside `APPROVE BOT/bot_data.db`**: Contains live invite links (`https://t.me/+Oxr4...ODg1`, `https://t.me/+ICQ_...Njk1`, `https://t.me/+Y_ln...Njll`, `https://t.me/+rSyR...ZWZl`, `https://t.me/+bSOl...ZDU1`). If this workspace folder or zip was shared externally, run `/relink` in Approve Bot and revoke the old links in Telegram channel settings.
- **24-Hour Auto-Backup DMs (`auto_backup_job`)**: Every ID in `ADMIN_IDS` receives the full database dump every 24 hours — set `SUPER_ADMIN_IDS` explicitly so no unintended ID receives backups.

#### 4. Update & Improvement Tips
- **Always Set `MONGO_URL` on Render**: Render's container filesystem is ephemeral — local `bot_data.db` and `backups/` are wiped on every deploy or spin-down restart. Setting `MONGO_URL` stores all Approve Bot data safely in MongoDB Atlas (`telegram_bot_db.approve_*`).
- **MongoDB Compound Index**: Add an index on `(channel_id, status, requested_at)` in `approve_join_requests` to keep `/stats` and CSV exports fast as request volume grows.

---

### 2.3 `Shortener bot/` — Premium File Share Bot & Admin Panel (`shortenerbot.py`, `admin_panel.html`, `requirements.txt`)

#### 1. Bugs Found and Fixed
1. **`Shortener bot/requirements.txt` (line 7) & `shortenerbot.py` (lines 1396–1403) — Missing `tzdata` for `Asia/Dhaka` timezone**:
   - **What was wrong**: `_tp_local_time()` called `ZoneInfo("Asia/Dhaka")`, failing on Windows and slim containers without `tzdata`.
   - **What changed**: Added `tzdata>=2024.1` to `Shortener bot/requirements.txt` plus a fixed `UTC+6` `timezone(timedelta(hours=6))` fallback in `_tp_local_time()`.
2. **`shortenerbot.py` (lines 9–40) — Missing `load_dotenv()`, Windows `cp1252` log crash, and leaked `bot.log` descriptor**:
   - **What was wrong**: `python-dotenv` was listed in `requirements.txt` but never called; `FileHandler("bot.log")` lacked `encoding="utf-8"` and leaked an open 0-byte file handle in CWD when imported by `main.py`.
   - **What changed**: Added `load_dotenv()`, anchored `_BASE_DIR`, guarded `logging.basicConfig(...)` behind `if not logging.getLogger().handlers:`, and attached UTF-8 `bot.log` (`delay=True`) only when run standalone (`__name__ == "__main__"`).
3. **`shortenerbot.py` (lines 48–61, 676–696, 751, 776) — Hardcoded `TERABOX_TOKEN` secret, unredacted API keys in logs, and `UNLOCK_MIN_AD_SECONDS=""` crash**:
   - **What was wrong**: Line 35 hardcoded live API key `71b1...63c82`; `get_short_link()` interpolated the key into the URL string (leaking it in `requests` exception logs) and didn't guard non-dict JSON; empty `UNLOCK_MIN_AD_SECONDS=""` raised `ValueError`.
   - **What changed**: Removed the hardcoded `TERABOX_TOKEN` fallback (`""`), passed `params={"api": token, "url": url}` with an early return when unset, scrubbed raw and URL-encoded (`quote` / `quote_plus`) `TERABOX_TOKEN` and `IMGBB_API_KEY` from logs via `_redact_secret()`, and guarded integer env parsing.
4. **`shortenerbot.py` (lines 74–134, 294, 570, 1720, 2257) — Import-time `MongoClient` hang/crash, infinite localhost worker spam, & URI credential log leak**:
   - **What was wrong**: Unconditional `MongoClient(MONGO_URL)` + 7 top-level `create_index()` calls crashed at import time on placeholder URIs (killing `main.py`), hung 30s on unreachable hosts, spammed `localhost:27017` every 10–30s from 4 daemon workers when `MONGO_URL` was unset, and could log raw `mongodb+srv://user:pass@...` credentials on URI errors.
   - **What changed**: Validated `MONGO_URL` (`_MONGO_VALID`), initialized `MongoClient(..., serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, connect=False)` inside `try/except`, moved index creation + `MAIN_ADMIN_ID` seeding to a background `_init_db_indexes()` thread, paused all 4 worker loops when `not _MONGO_VALID`, and scrubbed MongoDB credentials from startup/index error logs via `_scrub_mongo_err()` (including `@`-containing passwords).
5. **`shortenerbot.py` (lines 139–141, 154–169, 216–234, 283, 304, 875–929, 2116, 2229) — Shared mutable `_DEFAULTS["custom_buttons"]` corruption, `DuplicateKeyError` race, & invalid button URL crashes**:
   - **What was wrong**: `{**_DEFAULTS}` shallow-copied `"custom_buttons": []` across users; concurrent first-time messages under `num_threads=8` raced on `users_col.insert_one`; `get_setting()` risked `KeyError`; and empty or `@handle` / `t.me/...` button URLs triggered `400 BUTTON_URL_INVALID`.
   - **What changed**: Copied list fields in `get_user()`, handled `DuplicateKeyError`, used `doc.get("value", default)`, guarded blank `share_text`, and normalized/validated all inline button URLs via `_valid_btn_url()`.
6. **`shortenerbot.py` (lines 568–668, 822–865, 1091–1168, 2820–2866, 4615–4667) — Scheduled post 6-hour timezone bug, double-post race, live upload state corruption, `"203"` draft bug, & expired callback `status="error"` overwrite**:
   - **What was wrong**: Schedule writers store naive UTC (`dt - 6h`), but `_scheduled_post_worker` compared against local `datetime.now()` (firing 6 hours early on `UTC+6` hosts); worker + `sched_postnow_` + `/api/scheduled/post_now` could double-post the same item; firing a scheduled post overwrote the admin's live `users_col` upload state; `"203" in str(scheduled_at)` misclassified real timestamps containing `"203"` in microseconds as unscheduled drafts; and in `sched_postnow_`, a slow multi-channel post (>10s) caused `bot.answer_callback_query()` to raise `query is too old` inside `try:` and overwrite `status="done"` with `status="error"`.
   - **What changed**: Switched `_scheduled_post_worker` to `datetime.utcnow()`, added atomic `status: "pending" -> "posting"` claiming (with 10-minute stuck-claim recovery), added `persist_to_user=False` and `reset_state=False` + real `post_count` return when running scheduled posts, fixed draft detection to `str(scheduled_at).startswith("203")`, and moved `answer_callback_query()` (in its own `try/except`) and schedule-menu refresh outside the `status="error"` `try/except` block.
7. **`shortenerbot.py` (lines 952, 2282–3715, 3613–3631, 3826–4372) — Callback actor check, negative index & HTML escaping bugs, and CWD `backup.json` race**:
   - **What was wrong**: `cb()` checked `call.message.chat.id` instead of `call.from_user.id` for admin/ban auth, lacked negative-index/non-int guards on callback indices, interpolated unescaped user/channel/category strings into `parse_mode="HTML"`, wrote temporary `"backup.json"` to CWD on disk, and failed on `_id` collisions during `wait_restore`.
   - **What changed**: Verified `call.from_user.id`, guarded integer parsing and `idx < 0`, HTML-escaped dynamic strings in bot UI messages (preserving intentional HTML in channel/file captions), switched `cmd_backup` to race-free in-memory `io.BytesIO`, and stripped `_id` + deduplicated channels/force-sub entries on restore.
8. **`shortenerbot.py` (lines 4376–5050) — Critical `/panel` authentication bypass (`PANEL_SECRET` HTML leak) & Flask API hardening**:
   - **What was wrong**: `PANEL_SECRET` defaulted to `"my-s...this"`, and unauthenticated `GET /panel` (`:4372`) injected the live `PANEL_SECRET` directly into the HTML response served with `Access-Control-Allow-Origin: *` — handing full admin API access to anyone visiting `/panel`! In addition, `/api/users` and `/api/files` passed raw `q` into `$regex` (NoSQL regex injection / `500` crash on `[`) and allowed `limit=0` (unlimited dump).
   - **What changed**: Removed the hardcoded `PANEL_SECRET` default, made `require_auth` fail closed (`503`) when `PANEL_SECRET` is unset using constant-time `hmac.compare_digest`, **removed** `PANEL_SECRET` injection from `GET /panel` (so admins authenticate via `admin_panel.html`'s built-in setup screen), escaped `$regex` queries with `re.escape()`, clamped `limit` to `1..500`, validated JSON bodies via `_json_dict()`, hardened `verify_webapp_init_data` against clock skew, validated `interval_minutes >= 1`, and synced channel deletions into `categories_col`.
9. **`Shortener bot/admin_panel.html` (lines 16, 1051–2008) — Stored XSS, 6-hour timezone edit drift, Safari `Invalid Date`, undefined CSS vars, & category-channel data loss**:
   - **What was wrong**: Missing `--warn` / `--success` CSS variables; raw `innerHTML` interpolation of `c.name`, `ch.name`, `s.web_title`, `f.file_key`, `f.url`, `u.chat_id` (Stored XSS); naive UTC `scheduled_at` parsed as browser local time (shifting scheduled times by 6 hours on every edit, and failing with `Invalid Date` on Safari/iOS when space-separated); and `saveCatChannels()` wiping per-category channel `tutorial_url_1/2`, `type`, and `status`.
   - **What changed**: Defined `--warn` and `--success`, added `esc()`, `escJs()`, `safeUrl()`, and `encodeURIComponent()` across all dynamic DOM/URL sites, added `_toUtcDate()` normalizing `' '` -> `'T'` + `'Z'` (fixing both `UTC+6` edit drift and Safari/iOS WebView parsing), preserved existing channel metadata in `saveCatChannels()`, and auto-loaded categories on the Scheduled page.

#### 2. Bugs Found but NOT Fixed
- **`_send_media()` hardcodes `"protect_content": False` on channel posts (`shortenerbot.py:990`)**: While `_deliver_files()` enforces `protect_content` on DM file deliveries, channel teaser posts always pass `False`. Left unchanged in case channel post forwarding is intentionally allowed for organic reach. **Owner decision**: Confirm whether `protect_content` should also lock channel posts or only DM file deliveries.
- **Admin Panel `/api/settings` toggles vs per-uploader `users_col` settings (`shortenerbot.py:4863–4878`)**: Panel toggles `short_link_on` and `force_sub_on` are not checked in `shortenerbot.py` (and default to `0` in `settings_col`, so wiring them without migrating DB values would unexpectedly disable link shortening and Force Subscribe), while button toggles are read per-uploader from `users_col`. **Owner decision**: Confirm whether panel toggles should act as global overrides (defaulting `short_link_on=1` and `force_sub_on=1`).
- **Destructive Firebase `/categories.json` `PUT` overwrite (`shortenerbot.py:331`)**: `sync_categories_to_firebase()` overwrites `/categories` in Firebase with a flat array, wiping categories created inside `Web bot/video_admin.html`. **Owner decision**: Pick one source of truth for categories (see §3.3).
- **`WEBBOT_TOKEN` required in `_unlock_auth()` (`shortenerbot.py:56, 4450`)**: Returns `503` if `WEBBOT_TOKEN` is unset even when running a single shared bot via `BOT_TOKEN`. **Owner decision**: Confirm if `WEBBOT_TOKEN` should fall back to `BOT_TOKEN` in single-bot mode.

#### 3. Security Risks
- **ROTATE `TERABOX_TOKEN` (`71b1...63c82`) IMMEDIATELY**: Was hardcoded in baseline `shortenerbot.py:35` (now removed from code). Regenerate your API token at `teraboxlinks.com` and set `TERABOX_TOKEN` in Render Environment Variables.
- **SET / ROTATE `PANEL_SECRET`**: Baseline defaulted to `my-s...this` and leaked the live `PANEL_SECRET` publicly on `GET /panel` with `CORS: *`. Generate a strong 32+ character random secret, set `PANEL_SECRET` in Render Environment Variables, and sign in once on `/panel`.
- **Tighten CORS & Firebase Auth**: Once frontend domain(s) are finalized, restrict `Access-Control-Allow-Origin` from `*` to your Mini App / Admin origins and authenticate Firebase RTDB REST writes.

#### 4. Update & Improvement Tips
- **Split the 5,077-Line Monolith**: Incrementally extract `shortenerbot.py` into `config.py`, `db.py`, `workers.py`, `handlers.py`, and `panel_api.py` (do not swap in the outdated `shortener_bot/` folder as-is).
- **Compound MongoDB Indexes**: Add compound indexes on `scheduled_posts (status, scheduled_at)` and `files (batch_id)` to reduce Atlas CPU/IO during 10–30s background worker ticks.

---

### 2.4 `shortener_bot/` — Modular Package Partial Refactor (`config/`, `models/`, `utils/`)

#### 1. Bugs Found and Fixed
1. **`shortener_bot/config/settings.py` (lines 33–39, 53, 55, 65) — Import-time `ValueError` crash & ignored `SHORTENER_BOT_TOKEN`**:
   - **What was wrong**: `Settings.from_env()` ran at import time and called raw `int(...)` on `MAIN_ADMIN_ID` and `PORT` (crashing on empty `""` env vars) and ignored `SHORTENER_BOT_TOKEN`.
   - **What changed**: Added `_parse_int(value, default)` and checked `SHORTENER_BOT_TOKEN` before `BOT_TOKEN`.
2. **`shortener_bot/models/database.py` (lines 14–61, 65–119) — Eager import-time MongoDB crash & double-checked locking race**:
   - **What was wrong**: `db = DatabaseManager()` connected to MongoDB and created indexes at module import time (crashing when `MONGO_URL` was unset or unreachable) without thread synchronization.
   - **What changed**: Switched to thread-safe lazy connection (`threading.Lock`) on first `.db` / collection access, ran `_create_indexes(db_obj)` on a local `db_obj` *before* publishing `self._client` and `self._db` (so concurrent threads never see an unindexed or closed client), and used PyMongo 4-compliant `is None` checks.
3. **`shortener_bot/models/category.py` (line 56) — `NoneType` crash in `CategoryModel.get_channels()`**:
   - **What was wrong**: `cat.get("channels", [])` returned `None` when `"channels": null` existed in MongoDB, crashing list comprehensions.
   - **What changed**: Guarded with `[c for c in (cat.get("channels") or []) if isinstance(c, dict)]`.
4. **`shortener_bot/models/file.py` (lines 32–69) — Empty `batch_id` full-collection leak, `$regex` injection, & `limit <= 0` dump**:
   - **What was wrong**: Single uploads store `"batch_id": ""`, so passing `""` to `get_by_key` / `get_by_batch` / `count_by_*` matched every non-batch file in the database; `FileModel.search()` passed unescaped input to `$regex`; and `limit=0` in PyMongo means unlimited results.
   - **What changed**: Added early returns on empty keys/batch IDs, escaped `query` with `re.escape()`, and guarded `if limit <= 0: return []`.
5. **`shortener_bot/models/scheduled.py` (lines 7–27, 35–53) — Space/timezone string comparison bugs & `datetime` input handling**:
   - **What was wrong**: Space-separated `"YYYY-MM-DD HH:MM"` strings sorted lexicographically before `'T'` (`' ' < 'T'`), firing future same-day posts immediately; `limit <= 0` was unguarded.
   - **What changed**: Added `_normalize_scheduled_at()` (safely normalizing `None`, `datetime` objects, `' '` strings, and `'Z'`/offset ISO strings without crashing on unexpected formats) and guarded `limit <= 0`.
6. **`shortener_bot/models/user.py` (lines 50–65, 81–93, 144) — Shared mutable `DEFAULTS`, `DuplicateKeyError` race, & owner admin lockout**:
   - **What was wrong**: Shallow-copied `DEFAULTS["custom_buttons"]` leaked across users; concurrent inserts raised `DuplicateKeyError`; `UserModel.is_admin()` ignored `settings.bot.main_admin_id` (locking out the owner on a fresh DB); and `SettingsModel.get()` risked `KeyError`.
   - **What changed**: Used `copy.deepcopy` on `DEFAULTS`, caught `DuplicateKeyError` by re-fetching, checked `settings.bot.main_admin_id` in `is_admin()`, and used `doc.get("value", default)`.
7. **`shortener_bot/utils/helpers.py` (lines 35–54, 63, 85, 101–110, 124–150) — UTC `TypeError`, group callback auth bug, URL-encoded token log leak, & share URL bug**:
   - **What was wrong**: `format_time_ago()` subtracted an offset-aware `"Z"` datetime from naive `datetime.now()` (always raising `TypeError`); `admin_required` checked `call.message.chat.id` instead of `call.from_user.id` (crashing when `call.message` is `None`); `get_short_link()` stalled 8s when `terabox_token` was blank and leaked URL-encoded tokens in logs; and `build_post_markup()` put `share_text` into `?url=` instead of `&text=` and emitted empty share buttons when `share_text` was blank.
   - **What changed**: Matched timezone awareness in `format_time_ago()`, checked `call.from_user.id` first in `admin_required`, short-circuited blank `terabox_token` + scrubbed both raw and `quote()`-encoded tokens, allowed `_`/`-` in `start=` keys, and fixed `build_post_markup()` button/share URL guards.

#### 2. Bugs Found but NOT Fixed
- **Orphan / Incomplete Package**: Nothing imports `shortener_bot/`, and it lacks `__init__.py` files, bot handlers, background workers, Flask routes, and 8+ features present in `Shortener bot/shortenerbot.py`. **Owner decision**: Archive/delete `shortener_bot/` to eliminate confusion, or complete the modular refactor from `Shortener bot/shortenerbot.py`.
- **Database Name & Port Mismatch (`settings.py:17, 29`)**: Defaults to `db_name="shortener_bot_db"` (instead of live `"telegram_bot_db"`) and `port=10000` (instead of `8080`). Left unchanged to preserve dataclass signatures, **but must be changed to `"telegram_bot_db"` before ever connecting `shortener_bot/` to production**.

#### 3. Security Risks
- No hardcoded secrets exist in `shortener_bot/`. Previously vulnerable `$regex` injection, empty-key file enumeration, group callback auth bypass, and `terabox_token` log leaks are now fixed. If Flask endpoints are ever added to this package, enforce non-empty `PANEL_SECRET` with `hmac.compare_digest`.

#### 4. Update & Improvement Tips
- If retaining `shortener_bot/` as the target architecture, add `__init__.py` files, store BSON UTC `datetime` objects instead of ISO strings for `scheduled_at`, and add indexes on `admins.chat_id`, `banned_users.chat_id`, and `bot_settings.key` (`unique=True`).

---

### 2.5 `Web bot/` — StreamX Telegram Mini App Video Portal & Admin Console (`webbot.py`, `video.html`, `video_admin.html`)

#### 1. Bugs Found and Fixed
1. **`Web bot/webbot.py` (lines 11–40, 47–92, 303–305) — Missing `load_dotenv()`, UTF-8/0-byte `webbot.log` bugs, `@` username bug, & CWD `404` HTML lookup**:
   - **What was wrong**: `FileHandler("webbot.log")` lacked `encoding="utf-8"` and leaked a 0-byte file under `main.py`; `WEBBOT_USERNAME` with a leading `@` produced broken `https://t.me/@.../app` links; `"DUMMY_TOKEN"` lacked `<digits>:` token format; `run_bot()` misleadingly mentioned `BOT_TOKEN`; and `/` & `/admin` returned `404` whenever CWD was not the repo root.
   - **What changed**: Added optional `load_dotenv()`, guarded UTF-8 `logging.basicConfig(...)` behind `if not logging.getLogger().handlers:`, stripped `@`/whitespace, used `"0:DUMMY_TOKEN"`, fixed the error message, and resolved `video.html` / `video_admin.html` via `__file__` (`_BASE_DIR`) first.
2. **`Web bot/webbot.py` (lines 98–297) — `/start` validation, `/stats` non-200/list/HTML crashes, & `auto_post_worker` HTML injection + duplicate channel spam**:
   - **What was wrong**: `/start ` with a trailing space produced empty `?startapp=`; `/stats` called `.json()` without checking HTTP status (crashing with `AttributeError` on `401 {"error": ...}`, sparse Firebase `list` responses, or `<urllib3...>` angle brackets in `parse_mode="HTML"` error replies); and `auto_post_worker` injected unescaped `title`/`category` into HTML captions and re-posted the same video every 15s forever if Firebase `PATCH` returned `401/403`.
   - **What changed**: Validated `startapp` IDs (`^[A-Za-z0-9_-]{1,256}$`), added `raise_for_status()` + `dict`/`list` handling + `html.escape()` in `/stats`, and escaped captions + URL-encoded `vid_key` + tracked `posted_in_session` in `auto_post_worker`.
3. **`Web bot/video.html` (lines 1499–1649, 1885–1921, 2127–2162) — Critical Stored XSS in comments, video cards, & profile modal + 1-ad unlock bug**:
   - **What was wrong**: Anyone could post `<img src=x onerror=...>` to `videos/{id}/comments`, and `renderComments()`, `videos` `child_added`, and `openProfileModal()` injected `userName`, `text`, `adminReply`, `v.title`, `v.category`, `v.url`, `v.thumb`, and `tgUserName` raw into `innerHTML` / `insertAdjacentHTML` — enabling Stored XSS inside every user's Telegram Mini App WebView (exposing signed `Telegram.WebApp.initData`). In addition, `isUnlocked(id)` ran before `card-${id}` was inserted into the DOM, defaulting to `3` ads even on 1-ad videos!
   - **What changed**: Escaped all dynamic HTML/attributes with `esc()`, inline `onclick` args with `escJsAttr()`, and URLs with `safeUrl()`, rebuilt `openProfileModal()` with safe DOM APIs (`createElement` / `textContent`), and passed `isUnlocked(id, unlockAds)` explicitly.
4. **`Web bot/video.html` (lines 1152–1176, 1317–1379, 1618–1781, 1846–2006) — Ignored `repeatAdsgramId`, popup-blocker bug outside Telegram, permanently `0` Profile views, & cooldown bypass**:
   - **What was wrong**: `video_admin.html` saved `repeatAdsgramId` in Firebase, but `video.html` never read or used it for Repeat Ads; `window.Telegram.WebApp.openLink` existed even in regular browsers (where `platform === "unknown"`), breaking popup-blocker fallbacks; `watchVideo` never updated `userViewedCache` or `users/{id}/viewed` (leaving Profile "মোট ভিউস" permanently `0`) and crashed if `localStorage` threw; clicking the thumbnail bypassed button cooldowns; double-taps launched overlapping ads; and Monetag used protocol-relative `//libtl.com/sdk.js`.
   - **What changed**: Wired `repeatAdsgramController` into Repeat Ad unlocks, added `isTgMiniApp()` + `http(s)://`/`tg://` URL validation, synced `hasViewed`/`markViewed` with safe `localStorage` wrappers, enforced `adCooldowns[id]` and `adInProgress` on both button and thumbnail clicks, cleaned up timers on `child_removed`, guarded Firebase CDN load failure, and loaded Monetag over `https://` with validated zone IDs.
5. **`Web bot/video_admin.html` (lines 545–557, 718, 739–746, 873, 891–975, 1046–1140) — Unclosed `<div class="grid-2">`, inline `onclick` breakout, listener leak, & edit-modal category overwrite**:
   - **What was wrong**: An unclosed `<div class="grid-2">` broke the Settings layout; inline `onclick` handlers used HTML `esc()` instead of JS-string escaping; `manageComments()` leaked a new Firebase `.on('value')` listener on every click; editing a video whose category came from `Shortener bot` silently reset its category to `"Others"`; empty `#edit-id` risked updating root `/videos`; and Firebase writes lacked `.catch()` error toasts.
   - **What changed**: Balanced `<div class="grid-2">`, added `escJsAttr()` across all `onclick` sites, detached `activeCommentRef.off()` on re-open/close, preserved custom categories in `openEditModal`, guarded non-empty `id` + URL schemes + ad counts, and added `.catch()` error feedback on all Firebase writes.

#### 2. Bugs Found but NOT Fixed
- **Unauthenticated `/admin` (`video_admin.html`) & public client-side Firebase RTDB writes**: `/admin` has no login screen, and `video.html` / `video_admin.html` read and write directly to `https://telegram-bot-ca2a6-default-rtdb.firebaseio.com` using the client SDK without Firebase Auth (`firebaseConfig` was intentionally kept intact so live video loading and admin tools do not break). **Owner decision**: Enable Firebase Authentication + strict Firebase Security Rules (or proxy admin writes through authenticated Flask endpoints using a Firebase Service Account) and gate `/admin` behind authentication.
- **Client-readable target URLs on standard video cards**: Unlike protected file downloads (`playDlUnlockAd`, which verifies ad sessions server-side via HMAC `initData`), standard video card `url` / `fullCollectionUrl` values live in Firebase `/videos` readable by client DevTools. **Owner decision**: Move secret target URLs behind a server-verified `/api/unlock_video` endpoint if link scraping becomes a concern.
- **Unpaginated `db.ref('videos')` in `video.html` & missing `Web bot/requirements.txt`**: `video.html` loads all videos so instant client-side search/category filtering works across the full catalog (no new files were created per scope rules).

#### 3. Security Risks
- **CRITICAL — Lock Down Firebase Realtime Database Rules (`telegram-bot-ca2a6`)**: Because the public `databaseURL` and `apiKey` (`AIza...EZBE`) are visible in page source, open `.write: true` rules let anyone on the internet overwrite `/settings` (`directAdUrl`, `adsgramId`, `monetagZone`) to hijack ad revenue or `DELETE /videos.json` to wipe all videos! Restrict `.write` on `/settings`, `/categories`, and `/videos` immediately in Firebase Console.
- **Protect `/admin` (`video_admin.html`)**: Require `PANEL_SECRET` or Firebase Auth sign-in before serving or allowing edits in `/admin`.

#### 4. Update & Improvement Tips
- **Host `video.html` on Cloudflare Pages / Vercel (Free Edge CDN)**: Offload the ~90 KB Mini App HTML to Cloudflare Pages (unlimited free bandwidth, zero cold-start delay) and set `const UNLOCK_API_BASE = "https://<your-render-app>.onrender.com";` in `video.html`.
- **Enable `ETag` / 60s Caching & `.limitToLast(50)` Pagination**: Replace `Cache-Control: no-store` on `/` with `Cache-Control: public, max-age=60, must-revalidate` + `ETag`, and paginate `db.ref('videos').limitToLast(50)` to stay well inside Firebase Spark's **10 GB/month** free download limit.

---

## 3. Cross-Project Check Summary

### 3.1 Dependency Matrix (After Fixes vs Remaining Advisories)

| Package | Root `requirements.txt` | `Shortener bot/requirements.txt` | `APPROVE BOT/requirements.txt` | `Web bot/` & `shortener_bot/` | Status / Action |
|---|---|---|---|---|---|
| `pyTelegramBotAPI` | `==4.15.4` | `==4.15.4` | — | Used in code *(no reqs file)* | Coexists cleanly (`telebot`) with `python-telegram-bot` (`telegram`). |
| `python-telegram-bot` | `==21.6` | — | `==21.6` | — | Compatible with `button_colors.py` frozen-`__slots__` patch. |
| `APScheduler` | `==3.10.4` | — | `==3.10.4` | — | Lifecycle now bound cleanly to PTB `post_init` / `post_stop`. |
| `pymongo` | `==4.6.1` | `==4.6.1` | `==4.6.1` | Used in `shortener_bot/` | **Tip**: Bump all 3 files to `>=4.6.3,<5` (fixes CVE-2024-5629). Never install standalone `bson` from PyPI. |
| `dnspython` | `==2.5.0` | `==2.5.0` | **`==2.5.0` (Added!)** | — | **Fixed** standalone `APPROVE BOT` MongoDB Atlas `mongodb+srv://` crash. |
| `Flask` | `==3.0.2` | `==3.0.2` | — | Used in `Web bot/` | Shared cleanly across `main.py`, `shortener_bp`, and `webbot_bp`. |
| `requests` | `==2.31.0` | `==2.31.0` | — | Used in `Web bot/` & `shortener_bot/` | **Tip**: Bump to `>=2.32.3` (fixes CVE-2024-35195). |
| `python-dotenv` | `==1.0.1` | `==1.0.1` | — | Optional in `Web bot/` | Now actively called in `main.py`, `shortenerbot.py`, and `webbot.py`. |
| `tzdata` | **`>=2024.1` (Added!)** | **`>=2024.1` (Added!)** | *(via `tzlocal`)* | — | **Fixed** `ZoneInfo("Asia/Dhaka")` crash on Windows & slim containers. |
| `gunicorn` | Not added *(see §2.1)* | — | — | — | Add only if migrating bot threads out of `__main__` (`--workers 1 --threads 8`). |

### 3.2 Environment Variable (`.env`) Matrix Across All 5 Sub-Projects

| Variable | Read By | Current Default / Behavior | Cross-Project Trap / Owner Note |
|---|---|---|---|
| `SHORTENER_BOT_TOKEN` | `main.py`, `Shortener bot/`, `shortener_bot/` *(fixed)* | Primary token for Shortener Bot (falls back to `BOT_TOKEN`) | Recommended primary variable name so `BOT_TOKEN` is never ambiguous. |
| `BOT_TOKEN` | `main.py`, `Shortener bot/`, `shortener_bot/` | Fallback for `SHORTENER_BOT_TOKEN` | No longer falsely mentioned in `webbot.py` or `telegram_bot.py` error logs. |
| `WEBBOT_TOKEN` | `main.py`, `Web bot/`, `Shortener bot/` | Polling token for `Web bot` **AND** HMAC verifier for Mini App `initData` in `Shortener bot` | **Trap**: Even if Web Bot & Shortener Bot share 1 bot, you **must** set `WEBBOT_TOKEN` or `/api/ad_session` returns `503`! |
| `APPROVE_BOT_TOKEN` | `main.py`, `APPROVE BOT/` | Polling token for Approve Bot | Isolated cleanly from `BOT_TOKEN`. |
| `BOT_USERNAME` | `Shortener bot/`, `shortener_bot/` | `"YourBotUsername"` / `""` | **Must be set** in `.env` — otherwise direct file links break and Mini App unlock API returns `503`. |
| `WEBBOT_USERNAME` | `Shortener bot/`, `Web bot/` | `"StreamXVideoBot"` | Keep in sync with `settings/tgAppUrl` inside Firebase (`video_admin.html`). |
| `MAIN_ADMIN_ID` | `Shortener bot/`, `shortener_bot/`, `Web bot/`, `APPROVE BOT/` | `"5991854507"` (`0` in `shortener_bot/`) | In `APPROVE BOT/`, `MAIN_ADMIN_ID` is *appended* to `ADMIN_IDS`! |
| `SUPER_ADMIN_IDS` | `APPROVE BOT/` | Hardcoded `[7756038841]` when unset! | **Must set `SUPER_ADMIN_IDS` explicitly** so `7756038841` does not remain a co-super-admin receiving 24h DB backups! |
| `MONGO_URL` | `Shortener bot/`, `shortener_bot/`, `APPROVE BOT/` | `None` / `""` | **Must set on Render** — keeps `Shortener bot` active and prevents `APPROVE BOT` from losing data on ephemeral SQLite disk wipes. |
| `FIREBASE_DB_URL` | `Shortener bot/`, `Web bot/` | `https://telegram-bot-ca2a6-default-rtdb.firebaseio.com/` | **Trap**: Changing `FIREBASE_DB_URL` in `.env` does **not** update hardcoded `firebaseConfig` in `video.html` & `video_admin.html`! |
| `TERABOX_TOKEN` | `Shortener bot/`, `shortener_bot/` | `""` *(hardcoded `71b1...63c82` removed!)* | **Rotate key** at `teraboxlinks.com` and set in Render Environment Variables! |
| `PANEL_SECRET` | `Shortener bot/`, `shortener_bot/` | `""` *(hardcoded `my-s...this` & `/panel` leak removed!)* | **Must set** a strong 32+ char secret in Render Environment Variables (`/api/*` now fails closed with `503` if unset). |
| `IMGBB_API_KEY` *(+ `IMGBB_KEY`, `IMG_BB_API_KEY`)* | `Shortener bot/` | `""` (falls back to Catbox / Freeimage `6d20...85a5`) | Optional; set for reliable primary thumbnail hosting. |
| `PORT` | `main.py` (`8080`), `shortener_bot/` (`10000`) | Auto-set by Render (`PORT=""` crash fixed) | Default port differs in unused `shortener_bot/`. |
| `RENDER_EXTERNAL_URL` | `main.py` | Auto-set by Render | Used by `keep_alive_worker` to ping `/global_health`. |
| `BUTTON_COLORS`, `BOT_TZ`, `UNLOCK_MIN_AD_SECONDS`, `TELEGRAM_CHANNEL_ID`, `WEBHOOK_URL` | Root / `Shortener bot` / `Web bot` / `shortener_bot` | `"on"`, `"Asia/Dhaka"`, `"8"`, `"@yourchannel"`, `None` | Optional tuning flags (`BUTTON_COLORS=off` disables colored button patching globally). |

### 3.3 Unified Runtime, Database & Firebase Collisions
- **Flask Routes**: `webbot_bp` (`/`, `/index.html`, `/admin`, `/admin.html`), `shortener_bp` (`/panel`, `/admin_panel`, `/shortener_panel`, `/health`, `/shortener/status`, `/api/*`), and `main.py` (`/global_health`) register cleanly on one `Flask` app without URL or endpoint collisions. Note that `/admin` opens the **StreamX Video Portal Admin** (Firebase), whereas `/panel` / `/admin_panel` opens the **Shortener Bot Admin** (MongoDB).
- **Logging**: Leaked 0-byte log file descriptors in `shortenerbot.py`, `webbot.py`, and `telegram_bot.py` are now fixed via `if not logging.getLogger().handlers:` guards, and `main.py` writes UTF-8 `main.log` with early bot-token redaction.
- **Shared MongoDB (`telegram_bot_db`)**: Both `Shortener bot` (18 collections) and `APPROVE BOT` (5 `approve_*` collections) share `telegram_bot_db` without collection-name collisions, but they share the **512 MB MongoDB Atlas free-tier storage quota** and maintain separate admin lists. Meanwhile, orphan `shortener_bot/` points to a different database name (`shortener_bot_db`).
- **Destructive Firebase `/categories` Collision**: `Shortener bot` (`sync_categories_to_firebase()`) runs `PUT /categories.json` with a flat list of category names, wiping out any categories added via `Web bot/video_admin.html` (`db.ref('categories').push({ name })`). Manage categories from **one** place until unified.

### 3.4 Code Duplication Summary
- **`Shortener bot/` vs `shortener_bot/`**: `shortener_bot/` is an unused 685-line early refactor that duplicates only basic models/helpers while missing ~80% of `Shortener bot/shortenerbot.py`'s production features (multi-language `bn/hi/en` tutorials, Firebase sync, ImgBB/Catbox upload, Mini App HMAC unlock API, channel auto-detect/health checks, temp posts, post expiry sweep, and bulk scheduling).
- **Frontend Duplication**: `video.html` and `video_admin.html` duplicate `firebaseConfig` and category-normalization logic, while toast UI and HTML-escaping (`esc` / `escJs` / `safeUrl`) are now hardened across all 3 HTML files (`video.html`, `video_admin.html`, `admin_panel.html`).

---

## 4. Top 5 Priority Actions Overall

1. **Rotate Exposed Secrets & Configure Mandatory Env Vars Before Redeploying**:
   - Regenerate `TERABOX_TOKEN` (`71b1...63c82` was exposed in baseline code) and set the new `TERABOX_TOKEN` in Render.
   - Generate and set a strong 32+ character `PANEL_SECRET` in Render (required now that `/panel` no longer leaks or defaults `PANEL_SECRET`).
   - Explicitly set `SUPER_ADMIN_IDS` in Render to your own Telegram User ID(s) so fallback ID `7756038841` does not retain super-admin access or receive 24h DB backups, and set `BOT_USERNAME`, `WEBBOT_TOKEN`, and `MONGO_URL`.
   - If the workspace folder was ever shared externally, run `/relink` in Approve Bot to rotate the private invite links stored in `APPROVE BOT/bot_data.db`.
2. **Lock Down Firebase Realtime Database Rules & Protect `/admin` (`video_admin.html`)**:
   - In Firebase Console (`telegram-bot-ca2a6`), immediately restrict `.write` permissions on `/settings`, `/videos`, and `/categories` so anonymous internet users cannot hijack ad IDs (`directAdUrl` / `adsgramId` / `monetagZone`) or delete videos, and gate `/admin` behind authentication (`PANEL_SECRET` or Firebase Auth).
3. **Pick One Source of Truth for Video Categories**:
   - Stop adding categories simultaneously in both `video_admin.html` and `Shortener bot` (`Shortener bot`'s `PUT /categories.json` overwrites `video_admin.html` categories). Either manage categories exclusively through `Shortener bot` / `/panel` or change `sync_categories_to_firebase()` to merge non-destructively.
4. **Offload `video.html` to Cloudflare Pages (Free CDN) & Add Video Pagination**:
   - Host `Web bot/video.html` on Cloudflare Pages (free unlimited bandwidth, instant global loading) with `UNLOCK_API_BASE` pointing to your Render URL, and add `.limitToLast(50)` pagination on `db.ref('videos')` to protect Firebase Spark's 10 GB/month free bandwidth limit and Render's 512 MB RAM.
5. **Upgrade Vulnerable Patch Versions & Archive Dead `shortener_bot/`**:
   - Bump `pymongo` to `>=4.6.3,<5` (CVE-2024-5629) and `requests` to `>=2.32.3` (CVE-2024-35195) across `requirements.txt` files, commit a clean `.env.example`, and archive/remove the unused `shortener_bot/` directory so future edits never target the wrong folder or database (`shortener_bot_db`).

---

## 5. সংক্ষিপ্ত বাংলা সারসংক্ষেপ (Short Bangla Summary)

আপনার পুরো প্রজেক্টের ৫টি অংশই (`main.py` ও `button_colors.py`, `APPROVE BOT/`, `Shortener bot/`, `shortener_bot/`, এবং `Web bot/`) লাইন-বাই-লাইন অডিট, ফিক্স এবং দুই ধাপে যাচাই (adversarial verification) সম্পন্ন হয়েছে। কোনো ফাইল ডিলিট করা হয়নি এবং সব ফিক্স `audit-fixes` ব্রাঞ্চে রাখা আছে।

**প্রধান যে সমস্যাগুলো ঠিক (Fix) করা হয়েছে:**
- **সিকিউরিটি ও টোকেন সুরক্ষা:** `Shortener bot`-এর কোডে থাকা হার্ডকোডেড `TERABOX_TOKEN` (`71b1...63c82`) ও দুর্বল `PANEL_SECRET` সরানো হয়েছে। আগে `/panel` ওপেন করলেই যে কেউ HTML সোর্স থেকে আসল `PANEL_SECRET` পেয়ে যেত—সেই গুরুতর নিরাপত্তা ত্রুটি বন্ধ করা হয়েছে। পাশাপাশি সব লগে বট টোকেন ও ডাটাবেস পাসওয়ার্ড অটো-মাস্ক (redact) করা হয়েছে।
- **XSS ও ক্র্যাশ ফিক্স:** `video.html`, `video_admin.html`, এবং `admin_panel.html`—তিনটি ওয়েব ফাইলেই কমেন্ট, টাইটেল ও ক্যাটাগরির মাধ্যমে হ্যাকারদের স্ক্রিপ্ট ইনজেকশন (Stored XSS) বন্ধ করা হয়েছে। ১-অ্যাড ভিডিও আনলক বাগ, রিপিট অ্যাড (`repeatAdsgramId`), প্রোফাইল ভিউ কাউন্ট, এবং Safari/iOS-এ সিডিউল টাইমজোন (`UTC+6`) বাগ ঠিক করা হয়েছে।
- **বট ও ডাটাবেস স্ট্যাবিলিটি:** `APPROVE BOT`-এ ১৭টি বাটনের ডাবল `q.answer()` ক্র্যাশ, SQLite কানেকশন লিক, পুরনো ডাটাবেস টেবিল মাইগ্রেশন, MongoDB মোডে খালি CSV এক্সপোর্ট ও `dnspython` মিসিং সমস্যা ঠিক করা হয়েছে। `Shortener bot`-এ সিডিউল পোস্ট ৬ ঘণ্টা আগে চলে যাওয়া, ডাবল পোস্ট হওয়া এবং `MONGO_URL` না থাকলে সার্ভার ক্র্যাশ/হ্যাং হওয়া বন্ধ করা হয়েছে। `main.py`-এ একটি বট বন্ধ থাকলে পুরো সার্ভার বন্ধ হয়ে যাওয়া (`sys.exit(1)`), `/global_health`-এর ভুল `degraded` স্ট্যাটাস এবং `button_colors.py`-এ `"ব্যাকআপ"` বাটনের রঙ না আসা ঠিক করা হয়েছে।

**আপনার করণীয় (সবচেয়ে জরুরি ৫টি কাজ):**
১. **টোকেন পরিবর্তন ও `.env` সেটআপ:** `teraboxlinks.com` থেকে নতুন `TERABOX_TOKEN` তৈরি করে Render-এ বসান, একটি শক্তিশালী `PANEL_SECRET` (কমপক্ষে ৩২ অক্ষরের) দিন, এবং `SUPER_ADMIN_IDS` (যাতে ডিফল্ট `7756038841` আইডিতে অটো-ব্যাকআপ না যায়), `BOT_USERNAME`, `WEBBOT_TOKEN`, ও `MONGO_URL` সঠিকভাবে সেট করুন। ফোল্ডারটি আগে কারো সাথে শেয়ার করে থাকলে Approve Bot-এ `/relink` কমান্ড দিন।
২. **Firebase Rules ও `/admin` লক করুন:** আপনার Firebase Realtime Database (`telegram-bot-ca2a6`)-এর `.write` রুলস লক করুন এবং `/admin` (`video_admin.html`) পেজে পাসওয়ার্ড/অথেনটিকেশন যোগ করুন, নাহলে যে কেউ অ্যাড লিংক বা ভিডিও পরিবর্তন করতে পারবে।
৩. **ক্যাটাগরি এক জায়গা থেকে নিয়ন্ত্রণ করুন:** `Shortener bot` থেকে ক্যাটাগরি সেভ করলে তা Firebase-এর `/categories` ওভাররাইট করে দেয়, তাই `video_admin.html` ও বট—দুই জায়গা থেকে একসাথে ক্যাটাগরি যোগ না করে যেকোনো একটি মাধ্যম ব্যবহার করুন।
৪. **ফ্রি হোস্টিং ও খরচ বাঁচানোর টিপস:** `video.html` ফাইলটি **Cloudflare Pages**-এ (ফ্রি আনলিমিটেড ব্যান্ডউইথ) হোস্ট করুন এবং ভিডিও লিস্টে `.limitToLast(50)` পেজিনেশন যোগ করুন—এতে Render-এর 512 MB RAM ও Firebase-এর 10 GB ফ্রি লিমিট সহজে শেষ হবে না।
৫. **অব্যবহৃত কোড ও লাইব্রেরি আপডেট:** অব্যবহৃত `shortener_bot/` (আন্ডারস্কোর দেওয়া ফোল্ডারটি) মুছে ফেলুন বা আর্কাইভ করুন এবং `pymongo>=4.6.3,<5` ও `requests>=2.32.3` ভার্সনে আপডেট করে নিন।
