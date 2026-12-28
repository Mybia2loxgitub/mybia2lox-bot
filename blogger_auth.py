from pathlib import Path
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/blogger",
    "https://www.googleapis.com/auth/drive.file",
]

BASE = Path(__file__).parent
CLIENT = BASE / "client_secret.json"
TOKEN = BASE / "token.json"

if not CLIENT.exists():
    raise SystemExit("ERROR: client_secret.json not found")

flow = InstalledAppFlow.from_client_secrets_file(
    str(CLIENT), SCOPES
)

print("\nلینک ورود گوگل را در مرورگر گوشی باز کن.")
print("بعد از تأیید دسترسی، به Termux برمی‌گردی.\n")

credentials = flow.run_local_server(
    host="127.0.0.1",
    port=0,
    open_browser=False,
    authorization_prompt_message="Open this URL:\n{url}",
    success_message="Google authorization successful!",
    access_type="offline",
    prompt="consent",
)

TOKEN.write_text(credentials.to_json(), encoding="utf-8")
print("\nمجوز گوگل ذخیره شد.")

service = build("blogger", "v3", credentials=credentials)
result = service.blogs().listByUser(userId="self").execute()

blogs = result.get("items", [])

if not blogs:
    print("هیچ وبلاگی در این حساب پیدا نشد.")
else:
    for blog in blogs:
        print("\nنام وبلاگ:", blog.get("name"))
        print("آدرس:", blog.get("url"))
        print("شناسه وبلاگ:", blog.get("id"))

print("\nAUTH TEST FINISHED")
