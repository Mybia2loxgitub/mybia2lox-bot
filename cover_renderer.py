from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps

BASE_DIR = Path(__file__).resolve().parent
FONT_DIR = Path("/system/fonts")

MONTAGE_FONT = BASE_DIR / "fonts" / "Montage-Demo.ttf"


def make_cover(background_path, emotional_word=None, output_path=None):
    """Create clean square cinematic artwork without text, logos or watermarks."""
    background_path = Path(background_path)
    if not background_path.is_file():
        raise FileNotFoundError("تصویر پس‌زمینه پیدا نشد.")

    if output_path is None:
        output_path = BASE_DIR / "uploads" / "bia2lox_cover.jpg"

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    image = Image.open(background_path).convert("RGB")
    image = ImageOps.fit(
        image,
        (1200, 1200),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    ).convert("RGBA")

    # A single resized gradient is much faster than a Python per-pixel loop.
    gradient = Image.new("RGBA", (1, 1200))
    draw = ImageDraw.Draw(gradient)
    for y in range(1200):
        alpha = int(8 + 72 * (y / 1199))
        draw.point((0, y), fill=(4, 7, 17, alpha))
    gradient = gradient.resize((1200, 1200))
    image = Image.alpha_composite(image, gradient)

    image.convert("RGB").save(
        output_path,
        "JPEG",
        quality=91,
        optimize=False,
        progressive=True,
    )

    with Image.open(output_path) as check:
        if check.size != (1200, 1200) or check.format != "JPEG":
            raise RuntimeError("خروجی کاور معتبر نیست.")

    return str(output_path)
