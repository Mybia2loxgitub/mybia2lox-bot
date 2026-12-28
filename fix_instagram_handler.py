from pathlib import Path
import time

p = Path("main.py")
s = p.read_text(encoding="utf-8")

start_marker = "# MyBia2Lox Instagram pipeline handler"
end_marker = '    app.add_handler(CommandHandler("start", start))'

start = s.find(start_marker)
end = s.find(end_marker, start + 1)

if start < 0 or end < 0:
    raise SystemExit("STOP: محل Handler قدیمی پیدا نشد؛ فایل تغییر نکرد.")

old_block = s[start:end]
if "handle_instagram_auto_link" not in old_block:
    raise SystemExit("STOP: محتوای Handler قدیمی مطابق انتظار نیست؛ فایل تغییر نکرد.")

bad_pattern = r'filters.Regex(r"https?://(?:www\\.|m\\.)?instagram\\.com/(?:reel|p|tv)/")'
good_pattern = r'filters.Regex(r"https?://(?:www\.|m\.)?instagram\.com/(?:reel|p|tv)/")'

if s.count(bad_pattern) != 1:
    raise SystemExit("STOP: الگوی اشتباه دقیقاً یک‌بار پیدا نشد؛ فایل تغییر نکرد.")

updated = s[:start] + s[end:]
updated = updated.replace(bad_pattern, good_pattern, 1)

compile(updated, str(p), "exec")

backup = p.with_name(f"main.py.before_handler_fix_{int(time.time())}.bak")
backup.write_text(s, encoding="utf-8")
p.write_text(updated, encoding="utf-8")

print("INSTAGRAM_HANDLER_FIX_OK")
print("BACKUP:", backup)
print("Old handler registration removed; old pipeline file preserved.")
print("New Instagram URL regex corrected.")
