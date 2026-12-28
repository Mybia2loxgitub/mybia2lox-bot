from pathlib import Path
import time

p = Path("main.py")
s = p.read_text(encoding="utf-8")

start_marker = "# MyBia2Lox Instagram pipeline handler"
end_marker = 'app.add_handler(CommandHandler("start", start))'

start = s.find(start_marker)
end = s.find(end_marker, start + 1)

if start < 0 or end < 0:
    raise SystemExit("STOP: محل Handler پیدا نشد؛ فایل تغییر نکرد.")

old_start = s.rfind("\n", 0, start) + 1
end_line = s.rfind("\n", 0, end) + 1

old_block = s[old_start:end_line]

if "handle_instagram_auto_link" not in old_block:
    raise SystemExit("STOP: Handler قدیمی تأیید نشد؛ فایل تغییر نکرد.")

bad = r'filters.Regex(r"https?://(?:www\\.|m\\.)?instagram\\.com/(?:reel|p|tv)/")'
good = r'filters.Regex(r"https?://(?:www\.|m\.)?instagram\.com/(?:reel|p|tv)/")'

if s.count(bad) != 1:
    raise SystemExit("STOP: الگوی لینک دقیقاً یک‌بار پیدا نشد؛ فایل تغییر نکرد.")

updated = s[:old_start] + s[end_line:]
updated = updated.replace(bad, good, 1)

compile(updated, str(p), "exec")

backup = p.with_name("main.py.before_repair_" + str(int(time.time())) + ".bak")
backup.write_text(s, encoding="utf-8")
p.write_text(updated, encoding="utf-8")

print("REPAIR_OK")
print("BACKUP:", backup)
