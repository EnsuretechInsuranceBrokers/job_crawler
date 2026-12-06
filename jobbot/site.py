"""The private dashboard on GitHub Pages: each run's postings, tailored resumes and cover
letters, readable only with your password.

GitHub Pages serves static files and cannot ask for a password, so everything is encrypted
here and decrypted in the browser:

- key  = PBKDF2-HMAC-SHA256(password, salt, 600 000 iterations)  (OWASP 2023 guidance)
- blob = 12-byte nonce || AES-256-GCM(ciphertext + tag), with the blob's name as associated
         data, so a file cannot be swapped for another one.

The salt is random and kept in the bot's encrypted memory, so a browser that chose "remember
me" stays signed in from run to run. Without JOBBOT_SITE_PASSWORD nothing is built, so the site
is never published unencrypted. Each run replaces the whole site.
"""
import base64
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .util import log

STATIC = os.path.join(os.path.dirname(__file__), "site_static")
ITERATIONS = 600_000
FORMAT = 1
# Stopped applications that still need you, listed (links only) for this many days
WAITING_DAYS = 14
WAITING = ("verification", "captcha", "needs_answers", "manual", "unconfirmed", "rejected", "error")
STATUS_LABEL = {
    "submitted": "Submitted", "dry_run_ok": "Ready (dry run)", "verification": "Email code",
    "captcha": "CAPTCHA", "needs_answers": "Needs answers", "manual": "Apply yourself",
    "unconfirmed": "Check inbox", "rejected": "Form refused", "ineligible": "Not eligible",
    "error": "Error", "closed": "Closed",
}


def derive_key(password, salt, iterations=ITERATIONS):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return kdf.derive(password.encode("utf-8"))


def seal(key, name, data):
    """nonce || AES-GCM(data), bound to `name` (associated data)."""
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, data, name.encode("utf-8"))


def unseal(key, name, blob):
    return AESGCM(key).decrypt(blob[:12], blob[12:], name.encode("utf-8"))


def _safe_url(url):
    return url if isinstance(url, str) and re.match(r"https?://", url) else None


def _file_entry(key, out, path, label, mime):
    """Encrypt one file into data/f/<random>.bin and describe it for the manifest."""
    if not path or not os.path.exists(path):
        return None
    fid = secrets.token_hex(12)
    name = f"f/{fid}.bin"
    with open(path, "rb") as fh:
        raw = fh.read()
    with open(os.path.join(out, "data", name), "wb") as fh:
        fh.write(seal(key, name, raw))
    return {"blob": name, "name": label, "type": mime, "size": len(raw)}


def build(results, state, profile, out, password, run=None, apply_url=None):
    """Write the encrypted site to `out` (replacing it). results: (job, outcome, pdf, used_llm)."""
    if not password:
        log("dashboard: JOBBOT_SITE_PASSWORD is not set - not built")
        return False
    salt_b64 = state.meta.get("site_salt") if state is not None else None
    if not salt_b64:
        salt_b64 = base64.b64encode(secrets.token_bytes(16)).decode()
        if state is not None:
            state.meta["site_salt"] = salt_b64
    salt = base64.b64decode(salt_b64)
    key = derive_key(password, salt)

    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(STATIC, out, ignore=shutil.ignore_patterns("tsconfig.json", "*.md"))
    os.makedirs(os.path.join(out, "data", "f"), exist_ok=True)
    open(os.path.join(out, ".nojekyll"), "w").close()

    person = re.sub(r"\W+", "_", profile.get("name", "")).strip("_") or "Resume"
    jobs = []
    for job, outcome, pdf, used_llm in results:
        folder = os.path.dirname(pdf) if pdf else None
        letter_txt, letter_pdf, shot = None, None, None
        if folder and os.path.isdir(folder):
            p = os.path.join(folder, "cover_letter.txt")
            if os.path.exists(p):
                with open(p, encoding="utf-8") as fh:
                    letter_txt = fh.read()
            letter_pdf = next((os.path.join(folder, f) for f in sorted(os.listdir(folder))
                               if f.lower().endswith(".pdf") and "cover" in f.lower()), None)
            shot = os.path.join(folder, "form.png") if os.path.exists(os.path.join(folder, "form.png")) else None
        company = re.sub(r"\W+", "_", job.company or "Company").strip("_")[:40]
        jobs.append({
            "id": hashlib.sha256(job.key.encode()).hexdigest()[:16],
            "company": job.company, "title": job.title, "location": job.location or "",
            "remote": bool(getattr(job, "remote", False)), "source": job.source, "score": round(job.score or 0, 3),
            "posted": job.posted or 0,
            "url": _safe_url(job.url), "apply": _safe_url(apply_url(job) if apply_url else None),
            "status": outcome.status, "label": STATUS_LABEL.get(outcome.status, outcome.status),
            "detail": outcome.detail or "", "questions": list(outcome.unanswered or []),
            "ai": bool(used_llm),
            "files": {
                "resume": _file_entry(key, out, pdf, f"{person}_Resume_{company}.pdf", "application/pdf"),
                "letter": _file_entry(key, out, letter_pdf, f"{person}_Cover_Letter_{company}.pdf", "application/pdf"),
                "screenshot": _file_entry(key, out, shot, f"form_{company}.png", "image/png"),
            },
            "letter_text": letter_txt,
        })

    waiting = []
    if state is not None:
        cutoff = time.time() - WAITING_DAYS * 86400
        shown = {j["id"] for j in jobs}
        for k, v in sorted(state.jobs.items(), key=lambda kv: -kv[1].get("ts", 0)):
            if v.get("status") in WAITING and v.get("ts", 0) >= cutoff \
                    and hashlib.sha256(k.encode()).hexdigest()[:16] not in shown:
                waiting.append({"id": hashlib.sha256(k.encode()).hexdigest()[:16], "title": v.get("title", ""),
                                "company": v.get("company", ""), "url": _safe_url(v.get("url")),
                                "status": v["status"], "label": STATUS_LABEL.get(v["status"], v["status"]),
                                "ts": v.get("ts", 0)})
        waiting = waiting[:300]

    manifest = {
        "format": FORMAT,
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "run": run or {},
        "jobs": jobs,
        "waiting": waiting,
    }
    with open(os.path.join(out, "data", "manifest.bin"), "wb") as fh:
        fh.write(seal(key, "manifest.bin", json.dumps(manifest, ensure_ascii=False).encode("utf-8")))
    # Public: only what the browser needs to derive the key - no names, counts or dates.
    with open(os.path.join(out, "data", "meta.json"), "w") as fh:
        json.dump({"format": FORMAT, "kdf": "PBKDF2-SHA256", "iterations": ITERATIONS, "salt": salt_b64,
                   "cipher": "AES-256-GCM", "build": secrets.token_hex(4)}, fh)
    log(f"dashboard: {len(jobs)} postings, {len(waiting)} waiting on you, encrypted")
    return True
