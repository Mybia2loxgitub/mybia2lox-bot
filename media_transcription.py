import asyncio
import difflib
import logging
import os
import re
import shutil
import uuid
from pathlib import Path

import requests
from dotenv import load_dotenv

log = logging.getLogger("mybia2loox.transcription")

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

UPLOAD_DIR = BASE_DIR / "uploads"
TRANSCRIPT_DIR = UPLOAD_DIR / "transcripts"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)

WHISPER = Path.home() / "whisper.cpp" / "build" / "bin" / "whisper-cli"
MODELS_DIR = Path.home() / "whisper.cpp" / "models"

SMALL_MODEL = MODELS_DIR / "ggml-small.bin"
MEDIUM_MODEL = MODELS_DIR / "ggml-medium.bin"
BASE_MODEL = MODELS_DIR / "ggml-base.bin"

MAX_FILE_SIZE = 20 * 1024 * 1024

CHUNK_SECONDS = int(os.getenv("WHISPER_CHUNK_SECONDS", "360"))
OVERLAP_SECONDS = int(os.getenv("WHISPER_OVERLAP_SECONDS", "5"))
THREADS = int(os.getenv("WHISPER_THREADS", "4"))
GROQ_MAX_CONCURRENCY = max(1, min(3, int(os.getenv("GROQ_MAX_CONCURRENCY", "2"))))

RUN_MEDIUM = os.getenv(
    "WHISPER_RUN_MEDIUM", "0"
).strip().lower() in ("1", "true", "yes", "on")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv(
    "GROQ_MODEL", "openai/gpt-oss-20b"
).strip()

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


async def run_command(*args, timeout=3600):
    process = await asyncio.create_subprocess_exec(
        *map(str, args),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )

    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(),
            timeout=timeout
        )
    except asyncio.TimeoutError:
        process.kill()
        await process.communicate()
        raise RuntimeError("زمان پردازش فایل بیش از حد طول کشید.")

    if process.returncode != 0:
        error = stderr.decode("utf-8", errors="replace")
        raise RuntimeError(error[-2000:] or "خطا در اجرای دستور")

    return stdout.decode("utf-8", errors="replace")


def merge_overlapping_text(parts):
    """حذف تکرار کلمات ناشی از هم‌پوشانی بخش‌های صوتی."""
    result = ""

    for part in parts:
        part = part.strip()

        if not part:
            continue

        if not result:
            result = part
            continue

        left = result.split()
        right = part.split()

        max_overlap = min(15, len(left), len(right))
        overlap = 0

        for size in range(max_overlap, 3, -1):
            if left[-size:] == right[:size]:
                overlap = size
                break

        if overlap:
            part = " ".join(right[overlap:])

        if part:
            result += "\n" + part

    return result.strip()


def looks_suspicious(text):
    """Reject ASR labels and empty/repeated output while allowing short real lyrics."""
    value = str(text or "").strip()
    if not value:
        return True

    labels = {
        "موسیقی", "متن ترانه", "متن آهنگ", "ناموجود",
        "متن ترانه در دسترس نیست", "متن ترانه هنوز تأیید نشده است",
    }
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    while lines and lines[0].casefold() in labels:
        lines.pop(0)
    while lines and lines[-1].casefold() in labels:
        lines.pop()
    value = " ".join(lines).strip()
    value = re.sub(r"^(?:موسیقی)\s+", "", value).strip()
    value = re.sub(r"\s+(?:موسیقی)$", "", value).strip()
    if not value:
        return True

    normalized = re.sub(r"[\W_]+", "", value, flags=re.UNICODE)
    normalized = normalized.replace("\u200c", "").casefold()
    placeholders = {
        "موسیقی", "متنترانه", "متنآهنگ", "ناموجود",
        "متنترانهدر‌دسترسنیست", "متنترانههنوزتأییدنشدهاست",
    }
    if normalized in placeholders:
        return True

    words = re.findall(r"[\u0600-\u06FF]+", value)
    if len(words) < 2 or len(set(words)) < 2 or sum(map(len, words)) < 8:
        return True
    if len(set(words)) == 1 and len(words) > 5:
        return True
    return False



def correct_persian_text(text, reference=""):
    """اصلاح محافظه‌کارانه متن ترانه با مقایسه دو خروجی تشخیص."""
    if not GROQ_API_KEY:
        raise RuntimeError("کلید Groq تنظیم نشده است.")

    if not text or not text.strip():
        raise ValueError("متن ورودی خالی است.")

    user_text = (
        "متن اصلی تشخیص داده‌شده:\n\n"
        + text.strip()
    )

    if reference and reference.strip():
        user_text += (
            "\n\nمتن دوم برای مقایسه مستقل:\n\n"
            + reference.strip()
        )

    system_prompt = """
تو متخصص بازبینی و اصلاح متن ترانه فارسی هستی.

وظیفه تو بازسازی خلاقانه شعر نیست؛ فقط باید متن شنیده‌شده را
با استفاده از شواهد موجود در خروجی‌های تشخیص صوت اصلاح کنی.

قوانین بسیار مهم:

1. متن اصلی را پایه قرار بده و ترتیب جمله‌ها و کلمات را حفظ کن.
2. اگر متن دوم وجود دارد، دو متن را بخش‌به‌بخش مقایسه کن.
3. وقتی هر دو متن برای یک واژه شواهد مشابه دارند، همان واژه را حفظ کن.
4. اگر دو متن اختلاف دارند، فقط وقتی یکی را انتخاب کن که از نظر
   زبانی و ساختار جمله به‌وضوح معتبرتر باشد.
5. شباهت قافیه، وزن یا آهنگ به‌تنهایی دلیل انتخاب یک کلمه نیست.
6. کلمات محاوره‌ای و لحن خواننده را حفظ کن.
7. عبارت‌های مشکوک را با کلمات زیباتر یا حدسی جایگزین نکن.
8. اگر شواهد کافی برای اصلاح یک قسمت وجود ندارد، [نامفهوم] بنویس.
9. تکرارهای واقعی خواننده را حذف نکن.
10. کلمات و مصرع جدید نساز و چیزی از خودت به شعر اضافه نکن.
11. اگر یک عبارت در هر دو متن یکسان ولی نامفهوم است،
    آن را به‌زور اصلاح نکن.
12. نشانه‌گذاری را طبیعی و خوانا انجام بده.

ابتدا اختلاف‌های دو متن را بررسی کن، سپس متن نهایی را بنویس.
فقط متن نهایی ترانه را برگردان؛ بدون عنوان و توضیح.
"""

    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text}
        ],
        "temperature": 0,
        "max_completion_tokens": 6000
    }

    response = requests.post(
        GROQ_URL,
        headers={
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json"
        },
        json=payload,
        timeout=90
    )

    if not response.ok:
        raise RuntimeError(
            f"خطای Groq {response.status_code}: {response.text[:800]}"
        )

    result = response.json()
    corrected = (
        result.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
        .strip()
    )

    if not corrected:
        raise RuntimeError("Groq متن اصلاح‌شده‌ای برنگرداند.")

    # حذف کلمه موسیقی فقط از ابتدا و انتهای متن
    corrected = corrected.strip()
    marker = "موسیقی"

    if corrected.startswith(marker):
        if len(corrected) == len(marker) or corrected[len(marker)].isspace():
            corrected = corrected[len(marker):].lstrip()

    if corrected.endswith(marker):
        if len(corrected) == len(marker) or corrected[-len(marker)-1].isspace():
            corrected = corrected[:-len(marker)].rstrip()

    return corrected

def get_media(msg):
    if not msg:
        return None

    if msg.audio:
        return msg.audio

    if msg.voice:
        return msg.voice

    if msg.video:
        return msg.video

    if msg.video_note:
        return msg.video_note

    if msg.document:
        mime = (msg.document.mime_type or "").lower()

        if mime.startswith(("audio/", "video/")):
            return msg.document

    return None


async def make_chunks(audio_path, chunks_dir, duration):
    """ساخت بخش‌های صوتی با هم‌پوشانی واقعی."""
    chunks_dir.mkdir(parents=True, exist_ok=True)

    step = max(10, CHUNK_SECONDS - OVERLAP_SECONDS)
    starts = []
    current = 0

    while current < duration:
        starts.append(current)
        current += step

    chunks = []

    for index, start in enumerate(starts, start=1):
        output = chunks_dir / f"part_{index:03d}.wav"

        length = min(CHUNK_SECONDS, duration - start)

        await run_command(
            "ffmpeg",
            "-y",
            "-ss", str(start),
            "-i", str(audio_path),
            "-t", str(length),
            "-vn",
            "-ac", "1",
            "-ar", "16000",
            "-c:a", "pcm_s16le",
            str(output),
            timeout=300
        )

        if output.exists() and output.stat().st_size > 1000:
            chunks.append(output)

    return chunks


async def run_whisper_model(
    model_name,
    model_path,
    chunks,
    work_dir,
    status
):
    """اجرای مدل روی تمام بخش‌ها."""
    parts = []
    failures = []

    for index, chunk in enumerate(chunks, start=1):
        await status.edit_text(
            f"🧠 تشخیص متن با مدل {model_name.upper()}\n"
            f"بخش {index} از {len(chunks)}"
        )

        prefix = work_dir / f"{model_name}_{index:03d}"

        try:
            await run_command(
                str(WHISPER),
                "--no-gpu",
                "-m", str(model_path),
                "-f", str(chunk),
                "-l", "fa",
                "--prompt",
                (
                    "ترانه فارسی و گفتار محاوره‌ای فارسی. "
                    "کلمات را به خط فارسی بنویس. "
                    "به تلفظ محاوره‌ای توجه کن. "
                    "کلمات نامفهوم را حدس نزن."
                ),
                "--carry-initial-prompt",
                "-t", str(THREADS),
                "-otxt",
                "-of", str(prefix),
                "-np",
                timeout=3600
            )

            text_file = Path(str(prefix) + ".txt")

            if not text_file.exists():
                raise RuntimeError("فایل خروجی Whisper ساخته نشد.")

            part_text = text_file.read_text(
                encoding="utf-8"
            ).strip()

            if not part_text:
                raise RuntimeError("خروجی این بخش خالی است.")

            parts.append(part_text)

        except Exception as exc:
            log.exception(
                "Whisper failed: model=%s part=%s",
                model_name,
                index
            )

            failures.append(index)

            # بخش ناموفق را با متن ساختگی پر نمی‌کنیم.
            parts.append("[نامفهوم]")

    return merge_overlapping_text(parts), failures




def groq_transcribe_audio(audio_path, prompt="ترانه فارسی محاوره‌ای.", model_override=None):
    """تشخیص مستقیم صوت فارسی با Groq Whisper Large V3."""
    if not GROQ_API_KEY:
        raise RuntimeError("کلید Groq تنظیم نشده است.")

    audio_path = Path(audio_path)
    if not audio_path.exists():
        raise RuntimeError("فایل صوتی برای ارسال به Groq پیدا نشد.")

    model = str(model_override or os.getenv("GROQ_ASR_MODEL", "whisper-large-v3")).strip()
    if not model:
        model = "whisper-large-v3"

    url = "https://api.groq.com/openai/v1/audio/transcriptions"

    data = {
        "model": model,
        "language": "fa",
        "response_format": "json",
        "temperature": "0",
        "prompt": str(prompt)[:180],
    }

    import time

    response = None
    last_error = None

    # Keep retries bounded so a slow connection does not stall lyric extraction.
    for attempt in range(2):
        try:
            with audio_path.open("rb") as audio_file:
                response = requests.post(
                    url,
                    headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                    files={
                        "file": (
                            audio_path.name,
                            audio_file,
                            "audio/wav",
                        )
                    },
                    data=data,
                    timeout=(20, 120),
                )
            last_error = None
            break

        except requests.exceptions.RequestException as exc:
            last_error = exc
            if attempt < 1:
                wait_seconds = 2
                log.warning(
                    "Groq connection attempt %s/3 failed; retrying in %s seconds: %s",
                    attempt + 1,
                    wait_seconds,
                    exc,
                )
                time.sleep(wait_seconds)

    if last_error is not None:
        raise RuntimeError(
            f"اتصال به Groq پس از ۲ تلاش ناموفق بود: {last_error}"
        ) from last_error


    if not response.ok:
        raise RuntimeError(
            f"خطای Groq ASR ({response.status_code}): "
            f"{response.text[:800]}"
        )

    result = response.json()
    transcript = str(result.get("text", "")).strip()

    if not transcript:
        raise RuntimeError("Groq متن تشخیص داده‌شده‌ای برنگرداند.")

    return transcript


async def transcribe_media(msg, context):
    media = get_media(msg)

    if not media:
        raise RuntimeError("فایل صوتی یا تصویری قابل پردازش پیدا نشد.")

    if media.file_size and media.file_size > MAX_FILE_SIZE:
        raise RuntimeError("حجم فایل بیشتر از ۲۰ مگابایت است.")

    if CHUNK_SECONDS < 30 or OVERLAP_SECONDS < 0:
        raise RuntimeError("تنظیمات تقسیم صدا معتبر نیست.")

    if OVERLAP_SECONDS >= CHUNK_SECONDS:
        raise RuntimeError("زمان هم‌پوشانی باید کمتر از طول بخش باشد.")

    job_id = uuid.uuid4().hex[:12]
    work_dir = UPLOAD_DIR / f"work_{job_id}"
    save_dir = TRANSCRIPT_DIR / job_id

    work_dir.mkdir(parents=True, exist_ok=True)
    save_dir.mkdir(parents=True, exist_ok=True)

    status = await msg.reply_text(
        "📥 فایل دریافت شد.\n"
        "در حال آماده‌سازی صدا..."
    )

    try:
        original_name = (
            getattr(media, "file_name", None) or "media"
        )

        extension = Path(original_name).suffix

        if not extension:
            extension = (
                ".mp4" if (msg.video or msg.video_note)
                else ".audio"
            )

        input_path = work_dir / f"input{extension}"
        audio_path = work_dir / "audio.wav"

        telegram_file = await context.bot.get_file(media.file_id)

        await telegram_file.download_to_drive(
            custom_path=str(input_path)
        )

        await run_command(
            "ffmpeg",
            "-y",
            "-i", str(input_path),
            "-vn",
            "-ac", "1",
            "-ar", "16000",
            "-c:a", "pcm_s16le",
            str(audio_path),
            timeout=900
        )

        if not audio_path.exists() or audio_path.stat().st_size == 0:
            raise RuntimeError("صدایی در فایل پیدا نشد.")

        duration_output = await run_command(
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
            timeout=60
        )

        duration = float(duration_output.strip())

        if duration <= 0:
            raise RuntimeError("مدت فایل صوتی معتبر نیست.")

        await status.edit_text(
            "🎙 صدا آماده شد.\n"
            "در حال آماده‌سازی بخش‌های صوتی..."
        )

        chunks_dir = work_dir / "chunks"

        chunks = await make_chunks(
            audio_path,
            chunks_dir,
            duration
        )

        if not chunks:
            raise RuntimeError("ساخت بخش‌های صوتی ناموفق بود.")

        # تشخیص اصلی: Groq Whisper Large V3 Turbo
        raw_small = ""
        raw_medium = ""
        groq_failures = []
        local_fallback_used = False

        try:
            await status.edit_text(
                "🧠 تشخیص متن با Whisper Large V3\n"
                f"تعداد بخش‌ها: {len(chunks)} | پردازش موازی محدود: {GROQ_MAX_CONCURRENCY}"
            )

            semaphore = asyncio.Semaphore(GROQ_MAX_CONCURRENCY)

            async def transcribe_one(index, chunk_path):
                async with semaphore:
                    log.info("Groq transcription started: chunk %s/%s", index, len(chunks))
                    result = await asyncio.to_thread(groq_transcribe_audio, chunk_path)
                    log.info("Groq transcription finished: chunk %s/%s", index, len(chunks))
                    return result

            # gather نتایج را به ترتیب ورودی نگه می‌دارد؛ ترتیب متن آهنگ به‌هم نمی‌ریزد.
            parts = await asyncio.gather(*(
                transcribe_one(index, chunk_path)
                for index, chunk_path in enumerate(chunks, start=1)
            ))

            raw_small = merge_overlapping_text(parts)

            if not raw_small.strip():
                raise RuntimeError("متن تشخیص داده‌شده خالی است.")

        except Exception as groq_error:
            log.exception("Groq transcription failed")

            groq_failures.append(str(groq_error)[:500])

            # پشتیبان محلی فقط در صورت شکست Groq
            primary_model = (
                SMALL_MODEL if SMALL_MODEL.exists()
                else BASE_MODEL
            )

            if WHISPER.exists() and primary_model.exists():
                local_fallback_used = True

                await status.edit_text(
                    "⚠️ سرویس تشخیص آنلاین در دسترس نیست.\n"
                    "در حال استفاده از مدل محلی..."
                )

                raw_small, local_failures = await run_whisper_model(
                    "small",
                    primary_model,
                    chunks,
                    work_dir,
                    status
                )

                if (
                    not raw_small.strip()
                    or raw_small.strip() == "[نامفهوم]"
                ):
                    raise RuntimeError(
                        "تشخیص آنلاین و مدل پشتیبان محلی هر دو ناموفق بودند."
                    ) from groq_error

                groq_failures.extend(
                    [f"local_chunk_{x}" for x in local_failures]
                )
            else:
                raise RuntimeError(
                    "تشخیص Groq ناموفق بود و مدل محلی پشتیبان نیز موجود نیست. "
                    + str(groq_error)[:500]
                ) from groq_error

        failures = {
            "groq": groq_failures,
            "local_fallback": local_fallback_used
        }

        raw_path = save_dir / "transcript_raw_groq.txt"
        raw_path.write_text(raw_small, encoding="utf-8")

        medium_path = save_dir / "transcript_raw_medium.txt"

        combined_path = save_dir / "transcript_comparison.txt"
        combined_path.write_text(
            "========== WHISPER LARGE V3 / LOCAL FALLBACK ==========\n\n"
            + raw_small
            + "\n\n========== MEDIUM ==========\n\n"
            + "مدل Medium برای افزایش سرعت اجرا نشد."
            + "\n\n========== FAILURES ==========\n\n"
            + str(failures),
            encoding="utf-8"
        )

        preferred_text = raw_small
        comparison_text = ""

        # تشخیص دوم فقط برای متن‌های مشکوک اجرا می‌شود.
        # Short transcripts from a music clip are often hallucinated fragments.
        # Verify them independently before allowing them into a publishable post.
        transcript_word_count = len(
            re.findall(r"[\\u0600-\\u06FF]+", preferred_text)
        )
        suspicious_short_result = duration >= 18 and transcript_word_count <= 4

        needs_second_pass = (
            looks_suspicious(preferred_text)
            or "[نامفهوم]" in preferred_text
            or "نامفهوم" in preferred_text
            or suspicious_short_result
        )

        if needs_second_pass:
            log.info("Suspicious transcript; running second-pass verification.")
            # تشخیص دوم مستقل برای مقایسه
            try:
                await status.edit_text("🔎 تشخیص دوباره صوت...")

                await status.edit_text(
                    "🔎 خروجی مشکوک است؛ بررسی دوم با پردازش موازی محدود..."
                )
                second_semaphore = asyncio.Semaphore(GROQ_MAX_CONCURRENCY)

                async def verify_one(index, chunk_path):
                    async with second_semaphore:
                        result = await asyncio.to_thread(
                            groq_transcribe_audio,
                            chunk_path,
                            "ترانه فارسی محاوره‌ای؛ کلمات را دقیق و به خط فارسی بنویس.",
                            "whisper-large-v3-turbo"
                        )
                        return result.strip()

                comparison_parts = await asyncio.gather(*(
                    verify_one(index, chunk_path)
                    for index, chunk_path in enumerate(chunks, start=1)
                ))
                comparison_text = merge_overlapping_text(
                    [part for part in comparison_parts if part]
                )

                second_path = save_dir / "transcript_raw_second.txt"
                second_path.write_text(comparison_text, encoding="utf-8")


                # مقایسه دو تشخیص؛ پردازش اضافه فقط در صورت اختلاف قابل توجه
                def normalize_for_comparison(text):
                    return re.sub(r"[^\w]", "", text or "", flags=re.UNICODE)

                first_normalized = normalize_for_comparison(preferred_text)
                second_normalized = normalize_for_comparison(comparison_text)

                similarity = 0.0
                if first_normalized and second_normalized:
                    similarity = difflib.SequenceMatcher(
                        None,
                        first_normalized,
                        second_normalized,
                        autojunk=False
                    ).ratio()

                # پردازش صوت تقویت‌شده/آهسته به‌صورت پیش‌فرض خاموش است؛
                # این مرحله قبلاً برای هر قطعه چند درخواست اضافه ایجاد می‌کرد.
                # در صورت نیاز می‌توان آن را در نسخه بعدی به‌صورت انتخابی فعال کرد.
                if similarity < 0.82:
                    log.info(
                        "Audio enhancement passes skipped to keep processing fast; similarity=%.2f",
                        similarity
                    )

            except Exception:
                log.exception("Groq second transcription failed")
                comparison_text = ""

        await status.edit_text(
            "✅ تشخیص اولیه تمام شد.\n"
            "🧠 در حال بازبینی متن فارسی..."
        )

        ai_success = False
        corrected_path = None
        final_text = preferred_text

        # Do not spend an extra LLM request rewriting a clean single ASR result.
        # Run conservative correction only when an independent second transcript
        # exists, so the model has evidence to compare instead of guessing.
        if comparison_text.strip():
            try:
                corrected = await asyncio.to_thread(
                    correct_persian_text,
                    preferred_text,
                    comparison_text
                )

                if not corrected.strip():
                    raise RuntimeError("متن اصلاح‌شده خالی است.")

                corrected_path = save_dir / "transcript_corrected.txt"
                corrected_path.write_text(corrected, encoding="utf-8")
                final_text = corrected
                ai_success = True

            except Exception:
                log.exception("Groq correction failed; retaining primary ASR transcript")
                final_text = preferred_text
        else:
            log.info("No independent second transcript; skipped generative correction to preserve ASR wording.")

        await status.edit_text(
            "✅ پردازش فایل تمام شد.\n"
            + (
                "🧠 بازبینی هوشمند موفق بود."
                if ai_success
                else "⚠️ متن خام استفاده شد؛ بازبینی هوشمند انجام نشد."
            )
        )

        final_word_count = len(
            re.findall(r"[\\u0600-\\u06FF]+", final_text)
        )
        if looks_suspicious(final_text) or (
            duration >= 18 and final_word_count <= 4
        ):
            raise RuntimeError(
                "متن استخراج‌شده کیفیت کافی ندارد یا برای مدت فایل بیش از حد کوتاه است؛ "
                "برای جلوگیری از انتشار متن نامفهوم، انتشار متوقف شد. "
                "فایل اصلی حفظ شده و می‌توان دوباره متن‌نگاری را اجرا کرد."
            )

        return {
            "job_id": job_id,
            "raw_small": raw_small,
            "raw_medium": raw_medium,
            "final_text": final_text,
            "ai_success": ai_success,
            "raw_path": str(raw_path),
            "medium_path": "",
            "comparison_path": str(combined_path),
            "corrected_path": (
                str(corrected_path) if corrected_path else ""
            ),
            "google_path": "",
            "google_used": False,
            "save_dir": str(save_dir),
            "failures": failures
        }

    except Exception as error:
        log.exception("Media transcription failed")

        await status.edit_text(
            "❌ پردازش فایل ناموفق بود.\n\n"
            + str(error)[:1500]
        )

        raise

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def send_transcription_files(msg, result):
    paths = [
        ("raw_path", "📄 خروجی خام Whisper Turbo"),
        ("medium_path", "📄 خروجی خام مدل Medium"),
        ("comparison_path", "📊 مقایسه خروجی مدل‌ها"),
        ("corrected_path", "🧠 متن بازبینی‌شده"),
    ]

    for key, caption in paths:
        path = result.get(key)

        if not path or not Path(path).exists():
            continue

        with open(path, "rb") as file:
            await msg.reply_document(
                document=file,
                filename=Path(path).name,
                caption=caption
            )


async def handle_video(update, context):
    msg = update.effective_message

    if not msg:
        return

    try:
        result = await transcribe_media(msg, context)

        await msg.reply_text(
            "📝 متن نهایی فارسی:\n\n"
            + result["final_text"][:3500]
        )

        await send_transcription_files(msg, result)

    except Exception:
        log.exception("Video handler failed")
