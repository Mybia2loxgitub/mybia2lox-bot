from pathlib import Path
from datetime import datetime
import re, shutil, py_compile, sys

main = Path("main.py")
pipe = Path("instagram_auto_pipeline.py")
env = Path(".env")

if not all(x.is_file() for x in (main, pipe, env)):
    sys.exit("STOP: یکی از فایل‌های لازم موجود نیست.")

if not re.search(r"(?m)^ADMIN_USER_ID=\S+", env.read_text()):
    sys.exit("STOP: ADMIN_USER_ID تنظیم نشده است.")

m = main.read_text(encoding="utf-8")
p = pipe.read_text(encoding="utf-8")

# پیدا کردن دقیق دو ثبت قدیمی هندلر
url_re = re.compile(
    r"(?m)^    app\.add_handler\(\n"
    r"[ \t]*MessageHandler\([\s\S]*?"
    r"\n[ \t]*handle_instagram_url\n"
    r"[ \t]*\)\n[ \t]*\)\n"
)
link_re = re.compile(
    r"(?m)^    # لینک اینستاگرام باید قبل از handler عمومی متن بررسی شود\.\n"
    r"    app\.add_handler\(\n"
    r"[ \t]*MessageHandler\([\s\S]*?"
    r"\n[ \t]*handle_instagram_link\n"
    r"[ \t]*\)\n[ \t]*\)\n"
)

a = list(url_re.finditer(m))
b = list(link_re.finditer(m))

if len(a) != 1 or len(b) != 1:
    sys.exit(
        f"STOP: ثبت هندلرها دقیقاً مطابق انتظار نیست. "
        f"url={len(a)} link={len(b)}؛ فایل‌ها تغییر نکردند."
    )

new_block = """    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.Regex(INSTAGRAM_LINK_PATTERN),
            handle_instagram_auto_link
        )
    )
"""

# جایگزینی ثبت اول و حذف ثبت دوم
m2 = url_re.sub(new_block, m, count=1)
m2, removed = link_re.subn("", m2, count=1)

if removed != 1 or m2.count(new_block) != 1:
    sys.exit("STOP: یکپارچه‌سازی هندلر تأیید نشد.")

# پشتیبانی از آدرس‌های www و m
old_pattern = r'r"https?://(?:www\.)?instagram\.com/(?:p|reel|tv)/[A-Za-z0-9_-]+/?(?:\?[^\s]*)?"'
new_pattern = r'r"https?://(?:www\.|m\.)?instagram\.com/(?:p|reel|tv)/[A-Za-z0-9_-]+/?(?:\?[^\s]*)?"'

if m2.count(old_pattern) != 1:
    sys.exit("STOP: الگوی لینک main.py متفاوت است؛ فایل‌ها تغییر نکردند.")
m2 = m2.replace(old_pattern, new_pattern, 1)

# کاهش تعداد درخواست‌های تکراری به اینستاگرام
old_ytdlp = 'args = [exe, "--no-warnings", "--no-playlist", "--no-progress", "--socket-timeout", "80", "--retries", "5", "--fragment-retries", "5", "--extractor-retries", "5"]'
new_ytdlp = 'args = [exe, "--no-warnings", "--no-playlist", "--no-progress", "--socket-timeout", "80", "--retries", "3", "--fragment-retries", "3", "--extractor-retries", "2", "--sleep-requests", "2", "--sleep-interval", "5", "--max-sleep-interval", "10"]'

if p.count(old_ytdlp) != 1:
    sys.exit("STOP: تنظیمات yt-dlp متفاوت است؛ فایل‌ها تغییر نکردند.")
p2 = p.replace(old_ytdlp, new_ytdlp, 1)

old_re = 'INSTAGRAM_RE = re.compile(r"https?://(?:www\\.)?instagram\\.com/'
new_re = 'INSTAGRAM_RE = re.compile(r"https?://(?:www\\.|m\\.)?instagram\\.com/'

if p2.count(old_re) != 1:
    sys.exit("STOP: الگوی لینک پایپ‌لاین متفاوت است؛ فایل‌ها تغییر نکردند.")
p2 = p2.replace(old_re, new_re, 1)

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backups = [
    (main, Path(f"main.py.backup_instagram_{stamp}")),
    (pipe, Path(f"instagram_auto_pipeline.py.backup_instagram_{stamp}"))
]

try:
    for src, dst in backups:
        shutil.copy2(src, dst)

    main.write_text(m2, encoding="utf-8")
    pipe.write_text(p2, encoding="utf-8")

    py_compile.compile(str(main), doraise=True)
    py_compile.compile(str(pipe), doraise=True)

    check = main.read_text(encoding="utf-8")
    if check.count(new_block) != 1:
        raise RuntimeError("ثبت یگانه هندلر تأیید نشد.")

    print("SUCCESS: یک هندلر واحد برای لینک اینستاگرام ثبت شد.")
    print("SUCCESS: مسیر پایپ‌لاین و دیتابیس صف حفظ شد.")
    print("SUCCESS: تنظیمات مکث yt-dlp اصلاح شد.")
    print("PYTHON SYNTAX: OK")
    for _, backup in backups:
        print("BACKUP:", backup.name)
    print("توجه: تلاش مجدد زمان‌بندی‌شده هنوز پیاده‌سازی نشده است.")

except Exception as exc:
    for src, backup in backups:
        if backup.exists():
            shutil.copy2(backup, src)
    print("ROLLBACK: فایل‌های اصلی بازیابی شدند.")
    print(str(exc)[:300])
    sys.exit(1)
