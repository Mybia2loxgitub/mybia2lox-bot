import os
import uuid
import base64
import re
from pathlib import Path

import requests
from dotenv import load_dotenv

from cover_renderer import make_cover

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"

load_dotenv(BASE_DIR / ".env")


def _normalize_mood_text(value):
    value = str(value or "").lower().replace("\u200c", " ").replace("\u200f", " ")
    value = re.sub(r"[\s\u0640]+", " ", value)
    return value.strip()


def choose_emotional_word(text):
    """Classify the song mood from title and lyric meaning, not one first match."""
    text = _normalize_mood_text(text)
    groups = {
        "Joy": ["شادی", "شاد", "خوشحالی", "خنده", "لبخند", "حال خوب", "خوشم", "happy", "happiness", "smile", "joy"],
        "Celebration": ["جشن", "تولد", "مهمونی", "مهمانی", "پارتی", "امشب", "دورهمی", "celebrate", "party", "birthday"],
        "Dance": ["رقص", "برقص", "بزن", "دست بزن", "ریتم", "ضرب", "dance", "dancing", "rhythm", "beat"],
        "Hope": ["امید", "فردا", "آینده", "شروع دوباره", "بلند شو", "روشنایی", "طلوع", "hope", "tomorrow", "sunrise", "new beginning"],
        "Freedom": ["آزادی", "رها", "پرواز", "بال", "آزاد", "جاده", "سفر", "freedom", "free", "fly", "journey", "road"],
        "Passion": ["آغوش", "بوسه", "نبض", "آتیش", "آتش", "تب عشق", "دیوونه", "بی قرار", "passion", "desire", "kiss", "fire"],
        "Eternity": ["عشق", "عاشق", "دوستت دارم", "عاشقتم", "جانم", "نفسم", "love", "in love", "forever", "beloved"],
        "Heartbreak": ["شکست", "شکسته", "قلبم", "دل شکسته", "بی وفا", "خیانت", "دروغ", "broken heart", "heartbreak", "betrayal", "cheated"],
        "Goodbye": ["خداحافظ", "خداحافظی", "ترکم کردی", "رفتی", "رفتن", "دیگه نیستی", "پایان", "goodbye", "farewell", "leave me", "gone"],
        "Longing": ["دلتنگ", "دلتنگی", "جای خالیت", "کجایی", "برگرد", "انتظار", "بی تو", "miss you", "missing", "come back", "waiting"],
        "Memories": ["خاطره", "خاطرات", "یاد تو", "گذشته", "روزای قدیم", "دیروز", "یادت", "memory", "memories", "nostalgia", "yesterday"],
        "Loneliness": ["تنهایی", "تنها", "بی کسی", "بی کس", "غربت", "هیچکس", "lonely", "alone", "solitude"],
        "Tears": ["گریه", "اشک", "بارون", "باران", "چشم خیس", "غمگین", "اندوه", "cry", "tears", "rain", "sad"],
        "Midnight": ["شب", "نیمه شب", "ماه", "ستاره", "تاریکی", "سحر", "moon", "midnight", "night", "stars"],
        "Calm": ["آرامش", "آروم", "سکوت", "دریا", "موج", "نسیم", "آسمون", "آسمان", "peace", "calm", "quiet", "ocean", "sea"],
    }
    scores = {}
    for mood, keywords in groups.items():
        score = 0
        for keyword in keywords:
            key = _normalize_mood_text(keyword)
            if key and key in text:
                # Multi-word phrases carry more meaning than common single words.
                score += 3 if " " in key else 1
        scores[mood] = score
    best = max(scores, key=scores.get)
    return best if scores[best] else "Melancholy"

def generate_song_cover(title, lyrics="", category="موسیقی"):
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()

    if not account_id or not api_token:
        raise RuntimeError("تنظیمات Cloudflare در فایل env کامل نیست.")

    clean_lyrics = " ".join(str(lyrics or "").replace("\n", " ").split())
    song_context = " ".join(
        " ".join(str(value or "").replace("\n", " ").split())
        for value in (title, clean_lyrics, category)
    )
    emotional_word = choose_emotional_word(song_context)

    # The scene, palette, location and body language change with the song's
    # actual lyrical mood. Exactly two adults remain the visual brand signature.
    mood_scenes = {
        "Joy": "two adults laughing naturally together in a sunlit coastal town, vivid flowers, bright turquoise sea, warm golden sunlight and spontaneous joyful movement",
        "Celebration": "two adults enjoying an elegant outdoor celebration at dusk, tasteful festive lights, beautiful colorful decorations and an energetic cinematic atmosphere",
        "Dance": "two adults caught in a graceful joyful dance on a rooftop at sunset, flowing fully clothed outfits, dynamic movement, glowing city lights and rich vibrant colors",
        "Hope": "two adults walking toward a luminous sunrise over a green hillside, hopeful expressions, fresh morning mist, soft gold and sky-blue palette",
        "Freedom": "two adults standing beside a scenic open road near dramatic mountains and a vast sky, wind moving their clothes gently, adventurous expansive composition",
        "Passion": "two adults sharing an intense but tasteful romantic gaze in a warm lantern-lit courtyard, expressive faces, elegant posture and rich amber cinematic light",
        "Eternity": "two adults sharing a tender understated romantic moment beside the sea at golden hour, soft breeze, glowing horizon and delicate warm colors",
        "Heartbreak": "two adults separated by a little distance on a quiet rain-washed city street at blue hour, restrained heartbreak in their expressions, reflections and cinematic contrast",
        "Goodbye": "two adults saying a gentle farewell at a beautiful train-station platform at twilight, emotional but dignified expressions, cinematic depth and soft amber lights",
        "Longing": "two adults gazing toward a distant horizon from a seaside overlook, wistful expressions, flowing clouds and muted blue with warm highlights",
        "Memories": "two adults in a nostalgic old-town street with vintage architecture and warm window lights, gentle expressions, subtle film grain and honey-gold tones",
        "Loneliness": "two adults in the same wide landscape with a visible emotional distance between them, quiet open space, delicate fog and restrained cool colors",
        "Tears": "two adults beside a rain-streaked window overlooking a glowing city at night, reflective expressions, beautiful rain reflections and soft cinematic lighting",
        "Midnight": "two adults on a rooftop beneath a luminous moon and starry sky, elegant city skyline, deep indigo atmosphere balanced by warm window lights",
        "Calm": "two adults sitting peacefully beside a clear lake with gentle ripples and a light breeze, serene expressions, fresh natural greens and soft morning light",
        "Melancholy": "two adults in a distinctive cinematic landscape chosen to echo the lyric imagery, thoughtful expressions, layered scenery and balanced soft colors",
    }
    # Romantic covers must never reveal recognizable facial features.
    romantic_moods = {"Passion", "Eternity"}
    hide_faces = emotional_word in romantic_moods
    if hide_faces:
        romantic_scenes = {
            "Passion": "two adults shown only from behind and in elegant silhouette, standing close beneath warm lanterns in a beautiful courtyard; intimate body language, flowing fully clothed outfits, no visible facial details",
            "Eternity": "two adults seen from behind holding hands at the edge of the sea at golden hour, tender understated romantic mood, glowing horizon, faces completely turned away and not visible",
        }
        scene = romantic_scenes[emotional_word]
    else:
        scene = mood_scenes.get(emotional_word, mood_scenes["Melancholy"])
    lyric_context = clean_lyrics[:1800]
    face_direction = (
        "IMPORTANT: show exactly two adult people, but absolutely no visible or recognizable faces. "
        "Use rear view, distant silhouettes, faces turned fully away, shadowed profiles with no "
        "discernible features, or artistic framing that hides both faces. Do not show eyes, nose, "
        "mouth, or identifiable facial details. The people and their romantic connection should "
        "still be clear through posture, hands, clothing and composition. "
        if hide_faces else
        "Show exactly two clearly visible adult people with natural expressions and wardrobe "
        "that fit the song's mood. "
    )
    prompt = (
        "Create a unique premium square music-cover photograph that visually interprets "
        "the meaning, story, imagery and emotional progression of this Persian song. "
        "Song title: " + str(title or "Persian music") + ". "
        "Lyric context (use for meaning and imagery, never render these words): "
        + lyric_context + ". Emotional classification: " + emotional_word + ". "
        "Scene direction: " + scene + ". "
        + face_direction +
        "Their relationship may be romantic, friendly, or emotionally distant according to "
        "the song; do not force romance when it does not fit. Both must be fully clothed in "
        "tasteful, culturally respectful, non-explicit "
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
