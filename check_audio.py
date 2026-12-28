import requests
import re
import html

page = "https://bia2lox.blogspot.com/2026/12/blog-post_09.html"

print("=== BIA2LOX AUDIO TEST ===")

try:
    r = requests.get(page, timeout=40)
    print("BLOG STATUS:", r.status_code)

    players = re.findall(
        r'<audio\b[^>]*>.*?</audio>',
        r.text,
        re.I | re.S
    )

    if not players:
        print("ERROR: AUDIO PLAYER NOT FOUND")
        raise SystemExit

    for i, player in enumerate(players, 1):
        print("\nPLAYER:", i)

        urls = re.findall(
            r'\bsrc\s*=\s*["\']([^"\']+)',
            player,
            re.I
        )

        for raw_url in urls:
            url = html.unescape(raw_url)

            print("URL:", url)

            a = requests.get(
                url,
                headers={"Range": "bytes=0-1023"},
                stream=True,
                timeout=60
            )

            data = next(a.iter_content(32), b"")
            content_type = a.headers.get("Content-Type", "")

            print("STATUS:", a.status_code)
            print("TYPE:", content_type)
            print("FINAL URL:", a.url)
            print("SIGNATURE:", data[:16].hex())

            if a.status_code in (200, 206) and (
                "audio/" in content_type.lower()
                or data[:3] == b"ID3"
                or data[:2] in (
                    b"\xff\xfb",
                    b"\xff\xf3",
                    b"\xff\xf2"
                )
            ):
                print("RESULT: AUDIO OK")
            else:
                print("RESULT: AUDIO ERROR")

            a.close()

except Exception as e:
    print("ERROR:", repr(e))

print("\n=== FINISHED ===")
