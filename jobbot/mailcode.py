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


def _login_failed(e):
    STATS["login_failed"] += 1
    if STATS["login_failed"] == 1:
        log(f"emailed codes: cannot sign in to the mailbox ({type(e).__name__}: "
            f"{'wrong user or app password' if 'auth' in str(e).lower() or 'credentials' in str(e).lower() else 'connection'}) "
            "- check the JOBBOT_IMAP_USER / JOBBOT_IMAP_PASSWORD secrets")


def fetch_codes(since, seen=(), connect=_connect):
    """One look at the mailbox: the codes in security-code emails that arrived after `since`,
    newest first, as (when, lowercased subject + text, code, message id). Messages in `seen`
    are skipped. A fresh session each time: an open IMAP session may not show mail that arrived
    after it started (the 6 Dec run found 3 codes and missed 19)."""
    if not configured() and connect is _connect:
        return []
    try:
        box = connect()
    except Exception as e:  # noqa: BLE001 - wrong password, network: the forms simply wait for the user
        _login_failed(e)
        return []
    day = time.strftime("%d-%b-%Y", time.gmtime(since - 86400))
    found = []
    try:
        try:
            box.noop()  # also ask an open session for new mail
        except Exception:  # noqa: BLE001
            pass
        for sender in SENDERS:
            status, data = box.search(None, "SINCE", day, "FROM", f'"{sender}"')
            ids = data[0].split() if status == "OK" and data and data[0] else []
            for mid in reversed(ids[-25:]):  # newest first
                status, parts = box.fetch(mid, "(BODY.PEEK[])")  # PEEK: never marks as read
                if status != "OK" or not parts or not isinstance(parts[0], tuple):
                    continue
                msg = email.message_from_bytes(parts[0][1])
                msgid = (msg.get("Message-ID") or "").strip() or f"{sender}:{mid!r}:{msg.get('Date')}"
                if msgid in seen:
                    continue
                when = email.utils.parsedate_to_datetime(msg.get("Date")).timestamp() if msg.get("Date") else 0
                if when < since - 60:
                    continue
                subject = str(make_header(decode_header(msg.get("Subject", ""))))
                body = _text(msg)
                code = extract_code(body)
                if code:
                    found.append((when, (subject + " " + body).lower(), code, msgid))
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass
    return sorted(found, key=lambda f: -f[0])


def pick(codes, company, since, only_one_waiting=False):
    """The code for this application: the newest email after `since` that names the company -
    or, when this is the only form waiting, the newest one at all. None if nothing fits."""
    name = (company or "").strip().lower()
    fresh = [c for c in codes if c[0] >= since - 60]
    named = [c for c in fresh if name and name in c[1]]
    if named:
        return named[0]
    return fresh[0] if fresh and only_one_waiting else None


def fetch_code(since, company=None, wait=90, poll=6, connect=_connect, sleep=time.sleep):
    """Wait up to `wait` seconds for this application's code (blocking; for the local tools)."""
    if not configured() and connect is _connect:
        return None
    deadline = time.time() + wait
    while True:
        hit = pick(fetch_codes(since, (), connect), company, since, only_one_waiting=True)
        if hit:
            return hit[2]
        if STATS["login_failed"] or time.time() + poll > deadline:
            if not STATS["login_failed"]:
                STATS["no_email"] += 1
            return None
        sleep(poll)


def enter_code(page, code):
    """Type the code into the form: one box per character (Greenhouse) or a single field."""
    boxes = page.locator('input[id^="security-input-"], input[maxlength="1"]:visible')
    n = boxes.count()
    if n >= len(code):
        for i, ch in enumerate(code):
            boxes.nth(i).fill(ch, timeout=5000)
        if "".join(boxes.nth(i).input_value() for i in range(len(code))) != code:
            # boxes that move the cursor on by themselves: clear them and type the code like a person
            for i in range(n):
                boxes.nth(i).fill("", timeout=5000)
            boxes.nth(0).click(timeout=5000)
            page.keyboard.type(code, delay=80)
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
