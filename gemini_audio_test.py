from pathlib import Path
from dotenv import load_dotenv
import requests
import os
import json
import base64

load_dotenv(dotenv_path=Path(".env"), override=True)

api_key = os.getenv("GEMINI_API_KEY", "").strip()
if not api_key:
    print("ERROR: GEMINI_API_KEY not found")
    raise SystemExit(1)

audio = Path("uploads/song_original_full.wav")
if not audio.exists():
    print("ERROR: audio file not found")
    raise SystemExit(1)

models = [
    "gemini-3.5-transcribe",
    "gemini-3.5-flash-lite",
]

audio_b64 = base64.b64encode(audio.read_bytes()).decode("ascii")

prompt = """
این فایل یک آهنگ فارسی است.
متن آواز را دقیقاً به زبان فارسی پیاده‌سازی کن.
کلمات محاوره‌ای، ترتیب جمله‌ها و تکرارها را حفظ کن.
از روی قافیه یا حدس، کلمه‌ای اضافه نکن.
اگر بخشی واقعاً قابل تشخیص نیست، [نامفهوم] بنویس.
فقط متن شنیده‌شده را برگردان.
"""

for model in models:
    print(f"\n========== TEST {model} ==========")

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + model + ":generateContent"
    )

    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {
                    "inline_data": {
                        "mime_type": "audio/wav",
                        "data": audio_b64
                    }
                }
            ]
        }],
        "generationConfig": {
            "temperature": 0
        }
    }

    try:
        response = requests.post(
            url,
            params={"key": api_key},
            json=payload,
            timeout=180
        )

        if response.status_code != 200:
            print("HTTP ERROR:", response.status_code)
            try:
                print(response.json())
            except Exception:
                print(response.text[:1000])
            continue

        data = response.json()
        parts = data.get("candidates", [{}])[0].get(
            "content", {}
        ).get("parts", [])

        result = "\n".join(
            p.get("text", "") for p in parts if p.get("text")
        ).strip()

        if not result:
            print("ERROR: empty response")
            print(json.dumps(data, ensure_ascii=False)[:1500])
            continue

        out = Path("uploads") / f"transcript_{model.replace('.', '_')}.txt"
        out.write_text(result, encoding="utf-8")

        print(result)
        print("\nSaved:", out)

    except Exception as e:
        print("REQUEST ERROR:", str(e))
