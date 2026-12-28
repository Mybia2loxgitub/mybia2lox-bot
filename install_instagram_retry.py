from pathlib import Path
from datetime import datetime
import shutil
import re
import sys

main_path = Path("main.py")
pipe_path = Path("instagram_auto_pipeline.py")

main = main_path.read_text(encoding="utf-8")
pipe = pipe_path.read_text(encoding="utf-8")

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
shutil.copy2(main_path, f"main.py.backup_retry_{stamp}")
shutil.copy2(pipe_path, f"instagram_auto_pipeline.py.backup_retry_{stamp}")

# پذیرش لینک‌های www و m
old_host = '{"instagram.com", "www.instagram.com"}'
new_host = '{"instagram.com", "www.instagram.com", "m.instagram.com"}'
if old_host in pipe:
    pipe = pipe.replace(old_host, new_host, 1)
elif new_host not in pipe:
    raise SystemExit("STOP: محل اعتبارسنجی دامنه پیدا نشد.")

# افزودن پردازشگر زمان‌بندی‌شده قبل از handler اصلی
marker = "async def handle_instagram_auto_link(update, context) -> None:"
if marker not in pipe:
    raise SystemExit("STOP: محل handler پیدا نشد.")

retry_code = r'''
class _RetryUser:
    def __init__(self, user_id):
        self.id = int(user_id)


class _RetryUpdate:
    def __init__(self, url, user_id, message):
        self.effective_user = _RetryUser(user_id)
        self.effective_message = _RetryMessage(url, user_id, message)


class _RetryMessage:
    def __init__(self, url, user_id, message):
        self.text = url
        self.caption = None
        self.chat_id = int(user_id)
        self.message_id = message.message_id
        self._bot = None

    async def reply_text(self, text, **kwargs):
        sent = await self._bot.send_message(chat_id=self.chat_id, text=text, **kwargs)
        return sent


async def retry_queued_instagram_jobs(context) -> None:
    """Retry queued jobs with bounded exponential backoff."""
    admin_id = os.getenv("ADMIN_USER_ID", "").strip()
    if not admin_id:
        LOG.error("Instagram retry skipped: ADMIN_USER_ID is not configured.")
        return

    now = int(time.time())
    try:
        with _db() as conn:
            # Recover jobs left in retrying after an interrupted process.
            conn.execute(
                "UPDATE jobs SET status='queued', updated_at=? "
                "WHERE status='retrying' AND updated_at < ?",
                (now, now - 1800),
            )
            rows = conn.execute(
                "SELECT shortcode, url, attempts, updated_at FROM jobs "
                "WHERE status='queued' ORDER BY updated_at ASC LIMIT 20"
            ).fetchall()

        processed = 0
        for shortcode, url, attempts, updated_at in rows:
            # 1, 2, 4, 8... minutes; capped at 60 minutes.
            delay = min(60 * (2 ** min(max(int(attempts or 1) - 2, 0), 6)), 3600)
            if now < int(updated_at or 0) + delay:
                continue

            with _db() as conn:
                cur = conn.execute(
                    "UPDATE jobs SET status='retrying', updated_at=? "
                    "WHERE shortcode=? AND status='queued' AND updated_at=?",
                    (now, shortcode, updated_at),
                )
                if cur.rowcount != 1:
                    continue

            try:
                sent = await context.bot.send_message(
                    chat_id=int(admin_id),
                    text=f"🔁 تلاش مجدد خودکار برای لینک صف: {shortcode}",
                )
                msg = _RetryMessage(url, int(admin_id), sent)
                msg._bot = context.bot
                fake_update = _RetryUpdate(url, admin_id, sent)
                fake_update.effective_message = msg
                await handle_instagram_auto_link(fake_update, context)
                processed += 1
            except Exception:
                LOG.exception("Automatic retry failed for %s", shortcode)
                with _db() as conn:
                    conn.execute(
                        "UPDATE jobs SET status='queued', detail=?, updated_at=? "
                        "WHERE shortcode=? AND status='retrying'",
                        ("Retry scheduler error; see bot log.", int(time.time()), shortcode),
                    )

            if processed >= 2:
                break

    except Exception:
        LOG.exception("Instagram retry scheduler encountered an error")


'''
if "async def retry_queued_instagram_jobs(context)" not in pipe:
    pipe = pipe.replace(marker, retry_code + marker, 1)

# Import scheduler in main.py
old_import = "from instagram_auto_pipeline import handle_instagram_auto_link"
new_import = (
    "from instagram_auto_pipeline import "
    "handle_instagram_auto_link, retry_queued_instagram_jobs"
)
if old_import in main:
    main = main.replace(old_import, new_import, 1)
elif "retry_queued_instagram_jobs" not in main:
    raise SystemExit("STOP: import اصلی pipeline پیدا نشد.")

# Register repeating job after Application build
build_marker = "        .build()\n    )"
if "run_repeating(retry_queued_instagram_jobs" not in main:
    if build_marker not in main:
        raise SystemExit("STOP: محل ساخت Application پیدا نشد.")
    main = main.replace(
        build_marker,
        build_marker + (
            "\n\n    if app.job_queue is None:\n"
            "        raise RuntimeError('Telegram JobQueue is unavailable')\n"
            "    app.job_queue.run_repeating(\n"
            "        retry_queued_instagram_jobs,\n"
            "        interval=60,\n"
            "        first=30,\n"
            "        name='instagram-queued-retry',\n"
            "    )"
        ),
        1,
    )

pipe_path.write_text(pipe, encoding="utf-8")
main_path.write_text(main, encoding="utf-8")

import py_compile
py_compile.compile(str(pipe_path), doraise=True)
py_compile.compile(str(main_path), doraise=True)

print("SUCCESS: صف تلاش مجدد زمان‌بندی شد.")
print("SUCCESS: پشتیبانی از m.instagram.com اصلاح شد.")
print("SUCCESS: هر دو فایل از نظر سینتکس سالم هستند.")
print("BACKUPS:", f"main.py.backup_retry_{stamp}",
      f"instagram_auto_pipeline.py.backup_retry_{stamp}")
