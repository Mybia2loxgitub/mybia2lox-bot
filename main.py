import os
import fcntl
import re
import sys
import json
import uuid
import asyncio
import logging
import signal
import time
import urllib.parse
import urllib.request
from types import SimpleNamespace
from pathlib import Path

import requests
from dotenv import load_dotenv
from mutagen import File as MutagenFile
from wordpress_api import publish_wordpress_post, upload_preview_to_wordpress, upload_cover_to_wordpress, upload_cover_details_to_wordpress
from cloudflare_cover import generate_song_cover
from media_transcription import (
    transcribe_media, send_transcription_files, looks_suspicious
)
from instagram_auto_pipeline import (
    handle_instagram_auto_link, handle_instagram_metadata_reply,
    retry_queued_instagram_jobs,
)

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.error import Forbidden, NetworkError, RetryAfter
from telegram.request import HTTPXRequest
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    JobQueue,
    filters,
)

# -------------------- مسیرها و تنظیمات --------------------

BASE_DIR = Path(__file__).resolve().parent

# Keep one polling process per bot checkout. flock is released automatically
# by the OS when the process exits, so stale lock files are harmless.
_INSTANCE_LOCK_HANDLE = None


def acquire_instance_lock():
    global _INSTANCE_LOCK_HANDLE
    lock_path = BASE_DIR / ".bot-instance.lock"
    handle = lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        print(
            "BOT_INSTANCE_LOCK: another local instance already owns this bot. "
            "Exiting without starting Telegram polling.",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(0)

    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    _INSTANCE_LOCK_HANDLE = handle
    print(f"BOT_INSTANCE_LOCK: acquired by PID {os.getpid()}", flush=True)


def stop_stale_local_instances(grace_seconds=5):
    """Stop older bot processes from this exact checkout after owning the lock.

    The flock prevents new copies from entering; this cleanup removes copies
    started before the lock was introduced. It never targets other projects.
    """
    current_pid = os.getpid()
    expected_cwd = str(BASE_DIR.resolve())
    stale_pids = []

    for proc_dir in Path("/proc").iterdir():
        if not proc_dir.name.isdigit():
            continue
        pid = int(proc_dir.name)
        if pid == current_pid:
            continue
        try:
            raw = (proc_dir / "cmdline").read_bytes()
            argv = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
            cwd = str((proc_dir / "cwd").resolve())
            if cwd != expected_cwd or len(argv) < 2:
                continue
            executable = Path(argv[0]).name.lower()
            is_python = executable.startswith("python")
            script_args = [arg for arg in argv[1:] if not arg.startswith("-")]
            is_this_script = any(
                (Path(arg).name == "main.py" and
                 (not os.path.isabs(arg) or str(Path(arg).resolve()) == str(BASE_DIR / "main.py")))
                for arg in script_args
            )
            if is_python and is_this_script:
                stale_pids.append(pid)
        except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
            continue

    for pid in stale_pids:
        try:
            os.kill(pid, signal.SIGTERM)
            print(f"BOT_STALE_INSTANCE: stopping PID {pid}", flush=True)
        except ProcessLookupError:
            pass
        except PermissionError:
            log.warning("Cannot stop stale local bot process PID %s", pid)

    deadline = time.monotonic() + max(1, grace_seconds)
    remaining = set(stale_pids)
    while remaining and time.monotonic() < deadline:
        remaining = {pid for pid in remaining if Path(f"/proc/{pid}").exists()}
        if remaining:
            time.sleep(0.2)

    for pid in sorted(remaining):
        try:
            os.kill(pid, signal.SIGKILL)
            print(f"BOT_STALE_INSTANCE: force-stopped PID {pid}", flush=True)
        except (ProcessLookupError, PermissionError):
            pass

    print(f"BOT_STALE_INSTANCE: cleanup complete; found {len(stale_pids)} old local process(es)", flush=True)

load_dotenv(
    dotenv_path=BASE_DIR / ".env",
    override=False
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "").strip()

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()

GROQ_MODEL = os.getenv(
    "GROQ_MODEL",
    "openai/gpt-oss-20b"
).strip()

BLOG_URL = os.getenv(
    "BLOG_URL",
    "https://www.mybia2lox.ir/"
).strip()

AUTO_PUBLISH = (
    os.getenv("AUTO_PUBLISH", "false").lower() == "true"
)

CHANNEL_USERNAME = "@bia2lox"
CHANNEL_LINK = "https://t.me/bia2lox"

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

SONG_INFO_FILE = BASE_DIR / "song_info.json"

# -------------------- لاگ --------------------

logging.basicConfig(
    filename=str(BASE_DIR / "mybia2loox.log"),
    filemode="a",
    encoding="utf-8",
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)

# جلوگیری از ثبت آدرس درخواست‌های حاوی اطلاعات حساس
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

log = logging.getLogger("mybia2loox")

# -------------------- اطلاعات آهنگ‌ها --------------------

try:
    SONG_INFO = json.loads(
        SONG_INFO_FILE.read_text(encoding="utf-8")
    )
except (FileNotFoundError, json.JSONDecodeError):
    SONG_INFO = {}


def save_song_info():
    temp_file = SONG_INFO_FILE.with_suffix(".tmp")

    temp_file.write_text(
        json.dumps(
            SONG_INFO,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    temp_file.replace(SONG_INFO_FILE)


# -------------------- توابع عمومی --------------------

def is_admin(update: Update) -> bool:
    user = update.effective_user

    return (
        user is not None
        and bool(ADMIN_USER_ID)
        and str(user.id) == ADMIN_USER_ID
    )


def clean_title(filename):
    if not filename:
        return "آهنگ جدید"

    title = Path(filename).stem
    title = title.replace("_", " ")
    title = title.replace(".", " ")

    title = re.sub(r"\s+", " ", title).strip()
    title = re.sub(r"^\d+[\s\-_.]+", "", title)

    return title or "آهنگ جدید"


def detect_category(text):
    text = (text or "").lower()

    categories = {
        "پاپ": ["pop", "پاپ"],
        "رپ": ["rap", "hip hop", "رپ"],
        "غمگین": ["sad", "غمگین"],
        "شاد": ["happy", "شاد"],
        "سنتی": ["traditional", "سنتی"],
        "ریمیکس": ["remix", "ریمیکس"],
    }

    for category, keywords in categories.items():
        if any(word in text for word in keywords):
            return category

    return "عمومی"


def audio_duration(file_path):
    try:
        audio = MutagenFile(str(file_path))

        if audio and audio.info:
            return int(audio.info.length)

    except Exception:
        log.exception("Audio duration detection failed")

    return None


def split_artist_title(title):
    for separator in (" - ", " – ", " — "):
        if separator in title:
            artist, song = title.split(separator, 1)
            return artist.strip(), song.strip()

    return "نامشخص", title.strip()


# -------------------- بیوگرافی خواننده --------------------

def fetch_artist_bio(artist):
    if not artist or artist == "نامشخص":
        return "", ""

    for lang in ("fa", "en"):
        try:
            headers = {
                "User-Agent": "MyBia2LooxMusicBot/1.0"
            }

            search_params = urllib.parse.urlencode({
                "action": "query",
                "list": "search",
                "srsearch": artist,
                "format": "json",
            })

            search_url = (
                f"https://{lang}.wikipedia.org/w/api.php?"
                f"{search_params}"
            )

            req = urllib.request.Request(
                search_url,
                headers=headers
            )

            with urllib.request.urlopen(req, timeout=12) as response:
                result = json.loads(
                    response.read().decode("utf-8")
                )

            pages = result.get(
                "query", {}
            ).get("search", [])

            if not pages:
                continue

            page_title = pages[0]["title"]

            extract_params = urllib.parse.urlencode({
                "action": "query",
                "prop": "extracts",
                "exintro": "1",
                "explaintext": "1",
                "redirects": "1",
                "titles": page_title,
                "format": "json",
            })

            extract_url = (
                f"https://{lang}.wikipedia.org/w/api.php?"
                f"{extract_params}"
            )

            req = urllib.request.Request(
                extract_url,
                headers=headers
            )

            with urllib.request.urlopen(req, timeout=12) as response:
                data = json.loads(
                    response.read().decode("utf-8")
                )

            pages_data = data.get(
                "query", {}
            ).get("pages", {})

            for page in pages_data.values():
                bio = page.get("extract", "").strip()

                if bio:
                    link = (
                        f"https://{lang}.wikipedia.org/wiki/"
                        + urllib.parse.quote(
                            page_title.replace(" ", "_")
                        )
                    )

                    return bio[:2200], link

        except Exception:
            log.exception(
                "Wikipedia lookup failed for %s",
                lang
            )

    return "", ""


# -------------------- تولید ترانه با Groq --------------------

def generate_original_lyrics(song_title, artist):
    if not GROQ_API_KEY:
        raise RuntimeError(
            "کلید GROQ_API_KEY در فایل .env تنظیم نشده است."
        )

    prompt = f"""
برای یک آهنگ با مشخصات زیر، یک ترانه کاملاً جدید و اختصاصی بنویس.

نام آهنگ: {song_title}
نام خواننده یا هنرمند: {artist}

قوانین:
- متن را به زبان فارسی روان و طبیعی بنویس.
- متن باید کاملاً原创 و ساخته خودت باشد.
- از متن واقعی آهنگ‌های منتشرشده استفاده نکن.
- متن آهنگ موجود را بازسازی یا نقل‌قول نکن.
- از تقلید سبک اختصاصی خواننده‌های واقعی خودداری کن.
- یک ترانه کامل و منسجم شامل دو بند و یک ترجیع‌بند بنویس.
- از عنوان‌های کوتاه مثل [بند اول] و [ترجیع‌بند] استفاده کن.
- توضیح اضافه و مقدمه ننویس.
- فقط متن ترانه را تحویل بده.
"""

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "تو یک ترانه‌سرای حرفه‌ای هستی. "
                    "ترانه‌های کاملاً جدید و اصیل تولید می‌کنی."
                ),
            },
            {
                "role": "user",
                "content": prompt,
            },
        ],
        "max_completion_tokens": 1200,
    }

    response = requests.post(
        GROQ_URL,
        headers=headers,
        json=payload,
        timeout=90,
    )

    if not response.ok:
        raise RuntimeError(
            f"Groq API Error {response.status_code}: "
            f"{response.text[:1000]}"
        )

    result = response.json()

    lyrics = (
        result.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
        .strip()
    )

    if not lyrics:
        raise RuntimeError(
            "هوش مصنوعی متن قابل استفاده‌ای برنگرداند."
        )

    return lyrics


# -------------------- عضویت کانال --------------------

async def check_membership(user_id, context):
    try:
        member = await context.bot.get_chat_member(
            chat_id=CHANNEL_USERNAME,
            user_id=user_id
        )

        return (
            member.status in (
                "creator",
                "administrator",
                "member"
            )
            or (
                member.status == "restricted"
                and member.is_member
            )
        )

    except Exception:
        log.exception("Membership check failed")
        return None


async def show_join_message(update, edit=False):
    keyboard = [
        [
            InlineKeyboardButton(
                "عضویت در Bia2Lox",
                url=CHANNEL_LINK
            )
        ],
        [
            InlineKeyboardButton(
                "بررسی عضویت",
                callback_data="check_membership"
            )
        ]
    ]

    text = (
        "سلام! 🎵\n"
        "برای استفاده از ربات ابتدا عضو کانال Bia2Lox شو.\n"
        "بعد از عضویت، دکمه بررسی عضویت را بزن."
    )

    markup = InlineKeyboardMarkup(keyboard)

    if edit:
        await update.callback_query.edit_message_text(
            text,
            reply_markup=markup
        )
    else:
        await update.message.reply_text(
            text,
            reply_markup=markup
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    result = await check_membership(
        update.effective_user.id,
        context
    )

    if result is None:
        await update.message.reply_text(
            "خطا در بررسی عضویت. کمی بعد دوباره تلاش کن."
        )
        return

    if not result:
        await show_join_message(update)
        return

    if is_admin(update):
        await update.message.reply_text(
            "سلام مدیر عزیز! 🎵\n"
            "عضویت شما تأیید شد.\n"
            "حالا فایل آهنگ را برای آماده‌سازی انتشار بفرست."
        )
    else:
        await update.message.reply_text(
            "عضویت شما تأیید شد! 🎉\n"
            "به Bia2Lox خوش آمدی.\n\n"
            "برای دیدن متن اختصاصی آهنگ‌ها، "
            "از دکمه زیر پست‌های کانال استفاده کن."
        )


async def check_membership_button(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()

    result = await check_membership(
        query.from_user.id,
        context
    )

    if result is None:
        await query.message.reply_text(
            "خطا در بررسی عضویت. دوباره تلاش کن."
        )

    elif not result:
        await show_join_message(update, edit=True)

    else:
        if str(query.from_user.id) == ADMIN_USER_ID:
            text = (
                "عضویت مدیر تأیید شد! 🎉\n"
                "فایل صوتی را برای انتشار بفرست."
            )
        else:
            text = (
                "عضویت شما تأیید شد! 🎉\n"
                "به Bia2Lox خوش آمدی."
            )

        await query.edit_message_text(text)


# -------------------- دستورات ربات --------------------

async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"شناسه عددی تلگرام شما: {update.effective_user.id}"
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "/start - شروع\n"
        "/myid - نمایش شناسه تلگرام\n"
        "/status - وضعیت ربات\n"
        "/help - راهنما\n\n"
        "برای آماده‌سازی پست، فایل صوتی یا MP3 بفرست."
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("دسترسی ندارید.")
        return

    state = "فعال" if AUTO_PUBLISH else "غیرفعال"

    groq_state = "فعال" if GROQ_API_KEY else "تنظیم نشده"

    await update.message.reply_text(
        f"ربات تلگرام: فعال\n"
        f"وبلاگ: {BLOG_URL}\n"
        f"انتشار خودکار: {state}\n"
        f"هوش مصنوعی Groq: {groq_state}\n"
        f"مدل: {GROQ_MODEL}"
    )


# -------------------- دریافت آهنگ --------------------

async def show_audio_publish_options(msg, data):
    """نمایش گزینه‌های انتشار پس از دریافت عنوان دستی."""
    data["category"] = detect_category(data["title"])

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "📢 فقط کانال تلگرام",
                callback_data="publish_channel"
            )
        ],
        [
            InlineKeyboardButton(
                "🌐 فقط وبلاگ",
                callback_data="publish_blog"
            )
        ],
        [
            InlineKeyboardButton(
                "🚀 کانال و وبلاگ",
                callback_data="publish_both"
            )
        ],
        [
            InlineKeyboardButton(
                "❌ لغو انتشار",
                callback_data="cancel_audio"
            )
        ]
    ])

    await msg.reply_text(
        f"🎵 عنوان پست:\\n{data['title']}\\n\\n"
        "متن آهنگ آماده است. محل انتشار را انتخاب کن:",
        reply_markup=keyboard
    )


async def handle_audio(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    msg = update.effective_message
    if msg is None:
        return

    if not is_admin(update):
        await msg.reply_text("دسترسی ندارید.")
        return
    media = msg.audio or msg.voice or msg.document

    if not media:
        return

    # متن ترانه مستقل از عنوان، به‌صورت خودکار پردازش می‌شود.
    try:
        transcription = await transcribe_media(msg, context)

        await msg.reply_text(
            "📝 متن نهایی تشخیص داده‌شده:\\n\\n"
            + transcription["final_text"][:3500]
        )

        await send_transcription_files(msg, transcription)

    except Exception:
        log.exception("Audio transcription failed")
        await msg.reply_text(
            "⚠️ متن‌نگاری این فایل انجام نشد. "
            "برای جلوگیری از انتشار ناقص، فعلاً درخواست انتشار ساخته نشد."
        )
        return

    duration = getattr(media, "duration", None)
    duration_text = (
        f"{duration // 60}:{duration % 60:02d}"
        if duration
        else "نامشخص"
    )

    media_type = (
        "voice"
        if msg.voice
        else "document"
        if msg.document
        else "audio"
    )

    # عنوان فقط از کپشن دستی تلگرام خوانده می‌شود؛ نام فایل یا متن ترانه
    # هرگز به‌عنوان عنوان پست استفاده نمی‌شود.
    manual_title = (msg.caption or "").strip()

    data = {
        "file_id": media.file_id,
        "file_name": getattr(media, "file_name", None) or getattr(media, "title", None) or "source.bin",
        "media_type": media_type,
        "title": manual_title,
        "category": detect_category(manual_title),
        "duration": duration_text,
        "lyrics": transcription["final_text"],
        "transcript_dir": transcription["save_dir"],
    }
    context.user_data["pending_audio"] = data

    if not manual_title:
        await msg.reply_text(
            "✍️ متن آهنگ آماده شد. حالا فقط عنوان پست را در یک پیام جداگانه بفرست.\\n\\n"
            "مثال: دانلود آهنگ در سکوت شب از علیسون\\n\\n"
            "عنوان از نام فایل یا جمله اول ترانه حدس زده نمی‌شود."
        )
        return

    await show_audio_publish_options(msg, data)



INSTAGRAM_LINK_PATTERN = re.compile(
    r"https?://(?:www\.|m\.)?instagram\.com/(?:p|reel|tv)/[A-Za-z0-9_-]+/?(?:\?[^\s]*)?",
    re.IGNORECASE
)


def submit_instagram_link(url):
    base = os.getenv("WP_URL", "").strip().rstrip("/")
    username = os.getenv("WP_USERNAME", "").strip()
    password = os.getenv("WP_APP_PASSWORD", "").replace(" ", "").strip()

    if not all((base, username, password)):
        raise RuntimeError("تنظیمات اتصال وردپرس در فایل .env ناقص است.")

    response = requests.post(
        base + "/wp-json/mybia2lox-instagram/v1/link",
        json={"instagram_url": url},
        auth=(username, password),
        headers={"Accept": "application/json"},
        timeout=(15, 40),
    )

    try:
        result = response.json()
    except ValueError:
        result = {}

    if response.status_code == 200 and result.get("success"):
        return result

    message = result.get("message") or result.get("code")
    if not message:
        message = f"خطای HTTP {response.status_code}"

    raise RuntimeError(str(message)[:350])


async def handle_instagram_link(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    if not is_admin(update):
        await update.effective_message.reply_text("⛔ فقط مدیر ربات مجاز است.")
        return

    msg = update.effective_message
    text = msg.text or ""
    match = INSTAGRAM_LINK_PATTERN.search(text)

    if not match:
        return

    url = match.group(0).rstrip(".,!?؛،)»")

    await msg.reply_text("⏳ لینک دریافت شد؛ در حال ارسال به MyBia2Lox...")

    try:
        result = await asyncio.to_thread(submit_instagram_link, url)
        post_id = result.get("post_id", "نامشخص")

        await msg.reply_text(
            "✅ لینک با موفقیت به وردپرس ارسال شد.\n"
            f"شناسه پیش‌نویس: {post_id}\n"
            "وضعیت: پیش‌نویس برای بررسی"
        )

    except Exception as exc:
        log.exception("Instagram link submission failed")
        await msg.reply_text(
            "⚠️ ارسال لینک انجام نشد.\n"
            f"علت: {str(exc)[:300]}"
        )



async def handle_manual_title(update, context):
    if not is_admin(update):
        return

    msg = update.effective_message
    if not msg or not msg.text:
        return

    step = context.user_data.get("pending_metadata_step")
    data = context.user_data.get("pending_audio")
    value = msg.text.strip()

    if step and data:
        if len(value) < 2 or len(value) > 100:
            await msg.reply_text("لطفاً نام معتبر و کوتاه بفرست.")
            return

        if step == "artist":
            data["artist"] = value
            context.user_data["pending_metadata_step"] = "song"

            await msg.reply_text(
                "🎤 خواننده: " + value +
                "\n\nحالا نام آهنگ را بفرست:"
            )
            return

        if step == "song":
            data["song"] = value
            data["title"] = (
                "دانلود آهنگ " + data["song"] +
                " از " + data["artist"]
            )
            data["category"] = detect_category(data["title"])

            context.user_data["pending_metadata_step"] = "confirm"

            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "✅ تأیید نام‌ها",
                    callback_data="confirm_song_metadata"
                )],
                [
                    InlineKeyboardButton(
                        "✏️ اصلاح نام خواننده",
                        callback_data="edit_artist"
                    ),
                    InlineKeyboardButton(
                        "✏️ اصلاح نام آهنگ",
                        callback_data="edit_song"
                    )
                ],
                [InlineKeyboardButton(
                    "❌ لغو",
                    callback_data="cancel_audio"
                )]
            ])

            await msg.reply_text(
                "لطفاً اطلاعات را بررسی کن:\n\n"
                f"Artist: {data['artist']}\n"
                f"Song: {data['song']}\n\n"
                f"عنوان پست:\n{data['title']}\n\n"
                "بعد از تأیید، گزینه انتشار نمایش داده می‌شود.",
                reply_markup=keyboard
            )
            return

    # حفظ رفتار قبلی برای فایل‌هایی که مستقیماً ارسال می‌شوند
    if not data or data.get("title"):
        return

    data["title"] = value
    data["category"] = detect_category(value)
    await show_audio_publish_options(msg, data)


async def handle_video(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """Send administrator video uploads through the exact URL-processing pipeline."""
    msg = update.effective_message
    if msg is None or not is_admin(update):
        return

    media = msg.video or msg.video_note
    if media is None and msg.document is not None:
        candidate = msg.document
        filename = str(getattr(candidate, "file_name", "") or "").lower()
        mime_type = str(getattr(candidate, "mime_type", "") or "").lower()
        video_extensions = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp")
        if mime_type.startswith("video/") or filename.endswith(video_extensions):
            media = candidate

    # Do not consume ordinary documents: audio files must continue to the
    # dedicated audio handler and retain their existing workflow.
    if media is None:
        return

    await handle_instagram_auto_link(update, context)

    # Prevent any later handler from processing this same video as audio or
    # as a generic attachment.
    from telegram.ext import ApplicationHandlerStop
    raise ApplicationHandlerStop



async def send_audio_with_retry(
    bot, chat_id, audio_path, title="", performer="", attempts=7
):
    from telegram.error import NetworkError, RetryAfter

    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            # در هر تلاش فایل از ابتدا باز می‌شود.
            with Path(audio_path).open("rb") as audio_file:
                result = await bot.send_audio(
                    chat_id=chat_id,
                    audio=audio_file,
                    title=title,
                    performer=performer
                )
            log.info("Telegram audio upload succeeded on attempt %s", attempt)
            return result

        except RetryAfter as exc:
            last_error = exc
            delay = max(2, float(exc.retry_after) + 1)

        except (NetworkError, asyncio.TimeoutError, OSError) as exc:
            last_error = exc
            delay = min(60, 3 * (2 ** (attempt - 1)))
            log.warning(
                "Telegram audio upload failed (attempt %s/%s): %s",
                attempt, attempts, str(exc)[:300]
            )

        if attempt < attempts:
            log.info("Retrying Telegram audio upload in %s seconds", delay)
            await asyncio.sleep(delay)

    raise RuntimeError(
        f"ارسال فایل به تلگرام پس از {attempts} تلاش ناموفق بود. "
        f"فایل صوتی برای بازیابی نگهداری شد. علت: {last_error}"
    )


# ---------- Instagram URL -> MP3 -> Whisper -> Artist/Song confirmation ----------

async def handle_instagram_url(update, context):
    msg = update.effective_message

    if not msg or not is_admin(update):
        if msg:
            await msg.reply_text("فقط مدیر اجازه پردازش لینک را دارد.")
        return

    raw = (msg.text or "").strip()
    match = re.search(
        r"https?://(?:www\.|m\.)?instagram\.com/(reel|p|tv)/([A-Za-z0-9_-]+)",
        raw,
        re.I
    )

    if not match:
        await msg.reply_text("لینک معتبر پست یا Reel اینستاگرام پیدا نشد.")
        return

    kind, shortcode = match.group(1).lower(), match.group(2)
    url = f"https://www.instagram.com/{kind}/{shortcode}/"

    job_id = uuid.uuid4().hex[:12]
    output_template = UPLOAD_DIR / f"ig_{job_id}.%(ext)s"
    ready_audio = UPLOAD_DIR / f"ig_{job_id}_ready.mp3"

    await msg.reply_text(
        "🔗 لینک دریافت شد.\n"
        "در حال دریافت صدای محتوای عمومی و تبدیل آن به MP3..."
    )

    processing_succeeded = False
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "yt_dlp",
            "--no-warnings",
            "--no-playlist",
            "--no-progress",
            "--socket-timeout", "45",
            "--retries", "2",
            "--fragment-retries", "2",
            "--extractor-retries", "1",
            "--sleep-requests", "2",
            "--sleep-interval", "5",
            "--max-sleep-interval", "10",
            "--extract-audio",
            "--audio-format", "mp3",
            "--audio-quality", "5",
            "--output", str(output_template),
            url,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )

        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=600
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.communicate()
            raise RuntimeError("دریافت فایل پس از ۵ دقیقه متوقف شد.")

        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace")[-900:]
            if "429" in detail or "Too Many Requests" in detail:
                raise RuntimeError(
                    "اینستاگرام موقتاً درخواست‌ها را محدود کرده است (429). "
                    "فعلاً لینک را دوباره ارسال نکن.\n" + detail
                )
            raise RuntimeError(
                "دریافت محتوای عمومی اینستاگرام ناموفق بود:\n" + detail
            )

        candidates = list(UPLOAD_DIR.glob(f"ig_{job_id}*.mp3"))
        candidates = [
            p for p in candidates
            if p != ready_audio and p.is_file()
        ]

        if not candidates:
            raise RuntimeError("فایل MP3 پس از دریافت ساخته نشد.")

        source_audio = candidates[0]

        # تبدیل یکسان و فشرده برای پردازش Whisper و ارسال تلگرام
        ffmpeg = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y",
            "-i", str(source_audio),
            "-vn",
            "-ac", "1",
            "-ar", "44100",
            "-b:a", "128k",
            str(ready_audio),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )

        _, ffmpeg_error = await ffmpeg.communicate()

        if ffmpeg.returncode != 0:
            raise RuntimeError(
                "تبدیل MP3 ناموفق بود: " +
                ffmpeg_error.decode("utf-8", "replace")[-700:]
            )

        if not ready_audio.exists() or ready_audio.stat().st_size < 1000:
            raise RuntimeError("فایل صوتی نهایی معتبر نیست.")

        if ready_audio.stat().st_size > 19 * 1024 * 1024:
            raise RuntimeError(
                "فایل صوتی بیشتر از حد مجاز پردازش فعلی است."
            )

        await msg.reply_text(
            "✅ فایل صوتی آماده شد.\n"
            "در حال استخراج متن با سیستم Whisper فعلی..."
        )

        # فایل را به حساب مدیر در تلگرام می‌فرستیم تا file_id معتبر بگیریم.
        uploaded_message = await send_audio_with_retry(
            context.bot,
            int(ADMIN_USER_ID),
            ready_audio,
            title="MyBia2Lox extracted audio",
            performer="MyBia2Lox",
            attempts=7
        )

        if not uploaded_message.audio:
            raise RuntimeError("تلگرام شناسه فایل صوتی را برنگرداند.")

        # استفاده مجدد از موتور فعلی متن‌نگاری پروژه
        transcription = await transcribe_media(
            uploaded_message, context
        )

        lyrics = transcription.get("final_text", "").strip()

        if not lyrics:
            raise RuntimeError("متن قابل استفاده‌ای استخراج نشد.")

        await msg.reply_text(
            "📝 متن استخراج‌شده آماده شد:\n\n" + lyrics[:3500]
        )

        await send_transcription_files(msg, transcription)

        audio_info = uploaded_message.audio
        duration = getattr(audio_info, "duration", 0) or 0

        data = {
            "file_id": audio_info.file_id,
            "file_name": f"instagram_{job_id}.mp3",
            "media_type": "audio",
            "title": "",
            "artist": "",
            "song": "",
            "category": "موسیقی",
            "duration": (
                f"{duration // 60}:{duration % 60:02d}"
                if duration else "نامشخص"
            ),
            "lyrics": lyrics,
            "transcript_dir": transcription.get("save_dir", ""),
            "source_url": url,
        }

        context.user_data["pending_audio"] = data
        context.user_data["pending_metadata_step"] = "artist"

        await msg.reply_text(
            "✅ پردازش صوت و استخراج متن تمام شد.\n\n"
            "حالا نام خواننده را بفرست:"
        )
        processing_succeeded = True

    except Exception as error:
        log.exception("Instagram link processing failed")
        await msg.reply_text(
            "❌ پردازش این لینک کامل نشد.\n\n"
            + str(error)[:1200]
        )

    finally:
        for path in UPLOAD_DIR.glob(f"ig_{job_id}*"):
            try:
                if path == ready_audio and not processing_succeeded:
                    log.warning(
                        "Instagram audio preserved for recovery: %s",
                        path.name
                    )
                    continue
                path.unlink(missing_ok=True)
            except Exception:
                log.warning("Temporary Instagram file cleanup failed")


async def confirm_song_metadata(update, context):
    query = update.callback_query
    await query.answer()

    if str(query.from_user.id) != ADMIN_USER_ID:
        return

    data = context.user_data.get("pending_audio")

    if not data or context.user_data.get("pending_metadata_step") != "confirm":
        await query.edit_message_text("درخواست منقضی شده است.")
        return

    context.user_data.pop("pending_metadata_step", None)

    await query.edit_message_text("✅ نام خواننده و آهنگ تأیید شد.")

    await show_audio_publish_options(query.message, data)


async def edit_song_metadata(update, context):
    query = update.callback_query
    await query.answer()

    if str(query.from_user.id) != ADMIN_USER_ID:
        return

    data = context.user_data.get("pending_audio")
    if not data:
        await query.edit_message_text("درخواست منقضی شده است.")
        return

    if query.data == "edit_artist":
        context.user_data["pending_metadata_step"] = "artist"
        await query.edit_message_text("نام صحیح خواننده را بفرست:")
    else:
        context.user_data["pending_metadata_step"] = "song"
        await query.edit_message_text("نام صحیح آهنگ را بفرست:")



async def create_30_second_preview(context, data):
    """دانلود فایل اصلی از تلگرام و ساخت پیش‌نمایش MP3 حداکثر ۳۰ ثانیه‌ای."""
    file_name = data.get("file_name") or "source.bin"
    suffix = Path(file_name).suffix or ".bin"
    job_id = uuid.uuid4().hex[:12]
    source_path = UPLOAD_DIR / f"preview_source_{job_id}{suffix}"
    preview_path = UPLOAD_DIR / f"preview_{job_id}.mp3"

    try:
        telegram_file = await context.bot.get_file(data["file_id"])
        await telegram_file.download_to_drive(custom_path=str(source_path))

        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y",
            "-i", str(source_path),
            "-t", "30",
            "-vn",
            "-ac", "2",
            "-ar", "44100",
            "-codec:a", "libmp3lame",
            "-b:a", "128k",
            str(preview_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()

        if process.returncode != 0:
            raise RuntimeError(
                "ساخت پیش‌نمایش ۳۰ ثانیه‌ای ناموفق بود: "
                + stderr.decode("utf-8", "replace")[-1200:]
            )

        if not preview_path.exists() or preview_path.stat().st_size < 1000:
            raise RuntimeError("فایل پیش‌نمایش ساخته نشد یا خالی است.")

        duration = audio_duration(preview_path)
        if duration is not None and duration > 31:
            raise RuntimeError("مدت پیش‌نمایش بیشتر از ۳۰ ثانیه شد.")

        return preview_path

    finally:
        try:
            source_path.unlink(missing_ok=True)
        except Exception:
            log.warning("Could not remove temporary source file", exc_info=True)


# -------------------- انتشار آهنگ --------------------

async def publish_audio_button(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()

    if str(query.from_user.id) != ADMIN_USER_ID:
        await query.message.reply_text("فقط مدیر اجازه انتشار دارد.")
        return

    data = context.user_data.get("pending_audio")

    if not data:
        await query.edit_message_text(
            "این درخواست منقضی شده یا قبلاً انجام شده است."
        )
        return

    mode = query.data

    if mode not in ("publish_channel", "publish_blog", "publish_both"):
        await query.edit_message_text("گزینه انتشار معتبر نیست.")
        return

    publish_channel = mode in ("publish_channel", "publish_both")
    publish_blog = mode in ("publish_blog", "publish_both")

    caption = (
        f"🎵 {data['title']}\n\n"
        "❤️ برای آهنگ‌های بیشتر همراه Bia2Lox باشید."
    )

    channel_post_url = ""
    blog_post_url = ""
    channel_ok = False
    blog_ok = False
    errors = []

    # متن نامعتبر نباید به‌عنوان متن ترانه در سایت منتشر شود.
    # انتشار کانال در صورت انتخاب مستقل باقی می‌ماند.
    if publish_blog and looks_suspicious(data.get("lyrics", "")):
        publish_blog = False
        errors.append(
            "انتشار سایت انجام نشد: متن ترانه معتبر در دسترس نیست؛ "
            "عبارت‌هایی مثل «موسیقی» به‌عنوان متن آهنگ پذیرفته نمی‌شوند."
        )

    # انتشار در کانال، در صورت انتخاب
    if publish_channel:
        try:
            if data["media_type"] == "voice":
                channel_message = await context.bot.send_voice(
                    chat_id=CHANNEL_USERNAME,
                    voice=data["file_id"],
                    caption=caption
                )
            elif data["media_type"] == "video":
                channel_message = await context.bot.send_video(
                    chat_id=CHANNEL_USERNAME,
                    video=data["file_id"],
                    caption=caption
                )
            elif data["media_type"] == "document":
                channel_message = await context.bot.send_document(
                    chat_id=CHANNEL_USERNAME,
                    document=data["file_id"],
                    caption=caption
                )
            else:
                channel_message = await context.bot.send_audio(
                    chat_id=CHANNEL_USERNAME,
                    audio=data["file_id"],
                    caption=caption,
                    title=data["title"]
                )

            channel_post_url = (
                f"{CHANNEL_LINK}/{channel_message.message_id}"
            )
            channel_ok = True

            artist = data.get("artist") or split_artist_title(data["title"])[0]
            song = data.get("song") or split_artist_title(data["title"])[1]
            info_id = uuid.uuid4().hex[:12]

            SONG_INFO[info_id] = {
                "title": data["title"],
                "artist": artist,
                "song": song,
                "lyrics": data.get("lyrics", ""),
                "lyrics_type": "whisper",
                "created_by_ai": False,
            }
            save_song_info()

        except Exception as e:
            log.exception("Channel publishing failed")
            errors.append("انتشار در کانال ناموفق بود.")

    # ساخت کاور و پیش‌نمایش هم‌زمان؛ خطای کاور مانع انتشار متن معتبر نمی‌شود.
    if publish_blog:
        preview_path = None
        cover_path = None
        cover_url = ""
        cover_media_id = 0

        try:
            async def prepare_cover_asset():
                try:
                    local_cover = await asyncio.to_thread(
                        generate_song_cover,
                        data.get("title", ""),
                        data.get("lyrics", ""),
                        data.get("category", "موسیقی")
                    )
                    cover_data = await asyncio.to_thread(
                        upload_cover_details_to_wordpress,
                        str(local_cover)
                    )
                    return (
                        local_cover,
                        str(cover_data.get("url") or ""),
                        int(cover_data.get("id") or 0),
                    )
                except Exception as exc:
                    log.exception("Automatic cover generation/upload failed: %s", exc)
                    return (None, "", 0)

            async def prepare_preview_asset():
                local_preview = await create_30_second_preview(context, data)
                remote_preview = await asyncio.to_thread(
                    upload_preview_to_wordpress,
                    str(local_preview)
                )
                if not remote_preview:
                    raise RuntimeError("آپلود پیش‌نمایش در وردپرس آدرس برنگرداند.")
                return local_preview, remote_preview

            cover_result, preview_result = await asyncio.gather(
                prepare_cover_asset(),
                prepare_preview_asset(),
                return_exceptions=True,
            )

            if isinstance(cover_result, Exception):
                log.error("Cover task failed: %s", cover_result)
                errors.append("ساخت یا آپلود کاور ناموفق بود؛ انتشار پست بدون کاور ادامه می‌یابد.")
            else:
                cover_path, cover_url, cover_media_id = cover_result
                if not cover_url:
                    errors.append("ساخت یا آپلود کاور ناموفق بود؛ انتشار پست بدون کاور ادامه می‌یابد.")
                else:
                    log.info("Bia2Lox cover uploaded successfully.")

            if isinstance(preview_result, Exception):
                raise preview_result
            preview_path, preview_url = preview_result

            print(
                f"[LYRICS CHECK] chars={len(str(data.get('lyrics') or '').strip())} "
                f"transcript_dir={data.get('transcript_dir', '')}",
                flush=True
            )
            blog_post_url = await asyncio.to_thread(
                publish_wordpress_post,
                data["title"],
                channel_post_url,
                data.get("category", "موسیقی"),
                data.get("lyrics", ""),
                preview_url,
                cover_url,
                artist=data.get("artist", ""),
                song_name=data.get("song") or data.get("song_name", ""),
                cover_media_id=cover_media_id
            )
            blog_ok = True

        except Exception:
            log.exception("Preview upload or WordPress publishing failed")
            errors.append(
                "انتشار وردپرس یا ساخت/آپلود پیش‌نمایش ۳۰ ثانیه‌ای ناموفق بود."
            )

        finally:
            for temporary_file in (preview_path, cover_path):
                if temporary_file:
                    try:
                        Path(temporary_file).unlink(missing_ok=True)
                    except Exception:
                        log.warning(
                            "Could not remove temporary file",
                            exc_info=True
                        )

    # گزارش نتیجه
    result = [f"🎵 عنوان: {data['title']}"]

    if publish_channel:
        result.append(
            "✅ انتشار در کانال موفق بود."
            if channel_ok else "❌ انتشار در کانال ناموفق بود."
        )

    if publish_blog:
        result.append(
            "✅ انتشار در وبلاگ موفق بود."
            if blog_ok else "❌ انتشار در وبلاگ ناموفق بود."
        )

    if channel_post_url and channel_ok:
        result.append(f"📢 لینک کانال:\n{channel_post_url}")

    if blog_post_url and blog_ok:
        result.append(f"🌐 لینک وبلاگ:\n{blog_post_url}")

    if errors:
        result.extend(errors)

    if (not publish_channel or channel_ok) and (not publish_blog or blog_ok):
        context.user_data.pop("pending_audio", None)

    await query.edit_message_text("\n\n".join(result))


# -------------------- نمایش متن آهنگ --------------------

async def song_lyrics_button(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer(
        "قابلیت متن آهنگ فعلاً غیرفعال است.",
        show_alert=True
    )


# -------------------- لغو انتشار --------------------

async def cancel_audio_button(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()

    if str(query.from_user.id) != ADMIN_USER_ID:
        await query.message.reply_text(
            "فقط مدیر اجازه لغو دارد."
        )
        return

    context.user_data.pop("pending_audio", None)
    context.user_data.pop("pending_metadata_step", None)

    await query.edit_message_text(
        "انتشار این آهنگ لغو شد."
    )


# -------------------- مدیریت خطاها --------------------

async def error_handler(
    update: object,
    context: ContextTypes.DEFAULT_TYPE
):
    log.error(
        "Unhandled exception while processing update",
        exc_info=context.error
    )


# -------------------- اجرای ربات --------------------

def main():
    acquire_instance_lock()
    stop_stale_local_instances()

    if not BOT_TOKEN:
        raise SystemExit(
            "BOT_TOKEN را در فایل .env تنظیم کنید."
        )

    if not ADMIN_USER_ID or not ADMIN_USER_ID.isdigit():
        raise SystemExit(
            "ADMIN_USER_ID باید شناسه عددی مدیر در فایل .env باشد."
        )

    if not GROQ_API_KEY:
        log.warning(
            "GROQ_API_KEY تنظیم نشده است؛ تولید متن غیرفعال خواهد بود."
        )

    telegram_request = HTTPXRequest(
        connection_pool_size=10,
        connect_timeout=90,
        read_timeout=90,
        write_timeout=90,
        pool_timeout=90,
    )

    telegram_updates_request = HTTPXRequest(
        connection_pool_size=10,
        connect_timeout=90,
        read_timeout=90,
        write_timeout=90,
        pool_timeout=90,
    )

    # JobQueue is an optional PTB extra. Build the bot even when APScheduler
    # is missing, then use the asyncio retry loop below as a safe fallback.
    app_builder = (
        Application.builder()
        .token(BOT_TOKEN)
        .request(telegram_request)
        .get_updates_request(telegram_updates_request)
    )
    try:
        job_queue = JobQueue()
        app_builder = app_builder.job_queue(job_queue)
    except Exception as exc:
        log.warning(
            "PTB JobQueue unavailable; using asyncio retry fallback: %s",
            exc,
        )

    app = app_builder.build()

    if app.job_queue is not None:
        app.job_queue.run_repeating(
            retry_queued_instagram_jobs,
            interval=60,
            first=30,
            name='instagram-queued-retry',
        )
        print("INSTAGRAM_RETRY_SCHEDULER: JOBQUEUE", flush=True)
    else:
        # Keep retry/recovery operational even if PTB's optional JobQueue
        # integration is unavailable in the local Python environment.
        async def instagram_retry_fallback(application):
            async def retry_loop():
                while True:
                    try:
                        await retry_queued_instagram_jobs(
                            SimpleNamespace(bot=application.bot)
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception("Instagram fallback retry loop failed")
                    await asyncio.sleep(60)

            application.bot_data["_instagram_retry_task"] = asyncio.create_task(
                retry_loop(), name="instagram-queued-retry-fallback"
            )

        async def stop_instagram_retry_fallback(application):
            task = application.bot_data.pop("_instagram_retry_task", None)
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        app.post_init = instagram_retry_fallback
        app.post_shutdown = stop_instagram_retry_fallback
        print("INSTAGRAM_RETRY_SCHEDULER: ASYNC_FALLBACK", flush=True)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CommandHandler("status", status))

    app.add_handler(
        CallbackQueryHandler(
            check_membership_button,
            pattern="^check_membership$"
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            confirm_song_metadata,
            pattern="^confirm_song_metadata$"
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            edit_song_metadata,
            pattern="^edit_(artist|song)$"
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            publish_audio_button,
            pattern="^publish_(channel|blog|both)$"
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            song_lyrics_button,
            pattern=r"^songlyrics:[a-f0-9]+$"
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            cancel_audio_button,
            pattern="^cancel_audio$"
        )
    )

    # Capture an admin's artist/song reply before generic text handlers.
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_instagram_metadata_reply
        ),
        group=-1,
    )

    # Route Instagram URLs directly to the automatic publishing pipeline.
    # This preserves lyrics extraction, artist/song identification, cover,
    # 30-second preview and direct WordPress publishing without manual approval.
    app.add_handler(
        MessageHandler(
            (filters.TEXT & ~filters.COMMAND & (filters.Regex(INSTAGRAM_LINK_PATTERN) | filters.Entity("text_link")))
            | (filters.CAPTION & (filters.CaptionRegex(INSTAGRAM_LINK_PATTERN) | filters.CaptionEntity("text_link"))),
            handle_instagram_auto_link
        )
    )

    # Capture administrator video uploads first, including document uploads
    # whose MIME type is missing but whose filename identifies a video.
    app.add_handler(
        MessageHandler(
            (filters.VIDEO | filters.VIDEO_NOTE | filters.Document.ALL)
            & filters.User(user_id=int(ADMIN_USER_ID)),
            handle_video
        ),
        group=-2,
    )

    app.add_handler(
        MessageHandler(
            filters.AUDIO
            | filters.VOICE
            | filters.Document.AUDIO,
            handle_audio
        )
    )


    app.add_handler(
        MessageHandler(
            (
                filters.VIDEO
                | filters.VIDEO_NOTE
                | filters.Document.VIDEO
            ) & ~filters.User(user_id=int(ADMIN_USER_ID)),
            handle_video
        )
    )


    # پیام متنی بعد از فایل، در صورت نیاز، عنوان دستی همان آهنگ است.
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_manual_title
        )
    )

    app.add_error_handler(error_handler)

    log.info("MyBia2Loox bot is running")

    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        bootstrap_retries=-1
    )


if __name__ == "__main__":
    main()
