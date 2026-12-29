#!/usr/bin/env bash
# Safely restart only the MyBia2Lox bot process belonging to this checkout.
set -Eeuo pipefail

BASE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$BASE_DIR"

LOCK_FILE="$BASE_DIR/.bot-instance.lock"

is_this_bot() {
    local pid="$1"
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    [[ -r "/proc/$pid/cmdline" && -e "/proc/$pid/cwd" ]] || return 1

    local proc_cwd proc_exe proc_cmd
    proc_cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
    proc_exe="$(basename "$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)")"
    proc_cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"

    [[ "$proc_cwd" == "$BASE_DIR" ]] || return 1
    [[ "$proc_exe" == python || "$proc_exe" == python[0-9]* ]] || return 1
    [[ " $proc_cmd " == *" main.py "* || " $proc_cmd " == *"/main.py "* ]] || return 1
    return 0
}

echo "[1/4] بررسی نسخه قبلی ربات..."
if [[ -s "$LOCK_FILE" ]]; then
    OLD_PID="$(head -n 1 "$LOCK_FILE" | tr -cd '0-9')"
    if [[ -n "$OLD_PID" ]] && is_this_bot "$OLD_PID"; then
        echo "نسخه قبلی ربات با PID $OLD_PID شناسایی شد؛ توقف امن..."
        kill -TERM "$OLD_PID" 2>/dev/null || true

        for _ in $(seq 1 20); do
            if ! is_this_bot "$OLD_PID"; then
                break
            fi
            sleep 0.5
        done

        if is_this_bot "$OLD_PID"; then
            echo "ربات پس از ۱۰ ثانیه خارج نشد؛ هویت فرایند دوباره بررسی می‌شود."
            if is_this_bot "$OLD_PID"; then
                kill -KILL "$OLD_PID" 2>/dev/null || true
            fi
        fi

        for _ in $(seq 1 10); do
            is_this_bot "$OLD_PID" || break
            sleep 0.5
        done

        if is_this_bot "$OLD_PID"; then
            echo "خطا: فرایند قبلی متوقف نشد. اجرای نسخه جدید لغو شد."
            exit 1
        fi
        echo "نسخه قبلی با موفقیت متوقف شد."
    else
        echo "PID داخل فایل قفل، فرایند ربات این پوشه نیست؛ برای ایمنی هیچ فرایندی متوقف نشد."
        if [[ -n "$OLD_PID" ]] && kill -0 "$OLD_PID" 2>/dev/null; then
            echo "اجرای نسخه جدید لغو شد تا فرایند ناشناس دست‌نخورده بماند."
            exit 1
        fi
        echo "قفل قدیمی و بدون فرایند فعال است؛ ادامه می‌دهیم."
    fi
else
    echo "PID ثبت‌شده‌ای وجود ندارد؛ ادامه می‌دهیم."
fi

echo "[2/4] بررسی نحوی فایل‌های اصلی..."
python -m py_compile main.py instagram_auto_pipeline.py || {
    echo "خطای نحوی وجود دارد؛ ربات اجرا نشد."
    exit 1
}

echo "[3/4] کنترل تنظیمات ضروری بدون نمایش مقادیر محرمانه..."
python - <<'PY'
from pathlib import Path
from dotenv import dotenv_values
import os

env_file = Path(".env")
values = dotenv_values(env_file) if env_file.exists() else {}
token = os.getenv("BOT_TOKEN") or values.get("BOT_TOKEN")
admin = os.getenv("ADMIN_USER_ID") or values.get("ADMIN_USER_ID")
if not token or not str(token).strip():
    raise SystemExit("خطا: BOT_TOKEN در .env تنظیم نشده است.")
if not admin or not str(admin).strip().isdigit():
    raise SystemExit("خطا: ADMIN_USER_ID در .env معتبر نیست.")
print("تنظیمات ضروری موجود است؛ هیچ مقدار محرمانه‌ای نمایش داده نشد.")
PY

echo "[4/4] اجرای ربات و زمان‌بندی صف..."
exec python -u main.py
