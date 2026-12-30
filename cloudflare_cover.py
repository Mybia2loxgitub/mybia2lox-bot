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
        " ".join(str(value or "").replace("\n", " ").split())
        for value in (title, lyrics[:1200], category)
    )
    emotional_word = choose_emotional_word(song_context)

    # Every cover must show exactly two clearly visible adults. Their styling,
    # expressions, pose and environment follow the song's emotional direction.
    mood_scenes = {
        "Loneliness": "two adults sharing a quiet but emotionally distant moment in a spacious landscape, subtle separation and soft mist",
        "Memories": "two adults seen together on a nostalgic warm-lit street, gentle expressions and a timeless film atmosphere",
        "Goodbye": "two adults at a respectful distance on a road at twilight, a tender farewell mood without melodrama",
        "Silence": "two adults sitting peacefully beside still water under soft moonlight, quiet expressions and gentle fog",
        "Tears": "two adults near a rain-streaked window overlooking glowing city lights, intimate and reflective mood",
        "Longing": "two adults looking toward a faraway horizon at blue hour, tender expressions and delicate warm light",
        "Midnight": "two adults together on a beautiful moonlit rooftop with a luminous city skyline, deep blue atmosphere",
        "Heartbreak": "two adults in a cinematic sunset scene, emotionally expressive yet elegant and respectful framing",
        "Eternity": "two adults sharing a tender romantic moment beneath a glowing golden-hour sky, natural and understated",
        "Melancholy": "two adults in a beautiful atmospheric landscape, subtle emotion, soft light and cinematic depth",
    }
    scene = mood_scenes.get(emotional_word, mood_scenes["Melancholy"])
    prompt = (
        "Create a beautiful premium square music-cover photograph inspired by this song: "
        + str(title or "Persian music") + ". Emotional theme: " + emotional_word + ". "
        "Scene direction: " + scene + ". "
        "Show EXACTLY TWO clearly visible adult people as the main subjects; both people "
        "must be recognizable in the composition, naturally posed, with expressions and "
        "wardrobe that fit the song's mood. Their relationship may be romantic, friendly, "
        "or emotionally distant according to the song; do not force romance when it does "
        "not fit. Both must be fully clothed in tasteful, culturally respectful, non-explicit "
        "attire. No nudity, sexualization, suggestive posing, violence or disturbing imagery. "
        "Use the supplied lyric meaning only as emotional context; do not depict written lyrics. "
        "Square 1:1 composition, high-end cinematic photography, realistic details, "
        "beautiful balanced colors, clear focal subjects, refined lighting, rich but not "
        "overly dark shadows, subtle warm highlights and natural atmosphere. "
        "Make each cover visually distinct, polished and emotionally compelling; avoid "
        "generic stock-photo appearance. Leave a little clean space near the lower edge "
        "for a small website address to be added afterward. "
        "Do not generate any text, letters, words, typography, logos, signatures, "
        "watermarks, captions or symbols resembling text."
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
