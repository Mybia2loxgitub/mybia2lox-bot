import os
import html
import mimetypes
import re
from pathlib import Path

import requests


def _config():
    url = os.getenv("WP_URL", "").strip().rstrip("/")
    username = os.getenv("WP_USERNAME", "").strip()
    password = os.getenv("WP_APP_PASSWORD", "").replace(" ", "").strip()

    if not all((url, username, password)):
        raise RuntimeError(
            "تنظیمات وردپرس ناقص است؛ WP_URL و WP_USERNAME و WP_APP_PASSWORD را بررسی کن."
        )

    return url, (username, password)


def _upload_media(file_path, title, return_details=False):
    url, auth = _config()
    path = Path(file_path)

    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"فایل رسانه پیدا نشد: {path}")

    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    endpoint = f"{url}/wp-json/wp/v2/media"

    with path.open("rb") as file:
        response = requests.post(
            endpoint,
            auth=auth,
            files={"file": (path.name, file, mime)},
            data={"title": title},
            timeout=180,
        )

    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"آپلود رسانه وردپرس ناموفق بود: HTTP {response.status_code} - "
            f"{response.text[:1200]}"
        )

    result = response.json()
    media_url = result.get("source_url")

    if not media_url:
        raise RuntimeError("وردپرس آدرس فایل آپلودشده را برنگرداند.")

    if return_details:
        return {"url": media_url, "id": int(result.get("id") or 0)}
    return media_url
def upload_preview_to_wordpress(preview_path):
    return _upload_media(preview_path, "Bia2Lox Audio Preview")


def upload_cover_to_wordpress(cover_path):
    return _upload_media(cover_path, "Bia2Lox Music Cover")

def upload_cover_details_to_wordpress(cover_path):
    return _upload_media(cover_path, "Bia2Lox Music Cover", return_details=True)


def _latinize(value):
    table = {
        "ا":"a","آ":"a","ب":"b","پ":"p","ت":"t","ث":"s","ج":"j",
        "چ":"ch","ح":"h","خ":"kh","د":"d","ذ":"z","ر":"r","ز":"z",
        "ژ":"zh","س":"s","ش":"sh","ص":"s","ض":"z","ط":"t","ظ":"z",
        "ع":"","غ":"gh","ف":"f","ق":"gh","ک":"k","ك":"k","گ":"g",
        "ل":"l","م":"m","ن":"n","و":"o","ه":"h","ی":"i","ي":"i",
        "ئ":"i","ؤ":"o","ء":"","ۀ":"e","‌":" ","َ":"","ِ":"","ُ":"",
        "ّ":"","ً":"","ٌ":"","ٍ":"","ـ":"",
    }
    text = "".join(table.get(ch, ch) for ch in str(value or "").lower())
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip().title()


def _get_or_create_term(url, auth, taxonomy, name):
    name = str(name or "").strip()
    if not name:
        return 0
    endpoint = f"{url}/wp-json/wp/v2/{taxonomy}"
    try:
        r = requests.get(
            endpoint, auth=auth,
            params={"search": name, "per_page": 100, "_fields": "id,name"},
            timeout=(10, 30),
        )
        if r.status_code == 200:
            exact = next(
                (x for x in r.json()
                 if str(x.get("name", "")).casefold() == name.casefold()),
                None,
            )
            if exact:
                return int(exact.get("id") or 0)

        r = requests.post(
            endpoint, auth=auth, json={"name": name}, timeout=(10, 30)
        )
        if r.status_code in (200, 201):
            return int(r.json().get("id") or 0)

        # WordPress may report term_exists when the term was created by
        # another request or when the search endpoint did not return it.
        try:
            payload = r.json()
            existing_id = int(
                payload.get("data", {}).get("term_id")
                or payload.get("data", {}).get("resource_id")
                or 0
            )
            if existing_id:
                return existing_id
        except (ValueError, TypeError, AttributeError):
            pass

        # Re-query once after creation/conflict so artist categories are not
        # silently omitted from the published post.
        retry = requests.get(
            endpoint, auth=auth,
            params={"search": name, "per_page": 100, "_fields": "id,name"},
            timeout=(10, 30),
        )
        if retry.status_code == 200:
            exact = next(
                (x for x in retry.json()
                 if str(x.get("name", "")).casefold() == name.casefold()),
                None,
            )
            if exact:
                return int(exact.get("id") or 0)
        return 0
    except Exception:
        return 0


def publish_wordpress_post(
    title, channel_url, category="موسیقی", lyrics="",
    preview_url="", cover_url="", source_shortcode="",
    cover_media_id=0, artist="", song_name="",
):
    url, auth = _config()
    post_slug = (
        "mybia2lox-ig-" +
        re.sub(r"[^A-Za-z0-9_-]", "", str(source_shortcode))
    ) if source_shortcode else ""

    if post_slug:
        check = requests.get(
            f"{url}/wp-json/wp/v2/posts",
            auth=auth,
            params={"slug": post_slug, "_fields": "link"},
            timeout=(15, 60),
        )
        if check.status_code != 200:
            raise RuntimeError(
                f"بررسی پست قبلی وردپرس ناموفق بود: HTTP {check.status_code}"
            )
        found = check.json()
        if isinstance(found, list) and found and found[0].get("link"):
            return found[0]["link"]

    lyrics = str(lyrics or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    lyrics_unverified = lyrics == "متن ترانه هنوز تأیید نشده است"
    lyric_lines = [line.strip() for line in lyrics.splitlines() if line.strip()]
    placeholder_lines = {
        "موسیقی", "متن ترانه", "متن آهنگ", "ناموجود",
        "متن ترانه در دسترس نیست", "متن ترانه هنوز تأیید نشده است",
    }
    while lyric_lines and lyric_lines[0].casefold() in placeholder_lines:
        lyric_lines.pop(0)
    while lyric_lines and lyric_lines[-1].casefold() in placeholder_lines:
        lyric_lines.pop()
    lyrics = "\n".join(lyric_lines).strip()
    lyrics = re.sub(r"^(?:موسیقی)\s+", "", lyrics).strip()
    lyrics = re.sub(r"\s+(?:موسیقی)$", "", lyrics).strip()
    lyric_words = re.findall(r"[\u0600-\u06FF]+", lyrics)
    normalized_lyrics = re.sub(r"[\W_]+", "", lyrics, flags=re.UNICODE)
    normalized_lyrics = normalized_lyrics.replace("\u200c", "").casefold()
    placeholder_lyrics = {
        "موسیقی", "متنترانه", "متنآهنگ", "متنترانهدر‌دسترسنیست",
        "متنترانههنوزتأییدنشدهاست", "ناموجود"
    }
    if not lyrics_unverified and (
        not lyrics
        or normalized_lyrics in placeholder_lyrics
        or not re.search(r"[\u0600-\u06FF]", lyrics)
        or len(lyric_words) < 2
        or len(set(lyric_words)) < 2
        or sum(map(len, lyric_words)) < 8
    ):
        raise ValueError(
            "متن ترانه خالی یا نامعتبر است؛ پست سایت بدون متن فارسی منتشر نمی‌شود."
        )

    post_title = (title or "").strip()
    if not post_title:
        raise ValueError("عنوان پست خالی است؛ انتشار متوقف شد.")

    artist_name = (artist or "").strip()
    song = (song_name or "").strip()
    if not song:
        song = re.sub(r"^\s*دانلود\s+آهنگ\s+", "", post_title)
        if artist_name:
            song = re.sub(
                r"\s+از\s+" + re.escape(artist_name) + r"\s*$",
                "", song
            ).strip()

    en_artist = _latinize(artist_name)
    en_song = _latinize(song)
    safe_title = html.escape(post_title)
    telegram = "https://t.me/bia2lox"
    safe_telegram = html.escape(telegram, quote=True)
    safe_preview = html.escape(preview_url or "", quote=True)
    safe_cover = html.escape(cover_url or "", quote=True)

    preview_html = ""
    if safe_preview:
        player_title = html.escape(
            f"{song} - {artist_name}" if artist_name else song,
            quote=True,
        )
        preview_html = (
            '<h3>🎧 پیش‌نمایش آهنگ</h3>'
            '<p style="display:inline-block;margin:4px 0 12px;padding:7px 13px;'
            'border-radius:9px;background:#e8f3ff;color:#123b63;'
            'border:1px solid #b8d7f2;font-weight:bold">'
            '۳۰ ثانیه اول آهنگ:</p>'
            f'<div dir="ltr">[sonaar_audioplayer feed="{safe_preview}" '
            f'feed_title="{player_title}" '
            'player_layout="skin_float_tracklist" show_playlist="false"]</div>'
        )

    rows = []
    if en_artist:
        rows.append(f"<p><strong>Artist:</strong> {html.escape(en_artist)}</p>")
    if en_song:
        rows.append(f"<p><strong>Song:</strong> {html.escape(en_song)}</p>")
    if en_artist and en_song:
        rows.append(
            f"<p><strong>Full title:</strong> "
            f"{html.escape(en_song + ' by ' + en_artist)}</p>"
        )

    english_card = ""
    if rows:
        english_card = (
            '<div dir="ltr" style="text-align:left;background:#f3f5f8;'
            'border:1px solid #dce2ea;border-radius:12px;padding:12px 16px;'
            'margin:16px 0;font-family:Arial,sans-serif;line-height:1.8">'
            + "".join(rows) + '</div>'
        )

    cta = (
        '<div style="margin:22px 0;padding:22px 16px;text-align:center;'
        'border-radius:18px;background:linear-gradient(135deg,#101a35,#263e69);'
        'color:#fff;font-family:tahoma;box-shadow:0 8px 24px rgba(0,0,0,.18)">'
        '<h3 style="color:#fff;margin:0 0 8px">🎧 دریافت نسخه کامل آهنگ</h3>'
        '<p style="color:#e5eaf5;margin:0 0 18px">'
        'برای دریافت و شنیدن نسخه کامل، وارد کانال تلگرام ما شوید.</p>'
        f'<a href="{safe_telegram}" target="_blank" rel="noopener" '
        'style="display:inline-block;padding:13px 25px;border-radius:30px;'
        'background:linear-gradient(135deg,#229ed9,#1676c5);color:#fff;'
        'font-weight:bold;text-decoration:none;font-size:15px">'
        'ورود به کانال و دریافت آهنگ ➜</a></div>'
    )

    lyrics_html = ""
    if lyrics_unverified:
        lyrics_html = (
            '<h3 style="margin:22px 0 12px">متن ترانه</h3>'
            '<div dir="rtl" style="background:linear-gradient(135deg,#111827,#273449);'
            'border:1px solid rgba(255,255,255,.32);border-radius:16px;'
            'padding:20px;color:#fff;text-align:right;font-family:tahoma;line-height:2">'
            'متن ترانه پس از بررسی دقیق به این صفحه اضافه خواهد شد.'
            '</div>'
        )
    elif lyrics and lyrics.strip():
        bg = (
            f"background-image:linear-gradient(rgba(8,12,25,.86),"
            f"rgba(8,12,25,.91)),url('{safe_cover}');"
            if safe_cover else
            "background:linear-gradient(135deg,#111827,#273449);"
        )
        lyrics_html = (
            '<h3 style="margin:22px 0 12px">متن کامل آهنگ</h3>'
            f'<div dir="rtl" style="{bg}background-size:cover;'
            'background-position:center;border:1px solid rgba(255,255,255,.32);'
            'border-radius:16px;padding:26px 20px;'
            'background-color:#101827;color:#fff;text-align:right;'
            'font-family:tahoma;font-size:17px;font-weight:500;line-height:2.35;'
            'text-shadow:0 1px 3px rgba(0,0,0,.95);'
            'box-shadow:0 8px 24px rgba(0,0,0,.22);white-space:pre-wrap">'
            + html.escape(lyrics).replace("\n", "<br>")
            + '</div>'
        )

    content = f"""
    <div dir="rtl" style="text-align:right;font-family:tahoma;line-height:2">
      <h2>🎵 {safe_title}</h2>
      {english_card}
      {preview_html}
      {cta}
      {lyrics_html}
      <hr>
      <p>❤️ همراه Bia2Lox باشید.</p>
      <p><a href="{safe_telegram}" target="_blank" rel="noopener">
      کانال تلگرام Bia2Lox</a></p>
    </div>
    """

    category_ids = []
    if artist_name:
        cid = _get_or_create_term(url, auth, "categories", artist_name)
        if cid:
            category_ids.append(cid)

    tag_ids = []
    seen = set()
    for name in (artist_name, song, en_artist, en_song):
        name = str(name or "").strip()
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        tid = _get_or_create_term(url, auth, "tags", name)
        if tid and tid not in tag_ids:
            tag_ids.append(tid)

    payload = {
        "title": post_title,
        "content": content,
        "status": "publish",
        **({"slug": post_slug} if post_slug else {}),
    }

    try:
        media_id = int(cover_media_id or 0)
    except (TypeError, ValueError):
        media_id = 0

    if media_id > 0:
        payload["featured_media"] = media_id
    if category_ids:
        payload["categories"] = category_ids
    if tag_ids:
        payload["tags"] = tag_ids

    response = requests.post(
        f"{url}/wp-json/wp/v2/posts",
        auth=auth, json=payload, timeout=180,
    )
    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"انتشار وردپرس ناموفق بود: HTTP {response.status_code} - "
            f"{response.text[:1500]}"
        )
    result = response.json()
    link = result.get("link")
    if not link:
        raise RuntimeError("وردپرس لینک پست منتشرشده را برنگرداند.")
    return link
