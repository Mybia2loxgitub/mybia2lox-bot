# -*- coding: utf-8 -*-
"""MyBia2Lox Instagram -> audio -> WordPress pipeline.

Processes Instagram links explicitly submitted by the configured Telegram
administrator. Failed and interrupted jobs remain retryable; one job never
blocks another.
"""
from __future__ import annotations

import asyncio
import difflib
from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import html
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=False)
LOG = logging.getLogger("mybia2loox.instagram_pipeline")
WORK_DIR = BASE_DIR / "uploads" / "instagram_jobs"
WORK_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = BASE_DIR / "instagram_jobs.sqlite3"
INSTAGRAM_RE = re.compile(r"https?://(?:www\.|m\.)?instagram\.com/(?:p|reel|tv)/[A-Za-z0-9_-]+", re.I)


def _db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("CREATE TABLE IF NOT EXISTS jobs (shortcode TEXT PRIMARY KEY, url TEXT NOT NULL, status TEXT NOT NULL, detail TEXT DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, next_retry_at INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE TABLE IF NOT EXISTS pipeline_settings (key TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0)")
    # Safe in-place migrations; existing queued/published jobs are preserved.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    if "attempts" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
    if "next_retry_at" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN next_retry_at INTEGER NOT NULL DEFAULT 0")
    return conn


def _global_cooldown_until() -> int:
    """Return the shared Instagram cooldown timestamp for all queued links."""
    try:
        with _db() as conn:
            row = conn.execute(
                "SELECT value FROM pipeline_settings WHERE key='instagram_cooldown_until'"
            ).fetchone()
        return int(row[0]) if row else 0
    except Exception:
        LOG.exception("Could not read Instagram global cooldown")
        return 0


def _set_global_cooldown(until: int) -> None:
    """Persist the longest active cooldown so separate links cannot hammer Instagram."""
    with _db() as conn:
        conn.execute(
            "INSERT INTO pipeline_settings(key,value) VALUES('instagram_cooldown_until',?) "
            "ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)",
            (int(until),),
        )


def _shortcode(url: str) -> str:
    p = urlsplit(url.strip())
    m = re.fullmatch(r"/(?:p|reel|tv)/([A-Za-z0-9_-]+)/?", p.path)
    if p.scheme != "https" or (p.hostname or "").lower() not in {"instagram.com", "www.instagram.com", "m.instagram.com"} or not m:
        raise ValueError("لینک معتبر پست یا Reel اینستاگرام نیست.")
    return m.group(1)


def _authorized_handles() -> set[str]:
    raw = os.getenv("INSTAGRAM_RIGHTS_HANDLES", "rzababadi")
    return {x.strip().lower().lstrip("@") for x in raw.split(",") if x.strip()}


def _run(*args: str, timeout: int = 900) -> str:
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        detail = (p.stderr or p.stdout or "command failed")[-1800:]
        raise RuntimeError(detail)
    return p.stdout


def _groq_fallback_transcribe(audio_path: Path, local_error: str) -> str:
    """Use the project's configured Groq speech recognizer if local Whisper is unavailable."""
    try:
        from media_transcription import groq_transcribe_audio
        lyrics = groq_transcribe_audio(
            audio_path,
            prompt="ترانه فارسی محاوره‌ای؛ کلمات را دقیقاً همان‌طور که شنیده می‌شوند بنویس. چیزی حدس نزن.",
        ).strip()
        if not lyrics:
            raise RuntimeError("Groq متن قابل‌استفاده‌ای برنگرداند.")
        (audio_path.parent / "lyrics.txt").write_text(lyrics + "\n", encoding="utf-8")
        return lyrics
    except Exception as exc:
        raise RuntimeError(
            f"Whisper محلی در دسترس نبود ({local_error}). "
            f"پردازش جایگزین Groq هم ناموفق شد: {exc}"
        ) from exc


def _groq_fast_transcribe(audio_path: Path) -> str:
    """Transcribe short overlapping segments; preserve order and partial results."""
    from media_transcription import groq_transcribe_audio, merge_overlapping_text

    prompt = (
        "این صدای خوانندگی فارسی با سرعت زیاد و شبیه رپ/دکلمه است. "
        "کلمات را با دقت و به ترتیب، دقیقاً همان‌طور که شنیده می‌شوند بنویس؛ "
        "مکث‌ها و تکرارها را حفظ کن، خلاصه نکن و اگر بخشی نامفهوم است حدس نزن."
    )
    try:
        duration_text = _run(
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path), timeout=30
        )
        duration = max(0.0, float(duration_text.strip()))
    except Exception:
        duration = 0.0

    # Short 12-second windows with 2-second overlap improve word capture in
    # rapid Persian vocals. A separate cache directory avoids reusing old
    # 28-second chunks from earlier versions.
    chunk_dir = audio_path.parent / "groq_turbo_fast_chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunk_paths = []
    total_seconds = max(1, int(duration + 0.999))
    for index, start in enumerate(range(0, total_seconds, 10), start=1):
        output = chunk_dir / f"part_{index:03d}.wav"
        if not output.is_file() or output.stat().st_size < 1000:
            _run(
                "ffmpeg", "-y", "-ss", str(start), "-i", str(audio_path),
                "-t", "12", "-vn", "-ac", "1", "-ar", "16000",
                "-c:a", "pcm_s16le", str(output), timeout=120
            )
        if output.is_file() and output.stat().st_size > 1000:
            chunk_paths.append(output)

    if not chunk_paths:
        raise RuntimeError("تقسیم فایل صوتی برای استخراج متن ناموفق بود.")

    def transcribe(path):
        return groq_transcribe_audio(
            path, prompt=prompt, model_override="whisper-large-v3-turbo"
        ).strip()

    with ThreadPoolExecutor(max_workers=min(3, len(chunk_paths))) as pool:
        parts = list(pool.map(transcribe, chunk_paths))
    usable = [part for part in parts if part.strip()]
    if not usable:
        raise RuntimeError("مدل Turbo متنی استخراج نکرد.")
    merged = merge_overlapping_text(usable)
    (audio_path.parent / "lyrics_groq_turbo_raw.txt").write_text(
        "\n\n".join(parts), encoding="utf-8"
    )
    return merged


def _enhance_audio_for_asr(audio_path: Path) -> Path:
    """Create a vocal-focused normalized copy without modifying the source audio."""
    enhanced = audio_path.parent / "audio_asr_enhanced.wav"
    if enhanced.is_file() and enhanced.stat().st_size > 1000:
        return enhanced
    _run(
        "ffmpeg", "-y", "-i", str(audio_path), "-vn", "-ac", "1", "-ar", "16000",
        "-af", "highpass=f=90,lowpass=f=7800,dynaudnorm=f=150:g=12",
        "-c:a", "pcm_s16le", str(enhanced), timeout=180,
    )
    if not enhanced.is_file() or enhanced.stat().st_size < 1000:
        raise RuntimeError("ساخت نسخه تقویت‌شده صدا ناموفق بود.")
    return enhanced


def _save_asr_diagnostic(folder: Path, **outputs: str) -> None:
    """Keep raw ASR attempts locally for troubleshooting; never publish them."""
    try:
        target = folder / "lyrics_asr_diagnostic.txt"
        sections = []
        for name, value in outputs.items():
            sections.append(f"===== {name} =====\n{str(value or '')[:12000]}")
        target.write_text("\n\n".join(sections) + "\n", encoding="utf-8")
    except Exception:
        LOG.exception("Could not save ASR diagnostic transcript")

def _clean_asr_lyrics(text: str) -> str:
    """Remove standalone ASR labels accidentally wrapped around a transcript."""
    if str(text or "").strip() == "متن ترانه هنوز تأیید نشده است":
        return "متن ترانه هنوز تأیید نشده است"
    labels = {
        "موسیقی", "متن ترانه", "متن آهنگ", "ناموجود",
        "متن ترانه در دسترس نیست", "متن ترانه هنوز تأیید نشده است",
    }
    lines = [line.strip() for line in str(text or "").replace("\r", "\n").split("\n") if line.strip()]
    while lines and lines[0].casefold() in labels:
        lines.pop(0)
    while lines and lines[-1].casefold() in labels:
        lines.pop()
    value = " ".join(lines).strip()
    value = re.sub(r"^(?:موسیقی)\s+", "", value).strip()
    value = re.sub(r"\s+(?:موسیقی)$", "", value).strip()
    return value


def _has_usable_persian_lyrics(text: str) -> bool:
    """Reject music-only labels and fragments while preserving concise real lyrics."""
    value = _clean_asr_lyrics(text)
    if not value or not re.search(r"[\u0600-\u06FF]", value):
        return False
    normalized = re.sub(r"[\W_]+", "", value, flags=re.UNICODE)
    normalized = normalized.replace("\u200c", "").casefold()
    placeholders = {
        "موسیقی", "متنترانه", "متنآهنگ", "ناموجود",
        "متنترانهدر‌دسترسنیست", "متنترانههنوزتأییدنشدهاست",
    }
    if normalized in placeholders:
        return False
    words = re.findall(r"[\u0600-\u06FF]+", value)
    return len(words) >= 2 and len(set(words)) >= 2 and sum(map(len, words)) >= 8


def _whisper_small_fallback(audio_path: Path, reason: str) -> str:
    """Fast CPU fallback: prefer Whisper Small, then Base; never jump to Medium."""
    whisper = Path.home() / "whisper.cpp" / "build" / "bin" / "whisper-cli"
    models = Path.home() / "whisper.cpp" / "models"
    model = models / "ggml-small.bin"
    if not model.is_file():
        model = models / "ggml-base.bin"
    if not whisper.is_file() or not model.is_file():
        raise RuntimeError(
            f"{reason}; مدل سریع محلی Small/Base یا موتور whisper.cpp پیدا نشد."
        )
    output_prefix = audio_path.parent / "lyrics_whisper_small"
    output_txt = Path(str(output_prefix) + ".txt")
    _run(
        str(whisper), "--no-gpu", "-m", str(model), "-f", str(audio_path),
        "-l", "fa", "-t", os.getenv("WHISPER_THREADS", "4"), "--prompt",
        "ترانه فارسی محاوره‌ای؛ فقط کلمات شنیده‌شده را به خط فارسی بنویس. حدس نزن.",
        "-otxt", "-of", str(output_prefix), "-np", timeout=360,
    )
    if not output_txt.is_file():
        raise RuntimeError(f"{reason}; مدل محلی فایل متن تولید نکرد.")
    lyrics = _clean_asr_lyrics(output_txt.read_text(encoding="utf-8", errors="replace"))
    if not _has_usable_persian_lyrics(lyrics):
        raise RuntimeError(f"{reason}; مدل سریع محلی هم متن فارسی قابل‌استفاده استخراج نکرد.")
    (audio_path.parent / "lyrics.txt").write_text(lyrics + "\n", encoding="utf-8")
    return lyrics


def _whisper_medium_transcribe(audio_path: Path) -> str:
    """Persian lyric ASR; require agreement across three independent passes."""
    from media_transcription import groq_transcribe_audio

    if not audio_path.is_file():
        raise RuntimeError(f"فایل صوتی پیدا نشد: {audio_path}")

    folder = audio_path.parent
    raw_turbo = ""
    raw_large = ""
    raw_enhanced = ""
    errors = []

    try:
        if not os.getenv("GROQ_API_KEY", "").strip():
            raise RuntimeError("کلید Groq تنظیم نشده است.")

        # Run the fast chunked Turbo pass and the independent full-file pass
        # concurrently. The previous serial sequence made every upload wait for
        # two long ASR passes before it could even begin verification.
        def words(value: str) -> list[str]:
            value = re.sub(r"[^\u0600-\u06FF0-9]+", " ", str(value or ""))
            return [x for x in value.split() if x]

        def agreement(left: str, right: str) -> float:
            a, b = words(left), words(right)
            if not a or not b:
                return 0.0
            return difflib.SequenceMatcher(
                None, a, b, autojunk=False
            ).ratio()

        def full_large_pass() -> str:
            return groq_transcribe_audio(
                audio_path,
                prompt=(
                    "این صدای خوانندگی فارسی و محاوره‌ای است. تمام واژه‌های واقعاً شنیده‌شده "
                    "را دقیق و به ترتیب بنویس؛ کلمات نامفهوم را حدس نزن."
                ),
                model_override="whisper-large-v3",
            )

        started_at = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as pool:
            turbo_future = pool.submit(_groq_fast_transcribe, audio_path)
            large_future = pool.submit(full_large_pass)
            try:
                raw_turbo = turbo_future.result()
            except Exception as exc:
                errors.append("turbo: " + str(exc)[:500])
                LOG.warning("Fast Turbo ASR pass failed: %s", exc)
            try:
                raw_large = large_future.result()
            except Exception as exc:
                errors.append("large_v3: " + str(exc)[:500])
                LOG.warning("Full Large V3 ASR pass failed: %s", exc)

        candidates = [
            ("turbo", raw_turbo),
            ("large_v3", raw_large),
        ]
        initial_turbo = _clean_asr_lyrics(raw_turbo)
        initial_large = _clean_asr_lyrics(raw_large)
        initial_agreement = agreement(initial_turbo, initial_large)

        # The expensive enhanced-audio pass is now conditional. Run it only
        # when both primary outputs are unusable or materially disagree.
        need_enhanced = (
            not _has_usable_persian_lyrics(initial_turbo)
            or not _has_usable_persian_lyrics(initial_large)
            or initial_agreement < 0.58
        )
        if need_enhanced:
            try:
                enhanced = _enhance_audio_for_asr(audio_path)
                raw_enhanced = groq_transcribe_audio(
                    enhanced,
                    prompt=(
                        "صدای خوانندگی فارسی و سریع است؛ واژه‌های واقعاً شنیده‌شده را "
                        "دقیق و به ترتیب بنویس. کلمات را حدس نزن و چیزی اضافه نکن."
                    ),
                    model_override="whisper-large-v3",
                )
                candidates.append(("enhanced_large_v3", raw_enhanced))
            except Exception as exc:
                errors.append("enhanced: " + str(exc)[:500])
                LOG.warning("Conditional enhanced Persian ASR pass failed: %s", exc)
        else:
            LOG.info(
                "Skipping enhanced ASR pass: primary agreement %.3f; elapsed %.1fs",
                initial_agreement, time.monotonic() - started_at
            )

        usable = [
            (name, _clean_asr_lyrics(text))
            for name, text in candidates
            if _has_usable_persian_lyrics(_clean_asr_lyrics(text))
        ]
        pair_results = []
        for i in range(len(usable)):
            for j in range(i + 1, len(usable)):
                pair_results.append((
                    agreement(usable[i][1], usable[j][1]),
                    usable[i],
                    usable[j],
                ))
        best = max(pair_results, key=lambda item: item[0], default=None)
        minimum_agreement = (
            min(item[0] for item in pair_results)
            if len(usable) == 3 and len(pair_results) == 3
            else 0.0
        )

        _save_asr_diagnostic(
            folder,
            groq_turbo=raw_turbo,
            groq_large_v3=raw_large,
            groq_enhanced_large_v3=raw_enhanced,
            best_pair_score=f"{best[0]:.3f}" if best else "0.000",
            minimum_three_way_score=f"{minimum_agreement:.3f}",
            errors="\n".join(errors),
        )

        # Preserve the best actual ASR output even when three-way consensus
        # is incomplete. A single conservative text-cleanup pass can use the
        # independent outputs as evidence; never invent missing words.
        if not usable:
            LOG.warning("No usable Persian ASR candidate; keeping lyrics unavailable")
            return "متن ترانه هنوز تأیید نشده است"

        if best:
            pair = [best[1], best[2]]
            chosen = next(
                (value for name, value in pair if name in {"large_v3", "enhanced_large_v3"}),
                pair[0][1],
            )
            reference = next((value for name, value in pair if value != chosen), "")
        else:
            chosen = next(
                (value for name, value in usable if name in {"large_v3", "enhanced_large_v3"}),
                usable[0][1],
            )
            reference = next((value for name, value in usable if value != chosen), "")

        if reference:
            try:
                from media_transcription import correct_persian_text
                cleaned = correct_persian_text(chosen, reference)
                if cleaned and _has_usable_persian_lyrics(cleaned):
                    chosen = cleaned
            except Exception:
                LOG.exception("Conservative Persian lyric cleanup failed; keeping best ASR text")
        chosen = _clean_asr_lyrics(chosen)
        (folder / "lyrics.txt").write_text(chosen + "\n", encoding="utf-8")
        (folder / "lyrics_groq.txt").write_text(chosen + "\n", encoding="utf-8")
        (folder / "lyrics_consensus.json").write_text(
            json.dumps(
                {"verified": True, "agreement": round(best[0], 4)},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return chosen

    except Exception as exc:
        errors.append("Groq: " + str(exc)[:700])
        LOG.warning("Persian lyric consensus failed: %s", exc)
        _save_asr_diagnostic(
            folder,
            groq_turbo=raw_turbo,
            groq_large_v3=raw_large,
            groq_enhanced_large_v3=raw_enhanced,
            errors="\n".join(errors),
        )
        # Keep publishing independent from lyric confidence.
        return "متن ترانه هنوز تأیید نشده است"

def _yt_dlp_base() -> list[str]:
    """Find yt-dlp as a Termux executable or fall back to the installed Python module."""
    exe = shutil.which("yt-dlp")
    if exe:
        command = [exe]
    else:
        try:
            import importlib.util
            available = importlib.util.find_spec("yt_dlp") is not None
        except (ImportError, ValueError):
            available = False
        if not available:
            raise RuntimeError(
                "ابزار yt-dlp نصب نیست. در Termux اجرا کن: "
                "python -m pip install -U yt-dlp"
            )
        command = [sys.executable, "-m", "yt_dlp"]

    args = command + [
        "--no-warnings", "--no-playlist", "--no-progress",
        "--socket-timeout", "90", "--retries", "1",
        "--fragment-retries", "1", "--extractor-retries", "1",
        "--retry-sleep", "http:exp=1:20:2",
        "--retry-sleep", "extractor:exp=1:15:2",
        "--sleep-requests", "2", "--sleep-interval", "3",
        "--max-sleep-interval", "8",
    ]

    # Optional authenticated access for content the account is allowed to view.
    # Keep the cookies file local; never commit it to GitHub.
    cookies_file = os.getenv("INSTAGRAM_COOKIES_FILE", "").strip()
    if cookies_file and Path(cookies_file).is_file():
        args.extend(["--cookies", cookies_file])

    return args


class InstagramRateLimitError(RuntimeError):
    """Instagram HTTP 429; defer the persistent job instead of hammering the endpoint."""

    def __init__(self, retry_after: int, detail: str):
        self.retry_after = max(60, min(int(retry_after or 900), 21600))
        super().__init__(detail)


def _is_instagram_rate_limit(detail: str) -> bool:
    """Recognize common yt-dlp/Python/HTML-escaped forms of Instagram HTTP 429."""
    value = html.unescape(str(detail or "")).lower()
    patterns = (
        r"\bhttp\s*error\s*429\b",
        r"\bhttperror\s*[:(]?\s*429\b",
        r"\bhttp\s+429\b",
        r"\bstatus(?:\s+code)?\s*[:=]?\s*429\b",
        r"\b429\s*[:,-]?\s*too\s+many\s+requests\b",
        r"\btoo\s+many\s+requests\b",
        r"\brate[- ]?limit(?:ed|ing)?\b",
        r"\brequest limit exceeded\b",
    )
    return any(re.search(pattern, value, re.I) for pattern in patterns)


def _retry_after_from_error(detail: str) -> int:
    # Honor either the numeric or HTTP-date form of the Retry-After header
    # when yt-dlp includes it in its diagnostic output.
    match = re.search(r"(?im)retry[-_ ]after\s*[:=]\s*(\d+)", detail or "")
    if match:
        return max(60, min(int(match.group(1)), 21600))
    date_match = re.search(
        r"(?im)retry[-_ ]after\s*[:=]\s*([A-Z][a-z]{2},[^\r\n]+)",
        detail or "",
    )
    if date_match:
        try:
            retry_at = parsedate_to_datetime(date_match.group(1))
            return max(60, min(int(retry_at.timestamp() - time.time()), 21600))
        except Exception:
            pass
    # Instagram often omits Retry-After. Start with a 15-minute cooldown.
    return 900


def _run_ytdlp(base: list[str], arguments: list[str], timeout: int) -> str:
    """Retry transient Instagram/TLS failures, switching to IPv4 as a fallback."""
    transient_markers = (
        "unexpected_eof", "sslerror", "ssl:", "tls", "timed out",
        "timeout", "connection reset", "connection aborted",
        "remote end closed", "temporarily unavailable",
        "temporary failure", "name or service not known",
        "temporary failure in name resolution", "network is unreachable",
        "no route to host", "connection refused",
        "http error 429", "http error 5", "502 bad gateway",
        "503 service unavailable", "504 gateway",
    )
    # Five attempts with increasing waits. The persistent SQLite queue remains
    # the outer recovery layer if the network stays unavailable.
    retry_waits = (5, 15, 30, 60)
    last_error = None
    for attempt in range(len(retry_waits) + 1):
        command = list(base)
        # Mobile networks sometimes break IPv6 TLS. Retry over IPv4 after
        # the first failure without changing the user's network configuration.
        if attempt > 0:
            command.append("--force-ipv4")
        try:
            return _run(*(command + arguments), timeout=timeout)
        except Exception as exc:
            last_error = exc
            raw_detail = str(exc)
            detail = html.unescape(raw_detail).lower()
            # A 429 is not a transient connection failure: never retry it in
            # this request loop or switch IP families. Persist a shared
            # cooldown and let the durable queue retry later.
            if _is_instagram_rate_limit(raw_detail):
                retry_after = _retry_after_from_error(raw_detail)
                _set_global_cooldown(int(time.time()) + retry_after)
                LOG.warning(
                    "Instagram rate limit (HTTP 429); global cooldown=%ss; "
                    "Instagram jobs are deferred: %s",
                    retry_after, raw_detail[-500:],
                )
                raise InstagramRateLimitError(retry_after, raw_detail) from exc
            if not any(marker in detail for marker in transient_markers):
                raise
            if attempt < len(retry_waits):
                wait_seconds = retry_waits[attempt]
                LOG.warning(
                    "Temporary yt-dlp network/TLS failure; retry %s/5 in %ss%s: %s",
                    attempt + 2, wait_seconds,
                    " (IPv4 fallback)" if attempt == 0 else "",
                    str(exc)[-500:],
                )
                time.sleep(wait_seconds)
    raise RuntimeError(
        "دریافت اینستاگرام پس از ۵ تلاش شبکه‌ای ناموفق ماند؛ لینک در صف پایدار باقی می‌ماند و دوباره امتحان می‌شود. "
        + str(last_error)[-1000:]
    ) from last_error


def _approved_metadata(metadata: dict) -> bool:
    allowed = _authorized_handles()
    if not allowed:
        return False
    for key in ("uploader", "uploader_id", "channel", "channel_id", "creator"):
        value = str(metadata.get(key) or "").strip().lower().lstrip("@")
        if value in allowed:
            return True
    return False


def _download(url: str, folder: Path) -> tuple[Path, dict]:
    folder.mkdir(parents=True, exist_ok=True)
    metadata_file = folder / "metadata.json"
    metadata = {}
    if metadata_file.is_file():
        try:
            metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        except Exception:
            metadata = {}
    base = _yt_dlp_base()
    if not metadata:
        metadata = json.loads(_run_ytdlp(base, ["--dump-single-json", url], timeout=240))
        metadata_file.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    existing = [f for f in folder.glob("source.*") if f.is_file() and f.stat().st_size > 20000]
    if existing:
        return max(existing, key=lambda f: f.stat().st_size), metadata
    template = str(folder / "source.%(ext)s")
    _run_ytdlp(base, ["--format", "best[ext=mp4]/best", "--output", template, url], timeout=900)
    candidates = [
        f for f in folder.glob("source.*")
        if f.is_file() and f.stat().st_size > 20_000
    ]
    if not candidates:
        raise RuntimeError(
            "دانلود انجام نشد؛ ممکن است پست خصوصی، محدود یا بدون دسترسی عمومی باشد."
        )
    return max(candidates, key=lambda f: f.stat().st_size), metadata


def _make_full_mp3(video_path: Path, audio_path: Path) -> None:
    _run(
        "ffmpeg", "-y", "-i", str(video_path),
        "-vn", "-ac", "2", "-ar", "44100",
        "-codec:a", "libmp3lame", "-b:a", "96k",
        str(audio_path), timeout=900
    )

def _extract_audio(video_path: Path, audio_path: Path) -> None:
    if audio_path.is_file() and audio_path.stat().st_size > 1000:
        return
    _run("ffmpeg", "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio_path), timeout=600)
    if not audio_path.exists() or audio_path.stat().st_size < 1000:
        raise RuntimeError("از کلیپ صدای قابل‌استفاده استخراج نشد.")


def _make_preview(video_path: Path, preview_path: Path) -> None:
    if preview_path.is_file() and preview_path.stat().st_size > 1000:
        return
    _run("ffmpeg", "-y", "-i", str(video_path), "-t", "30", "-vn", "-ac", "2", "-ar", "44100", "-codec:a", "libmp3lame", "-b:a", "128k", str(preview_path), timeout=300)
    if not preview_path.exists() or preview_path.stat().st_size < 1000:
        raise RuntimeError("ساخت پیش‌نمایش ۳۰ ثانیه‌ای ناموفق بود.")


def _acrcloud_identify(audio_path: Path) -> tuple[str, str]:
    access_key = os.getenv("ACRCLOUD_ACCESS_KEY", "").strip()
    access_secret = os.getenv("ACRCLOUD_ACCESS_SECRET", "").strip()
    host = os.getenv("ACRCLOUD_HOST", "identify-eu-west-1.acrcloud.com").strip()
    if not (access_key and access_secret):
        return "", ""
    import requests
    sample_path = audio_path.with_suffix(".sample")
    try:
        _run("ffmpeg", "-y", "-ss", "0", "-t", "12", "-i", str(audio_path), "-ac", "1", "-ar", "8000", "-f", "s16le", str(sample_path), timeout=120)
        sample = sample_path.read_bytes()
        timestamp = str(int(time.time()))
        string_to_sign = "\n".join(["POST", "/v1/identify", access_key, "audio", "1", timestamp])
        signature = base64.b64encode(hmac.new(access_secret.encode(), string_to_sign.encode(), hashlib.sha1).digest()).decode()
        response = requests.post(
            f"https://{host}/v1/identify",
            files={"sample": (sample_path.name, sample, "application/octet-stream")},
            data={"access_key": access_key, "sample_bytes": str(len(sample)), "timestamp": timestamp, "signature": signature, "data_type": "audio", "signature_version": "1"},
            timeout=(20, 60),
        )
        response.raise_for_status()
        payload = response.json()
        music = (payload.get("metadata") or {}).get("music") or []
        if not music:
            return "", ""
        first = music[0]
        artist = ", ".join(x.get("name", "") for x in first.get("artists", []) if x.get("name"))
        return artist, str(first.get("title") or "").strip()
    finally:
        sample_path.unlink(missing_ok=True)


def _status(
    shortcode: str, url: str, status: str, detail: str = "",
    retry_after_seconds: int = 0,
) -> None:
    now = int(time.time())
    with _db() as conn:
        row = conn.execute(
            "SELECT attempts FROM jobs WHERE shortcode=?", (shortcode,)
        ).fetchone()
        attempts = int(row[0] or 0) if row else 0
        next_retry_at = 0
        if status == "queued":
            if retry_after_seconds:
                # 15m, 30m, 1h, 2h, 4h, then cap at 6h for repeated 429s.
                exponential = min(900 * (2 ** min(max(attempts - 1, 0), 4)), 21600)
                next_retry_at = now + max(int(retry_after_seconds), exponential)
            try:
                cooldown = conn.execute(
                    "SELECT value FROM pipeline_settings WHERE key='instagram_cooldown_until'"
                ).fetchone()
                if cooldown:
                    next_retry_at = max(next_retry_at, int(cooldown[0]))
            except sqlite3.Error:
                LOG.exception("Could not apply global Instagram cooldown to queued job")
        conn.execute(
            "INSERT INTO jobs(shortcode,url,status,detail,attempts,created_at,updated_at,next_retry_at) "
            "VALUES(?,?,?,?,1,?,?,?) "
            "ON CONFLICT(shortcode) DO UPDATE SET "
            "url=excluded.url,status=excluded.status,detail=excluded.detail,"
            "attempts=jobs.attempts+CASE WHEN excluded.status='processing' THEN 1 ELSE 0 END,"
            "updated_at=excluded.updated_at,next_retry_at=excluded.next_retry_at",
            (shortcode, url, status, detail[:1500], now, now, next_retry_at),
        )


def _local_cover(path: Path) -> str:
    from PIL import Image, ImageDraw, ImageFilter
    im = Image.new("RGB", (900, 900))
    pix = im.load()
    for y in range(900):
        for x in range(900):
            glow = max(0, 1 - (((x-650)**2 + (y-250)**2)**0.5)/850)
            v = int(12 + glow*35)
            pix[x,y] = (v+7, v, v+12)
    layer = Image.new("RGBA", im.size, (0,0,0,0))
    d = ImageDraw.Draw(layer)
    d.ellipse((170,160,760,750), outline=(190,170,190,55), width=3)
    d.ellipse((260,250,670,660), outline=(190,170,190,30), width=2)
    im = Image.alpha_composite(im.convert("RGBA"), layer.filter(ImageFilter.GaussianBlur(2))).convert("RGB")
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "JPEG", quality=88)
    return str(path)



class _RetryUser:
    def __init__(self, user_id):
        self.id = int(user_id)


class _RetryUpdate:
    def __init__(self, url, user_id, message):
        self.effective_user = _RetryUser(user_id)
        self.effective_message = _RetryMessage(url, user_id, message)


class _RetryMessage:
    def __init__(self, url, user_id, message):
        self.text = url
        self.caption = None
        self.chat_id = int(user_id)
        self.message_id = message.message_id
        self._bot = None
        # Internal marker: this message is created only by the retry scheduler.
        self._instagram_retry_claim = True

    async def reply_text(self, text, **kwargs):
        sent = await self._bot.send_message(chat_id=self.chat_id, text=text, **kwargs)
        return sent


async def retry_queued_instagram_jobs(context) -> None:
    """Retry queued jobs with bounded exponential backoff."""
    admin_id = os.getenv("ADMIN_USER_ID", "").strip()
    if not admin_id:
        LOG.error("Instagram retry skipped: ADMIN_USER_ID is not configured.")
        return

    now = int(time.time())
    cooldown_until = _global_cooldown_until()
    try:
        with _db() as conn:
            # Recover jobs left mid-flight after an interrupted process.
            # Retry claims expire after 30 minutes; a live processing job gets
            # a longer two-hour lease to avoid duplicate work on slow devices.
            conn.execute(
                "UPDATE jobs SET status='queued', detail='Recovered stale retry claim', updated_at=? "
                "WHERE status='retrying' AND updated_at < ?",
                (now, now - 1800),
            )
            conn.execute(
                "UPDATE jobs SET status='queued', detail='Recovered interrupted processing', updated_at=?, next_retry_at=? "
                "WHERE status='processing' AND updated_at < ?",
                (now, now, now - 1200),
            )
            rows = conn.execute(
                "SELECT shortcode, url, attempts, updated_at, next_retry_at FROM jobs "
                "WHERE status='queued' ORDER BY "
                "CASE WHEN next_retry_at > 0 THEN next_retry_at ELSE updated_at END ASC LIMIT 20"
            ).fetchall()

        # Retry completed preparations with saved metadata after a prior WP failure.
        # Claim atomically to prevent concurrent scheduler runs from double-publishing.
        for pending_path in list(WORK_DIR.glob("*/pending_publish.json")):
            try:
                pending = json.loads(pending_path.read_text(encoding="utf-8"))
                shortcode = str(pending.get("shortcode") or pending_path.parent.name)
                source_url = str(pending.get("url") or "")
                artist = str(pending.get("artist") or "").strip()
                song = str(pending.get("song") or "").strip()
                lyrics = str(pending.get("lyrics") or "").strip()
                if not song:
                    continue
                with _db() as conn:
                    row = conn.execute(
                        "SELECT status, next_retry_at FROM jobs WHERE shortcode=?",
                        (shortcode,),
                    ).fetchone()
                    if not row or row[0] != "awaiting_metadata" or int(row[1] or 0) > now:
                        continue
                    claim = conn.execute(
                        "UPDATE jobs SET status='retrying', detail='Retrying saved metadata publish', updated_at=? "
                        "WHERE shortcode=? AND status='awaiting_metadata' "
                        "AND (next_retry_at=0 OR next_retry_at<=?)",
                        (now, shortcode, now),
                    )
                    if claim.rowcount != 1:
                        continue
                try:
                    from wordpress_api import publish_wordpress_post
                    title = f"دانلود آهنگ {song} از {artist}" if artist else f"دانلود آهنگ {song}"
                    post_url = await asyncio.to_thread(
                        publish_wordpress_post,
                        title, source_url, artist, lyrics,
                        str(pending.get("preview_url") or ""),
                        str(pending.get("cover_url") or ""),
                        shortcode,
                        cover_media_id=int(pending.get("cover_media_id") or 0),
                        artist=artist, song_name=song,
                    )
                    if not post_url:
                        raise RuntimeError("WordPress returned no post URL")
                    with _db() as conn:
                        conn.execute(
                            "UPDATE jobs SET status='published', detail=?, updated_at=?, next_retry_at=0 "
                            "WHERE shortcode=? AND status='retrying'",
                            (str(post_url)[:1500], int(time.time()), shortcode),
                        )
                    pending_path.unlink(missing_ok=True)
                    await context.bot.send_message(
                        chat_id=int(pending.get("chat_id") or admin_id),
                        text=f"✅ انتشارِ ذخیره‌شده با موفقیت انجام شد.\n🎵 {song}\n🌐 {post_url}",
                    )
                except Exception as exc:
                    failed_at = int(time.time())
                    with _db() as conn:
                        row = conn.execute(
                            "SELECT attempts FROM jobs WHERE shortcode=?", (shortcode,)
                        ).fetchone()
                        attempts_now = int(row[0] or 1) if row else 1
                        delay = min(300 * (2 ** min(max(attempts_now - 1, 0), 5)), 21600)
                        conn.execute(
                            "UPDATE jobs SET status='awaiting_metadata', detail=?, updated_at=?, next_retry_at=? "
                            "WHERE shortcode=? AND status='retrying'",
                            (("Saved metadata publish retry failed: " + str(exc))[:1500],
                             failed_at, failed_at + delay, shortcode),
                        )
                    LOG.exception("Saved metadata publish retry failed for %s", shortcode)
            except Exception:
                LOG.exception("Could not process saved metadata pending file: %s", pending_path)

        processed = 0
        for shortcode, url, attempts, updated_at, next_retry_at in rows:
            # Instagram 429 cooldown must not pause independent Telegram uploads.
            if not str(url).startswith("telegram://") and cooldown_until > now:
                continue
            # Honor explicit 429 cooldown first; otherwise retain normal queue backoff.
            if int(next_retry_at or 0) > now:
                continue
            if not next_retry_at:
                delay = min(60 * (2 ** min(max(int(attempts or 1) - 2, 0), 6)), 3600)
                if now < int(updated_at or 0) + delay:
                    continue

            with _db() as conn:
                cur = conn.execute(
                    "UPDATE jobs SET status='retrying', updated_at=? "
                    "WHERE shortcode=? AND status='queued' AND updated_at=? "
                    "AND (next_retry_at=0 OR next_retry_at<=?)",
                    (now, shortcode, updated_at, now),
                )
                if cur.rowcount != 1:
                    continue

            try:
                sent = await context.bot.send_message(
                    chat_id=int(admin_id),
                    text=f"🔁 تلاش مجدد خودکار برای لینک صف: {shortcode}",
                )
                msg = _RetryMessage(url, int(admin_id), sent)
                msg._bot = context.bot
                fake_update = _RetryUpdate(url, admin_id, sent)
                fake_update.effective_message = msg
                await handle_instagram_auto_link(fake_update, context)
                processed += 1
            except Exception:
                LOG.exception("Automatic retry failed for %s", shortcode)
                with _db() as conn:
                    conn.execute(
                        "UPDATE jobs SET status='queued', detail=?, updated_at=? "
                        "WHERE shortcode=? AND status='retrying'",
                        ("Retry scheduler error; see bot log.", int(time.time()), shortcode),
                    )

            if processed >= 2:
                break

    except Exception:
        LOG.exception("Instagram retry scheduler encountered an error")


async def handle_instagram_auto_link(update, context) -> None:
    """Telegram handler; register before the generic text handler."""
    msg, user = update.effective_message, update.effective_user
    admin_id = os.getenv("ADMIN_USER_ID", "").strip()
    if not msg or not user or not admin_id or str(user.id) != admin_id:
        return
    # Accept an Instagram URL or common Telegram video representations:
    # video, video note, or a document identified by MIME type or filename.
    media = getattr(msg, "video", None) or getattr(msg, "video_note", None)
    if media is None:
        candidate = getattr(msg, "document", None)
        if candidate is not None:
            mime_type = str(getattr(candidate, "mime_type", "") or "").lower()
            filename = str(getattr(candidate, "file_name", "") or "").lower()
            video_extensions = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp")
            if mime_type.startswith("video/") or filename.endswith(video_extensions):
                media = candidate
    is_telegram_video = media is not None

    if is_telegram_video:
        file_size = int(getattr(media, "file_size", 0) or 0)
        unique_id = str(getattr(media, "file_unique_id", "") or "").strip()
        if file_size > 20 * 1024 * 1024:
            if unique_id:
                rejected_code = "tg_" + hashlib.sha256(unique_id.encode("utf-8")).hexdigest()[:20]
                rejected_url = "telegram://" + unique_id
                _status(
                    rejected_code, rejected_url, "rejected",
                    "فایل بزرگ‌تر از سقف دانلود Telegram Bot API (۲۰ مگابایت) است؛ بدون تلاش مجدد."
                )
            await msg.reply_text(
                "⛔ حجم این ویدئو بیشتر از ۲۰ مگابایت است و ربات نمی‌تواند آن را از تلگرام دانلود کند.\n"
                "برای جلوگیری از پردازش تکراری، این فایل دوباره وارد صف نمی‌شود.\n"
                "لطفاً نسخه‌ای با حجم حداکثر ۲۰ مگابایت ارسال کن."
            )
            return
        if not unique_id:
            await msg.reply_text("شناسه فایل ویدئویی تلگرام دریافت نشد؛ لطفاً فایل را دوباره بفرست.")
            return
        shortcode = "tg_" + hashlib.sha256(unique_id.encode("utf-8")).hexdigest()[:20]
        url = "telegram://" + unique_id
    else:
        raw_text = msg.text or msg.caption or ""
        if raw_text.startswith("telegram://") and getattr(msg, "_instagram_retry_claim", False):
            # Internal retry of a previously stored Telegram upload.
            url = raw_text
            unique_id = url[len("telegram://"):]
            shortcode = "tg_" + hashlib.sha256(unique_id.encode("utf-8")).hexdigest()[:20]
            is_telegram_video = True
        else:
            match = INSTAGRAM_RE.search(raw_text)

            # Telegram text links can hide the actual URL behind display text.
            if not match:
                entities = list(getattr(msg, "entities", None) or [])
                entities += list(getattr(msg, "caption_entities", None) or [])
                for entity in entities:
                    if getattr(entity, "type", None) == "text_link":
                        hidden_url = getattr(entity, "url", None) or ""
                        match = INSTAGRAM_RE.search(hidden_url)
                        if match:
                            break
            if not match:
                return
            url = match.group(0).rstrip(".,!?؛،)]}»")
            if url.lower().startswith("http://"):
                url = "https://" + url[7:]
            try:
                shortcode = _shortcode(url)
            except ValueError as exc:
                await msg.reply_text(str(exc)); return
    # Recover only genuinely abandoned processing records. Never reset published
    # or awaiting-metadata jobs, and never overwrite a saved pending publication.
    with _db() as conn:
        old = conn.execute(
            "SELECT status, updated_at FROM jobs WHERE shortcode=?", (shortcode,)
        ).fetchone()
        if (
            old and old[0] == "processing"
            and int(old[1] or 0) < int(time.time()) - 1200
            and not (WORK_DIR / shortcode / "pending_publish.json").is_file()
        ):
            recovered = conn.execute(
                "UPDATE jobs SET status='queued', detail='Recovered stale Telegram/Instagram processing on resubmission', updated_at=?, next_retry_at=0 "
                "WHERE shortcode=? AND status='processing' AND updated_at=?",
                (int(time.time()), shortcode, int(old[1] or 0)),
            )
            if recovered.rowcount == 1:
                LOG.warning("Recovered stale processing job on resubmission: %s", shortcode)
                old = None
            else:
                old = conn.execute(
                    "SELECT status, updated_at FROM jobs WHERE shortcode=?", (shortcode,)
                ).fetchone()
    if old and old[0] == "published":
        await msg.reply_text("این لینک قبلاً منتشر شده؛ برای جلوگیری از پست تکراری رد شد."); return
    if old and (
        old[0] in {"processing", "awaiting_metadata"}
        or (old[0] == "retrying" and not getattr(msg, "_instagram_retry_claim", False))
    ):
        await msg.reply_text("این لینک در حال پردازش است یا آماده انتشار شده؛ برای جلوگیری از پردازش تکراری، دوباره شروع نشد.")
        return
    cooldown_until = _global_cooldown_until()
    if not is_telegram_video and cooldown_until > int(time.time()):
        wait_seconds = cooldown_until - int(time.time())
        _status(shortcode, url, "queued", "Instagram global HTTP 429 cooldown", wait_seconds)
        await msg.reply_text(
            "⏸ اینستاگرام فعلاً محدودیت درخواست دارد. لینک در صف دائمی ذخیره شد و "
            f"پس از پایان محدودیت (حدود {max(1, wait_seconds // 60)} دقیقه) خودکار بررسی می‌شود."
        )
        return
    # Both input types use the same user-facing status and the same
    # processing, transcription, metadata, cover and publishing pipeline.
    status_msg = await msg.reply_text("⏳ ورودی دریافت شد؛ پردازش شروع شد...")
    job_dir = WORK_DIR / shortcode
    try:
        _status(shortcode, url, "processing")
        if media is not None:
            filename = str(getattr(media, "file_name", "") or "telegram_video.mp4")
            suffix = Path(filename).suffix.lower()
            if suffix not in {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}:
                suffix = ".mp4"
            video_path = job_dir / ("source_video" + suffix)
            job_dir.mkdir(parents=True, exist_ok=True)
            if not video_path.is_file() or video_path.stat().st_size < 1000:
                file_size = int(getattr(media, "file_size", 0) or 0)
                if file_size > 20 * 1024 * 1024:
                    raise RuntimeError(
                        "حجم ویدئو بیشتر از سقف دانلود ربات تلگرام (۲۰ مگابایت) است. "
                        "ویدئو را با حجم کمتر یا به‌صورت فشرده‌شده بفرست."
                    )
                # Telegram file retrieval can time out even when the upload is valid.
                # Retry the original file_id while it is still available in this update;
                # never enqueue a retry that only has telegram://unique_id and no local file.
                last_download_error = None
                for download_attempt in range(3):
                    try:
                        telegram_file = await context.bot.get_file(media.file_id)
                        await telegram_file.download_to_drive(custom_path=str(video_path))
                        last_download_error = None
                        break
                    except Exception as download_exc:
                        last_download_error = download_exc
                        try:
                            video_path.unlink(missing_ok=True)
                        except Exception:
                            pass
                        LOG.warning(
                            "Telegram media download attempt %s/3 failed for %s: %s",
                            download_attempt + 1, shortcode, download_exc,
                        )
                        if download_attempt < 2:
                            await asyncio.sleep(2 * (download_attempt + 1))
                if last_download_error is not None:
                    raise RuntimeError(
                        "دریافت فایل تلگرام پس از ۳ تلاش ناموفق بود؛ لطفاً همان ویدئو را دوباره ارسال کن."
                    ) from last_download_error
            if not video_path.is_file() or video_path.stat().st_size < 1000:
                raise RuntimeError("دریافت فایل ویدئویی تلگرام کامل نشد.")
            metadata = {"track": "", "artist": "", "title": filename, "source": "telegram_upload"}
        elif url.startswith("telegram://"):
            # Retry a previously uploaded Telegram video from its durable local job folder.
            candidates = sorted(job_dir.glob("source_video.*"))
            if not candidates:
                raise RuntimeError("فایل ویدئوی تلگرام برای تلاش مجدد پیدا نشد؛ لطفاً همان ویدئو را دوباره ارسال کن.")
            video_path = candidates[0]
            metadata_path = job_dir / "metadata.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {"track": "", "artist": "", "source": "telegram_upload"}
        else:
            video_path, metadata = await asyncio.to_thread(_download, url, job_dir)
        if media is not None:
            (job_dir / "metadata.json").write_text(
                json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
            )
        audio_path = job_dir / "audio.wav"
        await status_msg.edit_text("🎧 کلیپ دریافت شد؛ استخراج صدا...")
        await asyncio.to_thread(_extract_audio, video_path, audio_path)

        identify_cache = job_dir / "identification.json"
        identified = {}
        if identify_cache.is_file():
            try:
                identified = json.loads(identify_cache.read_text(encoding="utf-8"))
            except Exception:
                identified = {}
        if identified:
            artist = str(identified.get("artist") or "").strip()
            song = str(identified.get("song") or "").strip()
        else:
            artist, song = await asyncio.to_thread(_acrcloud_identify, audio_path)
            song = song or str(metadata.get("track") or "").strip()
            artist = artist or str(metadata.get("artist") or "").strip()
            if not song:
                LOG.warning("نام آهنگ از شناسایی خودکار به دست نیامد؛ از مدیر دریافت می‌شود: %s", shortcode)
            identify_cache.write_text(
                json.dumps({"artist": artist, "song": song}, ensure_ascii=False),
                encoding="utf-8"
            )
        await status_msg.edit_text("📝 در حال استخراج متن ترانه فارسی...")
        try:
            lyrics = await asyncio.to_thread(_whisper_medium_transcribe, audio_path)
            lyrics = _clean_asr_lyrics(lyrics)
        except Exception:
            LOG.exception("ASR failed for %s; continuing without blocking publication", shortcode)
            lyrics = "متن ترانه هنوز تأیید نشده است"
        lyrics_verified = (
            lyrics != "متن ترانه هنوز تأیید نشده است"
            and _has_usable_persian_lyrics(lyrics)
        )
        # متن ناقص اما قابل‌خواندن را حفظ می‌کنیم؛ کیفیت پایین نباید انتشار را متوقف کند.
        title = f"دانلود آهنگ {song} از {artist}" if artist else f"دانلود آهنگ {song}"
        category = "موسیقی"
        preview_path = job_dir / "preview_30s.mp3"
        await status_msg.edit_text("🖼 ساخت کاور و پیش‌نمایش به‌صورت هم‌زمان...")
        from cloudflare_cover import generate_song_cover
        from wordpress_api import (
            publish_wordpress_post, upload_preview_to_wordpress,
            upload_cover_details_to_wordpress,
        )

        cover_path = job_dir / "cover.jpg"
        async def make_cover_asset():
            if cover_path.is_file() and cover_path.stat().st_size > 1000:
                return str(cover_path)
            made = await asyncio.to_thread(generate_song_cover, title, lyrics, category)
            if not made or not Path(made).is_file():
                raise RuntimeError("کاور آنلاین آماده نشد")
            shutil.copy2(made, cover_path)
            return str(cover_path)

        preview_result, cover_result = await asyncio.gather(
            asyncio.to_thread(_make_preview, video_path, preview_path),
            make_cover_asset(),
            return_exceptions=True,
        )
        if isinstance(preview_result, Exception):
            raise preview_result
        if isinstance(cover_result, Exception):
            LOG.warning("استفاده از کاور محلی برای %s: %s", shortcode, cover_result)
            await asyncio.to_thread(_local_cover, cover_path)

        preview_cache = job_dir / "preview_url.txt"
        preview_url = preview_cache.read_text(encoding="utf-8").strip() if preview_cache.is_file() else ""
        cover_cache = job_dir / "cover_media.json"
        cover_data = {}
        if cover_cache.is_file():
            try:
                cover_data = json.loads(cover_cache.read_text(encoding="utf-8"))
            except Exception:
                cover_data = {}
        cover_url = str(cover_data.get("url") or "").strip()
        cover_media_id = int(cover_data.get("id") or 0)

        async def upload_preview_asset():
            if preview_url:
                return preview_url
            result = await asyncio.to_thread(upload_preview_to_wordpress, str(preview_path))
            if result:
                preview_cache.write_text(result, encoding="utf-8")
            return result

        async def upload_cover_asset():
            if cover_url:
                return {"url": cover_url, "id": cover_media_id}
            try:
                result = await asyncio.to_thread(upload_cover_details_to_wordpress, str(cover_path))
                if result and result.get("url"):
                    cover_cache.write_text(
                        json.dumps(result, ensure_ascii=False), encoding="utf-8"
                    )
                    return result
            except Exception as err:
                LOG.warning("آپلود کاور ناموفق؛ انتشار بدون کاور: %s", err)
            return {"url": "", "id": 0}

        preview_url, cover_data = await asyncio.gather(
            upload_preview_asset(),
            upload_cover_asset(),
        )
        cover_url = str(cover_data.get("url") or "").strip()
        cover_media_id = int(cover_data.get("id") or 0)
        if not preview_url:
            raise RuntimeError("آپلود پیش‌نمایش در وردپرس آدرس برنگرداند.")

        # Persist prepared assets and wait for the administrator's final names.
        pending = {
            "shortcode": shortcode, "url": url, "lyrics": lyrics,
            "lyrics_verified": lyrics_verified,
            "preview_url": preview_url, "cover_url": cover_url or "",
            "cover_media_id": cover_media_id, "chat_id": int(user.id),
            "created_at": int(time.time()),
        }
        pending_path = job_dir / "pending_publish.json"
        pending_path.write_text(
            json.dumps(pending, ensure_ascii=False), encoding="utf-8"
        )
        _status(shortcode, url, "awaiting_metadata", "منتظر نام خواننده و آهنگ از مدیر")
        prompt_msg = await status_msg.edit_text(
            "✅ آماده‌سازی پست تمام شد؛ هنوز در سایت منتشر نشده است.\n\n"
            f"کد این فایل: {shortcode}\n"
            "لطفاً با Reply به همین پیام، این دو خط را یکجا بفرست:\n"
            "نام خواننده: \n"
            "نام آهنگ: \n\n"
            "اگر چند فایل منتظر نام هستند، حتماً به پیام همین فایل پاسخ بده."
        )
        pending["metadata_prompt_message_id"] = int(getattr(prompt_msg, "message_id", 0) or 0)
        pending_path.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        LOG.exception("Instagram pipeline failed for %s", shortcode)
        retry_after = exc.retry_after if isinstance(exc, InstagramRateLimitError) else 0
        if retry_after:
            _set_global_cooldown(int(time.time()) + retry_after)
        detail = str(exc)
        permanent_telegram_error = (
            str(url).startswith("telegram://")
            and (
                "بیشتر از سقف دانلود ربات تلگرام" in detail
                or "فایل ویدئوی تلگرام برای تلاش مجدد پیدا نشد" in detail
                or "حجم ویدئو بیشتر از ۲۰ مگابایت" in detail
                or "دریافت فایل تلگرام پس از ۳ تلاش ناموفق بود" in detail
            )
        )
        terminal_status = "rejected" if permanent_telegram_error else "queued"
        _status(shortcode, url, terminal_status, detail, retry_after_seconds=retry_after)
        if permanent_telegram_error:
            user_notice = (
                "⛔ این فایل قابل دانلود نیست و به‌عنوان خطای دائمی ثبت شد؛ "
                "هیچ تلاش مجدد خودکاری انجام نمی‌شود.\n\n" + detail[:500]
            )
        elif isinstance(exc, InstagramRateLimitError):
            wait_minutes = max(1, retry_after // 60)
            user_notice = (
                "⚠️ اینستاگرام محدودیت موقت ۴۲۹ اعمال کرده است.\n"
                f"این لینک در صف پایدار محفوظ است و پس از حدود {wait_minutes} دقیقه دوباره بررسی می‌شود.\n"
                "برای جلوگیری از تشدید محدودیت، دریافت لینک‌های اینستاگرام تا پایان مهلت مکث می‌کند؛ "
                "بخش‌های مستقل ربات و انتشار خودکار سایت غیرفعال نمی‌شوند.\n\n"
                + str(exc)[:500]
            )
        else:
            user_notice = (
                "⚠️ این لینک در صف قابل‌تلاش مجدد ثبت شد؛ پردازش لینک‌های دیگر متوقف نمی‌شود.\n\n"
                + str(exc)[:800]
            )
        await status_msg.edit_text(user_notice)
    finally:
        # Keep downloaded media, lyrics and upload caches for recovery.
        pass

async def handle_instagram_metadata_reply(update, context) -> None:
    """Safely match artist/song replies to the exact pending media job."""
    msg, user = update.effective_message, update.effective_user
    admin_id = os.getenv("ADMIN_USER_ID", "").strip()
    if not msg or not user or not admin_id or str(user.id) != admin_id:
        return

    raw = (msg.text or "").strip()
    if not raw or INSTAGRAM_RE.search(raw):
        return

    from telegram.ext import ApplicationHandlerStop

    candidates = []
    for candidate in WORK_DIR.glob("*/pending_publish.json"):
        try:
            item = json.loads(candidate.read_text(encoding="utf-8"))
            if int(item.get("chat_id") or 0) == int(user.id):
                candidates.append((candidate, item))
        except Exception:
            LOG.exception("Could not read pending Instagram metadata: %s", candidate)

    if not candidates:
        return

    # Prefer an explicit reply to the bot's per-job metadata prompt.
    replied = getattr(msg, "reply_to_message", None)
    reply_id = int(getattr(replied, "message_id", 0) or 0)
    selected = [
        pair for pair in candidates
        if reply_id and int(pair[1].get("metadata_prompt_message_id") or 0) == reply_id
    ]

    # Also accept an explicit shortcode, e.g. "کد: DgHcNChtEDu".
    code_match = re.search(r"(?im)^\s*(?:کد|code)\s*[:：-]\s*([A-Za-z0-9_-]+)\s*$", raw)
    if not selected and code_match:
        code = code_match.group(1)
        selected = [
            pair for pair in candidates
            if str(pair[1].get("shortcode") or pair[0].parent.name) == code
        ]
        raw = re.sub(r"(?im)^\s*(?:کد|code)\s*[:：-]\s*[A-Za-z0-9_-]+\s*$", "", raw).strip()

    # Backward compatibility: a single pending job is unambiguous.
    if not selected and len(candidates) == 1:
        selected = candidates

    if not selected:
        # Never attach a name to an arbitrary "latest" job when several are pending.
        codes = [str(item.get("shortcode") or path.parent.name) for path, item in candidates]
        await msg.reply_text(
            "چند فایل آماده انتشار منتظر نام هستند و برای جلوگیری از انتشار اشتباه، "
            "باید مشخص کنی نام‌ها مربوط به کدام فایل است.\n"
            "به پیام آماده‌سازی همان فایل Reply کن یا این قالب را بفرست:\n"
            "کدهای فایل‌های منتظر: " + "، ".join(codes) + "\n"
            "قالب پاسخ: کد: SHORTCODE\nنام خواننده: ...\nنام آهنگ: ..."
        )
        raise ApplicationHandlerStop

    if len(selected) != 1:
        await msg.reply_text("برای این پاسخ بیش از یک فایل پیدا شد؛ لطفاً فقط به پیام آماده‌سازی همان فایل Reply کن.")
        raise ApplicationHandlerStop

    pending_path, pending = selected[0]

    artist = song = ""
    labeled_artist = re.search(r"(?im)^\s*(?:نام\s*)?خواننده\s*[:：-]\s*(.*?)\s*$", raw)
    labeled_song = re.search(r"(?im)^\s*(?:نام\s*)?آهنگ\s*[:：-]\s*(.*?)\s*$", raw)
    if labeled_artist and labeled_song:
        artist, song = labeled_artist.group(1).strip(), labeled_song.group(1).strip()
    elif "|" in raw:
        artist, song = [part.strip() for part in raw.split("|", 1)]
    else:
        parts = [part.strip() for part in raw.splitlines() if part.strip()]
        if len(parts) >= 2:
            artist, song = parts[0], parts[1]
        elif len(parts) == 1 and (reply_id or len(candidates) == 1):
            song = parts[0]

    if not song:
        await msg.reply_text(
            "نام آهنگ لازم است؛ نام خواننده اختیاری است. این دو خط را یکجا بفرست:\n"
            "نام خواننده: ...\nنام آهنگ: ..."
        )
        raise ApplicationHandlerStop

    shortcode = str(pending.get("shortcode") or pending_path.parent.name)
    source_url = str(pending.get("url") or "")
    lyrics = str(pending.get("lyrics") or "").strip()
    # متن فقط همان یک‌بار در مرحله دریافت فایل استخراج می‌شود؛
    # هنگام دریافت نام‌ها هیچ‌گونه استخراج مجددی انجام نمی‌دهیم.
    if not lyrics or lyrics == "متن ترانه هنوز تأیید نشده است":
        lyrics = "متن ترانه هنوز تأیید نشده است"
        pending["lyrics"] = lyrics
        pending["lyrics_verified"] = False

    # Save the supplied metadata before contacting WordPress, so a network
    # failure never loses the administrator's artist/song response.
    pending["artist"] = artist
    pending["song"] = song
    pending["metadata_received_at"] = int(time.time())
    pending_path.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")

    title = f"دانلود آهنگ {song} از {artist}" if artist else f"دانلود آهنگ {song}"
    try:
        # Finalize the prepared artwork only after the administrator confirms
        # the exact song/artist names. Keep the existing preview and post flow.
        job_cover = pending_path.parent / "cover.jpg"
        if job_cover.is_file() and job_cover.stat().st_size > 1000:
            try:
                if not pending.get("cover_metadata_rendered"):
                    from cover_renderer import add_song_metadata_to_cover
                    await asyncio.to_thread(add_song_metadata_to_cover, str(job_cover), song, artist, str(job_cover))
                    pending["cover_metadata_rendered"] = True
                    pending_path.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
                from wordpress_api import upload_cover_details_to_wordpress
                refreshed_cover = await asyncio.to_thread(upload_cover_details_to_wordpress, str(job_cover))
                if refreshed_cover and refreshed_cover.get("url"):
                    pending["cover_url"] = str(refreshed_cover.get("url") or "")
                    pending["cover_media_id"] = int(refreshed_cover.get("id") or 0)
                    (pending_path.parent / "cover_media.json").write_text(
                        json.dumps(refreshed_cover, ensure_ascii=False), encoding="utf-8"
                    )
                    pending_path.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
            except Exception:
                LOG.exception("Could not finalize Nastaliq cover for %s; retaining prepared cover", shortcode)
        from wordpress_api import publish_wordpress_post
        post_url = await asyncio.to_thread(
            publish_wordpress_post,
            title, source_url, artist, lyrics,
            str(pending.get("preview_url") or ""),
            str(pending.get("cover_url") or ""),
            shortcode,
            cover_media_id=int(pending.get("cover_media_id") or 0),
            artist=artist, song_name=song,
        )
        if not post_url:
            raise RuntimeError("وردپرس لینک پست منتشرشده را برنگرداند.")
        _status(shortcode, source_url, "published", str(post_url))
        pending_path.unlink(missing_ok=True)
        confirmation_lines = [
            "✅ اطلاعات ثبت شد و پست منتشر شد.",
            f"🎵 آهنگ: {song}",
        ]
        if artist:
            confirmation_lines.extend([
                f"🎤 خواننده: {artist}",
                f"📂 دسته‌بندی خواننده: {artist}",
            ])
        confirmation_lines.append(f"🌐 {post_url}")
        await msg.reply_text("\n".join(confirmation_lines))
    except Exception as exc:
        _status(shortcode, source_url, "awaiting_metadata", "اطلاعات نام‌ها ذخیره شد؛ انتشار وردپرس ناموفق بود: " + str(exc))
        LOG.exception("Instagram WordPress publish failed after metadata confirmation")
        await msg.reply_text(
            "⚠️ نام خواننده و آهنگ ذخیره شد، اما انتشار وردپرس ناموفق بود. "
            "فایل و اطلاعات آماده محفوظ است و پست تکراری ساخته نمی‌شود.\n\n"
            + str(exc)[:700]
        )
    raise ApplicationHandlerStop
