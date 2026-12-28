class RozblogNotConfigured(RuntimeError):
    """Raised until the site's real publishing flow has been verified."""

def publish_post(title: str, body_html: str, category: str, tags: list[str]) -> str:
    """
    Deliberately not implemented yet.

    The screenshots show the visible editor fields, but do not reveal the
    form's request method, hidden CSRF/session fields, category identifiers,
    or server response. Guessing these could publish malformed posts or
    expose the account. Complete this adapter only after inspecting a safe
    test submission in the user's own Rozblog account.
    """
    raise RozblogNotConfigured(
        "اتصال انتشار رزبلاگ هنوز با ارسال آزمایشی و بررسی پاسخ سرور تأیید نشده است."
    )
