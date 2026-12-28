from pathlib import Path
import re
import time
import sys

BASE = Path.home() / "MyBia2Loox" / "mybia2loox_bot"
MAIN = BASE / "main.py"

if not MAIN.exists():
    raise SystemExit("ERROR: main.py پیدا نشد.")

src = MAIN.read_text(encoding="utf-8")

required = [
    "async def handle_manual_title(",
    "async def create_30_second_preview(",
    "async def publish_audio_button(",
    "from media_transcription import transcribe_media, send_transcription_files",
    "publish_wordpress_post",
    "filters.TEXT & ~filters.COMMAND",
]

for item in required:
    if item not in src:
        raise SystemExit("نسخه فعلی main.py با این اصلاح سازگار نیست: " + item)

if "async def handle_instagram_url(" in src:
    raise SystemExit("این مسیر قبلاً نصب شده است؛ تغییری اعمال نشد.")

if "import sys" not in src:
    src = src.replace("import re\n", "import re\nimport sys\n", 1)

new_functions = r'''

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

    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "yt_dlp",
            "--no-warnings",
            "--no-playlist",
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
                process.communicate(), timeout=300
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.communicate()
            raise RuntimeError("دریافت فایل پس از ۵ دقیقه متوقف شد.")

        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace")[-900:]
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
        with ready_audio.open("rb") as audio_file:
            uploaded_message = await context.bot.send_audio(
                chat_id=int(ADMIN_USER_ID),
                audio=audio_file,
                title="MyBia2Lox extracted audio",
                performer="MyBia2Lox"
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

    except Exception as error:
        log.exception("Instagram link processing failed")
        await msg.reply_text(
            "❌ پردازش این لینک کامل نشد.\n\n"
            + str(error)[:1200]
        )

    finally:
        for path in UPLOAD_DIR.glob(f"ig_{job_id}*"):
            try:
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

'''

anchor = "\n\nasync def create_30_second_preview("
if anchor not in src:
    raise SystemExit("محل افزودن توابع پیدا نشد؛ فایل تغییر نکرد.")

src = src.replace(anchor, "\n" + new_functions + anchor, 1)

# جایگزینی تابع ورود اطلاعات دستی با روند دو مرحله‌ای
start = src.index("async def handle_manual_title(")
end = src.index("\n\nasync def handle_video(", start)

manual_handler = r'''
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
'''

src = src[:start] + manual_handler + src[end:]

# اطلاعات خواننده و آهنگ را مستقیم از پاسخ‌های مدیر بردار
old_artist = '            artist, song = split_artist_title(data["title"])'
new_artist = (
    '            artist = data.get("artist") or split_artist_title(data["title"])[0]\n'
    '            song = data.get("song") or split_artist_title(data["title"])[1]'
)

if old_artist not in src:
    raise SystemExit("بخش اطلاعات خواننده در تابع انتشار پیدا نشد؛ فایل تغییر نکرد.")

src = src.replace(old_artist, new_artist, 1)

# افزودن handler لینک اینستاگرام پیش از handlerهای فایل
audio_marker = (
    '    app.add_handler(\n'
    '        MessageHandler(\n'
    '            filters.AUDIO'
)

if audio_marker not in src:
    raise SystemExit("محل ثبت handler فایل‌ها پیدا نشد؛ فایل تغییر نکرد.")

url_handler = '''    app.add_handler(
        MessageHandler(
            filters.TEXT
            & ~filters.COMMAND
            & filters.Regex(r"https?://(?:www\\\\.|m\\\\.)?instagram\\\\.com/(?:reel|p|tv)/"),
            handle_instagram_url
        )
    )

'''

src = src.replace(audio_marker, url_handler + audio_marker, 1)

# ثبت دکمه‌های تأیید و اصلاح نام‌ها
publish_marker = (
    '    app.add_handler(\n'
    '        CallbackQueryHandler(\n'
    '            publish_audio_button,'
)

if publish_marker not in src:
    raise SystemExit("محل ثبت دکمه‌های انتشار پیدا نشد؛ فایل تغییر نکرد.")

metadata_handlers = '''    app.add_handler(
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

'''

src = src.replace(publish_marker, metadata_handlers + publish_marker, 1)

# پاک کردن وضعیت پرسش نام‌ها هنگام لغو
cancel_start = src.index("async def cancel_audio_button(")
cancel_end = src.index("\n\n# -------------------- مدیریت خطاها", cancel_start)
cancel_block = src[cancel_start:cancel_end]

cancel_block = cancel_block.replace(
    '    context.user_data.pop("pending_audio", None)',
    '    context.user_data.pop("pending_audio", None)\n'
    '    context.user_data.pop("pending_metadata_step", None)'
)

src = src[:cancel_start] + cancel_block + src[cancel_end:]

# بررسی نحوی پیش از نوشتن
compile(src, str(MAIN), "exec")

backup = MAIN.with_name(
    f"main.py.before_instagram_link_{int(time.time())}.bak"
)
backup.write_text(MAIN.read_text(encoding="utf-8"), encoding="utf-8")
MAIN.write_text(src, encoding="utf-8")

print("INSTAGRAM_LINK_FLOW_INSTALLED")
print("BACKUP:", backup.name)
print("UNCHANGED: wordpress_api.py")
print("UNCHANGED: WordPress plugins")
print("UNCHANGED: post 700 template")
