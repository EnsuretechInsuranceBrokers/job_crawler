"""Answers you give on the dashboard, delivered to the bot through the repository.

The dashboard is a static page, so it cannot send anything to the bot directly. Instead it
encrypts your answers to the bot's *inbox key* and opens GitHub's new-file page pre-filled with
dashboard/answers/<time>.json; committing it delivers them. The repository is public, so the file
is unreadable without the key:

- inbox key pair: P-256, the private scalar derived from the profile's secret state_key with
  HKDF-SHA256 - nothing new to store, and only the bot (which holds the profile key) can read;
- file: {"v": 1, "epk": ephemeral public key, "ct": 12-byte nonce || AES-256-GCM(json)}, the AES
  key from ECDH(ephemeral, inbox) + HKDF-SHA256, "answers" as associated data.

Each answer applies to one job (state.meta["learned_by_job"][job key]) or to every form with the
same question (state.meta["learned"]). Forms that stopped on a question are retried on the next
run because the answers are part of the bot's fingerprint.
"""
import base64
import glob
import json
import os

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .util import log

HKDF_INFO = b"jobbot answers v1"
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551  # order of P-256


def inbox_private(state_key):
    seed = HKDF(algorithm=hashes.SHA256(), length=48, salt=b"jobbot-inbox", info=b"inbox key").derive(str(state_key).encode())
    return ec.derive_private_key(int.from_bytes(seed, "big") % (_N - 1) + 1, ec.SECP256R1())


def inbox_public_b64(state_key):
    pub = inbox_private(state_key).public_key()
    return base64.b64encode(pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()


def open_file(state_key, data):
    """Decrypt one answers file (dict as committed). Returns the list of answers."""
    epk_raw = base64.b64decode(data["epk"])
    epk = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), epk_raw)
    shared = inbox_private(state_key).exchange(ec.ECDH(), epk)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk_raw, info=HKDF_INFO).derive(shared)
    sealed = base64.b64decode(data["ct"])
    body = json.loads(AESGCM(key).decrypt(sealed[:12], sealed[12:], b"answers"))
    return body.get("answers") or []


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit] if limit < 1000 else str(text or "").strip()[:limit]


def collect(folder, state_key, state):
    """Read every answers file not seen before and store its answers. Returns how many were stored."""
    seen = state.meta.setdefault("inbox_seen", [])
    learned = state.meta.setdefault("learned", {})
    by_job = state.meta.setdefault("learned_by_job", {})
    stored = 0
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        name = os.path.basename(path)
        if name in seen:
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                answers = open_file(state_key, json.load(fh))
        except Exception as e:  # noqa: BLE001 - a broken or foreign file must not stop the run
            log(f"answers file {name} could not be read ({type(e).__name__}) - skipped")
            seen.append(name)
            continue
        for a in answers:
            question = _clean(a.get("question"), 300).rstrip("*").strip()
            answer = _clean(a.get("answer"), 4000)
            if not question or not answer:
                continue
            if a.get("job"):
                by_job.setdefault(str(a["job"]), {})[question] = answer
            else:
                learned[question] = answer
            stored += 1
        seen.append(name)
    if stored:
        log(f"answers from the dashboard: {stored} stored")
    state.meta["inbox_seen"] = seen[-2000:]
    return stored
