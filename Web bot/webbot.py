import os
import re
import gzip
import json
import html
import time
import hmac
import hashlib
import threading
import requests
import telebot
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from flask import Blueprint, Response, request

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
_VIDEO_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_USER_ID_RE   = re.compile(r"^\d{1,20}$")
_SID_RE       = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_VISITOR_RE   = re.compile(r"^(?:tg|web)_[A-Za-z0-9_-]{1,48}$")
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

webbot = telebot.TeleBot(WEBBOT_TOKEN or "0:DUMMY_TOKEN", parse_mode="HTML")
webbot_bp = Blueprint('webbot', __name__)

# ══════════════════════════════════════════════════
#  ক্যাশড Firebase REST গেটওয়ে ও আনলিমিটেড লাইভ ট্র্যাকিং
#  (Firebase Spark-এর ১০০ WebSocket লিমিট এড়াতে)
# ══════════════════════════════════════════════════
_HTTP_LOCAL = threading.local()
_BG_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="webbot_fb")

_CACHE_TTL = {
    "settings": 60.0,
    "categories": 60.0,
    "latest": 30.0,
    "all": 300.0,
}
_CACHE_STORE = {}
_CACHE_LOCKS = {k: threading.Lock() for k in _CACHE_TTL}
_CACHE_MUT_LOCK = threading.Lock()
_LAST_INVALIDATE_TS = 0.0

_LIVE_TTL_SEC = 160.0
_LIVE_LOCK = threading.Lock()
_LIVE_SESSIONS = {}          # sid -> last_seen_monotonic
_LIVE_LAST_SYNC_TS = 0.0
_LIVE_PEAK_BY_DAY = {}       # 'YYYY-MM-DD' -> int
_SEEN_VISITORS_BY_DAY = {}   # 'YYYY-MM-DD' -> set(visitor_key)

_HTML_CACHE_LOCK = threading.Lock()
_HTML_CACHE = {}             # abs_path -> {mtime_ns, size, raw, gz, etag}


def _etag_matches(etag):
    inm = (request.headers.get('If-None-Match') or '').strip()
    if not inm:
        return False
    if inm == '*':
        return True
    clean_target = etag[2:] if etag.startswith('W/') else etag
    for part in inm.split(','):
        tok = part.strip()
        if tok.startswith('W/'):
            tok = tok[2:]
        if tok == clean_target:
            return True
    return False


def _serve_html_candidates(candidates, not_found_msg, max_age=300, cache_scope='public'):
    target_path = None
    for p in candidates:
        if os.path.exists(p):
            target_path = os.path.abspath(p)
            break
    if not target_path:
        return not_found_msg, 404

    st = os.stat(target_path)
    with _HTML_CACHE_LOCK:
        entry = _HTML_CACHE.get(target_path)
        if not entry or entry['mtime_ns'] != st.st_mtime_ns or entry['size'] != st.st_size:
            with open(target_path, 'rb') as f:
                raw = f.read()
            etag = '"' + hashlib.sha256(raw).hexdigest()[:16] + '"'
            gz = gzip.compress(raw, compresslevel=9)
            entry = {
                'mtime_ns': st.st_mtime_ns,
                'size': st.st_size,
                'raw': raw,
                'gz': gz,
                'etag': etag,
            }
            _HTML_CACHE[target_path] = entry

    cache_ctrl = f'{cache_scope}, max-age={max_age}, must-revalidate' if max_age > 0 else f'{cache_scope}, no-cache'
    vary_hdr = 'Accept-Encoding, Authorization' if cache_scope == 'private' else 'Accept-Encoding'
    if _etag_matches(entry['etag']):
        return Response(b'', status=304, headers={
            'ETag': entry['etag'],
            'Cache-Control': cache_ctrl,
            'Vary': vary_hdr,
        })

    ae = request.headers.get('Accept-Encoding', '')
    headers = {
        'Content-Type': 'text/html; charset=utf-8',
        'Cache-Control': cache_ctrl,
        'ETag': entry['etag'],
        'Vary': vary_hdr,
    }
    if 'gzip' in ae.lower():
        headers['Content-Encoding'] = 'gzip'
        return Response(entry['gz'], status=200, headers=headers)
    return Response(entry['raw'], status=200, headers=headers)


def _http_session():
    sess = getattr(_HTTP_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        _HTTP_LOCAL.session = sess
    return sess


def _fb_base():
    return (FIREBASE_DB_URL or "").strip().rstrip("/")


def _bd_parts():
    bd_now = datetime.now(timezone(timedelta(hours=6)))
    return bd_now.strftime("%Y-%m-%d"), bd_now.strftime("%H")


def _send_compressed(body_bytes, content_type, status=200, cache_control='no-store', use_etag=False):
    headers = {
        'Content-Type': content_type,
        'Cache-Control': cache_control,
    }
    if cache_control.startswith('no-store'):
        headers['Pragma'] = 'no-cache'
        headers['Expires'] = '0'
    if use_etag and status == 200:
        etag = '"' + hashlib.sha1(body_bytes).hexdigest()[:16] + '"'
        headers['ETag'] = etag
        headers['Vary'] = 'Accept-Encoding'
        if _etag_matches(etag):
            return Response(b'', status=304, headers={
                'ETag': etag,
                'Cache-Control': cache_control,
                'Vary': 'Accept-Encoding',
            })
    ae = request.headers.get('Accept-Encoding', '')
    if 'gzip' in ae.lower() and len(body_bytes) > 512:
        body_bytes = gzip.compress(body_bytes, compresslevel=6)
        headers['Content-Encoding'] = 'gzip'
        headers['Vary'] = 'Accept-Encoding'
    return Response(body_bytes, status=status, headers=headers)


def _json_response(payload, status=200, cache_control='no-store', use_etag=False):
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _send_compressed(raw, 'application/json; charset=utf-8', status=status, cache_control=cache_control, use_etag=use_etag)


def _wire_video(v):
    """ক্লায়েন্টে পাঠানোর জন্য স্লিম ভিডিও অবজেক্ট (অপ্রয়োজনীয় ও শূন্য ফিল্ড বাদ দিয়ে ব্যান্ডউইথ বাঁচায়)"""
    if not isinstance(v, dict):
        return {}
    out = {
        "title": v.get("title") or "Untitled",
        "category": v.get("category") or "Others",
        "thumb": v.get("thumb") or "",
        "url": v.get("url") or "",
    }
    views = _safe_int(v.get("views", 0))
    likes = _safe_int(v.get("likes", 0))
    c_count = _safe_int(v.get("commentCount", 0))
    if views > 0:
        out["views"] = views
    if likes > 0:
        out["likes"] = likes
    if c_count > 0:
        out["commentCount"] = c_count
    fc_url = str(v.get("fullCollectionUrl") or "").strip()
    watch_ads = v.get("watchAds")
    if watch_ads not in (None, ""):
        out["watchAds"] = watch_ads
    if fc_url:
        out["fullCollectionUrl"] = fc_url
        fc_ads = v.get("fullCollectionAds")
        if fc_ads not in (None, ""):
            out["fullCollectionAds"] = fc_ads
    elif watch_ads in (None, "") and v.get("fullCollectionAds") not in (None, ""):
        out["fullCollectionAds"] = v.get("fullCollectionAds")
    for opt in ("thumb2", "thumb3", "uploaderName"):
        val = v.get(opt)
        if val not in (None, ""):
            out[opt] = val
    return out


def _top_sort_key(pair):
    v = pair[1] if isinstance(pair[1], dict) else {}
    views = max(0, _safe_int(v.get("views", 0)))
    likes = max(0, _safe_int(v.get("likes", 0)))
    score = views + (likes * 3)
    ts = _safe_int(v.get("timestamp", 0))
    return (-score, -views, -likes, -ts)


def _compact_video(v):
    if not isinstance(v, dict):
        return {}
    comments = v.get("comments")
    if isinstance(comments, dict):
        c_count = sum(1 for item in comments.values() if isinstance(item, dict))
    elif isinstance(comments, list):
        c_count = sum(1 for item in comments if isinstance(item, dict))
    else:
        c_count = _safe_int(v.get("commentCount", 0))

    out = {
        "title": v.get("title") or "Untitled",
        "category": v.get("category") or "Others",
        "thumb": v.get("thumb") or "",
        "url": v.get("url") or "",
        "views": _safe_int(v.get("views", 0)),
        "likes": _safe_int(v.get("likes", 0)),
        "dislikes": _safe_int(v.get("dislikes", 0)),
        "commentCount": c_count,
    }
    for opt in ("thumb2", "thumb3", "watchAds", "fullCollectionUrl", "fullCollectionAds", "uploaderName", "timestamp"):
        val = v.get(opt)
        if val not in (None, ""):
            out[opt] = val
    return out


def _normalize_video_pairs(raw):
    pairs = []
    if isinstance(raw, dict):
        for k in sorted(raw.keys()):
            v = raw[k]
            if k and isinstance(v, dict):
                pairs.append((str(k), _compact_video(v)))
    elif isinstance(raw, list):
        for idx, v in enumerate(raw):
            if isinstance(v, dict):
                pairs.append((str(idx), _compact_video(v)))
    pairs.reverse()  # newest first
    return pairs


def _fb_get_json(path, params=None, timeout=12):
    base = _fb_base()
    if not base:
        raise RuntimeError("FIREBASE_DB_URL not configured")
    resp = _http_session().get(f"{base}/{path.lstrip('/')}", params=params, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _fb_patch_json(path, payload, timeout=8):
    base = _fb_base()
    if not base:
        return None
    resp = _http_session().patch(f"{base}/{path.lstrip('/')}", json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _fb_put_json(path, payload, timeout=8):
    base = _fb_base()
    if not base:
        return None
    resp = _http_session().put(f"{base}/{path.lstrip('/')}", json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _fb_post_json(path, payload, timeout=8):
    base = _fb_base()
    if not base:
        return None
    resp = _http_session().post(f"{base}/{path.lstrip('/')}", json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _get_cached(key, fetcher):
    ttl = _CACHE_TTL[key]
    now = time.monotonic()
    entry = _CACHE_STORE.get(key)
    if entry and (now - entry["ts"]) < ttl:
        return entry["data"]

    lock = _CACHE_LOCKS[key]
    acquired = lock.acquire(blocking=(entry is None))
    if not acquired:
        # আরেক থ্রেড ইতিমধ্যে রিফ্রেশ করছে — অপেক্ষা না করে আগের ক্যাশড ডেটা দিই
        return entry["data"]
    try:
        now2 = time.monotonic()
        entry2 = _CACHE_STORE.get(key)
        if entry2 and (now2 - entry2["ts"]) < ttl:
            return entry2["data"]
        data = fetcher()
        with _CACHE_MUT_LOCK:
            _CACHE_STORE[key] = {"data": data, "ts": time.monotonic()}
        return data
    except Exception as e:
        logger.warning(f"Firebase REST fetch failed for cache '{key}': {e}")
        if entry is not None:
            return entry["data"]
        raise
    finally:
        lock.release()


def _merge_latest_into_all_cache(latest_pairs):
    with _CACHE_MUT_LOCK:
        all_entry = _CACHE_STORE.get("all")
        if not all_entry or not isinstance(all_entry.get("data"), list):
            return
        existing = dict(all_entry["data"])
        for vid, vdata in latest_pairs:
            existing[vid] = vdata
        merged = [(k, existing[k]) for k in sorted(existing.keys(), reverse=True)]
        all_entry["data"] = merged


def _get_settings_cached():
    def _fetch():
        raw = _fb_get_json("settings.json", timeout=8)
        return raw if isinstance(raw, dict) else {}
    return _get_cached("settings", _fetch)


def _get_categories_cached():
    def _fetch():
        raw = _fb_get_json("categories.json", timeout=8)
        return raw if raw is not None else []
    return _get_cached("categories", _fetch)


def _get_latest_videos_cached():
    def _fetch():
        raw = _fb_get_json("videos.json", params={"orderBy": '"$key"', "limitToLast": 30}, timeout=12)
        pairs = _normalize_video_pairs(raw)
        _merge_latest_into_all_cache(pairs)
        return pairs
    return _get_cached("latest", _fetch)


def _get_all_videos_cached():
    def _fetch():
        raw = _fb_get_json("videos.json", timeout=20)
        return _normalize_video_pairs(raw)
    return _get_cached("all", _fetch)


def _bump_cached_video_field(video_id, field, delta=1):
    with _CACHE_MUT_LOCK:
        for ck in ("latest", "all"):
            entry = _CACHE_STORE.get(ck)
            if not entry or not isinstance(entry.get("data"), list):
                continue
            for vid, vdata in entry["data"]:
                if vid == video_id and isinstance(vdata, dict):
                    vdata[field] = max(0, _safe_int(vdata.get(field, 0)) + delta)
                    break


def _find_cached_video(video_id):
    with _CACHE_MUT_LOCK:
        for ck in ("latest", "all"):
            entry = _CACHE_STORE.get(ck)
            if not entry or not isinstance(entry.get("data"), list):
                continue
            for vid, vdata in entry["data"]:
                if vid == video_id:
                    return vdata
    return None


def invalidate_web_cache(force=False):
    global _LAST_INVALIDATE_TS
    now = time.monotonic()
    with _CACHE_MUT_LOCK:
        if not force and (now - _LAST_INVALIDATE_TS) < 3.0:
            return False
        _LAST_INVALIDATE_TS = now
        _CACHE_STORE.clear()
        return True


def _prune_live_sessions_locked(now):
    expired = [sid for sid, ts in _LIVE_SESSIONS.items() if (now - ts) > _LIVE_TTL_SEC]
    for sid in expired:
        _LIVE_SESSIONS.pop(sid, None)
    return len(_LIVE_SESSIONS)


def _get_live_count():
    now = time.monotonic()
    with _LIVE_LOCK:
        return _prune_live_sessions_locked(now)


def _bg_sync_live_status(day_key, live_count, need_peak_update):
    try:
        _fb_put_json(
            "analytics/live_status.json",
            {"count": int(live_count), "updated_at": int(time.time() * 1000)},
            timeout=6,
        )
        if need_peak_update and live_count > 0:
            cur = _fb_get_json(f"analytics/summary/{day_key}/peak_live.json", timeout=6)
            cur_int = _safe_int(cur)
            if live_count > cur_int:
                _fb_put_json(f"analytics/summary/{day_key}/peak_live.json", int(live_count), timeout=6)
    except Exception as e:
        logger.debug(f"Live status sync skipped: {e}")


def _bg_record_session_and_visitor(day_key, visitor_key):
    try:
        _fb_patch_json(
            f"analytics/summary/{day_key}.json",
            {"sessions": {".sv": {"increment": 1}}},
            timeout=6,
        )
        if visitor_key:
            seen_remote = _fb_get_json(f"analytics/visitors/{day_key}/{quote(visitor_key, safe='')}.json", timeout=6)
            if not seen_remote:
                _fb_put_json(
                    f"analytics/visitors/{day_key}/{quote(visitor_key, safe='')}.json",
                    int(time.time() * 1000),
                    timeout=6,
                )
                _fb_patch_json(
                    f"analytics/summary/{day_key}.json",
                    {"unique_members": {".sv": {"increment": 1}}},
                    timeout=6,
                )
    except Exception as e:
        logger.debug(f"Session/visitor analytics skipped: {e}")


def _bg_record_view(video_id, tg_user_id, day_key, hour_key):
    try:
        _fb_patch_json(
            f"videos/{quote(video_id, safe='')}.json",
            {"views": {".sv": {"increment": 1}}},
            timeout=6,
        )
        if tg_user_id:
            _fb_put_json(
                f"users/{quote(tg_user_id, safe='')}/viewed/{quote(video_id, safe='')}.json",
                True,
                timeout=6,
            )
        _fb_patch_json(
            f"analytics/summary/{day_key}.json",
            {"views": {".sv": {"increment": 1}}},
            timeout=6,
        )
        _fb_patch_json(
            f"analytics/summary/{day_key}/hourly_views.json",
            {hour_key: {".sv": {"increment": 1}}},
            timeout=6,
        )
    except Exception as e:
        logger.warning(f"View record failed for {video_id}: {e}")


def _bg_record_react(video_id, field):
    try:
        _fb_patch_json(
            f"videos/{quote(video_id, safe='')}.json",
            {field: {".sv": {"increment": 1}}},
            timeout=6,
        )
    except Exception as e:
        logger.warning(f"React record failed for {video_id}/{field}: {e}")


def _bg_record_unlock(video_id, tg_user_id, unlock_ts, day_key):
    try:
        if tg_user_id:
            _fb_put_json(
                f"users/{quote(tg_user_id, safe='')}/unlocked/{quote(video_id, safe='')}.json",
                unlock_ts,
                timeout=6,
            )
        _fb_patch_json(
            f"analytics/summary/{day_key}.json",
            {"unlocks": {".sv": {"increment": 1}}},
            timeout=6,
        )
    except Exception as e:
        logger.warning(f"Unlock record failed for {video_id}: {e}")

# ══════════════════════════════════════════════════
#  Flask Web Routes (HTML Serving)
# ══════════════════════════════════════════════════

@webbot_bp.route('/')
@webbot_bp.route('/index.html')
def index():
    """ভিডিও পোর্টাল ওয়েব পেজ সার্ভ করে (ETag + 304 + pre-compressed gzip9)"""
    candidates = [
        os.path.join(_BASE_DIR, 'video.html'),
        'Web bot/video.html',
        'web bot/video.html',
        'video.html',
        '../video.html',
    ]
    return _serve_html_candidates(candidates, '<h2>video.html ফাইলটি পাওয়া যায়নি।</h2>', max_age=300)

@webbot_bp.route('/admin')
@webbot_bp.route('/admin.html')
def admin():
    """ভিডিও পোর্টাল এডমিন পেজ সার্ভ করে (ETag + 304 + pre-compressed gzip9 + ঐচ্ছিক Basic Auth)"""
    # ADMIN_PASSWORD সেট থাকলে তবেই লগইন চাইবে
    pw = (os.environ.get('ADMIN_PASSWORD') or '').strip()
    if pw:
        auth = request.authorization
        provided = (auth.password or '') if auth else ''
        if not (auth and hmac.compare_digest(provided.encode('utf-8'), pw.encode('utf-8'))):
            return Response(
                'Login required',
                401,
                {
                    'WWW-Authenticate': 'Basic realm="admin"',
                    'Cache-Control': 'no-store',
                },
            )
    candidates = [
        os.path.join(_BASE_DIR, 'video_admin.html'),
        'Web bot/video_admin.html',
        'web bot/video_admin.html',
        'video_admin.html',
        '../video_admin.html',
    ]
    return _serve_html_candidates(
        candidates,
        '<h2>video_admin.html ফাইলটি পাওয়া যায়নি।</h2>',
        max_age=0 if pw else 60,
        cache_scope='private' if pw else 'public',
    )


# ══════════════════════════════════════════════════
#  Mini App REST API (Zero WebSocket — Low Bandwidth — Unlimited Users)
# ══════════════════════════════════════════════════

@webbot_bp.route('/api/web/feed', methods=['GET'])
def api_web_feed():
    mode = (request.args.get('mode') or 'latest').strip().lower()
    include_meta = (request.args.get('meta') or '1').strip() != '0'
    pin_id = (request.args.get('v') or '').strip()
    cat_filter = (request.args.get('cat') or '').strip()
    q_filter = (request.args.get('q') or '').strip().lower()
    ids_raw = (request.args.get('ids') or '').strip()
    try:
        offset = max(0, int(request.args.get('offset') or 0))
    except (ValueError, TypeError):
        offset = 0
    try:
        limit = int(request.args.get('limit') or 30)
    except (ValueError, TypeError):
        limit = 30
    limit = max(1, min(limit, 200 if mode != 'all' else 5000))

    try:
        ranks = None
        total = None

        if mode == 'top':
            all_pairs = _get_all_videos_cached()
            ranked_all = sorted(all_pairs, key=_top_sort_key)
            if q_filter:
                matched = [
                    (pair[0], pair[1], idx + 1)
                    for idx, pair in enumerate(ranked_all)
                    if q_filter in str(pair[1].get("title") or "").lower()
                ]
            else:
                matched = [(pair[0], pair[1], idx + 1) for idx, pair in enumerate(ranked_all)]
            total = len(matched)
            page = matched[offset : offset + limit]
            items = [(vid, _wire_video(v)) for vid, v, _ in page]
            ranks = [r for _, _, r in page]
            has_more = (offset + len(page)) < total

        elif mode == 'cat':
            all_pairs = _get_all_videos_cached()
            matched = [
                p for p in all_pairs
                if (not cat_filter or cat_filter == 'All' or str(p[1].get("category") or "Others") == cat_filter)
                and (not q_filter or q_filter in str(p[1].get("title") or "").lower())
            ]
            total = len(matched)
            page = matched[offset : offset + limit]
            items = [(vid, _wire_video(v)) for vid, v in page]
            has_more = (offset + len(page)) < total

        elif mode == 'search':
            all_pairs = _get_all_videos_cached()
            matched = [
                p for p in all_pairs
                if (not cat_filter or cat_filter == 'All' or str(p[1].get("category") or "Others") == cat_filter)
                and (not q_filter or q_filter in str(p[1].get("title") or "").lower())
            ]
            total = len(matched)
            page = matched[offset : offset + limit]
            items = [(vid, _wire_video(v)) for vid, v in page]
            has_more = (offset + len(page)) < total

        elif mode == 'ids':
            req_ids = [s.strip() for s in ids_raw.split(',') if s.strip() and _VIDEO_KEY_RE.match(s.strip())][:100]
            if not req_ids:
                items = []
                total = 0
                has_more = False
            else:
                want = set(req_ids)
                all_pairs = _get_all_videos_cached()
                matched = [p for p in all_pairs if p[0] in want]
                total = len(matched)
                page = matched[offset : offset + limit]
                items = [(vid, _wire_video(v)) for vid, v in page]
                has_more = (offset + len(page)) < total

        elif mode == 'all':
            all_pairs = _get_all_videos_cached()
            items = [(vid, _wire_video(v)) for vid, v in all_pairs]
            total = len(all_pairs)
            has_more = False

        else:  # 'latest'
            if offset == 0 and limit <= 30:
                latest_pairs = _get_latest_videos_cached()
                page = latest_pairs[:limit]
                items = [(vid, _wire_video(v)) for vid, v in page]
                has_more = len(latest_pairs) >= limit
            else:
                all_pairs = _get_all_videos_cached()
                total = len(all_pairs)
                page = all_pairs[offset : offset + limit]
                items = [(vid, _wire_video(v)) for vid, v in page]
                has_more = (offset + len(page)) < total

        payload = {
            "ok": True,
            "mode": mode,
            "offset": offset,
            "items": items,
            "has_more": has_more,
        }
        if ranks is not None:
            payload["ranks"] = ranks
        if total is not None:
            payload["total"] = total

        if include_meta:
            try:
                payload["settings"] = _get_settings_cached()
            except Exception:
                payload["settings"] = {}
            try:
                payload["categories"] = _get_categories_cached()
            except Exception:
                payload["categories"] = []

        if offset == 0 and pin_id and _VIDEO_KEY_RE.match(pin_id) and not any(p[0] == pin_id for p in items):
            pinned_vid = _find_cached_video(pin_id)
            if pinned_vid is None:
                try:
                    raw_pin = _fb_get_json(f"videos/{quote(pin_id, safe='')}.json", timeout=8)
                    if isinstance(raw_pin, dict):
                        pinned_vid = _compact_video(raw_pin)
                except Exception:
                    pinned_vid = None
            if pinned_vid is not None:
                payload["pinned"] = [pin_id, _wire_video(pinned_vid)]

        return _json_response(
            payload,
            status=200,
            cache_control='private, max-age=30, must-revalidate',
            use_etag=True,
        )
    except Exception as e:
        logger.error(f"/api/web/feed error: {e}")
        return _json_response({"ok": False, "error": "ডেটা লোড করা যায়নি"}, status=502)


@webbot_bp.route('/api/web/video/<video_id>', methods=['GET'])
def api_web_single_video(video_id):
    video_id = (video_id or '').strip()
    if not _VIDEO_KEY_RE.match(video_id):
        return _json_response({"ok": False, "error": "অবৈধ ভিডিও আইডি"}, status=400)
    cached = _find_cached_video(video_id)
    if cached is not None:
        return _json_response({"ok": True, "id": video_id, "video": cached}, status=200)
    try:
        raw = _fb_get_json(f"videos/{quote(video_id, safe='')}.json", timeout=8)
        if not isinstance(raw, dict):
            return _json_response({"ok": False, "error": "ভিডিওটি পাওয়া যায়নি"}, status=404)
        return _json_response({"ok": True, "id": video_id, "video": _compact_video(raw)}, status=200)
    except Exception as e:
        logger.error(f"/api/web/video/{video_id} error: {e}")
        return _json_response({"ok": False, "error": "ভিডিও লোড করা যায়নি"}, status=502)


@webbot_bp.route('/api/web/view', methods=['POST'])
def api_web_view():
    data = request.get_json(silent=True) or {}
    video_id = str(data.get("video_id") or "").strip()
    tg_user_id = str(data.get("tg_user_id") or "").strip()
    if not _VIDEO_KEY_RE.match(video_id):
        return _json_response({"ok": False, "error": "invalid video_id"}, status=400)
    if tg_user_id and not _USER_ID_RE.match(tg_user_id):
        tg_user_id = ""
    _bump_cached_video_field(video_id, "views", 1)
    day_key, hour_key = _bd_parts()
    _BG_POOL.submit(_bg_record_view, video_id, tg_user_id, day_key, hour_key)
    return _json_response({"ok": True}, status=200)


@webbot_bp.route('/api/web/react', methods=['POST'])
def api_web_react():
    data = request.get_json(silent=True) or {}
    video_id = str(data.get("video_id") or "").strip()
    rtype = str(data.get("type") or "").strip().lower()
    if not _VIDEO_KEY_RE.match(video_id) or rtype not in ("like", "dislike"):
        return _json_response({"ok": False, "error": "invalid params"}, status=400)
    field = "likes" if rtype == "like" else "dislikes"
    _bump_cached_video_field(video_id, field, 1)
    _BG_POOL.submit(_bg_record_react, video_id, field)
    return _json_response({"ok": True}, status=200)


@webbot_bp.route('/api/web/comments/<video_id>', methods=['GET', 'POST'])
def api_web_comments(video_id):
    video_id = (video_id or '').strip()
    if not _VIDEO_KEY_RE.match(video_id):
        return _json_response({"ok": False, "error": "invalid video_id"}, status=400)

    if request.method == 'GET':
        try:
            raw = _fb_get_json(f"videos/{quote(video_id, safe='')}/comments.json", timeout=8)
            comments = raw if isinstance(raw, dict) else {}
            return _json_response({"ok": True, "comments": comments}, status=200)
        except Exception as e:
            logger.error(f"GET comments error for {video_id}: {e}")
            return _json_response({"ok": False, "error": "কমেন্ট লোড করা যায়নি"}, status=502)

    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()[:500]
    user_name = str(data.get("userName") or "Anonymous User").strip()[:80] or "Anonymous User"
    if not text:
        return _json_response({"ok": False, "error": "কমেন্ট খালি রাখা যাবে না"}, status=400)
    comment_obj = {"userName": user_name, "text": text, "timestamp": int(time.time() * 1000)}
    try:
        res = _fb_post_json(f"videos/{quote(video_id, safe='')}/comments.json", comment_obj, timeout=8)
        _bump_cached_video_field(video_id, "commentCount", 1)
        cid = res.get("name") if isinstance(res, dict) else None
        return _json_response({"ok": True, "id": cid, "comment": comment_obj}, status=200)
    except Exception as e:
        logger.error(f"POST comment error for {video_id}: {e}")
        return _json_response({"ok": False, "error": "কমেন্ট পোস্ট করা যায়নি"}, status=502)


@webbot_bp.route('/api/web/user/<tg_user_id>', methods=['GET'])
def api_web_user(tg_user_id):
    tg_user_id = (tg_user_id or '').strip()
    if not _USER_ID_RE.match(tg_user_id):
        return _json_response({"ok": False, "error": "invalid user_id"}, status=400)
    try:
        raw = _fb_get_json(f"users/{quote(tg_user_id, safe='')}.json", timeout=8)
        d = raw if isinstance(raw, dict) else {}
        return _json_response({
            "ok": True,
            "unlocked": d.get("unlocked") if isinstance(d.get("unlocked"), dict) else {},
            "viewed": d.get("viewed") if isinstance(d.get("viewed"), dict) else {},
        }, status=200)
    except Exception as e:
        logger.warning(f"GET user state error for {tg_user_id}: {e}")
        return _json_response({"ok": False, "error": "ইউজার ডেটা লোড করা যায়নি"}, status=502)


@webbot_bp.route('/api/web/unlock', methods=['POST'])
def api_web_unlock():
    data = request.get_json(silent=True) or {}
    video_id = str(data.get("video_id") or "").strip()
    tg_user_id = str(data.get("tg_user_id") or "").strip()
    if not _VIDEO_KEY_RE.match(video_id):
        return _json_response({"ok": False, "error": "invalid video_id"}, status=400)
    if tg_user_id and not _USER_ID_RE.match(tg_user_id):
        tg_user_id = ""
    unlock_ts = int(time.time() * 1000)
    day_key, _ = _bd_parts()
    _BG_POOL.submit(_bg_record_unlock, video_id, tg_user_id, unlock_ts, day_key)
    return _json_response({"ok": True, "ts": unlock_ts}, status=200)


@webbot_bp.route('/api/web/ping', methods=['POST'])
def api_web_ping():
    global _LIVE_LAST_SYNC_TS
    data = request.get_json(silent=True) or {}
    sid = str(data.get("sid") or "").strip()
    visitor_key = str(data.get("visitor_key") or "").strip()
    if not _SID_RE.match(sid):
        return _json_response({"ok": False, "error": "invalid sid"}, status=400)
    if visitor_key and not _VISITOR_RE.match(visitor_key):
        visitor_key = ""

    now = time.monotonic()
    day_key, _ = _bd_parts()
    is_new_session = False
    is_new_visitor = False
    should_sync_live = False
    need_peak_update = False

    with _LIVE_LOCK:
        is_new_session = sid not in _LIVE_SESSIONS
        _LIVE_SESSIONS[sid] = now
        live_count = _prune_live_sessions_locked(now)

        if len(_SEEN_VISITORS_BY_DAY) > 3:
            for old_day in list(_SEEN_VISITORS_BY_DAY.keys()):
                if old_day != day_key:
                    _SEEN_VISITORS_BY_DAY.pop(old_day, None)
        if len(_LIVE_PEAK_BY_DAY) > 3:
            for old_day in list(_LIVE_PEAK_BY_DAY.keys()):
                if old_day != day_key:
                    _LIVE_PEAK_BY_DAY.pop(old_day, None)

        if visitor_key:
            seen_set = _SEEN_VISITORS_BY_DAY.setdefault(day_key, set())
            if visitor_key not in seen_set:
                seen_set.add(visitor_key)
                is_new_visitor = True

        prev_peak = _LIVE_PEAK_BY_DAY.get(day_key, 0)
        if live_count > prev_peak:
            _LIVE_PEAK_BY_DAY[day_key] = live_count
            need_peak_update = True
            should_sync_live = True
        elif (now - _LIVE_LAST_SYNC_TS) >= 15.0:
            should_sync_live = True

        if should_sync_live:
            _LIVE_LAST_SYNC_TS = now

    if is_new_session:
        _BG_POOL.submit(_bg_record_session_and_visitor, day_key, visitor_key if is_new_visitor else "")
    if should_sync_live:
        _BG_POOL.submit(_bg_sync_live_status, day_key, live_count, need_peak_update)

    return _json_response({"ok": True, "live_count": live_count}, status=200)


@webbot_bp.route('/api/web/bye', methods=['POST'])
def api_web_bye():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        try:
            data = json.loads(request.get_data(as_text=True) or "{}")
        except Exception:
            data = {}
    sid = str((data or {}).get("sid") or "").strip()
    if _SID_RE.match(sid):
        with _LIVE_LOCK:
            _LIVE_SESSIONS.pop(sid, None)
    return _json_response({"ok": True}, status=200)


@webbot_bp.route('/api/web/live', methods=['GET'])
def api_web_live():
    return _json_response({"ok": True, "live_count": _get_live_count()}, status=200)


@webbot_bp.route('/api/web/invalidate', methods=['POST'])
def api_web_invalidate():
    cleared = invalidate_web_cache(force=False)
    return _json_response({"ok": True, "cleared": cleared}, status=200)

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
        
        # fetch online users (legacy Firebase WebSocket + new unlimited REST presence)
        fb_users_count = 0
        try:
            resp_users = requests.get(f"{clean_db_url}/online_users.json?shallow=true", timeout=10)
            if resp_users.ok:
                r_users = resp_users.json()
                if isinstance(r_users, dict):
                    fb_users_count = len(r_users)
                elif isinstance(r_users, list):
                    fb_users_count = sum(1 for u in r_users if u is not None)
        except Exception:
            fb_users_count = 0
        users_count = fb_users_count + _get_live_count()

        # fetch daily analytics summary (BD time UTC+6)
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
