from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps
import requests

BASE_DIR = Path(__file__).resolve().parent
FONT_DIR = Path("/system/fonts")
FONT_CACHE = BASE_DIR / "uploads" / "fonts"


def _load_nastaliq_font(size):
    """Load the open-licensed Noto Nastaliq Urdu font, with local fallbacks."""
    candidates = [
        FONT_DIR / "NotoNastaliqUrdu-Regular.ttf",
        FONT_DIR / "NotoNastaliqUrdu[wght].ttf",
        Path("/usr/share/fonts/truetype/noto/NotoNastaliqUrdu-Regular.ttf"),
        Path("/usr/share/fonts/opentype/noto/NotoNastaliqUrdu-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return ImageFont.truetype(str(candidate), size=size, layout_engine=ImageFont.Layout.RAQM)
        except Exception:
            continue

    # Google Fonts' Noto Nastaliq Urdu is OFL-licensed; cache it locally.
    FONT_CACHE.mkdir(parents=True, exist_ok=True)
    cached = FONT_CACHE / "NotoNastaliqUrdu.ttf"
    if not cached.is_file() or cached.stat().st_size < 10000:
        url = "https://raw.githubusercontent.com/google/fonts/main/ofl/notonastaliqurdu/NotoNastaliqUrdu%5Bwght%5D.ttf"
        response = requests.get(url, timeout=25)
        response.raise_for_status()
        if len(response.content) < 10000:
            raise RuntimeError("فونت نستعلیق معتبر دریافت نشد.")
        cached.write_bytes(response.content)
    return ImageFont.truetype(str(cached), size=size, layout_engine=ImageFont.Layout.RAQM)


def add_song_metadata_to_cover(image_path, song_name, artist_name="", output_path=None):
    """Overlay only confirmed song/artist metadata in small Nastaliq lettering."""
    source = Path(image_path)
    if not source.is_file():
        raise FileNotFoundError("تصویر کاور برای درج نام آهنگ پیدا نشد.")
    output = Path(output_path) if output_path else source
    output.parent.mkdir(parents=True, exist_ok=True)
    image = Image.open(source).convert("RGBA")
    if image.size != (1200, 1200):
        image = ImageOps.fit(image, (1200, 1200), method=Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(image, "RGBA")
    lines = [str(song_name or "").strip()]
    if str(artist_name or "").strip():
        lines.append(str(artist_name).strip())
    lines = [line for line in lines if line]
    if not lines:
        raise ValueError("نام آهنگ برای درج روی کاور خالی است.")

    # A subtle translucent backing keeps the delicate script legible without
    # obscuring the artwork or making the lettering oversized.
    font_size = 48 if len(lines) == 1 else 43
    font = _load_nastaliq_font(font_size)
    rendered = []
    max_width = 0
    total_height = 0
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font, direction="rtl", language="fa", stroke_width=1)
        width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
        rendered.append((line, bbox, width, height))
        max_width = max(max_width, width)
        total_height += height + 5
    pad_x, pad_y = 25, 16
    box_width = min(image.width - 80, max_width + pad_x * 2)
    box_height = total_height + pad_y * 2
    box_x = (image.width - box_width) // 2
    box_y = image.height - box_height - 58
    draw.rounded_rectangle(
        (box_x, box_y, box_x + box_width, box_y + box_height),
        radius=18, fill=(8, 12, 22, 105),
        outline=(255, 255, 255, 45), width=1,
    )
    y = box_y + pad_y
    for line, bbox, width, height in rendered:
        x = (image.width - width) // 2 - bbox[0]
        draw.text(
            (x, y - bbox[1]), line, font=font,
            fill=(255, 255, 255, 245), direction="rtl", language="fa",
            stroke_width=2, stroke_fill=(0, 0, 0, 150),
        )
        y += height + 5
    image.convert("RGB").save(output, "JPEG", quality=94, optimize=True, progressive=True)
    return str(output)


def make_cover(background_path, emotional_word=None, output_path=None):
    """Create a polished square cover; metadata is added after admin confirmation."""
    background_path = Path(background_path)
    if not background_path.is_file():
        raise FileNotFoundError("تصویر پس‌زمینه پیدا نشد.")
    if output_path is None:
        output_path = BASE_DIR / "uploads" / "bia2lox_cover.jpg"
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.open(background_path).convert("RGB")
    image = ImageOps.fit(image, (1200, 1200), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5)).convert("RGBA")
    gradient = Image.new("RGBA", (1, 1200))
    draw = ImageDraw.Draw(gradient)
    for y in range(1200):
        draw.point((0, y), fill=(4, 7, 17, int(4 + 22 * (y / 1199))))
    image = Image.alpha_composite(image, gradient.resize((1200, 1200)))
    image.convert("RGB").save(output_path, "JPEG", quality=93, optimize=True, progressive=True)
    with Image.open(output_path) as check:
        if check.size != (1200, 1200) or check.format != "JPEG":
            raise RuntimeError("خروجی کاور معتبر نیست.")
    return str(output_path)
