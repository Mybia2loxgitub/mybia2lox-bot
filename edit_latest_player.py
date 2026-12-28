import re
import json
import html
import requests
from datetime import datetime
from pathlib import Path

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

BLOG_ID = "8509226015936003859"

NEW_URL = (
    "https://drive.usercontent.google.com/download"
    "?id=1MTLJj3vsPsrgKXD_e_PrE_GwHow-UJpy"
    "&export=download"
)

TOKEN_FILE = Path(__file__).resolve().parent / "token.json"

def stop(message):
    raise RuntimeError(message)

print("=" * 55)
print("BIA2LOX - UPDATE LATEST POST PLAYER")
print("=" * 55)

# 1. Load existing Google authorization
credentials = Credentials.from_authorized_user_file(
    str(TOKEN_FILE),
    [
        "https://www.googleapis.com/auth/blogger",
        "https://www.googleapis.com/auth/drive.file"
    ]
)

if credentials.expired and credentials.refresh_token:
    credentials.refresh(Request())
    TOKEN_FILE.write_text(
        credentials.to_json(),
        encoding="utf-8"
    )

if not credentials.valid:
    stop("مجوز Google معتبر نیست.")

# 2. Connect using the ORIGINAL blog ID
service = build(
    "blogger",
    "v3",
    credentials=credentials,
    cache_discovery=False
)

print("\nاتصال به Blogger برقرار شد.")

# 3. Find latest published post
result = service.posts().list(
    blogId=BLOG_ID,
    status=["LIVE"],
    orderBy="PUBLISHED",
    maxResults=1
).execute()

posts = result.get("items", [])

if not posts:
    stop("هیچ پست منتشرشده‌ای پیدا نشد.")

post_id = posts[0]["id"]

# 4. Retrieve complete post
post = service.posts().get(
    blogId=BLOG_ID,
    postId=post_id
).execute()

content = post.get("content", "")

print("\nآخرین پست:")
print("عنوان:", post.get("title"))
print("لینک:", post.get("url"))

# 5. Find audio player
match = re.search(
    r"<audio\b[^>]*>.*?</audio>",
    content,
    re.I | re.S
)

if not match:
    stop("در آخرین پست پلیر صوتی پیدا نشد.")

audio_block = match.group(0)

src_match = re.search(
    r'\bsrc\s*=\s*(["\'])(.*?)\1',
    audio_block,
    re.I | re.S
)

if not src_match:
    stop("آدرس صوتی پلیر پیدا نشد.")

old_url = html.unescape(src_match.group(2))

print("\nآدرس فعلی:")
print(old_url)

# 6. Verify new audio URL before editing
print("\nآزمایش فایل صوتی...")

response = requests.get(
    NEW_URL,
    headers={"Range": "bytes=0-1023"},
    stream=True,
    timeout=60,
    allow_redirects=True
)

data = next(response.iter_content(32), b"")
content_type = response.headers.get("Content-Type", "")

print("HTTP:", response.status_code)
print("TYPE:", content_type)
print("SIGNATURE:", data[:16].hex())

valid_mp3 = (
    data[:3] == b"ID3"
    or data[:2] in (
        b"\xff\xfb",
        b"\xff\xf3",
        b"\xff\xf2"
    )
)

valid_audio = (
    response.status_code in (200, 206)
    and (
        "audio/" in content_type.lower()
        or valid_mp3
    )
)

response.close()

if not valid_audio:
    stop("فایل صوتی معتبر نیست؛ پست تغییر نکرد.")

print("فایل صوتی سالم است.")

# 7. Check whether edit is necessary
if old_url == NEW_URL:
    print("\nآدرس پلیر از قبل اصلاح شده است.")
    raise SystemExit(0)

# 8. Replace ONLY audio player URL
new_audio_block = re.sub(
    r'(\bsrc\s*=\s*)(["\']).*?\2',
    lambda m: (
        m.group(1)
        + m.group(2)
        + html.escape(NEW_URL, quote=True)
        + m.group(2)
    ),
    audio_block,
    count=1,
    flags=re.I | re.S
)

new_content = content.replace(
    audio_block,
    new_audio_block,
    1
)

if new_content == content:
    stop("تغییر پلیر انجام نشد.")

# 9. Save backup before updating
backup_file = (
    "latest_post_backup_"
    + datetime.now().strftime("%Y%m%d_%H%M%S")
    + ".json"
)

with open(backup_file, "w", encoding="utf-8") as f:
    json.dump(post, f, ensure_ascii=False, indent=2)

print("\nنسخه پشتیبان:", backup_file)

# 10. Update existing post
post["content"] = new_content

updated = service.posts().update(
    blogId=BLOG_ID,
    postId=post_id,
    body=post
).execute()

print("\n" + "=" * 55)
print("SUCCESS: LATEST POST UPDATED")
print("عنوان:", updated.get("title"))
print("لینک پست:", updated.get("url"))
print("لینک جدید پلیر:", NEW_URL)
print("نسخه پشتیبان:", backup_file)
print("=" * 55)
