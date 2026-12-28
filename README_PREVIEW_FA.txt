اصلاح MyBia2Loox: عنوان دستی + پیش‌نمایش ۳۰ ثانیه‌ای

این بسته بر پایه نسخه عنوان دستی ساخته شده و قابلیت Google Drive را نیز فعال می‌کند:
- دریافت عنوان فقط از کپشن فایل یا پیام متنی بعد از فایل
- ساخت خودکار MP3 از ۳۰ ثانیه اول فایل صوتی/ویدئویی
- آپلود پیش‌نمایش در Google Drive و تنظیم دسترسی anyone/reader
- قرار دادن پلیر HTML5 در پست Blogger
- حفظ فایل کامل در کانال تلگرام و لینک پست کانال در وبلاگ

پیش‌نیازها:
- ffmpeg در Termux نصب و در PATH باشد (برای متن‌نگاری هم لازم است).
- token.json فعلی باید با هر دو مجوز Blogger و drive.file صادر شده باشد.
- این بسته token.json، .env یا client_secret.json را جایگزین نمی‌کند.

نصب:
cd ~/MyBia2Loox/mybia2loox_bot
cp main.py main.py.before_preview.bak
cp blogger_api.py blogger_api.py.before_preview.bak
unzip -o ~/storage/downloads/MyBia2Loox_30sec_preview.zip -d .
python -m py_compile main.py blogger_api.py
python main.py

در صورت خطای insufficientPermissions یا invalid_scope، لازم است OAuth را دوباره با مجوزهای Blogger و drive.file صادر کنید.
