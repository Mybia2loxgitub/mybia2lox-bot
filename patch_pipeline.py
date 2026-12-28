from pathlib import Path
import re, time

p = Path("instagram_auto_pipeline.py")
w = Path("wordpress_api.py")
s = p.read_text(encoding="utf-8")
t = w.read_text(encoding="utf-8")

def replace_once(src, old, new, label):
    if src.count(old) != 1:
        raise SystemExit("توقف؛ الگوی مورد انتظار پیدا نشد: " + label)
    return src.replace(old, new, 1)

# استفاده مجدد از فایل دانلودشده
s = replace_once(s,
'''    base = _yt_dlp_base()
    metadata = json.loads(_run(*(base + ["--dump-single-json", url]), timeout=180))
    template = str(folder / "source.%(ext)s")
    _run(*(base + [
        "--format", "best[ext=mp4]/best",
        "--output", template,
        url
    ]), timeout=900)
''',
'''    metadata_file = folder / "metadata.json"
    metadata = {}
    if metadata_file.is_file():
        try:
            metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        except Exception:
            metadata = {}
    base = _yt_dlp_base()
    if not metadata:
        metadata = json.loads(_run(*(base + ["--dump-single-json", url]), timeout=180))
        metadata_file.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    existing = [f for f in folder.glob("source.*") if f.is_file() and f.stat().st_size > 20000]
    if existing:
        return max(existing, key=lambda f: f.stat().st_size), metadata
    template = str(folder / "source.%(ext)s")
    _run(*(base + ["--format", "best[ext=mp4]/best", "--output", template, url]), timeout=900)
''', "دانلود")

# استفاده مجدد از صدا
s = replace_once(s,
'''def _extract_audio(video_path: Path, audio_path: Path) -> None:
    _run("ffmpeg",''',
'''def _extract_audio(video_path: Path, audio_path: Path) -> None:
    if audio_path.is_file() and audio_path.stat().st_size > 1000:
        return
    _run("ffmpeg",''', "استخراج صدا")

# استفاده مجدد از متن Whisper
s = replace_once(s,
'''def _whisper_medium_transcribe(audio_path: Path) -> str:
    """Transcribe Persian lyrics locally with whisper.cpp Medium."""
    whisper =''',
'''def _whisper_medium_transcribe(audio_path: Path) -> str:
    """Transcribe Persian lyrics locally with whisper.cpp Medium."""
    cached = audio_path.parent / "lyrics_whisper_medium.txt"
    if cached.is_file() and cached.stat().st_size:
        lyrics = cached.read_text(encoding="utf-8", errors="replace").strip()
        if lyrics:
            (audio_path.parent / "lyrics.txt").write_text(lyrics + "\\\\n", encoding="utf-8")
            return lyrics
    whisper =''', "متن ترانه")

# استفاده مجدد از پیش‌نمایش
s = replace_once(s,
'''def _make_preview(video_path: Path, preview_path: Path) -> None:
    _run("ffmpeg",''',
'''def _make_preview(video_path: Path, preview_path: Path) -> None:
    if preview_path.is_file() and preview_path.stat().st_size > 1000:
        return
    _run("ffmpeg",''', "پیش‌نمایش")

# کاور محلی بدون نوشته برای زمان قطعی سرویس کاور
anchor = "async def handle_instagram_auto_link"
helper = '''def _local_cover(path: Path) -> str:
    from PIL import Image, ImageDraw, ImageFilter
    im = Image.new("RGB", (900, 900))
    pix = im.load()
    for y in range(900):
        for x in range(900):
            glow = max(0, 1 - (((x-650)**2 + (y-250)**2)**0.5)/850)
            v = int(12 + glow*35)
            pix[x,y] = (v+7, v, v+12)
    layer = Image.new("RGBA", im.size, (0,0,0,0))
    d = ImageDraw.Draw(layer)
    d.ellipse((170,160,760,750), outline=(190,170,190,55), width=3)
    d.ellipse((260,250,670,660), outline=(190,170,190,30), width=2)
    im = Image.alpha_composite(im.convert("RGBA"), layer.filter(ImageFilter.GaussianBlur(2))).convert("RGB")
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "JPEG", quality=88)
    return str(path)


'''
if s.count(anchor) != 1:
    raise SystemExit("توقف؛ محل افزودن کاور پیدا نشد.")
s = s.replace(anchor, helper + anchor, 1)

old = '''        from cloudflare_cover import generate_song_cover
        from wordpress_api import publish_wordpress_post, upload_preview_to_wordpress, upload_cover_to_wordpress
        cover_path = await asyncio.to_thread(generate_song_cover, title, lyrics, category)
        if not cover_path or not Path(cover_path).is_file():
            raise RuntimeError("فایل کاور ساخته نشد.")
        preview_url = await asyncio.to_thread(upload_preview_to_wordpress, str(preview_path))
        cover_url = await asyncio.to_thread(upload_cover_to_wordpress, str(cover_path))
        if not preview_url:
            raise RuntimeError("آپلود پیش‌نمایش در وردپرس آدرس برنگرداند.")
        post_url = await asyncio.to_thread(publish_wordpress_post, title, url, category, lyrics, preview_url, cover_url or "")
'''
new = '''        from cloudflare_cover import generate_song_cover
        from wordpress_api import publish_wordpress_post, upload_preview_to_wordpress, upload_cover_to_wordpress
        cover_path = job_dir / "cover.jpg"
        if not cover_path.is_file():
            try:
                made = await asyncio.to_thread(generate_song_cover, title, lyrics, category)
                if made and Path(made).is_file():
                    shutil.copy2(made, cover_path)
                else:
                    raise RuntimeError("کاور آنلاین آماده نشد")
            except Exception as err:
                LOG.warning("استفاده از کاور محلی برای %s: %s", shortcode, err)
                await asyncio.to_thread(_local_cover, cover_path)

        preview_cache = job_dir / "preview_url.txt"
        preview_url = preview_cache.read_text().strip() if preview_cache.is_file() else ""
        if not preview_url:
            preview_url = await asyncio.to_thread(upload_preview_to_wordpress, str(preview_path))
            if preview_url:
                preview_cache.write_text(preview_url)

        cover_cache = job_dir / "cover_url.txt"
        cover_url = cover_cache.read_text().strip() if cover_cache.is_file() else ""
        if not cover_url:
            try:
                cover_url = await asyncio.to_thread(upload_cover_to_wordpress, str(cover_path))
                if cover_url:
                    cover_cache.write_text(cover_url)
            except Exception as err:
                LOG.warning("آپلود کاور ناموفق؛ انتشار بدون کاور: %s", err)
                cover_url = ""

        if not preview_url:
            raise RuntimeError("آپلود پیش‌نمایش در وردپرس آدرس برنگرداند.")
        post_url = await asyncio.to_thread(
            publish_wordpress_post, title, url, category, lyrics,
            preview_url, cover_url or "", shortcode
        )
'''
s = replace_once(s, old, new, "مراحل انتشار")

# شناسه یکتا و جلوگیری از ساخت پست تکراری در وردپرس
t = t.replace("import mimetypes\n", "import mimetypes\nimport re\n", 1)
t = replace_once(t,
'''    cover_url=""
):
    url, auth = _config()
''',
'''    cover_url="",
    source_shortcode=""
):
    url, auth = _config()
    post_slug = ("mybia2lox-ig-" + re.sub(r"[^A-Za-z0-9_-]", "", str(source_shortcode))) if source_shortcode else ""
    if post_slug:
        check = requests.get(
            f"{url}/wp-json/wp/v2/posts",
            auth=auth,
            params={"slug": post_slug, "_fields": "link"},
            timeout=(15, 60),
        )
        if check.status_code != 200:
            raise RuntimeError(f"بررسی پست قبلی وردپرس ناموفق بود: HTTP {check.status_code}")
        found = check.json()
        if isinstance(found, list) and found and found[0].get("link"):
            return found[0]["link"]
''', "بررسی پست تکراری")

t = replace_once(t,
'''            "status": "publish",
        },
''',
'''            "status": "publish",
            **({"slug": post_slug} if post_slug else {}),
        },
''', "ثبت شناسه پست")

# بررسی کامل پیش از ذخیره
compile(s, str(p), "exec")
compile(t, str(w), "exec")
if "source_shortcode" not in t or "preview_url.txt" not in s:
    raise SystemExit("اعتبارسنجی نهایی ناموفق؛ فایل اصلی تغییر نکرد.")

stamp = time.strftime("%Y%m%d_%H%M%S")
for f in (p, w):
    f.with_name(f.name + ".bak." + stamp).write_bytes(f.read_bytes())

p.write_text(s, encoding="utf-8")
w.write_text(t, encoding="utf-8")
print("PATCH_OK")
print("نسخه پشتیبان هر دو فایل ساخته شد.")
