"""Read the emailed security code some application forms ask for (Greenhouse: "we sent a code
to your email"), from the user's own mailbox, so the application can be finished.

Opt-in: only when JOBBOT_IMAP_USER and JOBBOT_IMAP_PASSWORD are set (GitHub secrets). For Gmail
the password is an *app password* (Google account -> Security -> App passwords), never the
account password; it can be revoked at any time. The mailbox is opened read-only, only recent
messages from the form's sender are read, nothing is deleted or marked, and neither the code nor
any message text is written to logs.

This confirms that the applicant owns the email address they applied with. It is not a CAPTCHA
and does not get around one: a CAPTCHA still stops the application for the user.
"""
import email
import email.utils
import imaplib
import os
import re
import time
from email.header import decode_header, make_header

from .util import log

# What happened to each emailed-code form this run, logged at the end (reasons only, never codes or mail).
STATS = {"entered": 0, "no_email": 0, "login_failed": 0, "no_field": 0}

SENDERS = ("greenhouse",)  # From: no-reply@us.greenhouse-mail.io and regional variants
# "Copy and paste this code into the security code field on your application: Ab3dE5fG"
TOKEN = re.compile(r"\b[A-Za-z0-9]{6,10}\b")


def configured():
    return bool(os.environ.get("JOBBOT_IMAP_USER") and os.environ.get("JOBBOT_IMAP_PASSWORD"))


def _text(msg):
    parts = []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_type() in ("text/plain", "text/html"):
            raw = part.get_payload(decode=True) or b""
            text = raw.decode(part.get_content_charset() or "utf-8", "replace")
            if part.get_content_type() == "text/html":
                text = re.sub(r"<(script|style).*?</\1>", " ", text, flags=re.S | re.I)
                text = re.sub(r"<[^>]+>", " ", text)
            parts.append(text)
    return re.sub(r"\s+", " ", " ".join(parts))


def _looks_like_code(t):
    # a digit, or capitals after the first letter ("X7KQ2PLM", "aB3dE5fG"); never an ordinary word
    return bool(re.search(r"\d", t)) or bool(re.search(r"[A-Z]", t[1:]) and re.search(r"[a-z]", t)) or (t.isupper() and len(t) >= 6)


def extract_code(text):
    """The code in a security-code email: the first code-like token after the word "code", or None."""
    m = re.search(r"\bcode\b", text, re.I)
    if not m:
        return None
    for tok in TOKEN.finditer(text, m.end()):
        if tok.start() - m.end() > 300:
            break
        if _looks_like_code(tok.group()):
            return tok.group()
    return None


def _connect():
    host = os.environ.get("JOBBOT_IMAP_HOST", "imap.gmail.com")
    box = imaplib.IMAP4_SSL(host, 993, timeout=30)
    box.login(os.environ["JOBBOT_IMAP_USER"], os.environ["JOBBOT_IMAP_PASSWORD"])
    box.select("INBOX", readonly=True)
    return box


def fetch_code(since, company=None, wait=90, poll=6, connect=_connect, sleep=time.sleep):
    """Wait up to `wait` seconds for a security-code email that arrived after `since` (unix time)
    and return the code. Prefers a message that names `company`. None when nothing arrives."""
    if not configured() and connect is _connect:
        return None
    deadline = time.time() + wait
    day = time.strftime("%d-%b-%Y", time.gmtime(since - 86400))
    try:
        box = connect()
    except Exception as e:  # noqa: BLE001 - wrong password, network: the form simply waits for the user
        STATS["login_failed"] += 1
        if STATS["login_failed"] == 1:
            log(f"emailed codes: cannot sign in to the mailbox ({type(e).__name__}: "
                f"{'wrong user or app password' if 'auth' in str(e).lower() or 'credentials' in str(e).lower() else 'connection'}) "
                "- check the JOBBOT_IMAP_USER / JOBBOT_IMAP_PASSWORD secrets")
        return None
    try:
        while True:
            found = []
            for sender in SENDERS:
                status, data = box.search(None, "SINCE", day, "FROM", f'"{sender}"')
                ids = data[0].split() if status == "OK" and data and data[0] else []
                for mid in reversed(ids[-10:]):  # newest first
                    status, parts = box.fetch(mid, "(BODY.PEEK[])")  # PEEK: never marks as read
                    if status != "OK" or not parts or not isinstance(parts[0], tuple):
                        continue
                    msg = email.message_from_bytes(parts[0][1])
                    when = email.utils.parsedate_to_datetime(msg.get("Date")).timestamp() if msg.get("Date") else 0
                    if when < since - 60:
                        continue
                    subject = str(make_header(decode_header(msg.get("Subject", ""))))
                    body = _text(msg)
                    code = extract_code(body)
                    if code:
                        named = bool(company) and company.lower() in (subject + " " + body).lower()
                        found.append((named, when, code))
            if found:
                return max(found)[2]  # the newest, preferring one that names the company
            if time.time() + poll > deadline:
                STATS["no_email"] += 1
                return None
            sleep(poll)
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass


def enter_code(page, code):
    """Type the code into the form: one box per character (Greenhouse) or a single field."""
    boxes = page.locator('input[id^="security-input-"], input[maxlength="1"]:visible')
    n = boxes.count()
    if n >= len(code):
        for i, ch in enumerate(code):
            boxes.nth(i).fill(ch, timeout=5000)
        return True
    single = page.locator('input[name*="code" i]:visible, input[id*="code" i]:visible, '
                          'input[autocomplete="one-time-code"]:visible, input[aria-label*="code" i]:visible')
    if single.count():
        single.first.fill(code, timeout=5000)
        return True
    return False


def summary():
    """One line for the run log, or None when nothing happened."""
    if not any(STATS.values()):
        return None
    return ("emailed codes: " + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in STATS.items() if v)
            + ("" if configured() else " (mailbox not configured)"))
