"""The private dashboard on GitHub Pages: each run's postings, tailored resumes and cover
letters, readable only by the user who registered.

GitHub Pages serves static files and cannot keep accounts, so:

1. Registration (once, in the browser, jobbot/site_static/app.js): the browser creates an
   ECDH P-256 key pair and locks the private key with PBKDF2-SHA256(username + password,
   600 000 iterations) -> AES-256-GCM. The resulting registration file (public key, locked
   private key, salt) holds nothing readable and is committed to the repository at
   dashboard/registration.json - only someone who can write to the repository can register,
   and once the file exists the site offers sign-in only.
2. Each run (here): a random content key encrypts the manifest and every file (AES-256-GCM,
   12-byte nonce || ciphertext+tag, the blob's path as associated data). The content key is
   wrapped for the registered public key with ECDH (fresh ephemeral key) + HKDF-SHA256.
3. Sign-in: the browser unlocks the private key with the username and password, unwraps the
   content key and decrypts. Nothing secret is stored by the bot; no password secret is needed.

Before registration the site is published without any data. Each run replaces the whole site.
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

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .util import log

STATIC = os.path.join(os.path.dirname(__file__), "site_static")
REGISTRATION = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard", "registration.json")
ITERATIONS = 600_000
FORMAT = 2
HKDF_INFO = b"jobbot dashboard v2"
# Stopped applications that still need you, listed (links only) for this many days
WAITING_DAYS = 14
WAITING = ("verification", "captcha", "needs_answers", "manual", "unconfirmed", "rejected", "error")
STATUS_LABEL = {
    "submitted": "Submitted", "dry_run_ok": "Ready (dry run)", "verification": "Email code",
    "captcha": "CAPTCHA", "needs_answers": "Needs answers", "manual": "Apply yourself",
    "unconfirmed": "Check inbox", "rejected": "Form refused", "ineligible": "Not eligible",
    "error": "Error", "closed": "Closed",
}


def derive_key(secret, salt, iterations=ITERATIONS):
    """PBKDF2-SHA256 -> 32 bytes (the browser's registration uses the same for the private key)."""
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return kdf.derive(secret.encode("utf-8"))


def load_registration(path=REGISTRATION):
    """The committed registration (public key etc.), or None before the user registers."""
    try:
        with open(path, encoding="utf-8") as fh:
            reg = json.load(fh)
        serialization.load_der_public_key(base64.b64decode(reg["public_key"]))
        return reg
    except (OSError, ValueError, KeyError, TypeError):
        return None


def wrap_for(reg, content_key):
    """Wrap the run's content key for the registered public key: ECDH (ephemeral) + HKDF + AES-GCM."""
    user_pub = serialization.load_der_public_key(base64.b64decode(reg["public_key"]))
    eph = ec.generate_private_key(ec.SECP256R1())
    epk = eph.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = eph.exchange(ec.ECDH(), user_pub)
    kek = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk, info=HKDF_INFO).derive(shared)
    return {"epk": base64.b64encode(epk).decode(), "wrapped": base64.b64encode(seal(kek, "content-key", content_key)).decode()}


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


def build(results, state, profile, out, registration=None, run=None, apply_url=None, repo=None):
    """Write the site to `out` (replacing it). results: (job, outcome, pdf, used_llm).
    Without a registration only the sign-up page is published - never any data."""
    repo = repo or os.environ.get("GITHUB_REPOSITORY", "")
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(STATIC, out, ignore=shutil.ignore_patterns("tsconfig.json", "*.md"))
    os.makedirs(os.path.join(out, "data", "f"), exist_ok=True)
    open(os.path.join(out, ".nojekyll"), "w").close()
    public = {"format": FORMAT, "repo": repo, "branch": "main", "registration_path": "dashboard/registration.json"}
    if not registration:
        with open(os.path.join(out, "data", "meta.json"), "w") as fh:
            json.dump(dict(public, registered=False), fh)
        log("dashboard: not registered yet - published the sign-up page only")
        return True
    key = secrets.token_bytes(32)  # this run's content key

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
            "id": hashlib.sha256(job.key.encode()).hexdigest()[:16], "key": job.key,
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
                waiting.append({"id": hashlib.sha256(k.encode()).hexdigest()[:16], "key": k, "title": v.get("title", ""),
                                "questions": list(v.get("questions") or []),
                                "company": v.get("company", ""), "url": _safe_url(v.get("url")),
                                "status": v["status"], "label": STATUS_LABEL.get(v["status"], v["status"]),
                                "ts": v.get("ts", 0)})
        waiting = waiting[:300]

    saved = [{"question": q, "answer": a, "job": None} for q, a in ((state.meta.get("learned") or {}).items() if state is not None else [])
             if isinstance(a, str)]
    if state is not None:
        names = {k: f'{v.get("company", "")} - {v.get("title", "")}' for k, v in state.jobs.items()}
        for k, answers in (state.meta.get("learned_by_job") or {}).items():
            saved += [{"question": q, "answer": a, "job": names.get(k, k)} for q, a in answers.items()]
    manifest = {
        "format": FORMAT,
        "saved": saved[-500:],
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "run": run or {},
        "jobs": jobs,
        "waiting": waiting,
    }
    with open(os.path.join(out, "data", "manifest.bin"), "wb") as fh:
        fh.write(seal(key, "manifest.bin", json.dumps(manifest, ensure_ascii=False).encode("utf-8")))
    # Public: only what the browser needs to unlock - no names, counts or dates.
    reg_public = {k: registration[k] for k in ("kdf", "iterations", "salt", "private_key", "public_key") if k in registration}
    with open(os.path.join(out, "data", "meta.json"), "w") as fh:
        inbox_key = None
        if profile.get("state_key"):
            from .inbox import inbox_public_b64
            inbox_key = inbox_public_b64(profile["state_key"])  # answers typed on the site are encrypted to this
        json.dump(dict(public, registered=True, registration=reg_public, inbox_key=inbox_key,
                       answers_path="dashboard/answers", **wrap_for(registration, key)), fh)
    log(f"dashboard: {len(jobs)} postings, {len(waiting)} waiting on you, encrypted")
    return True
