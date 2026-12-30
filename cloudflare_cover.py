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

    song_context = " ".join(
        " ".join(str(value or "").replace("\\n", " ").split())
        for value in (title, lyrics[:1200], category)
    )
    emotional_word = choose_emotional_word(song_context)
    mood_scenes = {
        "Loneliness": "a solitary figure in a spacious quiet landscape, intimate distance and soft mist",
        "Memories": "a nostalgic warm-lit street with subtle film-like atmosphere and distant silhouettes",
        "Goodbye": "an empty road fading toward the horizon at twilight, cinematic sense of departure",
        "Silence": "a peaceful minimal landscape under soft moonlight, still water and gentle fog",
        "Tears": "rain on a window overlooking glowing city lights, intimate emotional photography",
        "Longing": "a person looking toward a faraway horizon at blue hour, delicate warm light",
        "Midnight": "a beautiful moonlit city skyline with luminous windows and deep blue atmosphere",
        "Heartbreak": "a lone figure beneath dramatic sunset light, expressive but elegant cinematic framing",
        "Eternity": "two distant silhouettes beneath a glowing golden-hour sky, tender romantic atmosphere",
        "Melancholy": "a beautiful atmospheric landscape with soft light, depth and restrained emotion",
    }
    scene = mood_scenes.get(emotional_word, mood_scenes["Melancholy"])
    prompt = (
        "Create a beautiful premium music-album cover inspired by this song: "
        + str(title or "Persian music") + ". Emotional theme: " + emotional_word + ". "
        "Visual scene direction: " + scene + ". "
        "Use the supplied lyric meaning only as emotional context; do not depict written lyrics. "
        "Square 1:1 composition, high-end cinematic photography, realistic details, "
        "beautiful balanced colors, clear focal subject, refined lighting, "
        "rich but not overly dark shadows, subtle warm highlights, natural atmosphere. "
        "Make each cover visually distinct and elegant; avoid generic stock-photo appearance. "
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
