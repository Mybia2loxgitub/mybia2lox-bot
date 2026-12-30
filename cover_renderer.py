from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps

BASE_DIR = Path(__file__).resolve().parent
FONT_DIR = Path("/system/fonts")

WEBSITE_ADDRESS = "MyBia2lox.ir"


def _load_brand_font(size):
    """Load a clean Latin font across Android/Termux and Linux deployments."""
    candidates = [
        FONT_DIR / "Roboto-Regular.ttf",
        FONT_DIR / "GoogleSans-Regular.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
    ]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return ImageFont.truetype(str(candidate), size=size)
        except Exception:
            continue
    return ImageFont.load_default()


def _draw_website_address(image):
    """Add only the small, discreet, readable MyBia2lox.ir brand signature."""
    draw = ImageDraw.Draw(image, "RGBA")
    font = _load_brand_font(27)
    bbox = draw.textbbox((0, 0), WEBSITE_ADDRESS, font=font, stroke_width=0)
    text_width = bbox[2] - bbox[0]
    text_height = bbox[3] - bbox[1]

    # Keep the address modest in size and visually secondary to the artwork.
    pad_x, pad_y = 13, 7
    box_width = text_width + pad_x * 2
    box_height = text_height + pad_y * 2
    x = (image.width - box_width) // 2
    y = image.height - box_height - 34

    draw.rounded_rectangle(
        (x, y, x + box_width, y + box_height),
        radius=12,
        fill=(8, 12, 22, 105),
        outline=(255, 255, 255, 38),
        width=1,
    )
    text_x = (image.width - text_width) // 2 - bbox[0]
    text_y = y + pad_y - bbox[1]
    draw.text(
        (text_x, text_y),
        WEBSITE_ADDRESS,
        font=font,
        fill=(255, 255, 255, 232),
        stroke_width=1,
        stroke_fill=(0, 0, 0, 90),
    )


def make_cover(background_path, emotional_word=None, output_path=None):
    """Create a polished square cover with two-person artwork and one small site address."""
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

    # A restrained gradient improves legibility without making the artwork too dark.
    gradient = Image.new("RGBA", (1, 1200))
    draw = ImageDraw.Draw(gradient)
    for y in range(1200):
        alpha = int(5 + 38 * (y / 1199))
        draw.point((0, y), fill=(4, 7, 17, alpha))
    gradient = gradient.resize((1200, 1200))
    image = Image.alpha_composite(image, gradient)

    _draw_website_address(image)

    image.convert("RGB").save(
        output_path,
        "JPEG",
        quality=93,
        optimize=False,
        progressive=True,
    )

    with Image.open(output_path) as check:
        if check.size != (1200, 1200) or check.format != "JPEG":
            raise RuntimeError("خروجی کاور معتبر نیست.")

    return str(output_path)
