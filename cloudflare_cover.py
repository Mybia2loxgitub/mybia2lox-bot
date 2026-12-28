import os
import uuid
import base64
from pathlib import Path

import requests
from dotenv import load_dotenv

from cover_renderer import make_cover

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"

load_dotenv(BASE_DIR / ".env")

def choose_emotional_word(text):
    text = (text or "").lower()

    groups = [
        (["تنهایی", "تنها", "بی کسی", "lonely", "alone"], "Loneliness"),
        (["خاطره", "یاد", "گذشته", "memory", "memories"], "Memories"),
        (["خداحافظ", "رفتی", "رفت", "goodbye", "farewell"], "Goodbye"),
        (["سکوت", "خاموش", "silence", "silent"], "Silence"),
        (["گریه", "اشک", "باران", "cry", "tears"], "Tears"),
        (["دلتنگ", "دلتنگی", "miss you", "missing"], "Longing"),
        (["شب", "تاریکی", "dark", "night"], "Midnight"),
        (["شکست", "شکسته", "قلب", "broken", "heart"], "Heartbreak"),
        (["عشق", "عاشق", "love"], "Eternity"),
    ]

    for keywords, word in groups:
        if any(key in text for key in keywords):
            return word

    return "Melancholy"


def generate_song_cover(title, lyrics="", category="موسیقی"):
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()

    if not account_id or not api_token:
        raise RuntimeError("تنظیمات Cloudflare در فایل env کامل نیست.")

    emotional_word = choose_emotional_word(
        f"{title or ''} {lyrics or ''}"
    )

    prompt = (
        "Create a premium cinematic emotional music cover photograph, "
        "square 1:1 composition, designed for a premium square album cover. "
        "Dark melancholic atmosphere, deep navy and black tones, "
        "subtle restrained amber or muted red lighting, "
        "high-end realistic photography blended with sophisticated "
        "graphic art and cinematic digital compositing. "
        "A solitary human figure or two distant separated figures, "
        "never romantic, never embracing, no affectionate pose. "
        "Carefully composed square framing, subject positioned beautifully, strong atmospheric depth, dramatic film lighting, "
        "beautiful professional album artwork, detailed and artistic. "
        "The mood is emotional, lonely and introspective. "
        "Absolutely NO text, NO letters, NO words, NO typography, "
        "NO logos, NO signatures, NO watermark, NO symbols resembling text."
    )

    endpoint = (
        "https://api.cloudflare.com/client/v4/accounts/"
        + account_id
        + "/ai/run/@cf/black-forest-labs/flux-1-schnell"
    )

    response = requests.post(
        endpoint,
        headers={"Authorization": f"Bearer {api_token}"},
        json={"prompt": prompt, "steps": 4},
        timeout=240
    )
    response.raise_for_status()

    data = response.json()
    if not data.get("success"):
        raise RuntimeError("Cloudflare تصویر را تولید نکرد.")

    encoded = data.get("result", {}).get("image")
    if not encoded:
        raise RuntimeError("تصویر در پاسخ Cloudflare وجود ندارد.")

    image_bytes = base64.b64decode(encoded)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    job_id = uuid.uuid4().hex[:12]
    background = UPLOAD_DIR / f"cover_bg_{job_id}.jpg"
    output = UPLOAD_DIR / f"bia2lox_cover_{job_id}.jpg"

    try:
        background.write_bytes(image_bytes)
        result = make_cover(
            background,
            emotional_word,
            output
        )
        return result
    finally:
        background.unlink(missing_ok=True)
