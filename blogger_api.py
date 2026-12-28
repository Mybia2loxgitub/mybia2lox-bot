from pathlib import Path
from html import escape
import re

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

BASE_DIR = Path(__file__).resolve().parent
TOKEN_FILE = BASE_DIR / "token.json"

BLOG_ID = "8509226015936003859"
BLOG_URL = "https://bia2lox.blogspot.com/"


def extract_sentences(lyrics, count=2):
    text = (lyrics or "").strip()

    if not text:
        return []

    # ابتدا جمله‌ها را با نشانه‌های پایان جمله جدا می‌کنیم.
    parts = re.split(r"(?<=[.!?؟])\s+|[\r\n]+", text)

    sentences = [
        re.sub(r"\s+", " ", part).strip(" \t-–—")
        for part in parts
        if part.strip(" \t-–—")
    ]

    # اگر متن نشانه‌گذاری نداشت، از ابتدای متن استفاده می‌کنیم.
    if not sentences:
        return []

    return sentences[:count]


def make_blog_title(filename, lyrics):
    filename = (filename or "").strip()

    artist = "نامشخص"

    for separator in (" - ", " – ", " — "):
        if separator in filename:
            possible_artist, _ = filename.split(separator, 1)
            if possible_artist.strip():
                artist = possible_artist.strip()
                break

    if artist != "نامشخص":
        sentences = extract_sentences(lyrics, 1)

        first_sentence = (
            sentences[0] if sentences
            else filename
        )

        return f"دانلود آهنگ {first_sentence} از {artist}"

    sentences = extract_sentences(lyrics, 2)

    if sentences:
        text_for_title = " ".join(sentences)
    else:
        text_for_title = filename or "آهنگ جدید"

    return f"دانلود آهنگ {text_for_title}"




def upload_preview_to_drive(preview_path):
    """آپلود فایل پیش‌نمایش در Drive و ایجاد دسترسی عمومی فقط برای خواندن."""
    preview_path = Path(preview_path)
    if not preview_path.exists() or preview_path.stat().st_size == 0:
        raise RuntimeError("فایل پیش‌نمایش برای آپلود پیدا نشد.")

    credentials = Credentials.from_authorized_user_file(
        str(TOKEN_FILE),
        [
            "https://www.googleapis.com/auth/blogger",
            "https://www.googleapis.com/auth/drive.file",
        ]
    )
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")
    if not credentials.valid:
        raise RuntimeError("مجوز Google برای Drive معتبر نیست.")

    drive = build("drive", "v3", credentials=credentials, cache_discovery=False)
    metadata = {
        "name": f"Bia2Lox_Preview_{preview_path.stem}.mp3",
        "mimeType": "audio/mpeg",
    }
    media = MediaFileUpload(
        str(preview_path),
        mimetype="audio/mpeg",
        resumable=True,
    )
    uploaded = drive.files().create(
        body=metadata,
        media_body=media,
        fields="id,name,webViewLink",
    ).execute()

    file_id = uploaded.get("id")
    if not file_id:
        raise RuntimeError("Google Drive شناسه فایل آپلودشده را برنگرداند.")

    drive.permissions().create(
        fileId=file_id,
        body={"type": "anyone", "role": "reader"},
        fields="id",
    ).execute()

    return f"https://drive.google.com/uc?export=download&id={file_id}"



def upload_cover_to_drive(cover_path):
    """آپلود کاور JPG در Google Drive با دسترسی عمومی خواندن."""
    cover_path = Path(cover_path)

    if not TOKEN_FILE.exists():
        raise RuntimeError("فایل مجوز گوگل پیدا نشد.")

    if not cover_path.exists() or cover_path.stat().st_size == 0:
        raise RuntimeError("فایل کاور برای آپلود پیدا نشد.")

    credentials = Credentials.from_authorized_user_file(
        str(TOKEN_FILE),
        [
            "https://www.googleapis.com/auth/blogger",
            "https://www.googleapis.com/auth/drive.file",
        ]
    )

    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        TOKEN_FILE.write_text(
            credentials.to_json(),
            encoding="utf-8"
        )

    if not credentials.valid:
        raise RuntimeError("مجوز Google برای آپلود کاور معتبر نیست.")

    drive = build(
        "drive",
        "v3",
        credentials=credentials,
        cache_discovery=False
    )

    metadata = {
        "name": f"Bia2Lox_Cover_{cover_path.stem}.jpg",
        "mimeType": "image/jpeg",
    }

    media = MediaFileUpload(
        str(cover_path),
        mimetype="image/jpeg",
        resumable=True,
    )

    uploaded = drive.files().create(
        body=metadata,
        media_body=media,
        fields="id,name,webViewLink",
    ).execute()

    file_id = uploaded.get("id")
    if not file_id:
        raise RuntimeError("Google Drive شناسه کاور را برنگرداند.")

    drive.permissions().create(
        fileId=file_id,
        body={"type": "anyone", "role": "reader"},
        fields="id",
    ).execute()

    return f"https://drive.google.com/uc?export=view&id={file_id}"


def publish_blog_post(
    title,
    channel_url,
    category="موسیقی",
    lyrics="",
    preview_url="",
    cover_url=""
):
    if not TOKEN_FILE.exists():
        raise RuntimeError("فایل مجوز گوگل پیدا نشد.")

    credentials = Credentials.from_authorized_user_file(
        str(TOKEN_FILE),
        ["https://www.googleapis.com/auth/blogger", "https://www.googleapis.com/auth/drive.file"]
    )

    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        TOKEN_FILE.write_text(
            credentials.to_json(),
            encoding="utf-8"
        )

    if not credentials.valid:
        raise RuntimeError(
            "مجوز گوگل معتبر نیست؛ باید دوباره وارد حساب شوی."
        )

    service = build(
        "blogger",
        "v3",
        credentials=credentials,
        cache_discovery=False
    )

    # عنوان وبلاگ باید دقیقاً همان عنوان دستی مدیر باشد.
    post_title = (title or "").strip()
    if not post_title:
        raise ValueError("عنوان دستی پست خالی است؛ انتشار متوقف شد.")

    safe_title = escape(post_title)
    safe_url = escape(channel_url or "", quote=True)
    safe_category = escape(category or "موسیقی")

    cover_html = ""
    if cover_url:
        safe_cover_url = escape(cover_url, quote=True)
        safe_blog_url = escape(BLOG_URL, quote=True)
        cover_html = (
            '<div style="text-align:center;margin:18px auto">'
            f'<a href="{safe_blog_url}" target="_blank">'
            f'<img src="{safe_cover_url}" '
            'alt="Bia2Lox music cover" '
            'style="display:block;width:100%;max-width:1200px;'
            'height:auto;margin:auto;border-radius:8px" />'
            '</a></div><hr>'
        )


    channel_link_html = (
        f'<p><a href="{safe_url}" target="_blank">'
        '🎧 دریافت و پخش آهنگ در کانال تلگرام Bia2Lox</a></p>'
        if channel_url
        else '<p>این آهنگ در وبلاگ Bia2Lox منتشر شده است.</p>'
    )

    preview_html = ""
    if preview_url:
        safe_preview_url = escape(preview_url, quote=True)
        preview_html = (
            '<h3>🎧 پیش‌نمایش آهنگ</h3>'
            '<p>پخش ۳۰ ثانیه اول آهنگ:</p>'
            '<audio controls preload="metadata" '
            'style="width:100%;max-width:520px" '
            f'src="{safe_preview_url}">'
            'مرورگر شما از پخش صوت پشتیبانی نمی‌کند.'
            '</audio><hr>'
        )

    lyrics_html = ""

    if lyrics and lyrics.strip():
        lyrics_html = (
            '<hr><h3>متن کامل آهنگ</h3>'
            '<div dir="rtl" style="white-space:pre-wrap;'
            'text-align:right;font-family:tahoma;line-height:2">'
            + escape(lyrics).replace("\n", "<br>")
            + "</div>"
        )

    content = f"""
    <div dir="rtl" style="text-align:right;font-family:tahoma;line-height:2">
        {cover_html}
        <h2>🎵 {safe_title}</h2>
        <p>{safe_title}</p>
        <p>دسته‌بندی: {safe_category}</p>
        {preview_html}
        {channel_link_html}
        {lyrics_html}
        <hr>
        <p>❤️ همراه Bia2Lox باشید.</p>
        <p><a href="https://t.me/bia2lox">کانال تلگرام Bia2Lox</a></p>
    </div>
    """

    result = service.posts().insert(
        blogId=BLOG_ID,
        body={
            "title": post_title,
            "content": content,
            "labels": [category or "موسیقی", "Bia2Lox", "موزیک"]
        },
        isDraft=False
    ).execute()

    return result.get("url", BLOG_URL)
