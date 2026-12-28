from pathlib import Path
import re

p = Path("main.py")
s = p.read_text(encoding="utf-8")

# حذف دسته‌بندی و مدت از متن پیش‌نمایش
s = s.replace(
    '''        caption = (
            f"🎵 {title}\\n"
            f"🎤 دسته‌بندی: {category}\\n"
            f"⏱ مدت: {duration_text}\\n\\n"
            "آیا این آهنگ در کانال Bia2Lox منتشر شود؟"
        )''',
    '''        caption = (
            f"🎵 {title}\\n\\n"
            "آیا این آهنگ در کانال Bia2Lox منتشر شود؟"
        )'''
)

p.write_text(s, encoding="utf-8")
print("تغییر متن پیش‌نمایش انجام شد.")
