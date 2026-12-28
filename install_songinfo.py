from pathlib import Path

p = Path("main.py")
s = p.read_text(encoding="utf-8")

# افزودن کتابخانه‌های موردنیاز
for imp in [
    "import json",
    "import uuid",
    "import asyncio",
    "import urllib.request",
    "import urllib.parse",
]:
    if imp not in s:
        s = s.replace("import os\n", "import os\n" + imp + "\n", 1)

# اطلاعات پایدار آهنگ‌ها و دریافت بیوگرافی
marker = "UPLOAD_DIR.mkdir(exist_ok=True)"
if marker not in s:
    raise SystemExit("محل درج تنظیمات پیدا نشد؛ فایل تغییر نکرد.")

extra = r'''

SONG_INFO_FILE = Path("song_info.json")

try:
    SONG_INFO = json.loads(SONG_INFO_FILE.read_text(encoding="utf-8"))
except (FileNotFoundError, json.JSONDecodeError):
    SONG_INFO = {}


def save_song_info():
    SONG_INFO_FILE.write_text(
        json.dumps(SONG_INFO, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def split_artist_title(title):
    for separator in (" - ", " – ", " — "):
        if separator in title:
            artist, song = title.split(separator, 1)
            return artist.strip(), song.strip()
    return "نامشخص", title.strip()


def fetch_artist_bio(artist):
    if not artist or artist == "نامشخص":
        return "", ""

    for lang in ("fa", "en"):
        try:
            headers = {"User-Agent": "MyBia2LooxMusicBot/1.0"}
            search_params = urllib.parse.urlencode({
                "action": "query",
                "list": "search",
                "srsearch": artist,
                "format": "json",
            })
            search_url = f"https://{lang}.wikipedia.org/w/api.php?{search_params}"
            req = urllib.request.Request(search_url, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as response:
                result = json.loads(response.read().decode("utf-8"))

            pages = result.get("query", {}).get("search", [])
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
            extract_url = f"https://{lang}.wikipedia.org/w/api.php?{extract_params}"
            req = urllib.request.Request(extract_url, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as response:
                data = json.loads(response.read().decode("utf-8"))

            pages_data = data.get("query", {}).get("pages", {})
            for page in pages_data.values():
                bio = page.get("extract", "").strip()
                if bio:
                    link = (
                        f"https://{lang}.wikipedia.org/wiki/"
                        + urllib.parse.quote(page_title.replace(" ", "_"))
                    )
                    return bio[:2200], link
        except Exception:
            continue

    return "", ""


async def song_info_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    info_id = query.data.split(":", 1)[1]
    info = SONG_INFO.get(info_id)

    if not info:
        await query.answer("اطلاعات این آهنگ پیدا نشد.", show_alert=True)
        return

    if info.get("info_posted"):
        await query.answer("اطلاعات این آهنگ قبلاً در کانال منتشر شده است.", show_alert=True)
        return

    try:
        artist = info.get("artist", "نامشخص")
        song = info.get("song", info.get("title", ""))
        bio, bio_link = await asyncio.to_thread(fetch_artist_bio, artist)

        message = (
            f"📖 اطلاعات آهنگ\n\n"
            f"🎵 نام آهنگ: {song}\n"
            f"🎤 خواننده: {artist}\n\n"
        )

        if bio:
            message += f"📝 بیوگرافی خواننده:\n{bio}\n\n"
        else:
            message += "📝 اطلاعات بیوگرافی معتبری برای این خواننده پیدا نشد.\n\n"

        if bio_link:
            message += f"🔗 منبع اطلاعات:\n{bio_link}\n\n"

        message += (
            "❤️ همراه Bia2Lox باشید.\n"
            "توجه: متن کامل ترانه‌های دارای حق نشر بازنشر نمی‌شود."
        )

        await context.bot.send_message(
            chat_id=CHANNEL_USERNAME,
            text=message,
            disable_web_page_preview=True
        )

        info["info_posted"] = True
        save_song_info()
        await query.answer("اطلاعات آهنگ در کانال منتشر شد.")

    except Exception:
        log.exception("Song information publishing failed")
        await query.answer(
            "انتشار اطلاعات ناموفق بود. دسترسی ربات به کانال را بررسی کنید.",
            show_alert=True
        )
'''

if "SONG_INFO_FILE = Path(" not in s:
    s = s.replace(marker, marker + extra, 1)

# جایگزینی تابع انتشار آهنگ
start = s.find("async def publish_audio_button(")
end = s.find("async def cancel_audio_button(", start)

if start == -1 or end == -1:
    raise SystemExit("تابع انتشار یا لغو پیدا نشد؛ فایل تغییر نکرد.")

new_func = r'''async def publish_audio_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if str(query.from_user.id) != ADMIN_USER_ID:
        await query.message.reply_text("فقط مدیر اجازه انتشار دارد.")
        return

    data = context.user_data.get("pending_audio")
    if not data:
        await query.edit_message_text("این درخواست منقضی شده یا قبلاً انجام شده است.")
        return

    artist, song = split_artist_title(data["title"])
    info_id = uuid.uuid4().hex[:12]

    SONG_INFO[info_id] = {
        "title": data["title"],
        "artist": artist,
        "song": song,
        "info_posted": False,
    }
    save_song_info()

    caption = (
        f"🎵 {data['title']}\n\n"
        "❤️ برای آهنگ‌های بیشتر همراه Bia2Lox باشید."
    )

    info_keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "📖 متن آهنگ و بیوگرافی خواننده",
            callback_data=f"songinfo:{info_id}"
        )
    ]])

    try:
        if data["media_type"] == "voice":
            await context.bot.send_voice(
                chat_id=CHANNEL_USERNAME,
                voice=data["file_id"],
                caption=caption,
                reply_markup=info_keyboard
            )
        elif data["media_type"] == "document":
            await context.bot.send_document(
                chat_id=CHANNEL_USERNAME,
                document=data["file_id"],
                caption=caption,
                reply_markup=info_keyboard
            )
        else:
            await context.bot.send_audio(
                chat_id=CHANNEL_USERNAME,
                audio=data["file_id"],
                caption=caption,
                title=data["title"],
                reply_markup=info_keyboard
            )

        context.user_data.pop("pending_audio", None)
        await query.edit_message_text("✅ آهنگ با دکمه اطلاعات در کانال Bia2Lox منتشر شد.")

    except Exception:
        SONG_INFO.pop(info_id, None)
        save_song_info()
        log.exception("Channel publishing failed")
        await query.message.reply_text(
            "انتشار ناموفق بود. دسترسی مدیر ربات به کانال و اتصال تلگرام را بررسی کن."
        )


'''
s = s[:start] + new_func + s[end:]

# ثبت handler دکمه اطلاعات
handler_marker = 'app.add_handler(CallbackQueryHandler(publish_audio_button, pattern="^publish_audio$"))'
if handler_marker not in s:
    raise SystemExit("محل ثبت handler انتشار پیدا نشد.")

song_handler = '    app.add_handler(CallbackQueryHandler(song_info_button, pattern=r"^songinfo:[a-f0-9]+$"))'
if "CallbackQueryHandler(song_info_button" not in s:
    s = s.replace(handler_marker, handler_marker + "\n" + song_handler, 1)

p.write_text(s, encoding="utf-8")
print("تغییرات دکمه اطلاعات آهنگ با موفقیت اعمال شد.")
