from pathlib import Path

p = Path("main.py")
s = p.read_text(encoding="utf-8")

# اصلاح پاسخ دکمه اطلاعات آهنگ
start = s.find("async def song_info_button(")
end = s.find("\nasync def ", start + 10)

if start == -1 or end == -1:
    raise SystemExit("تابع اطلاعات آهنگ پیدا نشد.")

new_func = '''async def song_info_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    info_id = query.data.split(":", 1)[1]
    info = SONG_INFO.get(info_id)

    if not info:
        await query.answer("اطلاعات این آهنگ پیدا نشد.", show_alert=True)
        return

    if info.get("info_posted"):
        await query.answer("اطلاعات این آهنگ قبلاً منتشر شده است.", show_alert=True)
        return

    try:
        artist = info.get("artist", "نامشخص")
        song = info.get("song", info.get("title", ""))
        bio, bio_link = await asyncio.to_thread(fetch_artist_bio, artist)

        message = (
            f"📖 اطلاعات آهنگ\\\\n\\\\n"
            f"🎵 نام آهنگ: {song}\\\\n"
            f"🎤 خواننده: {artist}\\\\n\\\\n"
        )

        if bio:
            message += f"📝 بیوگرافی خواننده:\\\\n{bio}\\\\n\\\\n"
        else:
            message += "📝 اطلاعات بیوگرافی معتبری پیدا نشد.\\\\n\\\\n"

        if bio_link:
            message += f"🔗 منبع اطلاعات:\\\\n{bio_link}\\\\n\\\\n"

        message += (
            "❤️ همراه Bia2Lox باشید.\\\\n"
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

s = s[:start] + new_func + s[end:]

# حذف دسته‌بندی و مدت از پیش‌نمایش مدیر
handle_start = s.find("async def handle_audio(")
if handle_start == -1:
    raise SystemExit("تابع دریافت آهنگ پیدا نشد.")

cap_start = s.find("    caption = (", handle_start)
key_start = s.find("    keyboard = ", cap_start)

if cap_start == -1 or key_start == -1:
    raise SystemExit("بخش کپشن پیش‌نمایش پیدا نشد.")

new_caption = '''    caption = (
        f"🎵 {title}\\\\n\\\\n"
        "آیا این آهنگ در کانال Bia2Lox منتشر شود؟"
    )

'''
s = s[:cap_start] + new_caption + s[key_start:]

p.write_text(s, encoding="utf-8")
print("اصلاح کپشن و پاسخ دکمه انجام شد.")
