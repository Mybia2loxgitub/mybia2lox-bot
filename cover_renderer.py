from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps

BASE_DIR = Path(__file__).resolve().parent
FONT_DIR = Path("/system/fonts")

MONTAGE_FONT = BASE_DIR / "fonts" / "Montage-Demo.ttf"


def make_cover(background_path, emotional_word, output_path=None):
    background_path = Path(background_path)

    if not background_path.exists():
        raise FileNotFoundError("تصویر پس‌زمینه پیدا نشد.")

    if output_path is None:
        output_path = BASE_DIR / "uploads" / "bia2lox_cover.jpg"

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Square cinematic composition
    image = Image.open(background_path).convert("RGB")
    image = ImageOps.fit(
        image,
        (1200, 1200),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5)
    ).convert("RGBA")

    # Dark cinematic bottom gradient
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    pixels = overlay.load()

    for y in range(1200):
        alpha = int(10 + 105 * (y / 1200))
        for x in range(1200):
            pixels[x, y] = (4, 7, 17, alpha)

    image = Image.alpha_composite(image, overlay)
    draw = ImageDraw.Draw(image)

    # One subtle emotional English word
    font_path = MONTAGE_FONT

    if not font_path.exists():
        raise FileNotFoundError("فونت Montage پیدا نشد.")

    word = str(emotional_word or "Memories").strip().upper()

    size = 58
    while size > 35:
        font = ImageFont.truetype(str(font_path), size)
        box = draw.textbbox((0, 0), word, font=font)

        if box[2] - box[0] <= 1050:
            break

        size -= 2

    draw.text(
        (600, 1040),
        word,
        font=font,
        fill=(232, 211, 174, 245),
        anchor="mm",
        stroke_width=1,
        stroke_fill=(20, 18, 18, 120)
    )

    # Tiny professional blog signature
    signature_font = ImageFont.truetype(
        "/system/fonts/DroidSansMono.ttf",
        15
    )

    draw.text(
        (600, 1100),
        "bia2lox.blogspot.com",
        font=signature_font,
        fill=(190, 164, 119, 205),
        anchor="mm"
    )

    image.convert("RGB").save(
        output_path,
        "JPEG",
        quality=94,
        optimize=True
    )

    with Image.open(output_path) as check:
        if check.size != (1200, 1200):
            raise RuntimeError("ابعاد کاور صحیح نیست.")

        if check.format != "JPEG":
            raise RuntimeError("فرمت کاور JPEG نیست.")

    print("COVER CREATED:", output_path)
    print("WORD:", word)
    print("SIZE: (1200, 1200)")

    return str(output_path)
