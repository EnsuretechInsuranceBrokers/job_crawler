import base64
import functools
import http.server
import json
import secrets
import threading

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from jobbot import site
from jobbot.models import Job, Outcome
from jobbot.state import State

USER, PASSWORD = "Utkarsh", "correct horse battery staple"


def _secret(user, password):
    return f"{user.strip().lower()}\n{password}"


def _register_like_the_browser(user=USER, password=PASSWORD):
    """What app.js register() produces, done in Python (for the unit tests)."""
    priv = ec.generate_private_key(ec.SECP256R1())
    pkcs8 = priv.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    spki = priv.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    salt, iv = secrets.token_bytes(16), secrets.token_bytes(12)
    kek = site.derive_key(_secret(user, password), salt)
    locked = iv + AESGCM(kek).encrypt(iv, pkcs8, b"jobbot-private-key")
    b = lambda x: base64.b64encode(x).decode()
    return {"v": 2, "kdf": "PBKDF2-SHA256", "iterations": site.ITERATIONS, "salt": b(salt), "public_key": b(spki), "private_key": b(locked)}


def _open_like_the_browser(out, user=USER, password=PASSWORD):
    """What app.js does on sign-in: unlock the private key, unwrap the content key, open the manifest."""
    meta = json.loads((out / "data" / "meta.json").read_text())
    reg = meta["registration"]
    kek = site.derive_key(_secret(user, password), base64.b64decode(reg["salt"]), reg["iterations"])
    sealed = base64.b64decode(reg["private_key"])
    priv = serialization.load_der_private_key(AESGCM(kek).decrypt(sealed[:12], sealed[12:], b"jobbot-private-key"), None)
    epk_raw = base64.b64decode(meta["epk"])
    epk = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), epk_raw)
    wrap_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk_raw, info=site.HKDF_INFO).derive(priv.exchange(ec.ECDH(), epk))
    key = site.unseal(wrap_key, "content-key", base64.b64decode(meta["wrapped"]))
    return key, json.loads(site.unseal(key, "manifest.bin", (out / "data" / "manifest.bin").read_bytes()))


def _fake_run(tmp_path):
    rows = []
    for i, (status, company) in enumerate([("submitted", "Acme"), ("needs_answers", "Initech"), ("manual", "Globex")]):
        d = tmp_path / "out" / f"{i:02d}_{company}"
        d.mkdir(parents=True)
        (d / "Jane_Doe_Resume.pdf").write_bytes(b"%PDF-1.4 resume for " + company.encode())
        (d / "Jane_Doe_Cover_Letter.pdf").write_bytes(b"%PDF-1.4 letter")
        (d / "cover_letter.txt").write_text(f"Dear {company} hiring team,\nI would like to apply.")
        if status == "needs_answers":
            (d / "form.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        job = Job("greenhouse", str(i), company, f"Backend Engineer {i}", "Remote", f"https://example.com/{company}", board=company.lower())
        job.score = 0.9 - i / 10
        out = Outcome(status, "", ["What is your favourite colour?"] if status == "needs_answers" else [])
        rows.append((job, out, str(d / "Jane_Doe_Resume.pdf"), False))
    return rows


def _build(tmp_path, registration, out=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    state = State(str(tmp_path / "s.enc"), "k")
    state.record(Job("lever", "x", "OldCo", "Old role", "Pune", "https://example.com/old"), "captcha")
    out = out or tmp_path / "site"
    assert site.build(_fake_run(tmp_path), state, {"name": "Jane Doe"}, str(out), registration,
                      run={"submitted": 1, "today": 5, "target": 400}, apply_url=lambda j: j.url + "/apply", repo="acme/jobbot")
    return out


def test_everything_published_is_encrypted_for_the_registered_user(tmp_path):
    out = _build(tmp_path, _register_like_the_browser())
    blobs = list((out / "data").rglob("*.bin"))
    assert len(blobs) == 1 + 3 + 3 + 1              # manifest, 3 resumes, 3 letters, 1 screenshot
    for p in blobs:
        raw = p.read_bytes()
        assert b"Acme" not in raw and b"%PDF" not in raw and b"Dear" not in raw
    meta = (out / "data" / "meta.json").read_text()
    assert "Acme" not in meta and "OldCo" not in meta
    key, manifest = _open_like_the_browser(out)
    assert [j["company"] for j in manifest["jobs"]] == ["Acme", "Initech", "Globex"]
    assert manifest["waiting"][0]["company"] == "OldCo"
    resume = manifest["jobs"][0]["files"]["resume"]
    assert site.unseal(key, resume["blob"], (out / "data" / resume["blob"]).read_bytes()) == b"%PDF-1.4 resume for Acme"
    other = manifest["jobs"][1]["files"]["resume"]["blob"]
    with pytest.raises(Exception):                  # a blob cannot be passed off under another name
        site.unseal(key, resume["blob"], (out / "data" / other).read_bytes())
    with pytest.raises(Exception):
        _open_like_the_browser(out, password="wrong password!!")
    with pytest.raises(Exception):
        _open_like_the_browser(out, user="someone-else")


def test_before_registration_only_the_sign_up_page_is_published(tmp_path):
    out = _build(tmp_path, None)
    meta = json.loads((out / "data" / "meta.json").read_text())
    assert meta["registered"] is False and meta["repo"] == "acme/jobbot"
    assert not list((out / "data").rglob("*.bin"))  # no data at all


def test_load_registration(tmp_path):
    p = tmp_path / "registration.json"
    assert site.load_registration(str(p)) is None
    p.write_text(json.dumps(_register_like_the_browser()))
    assert site.load_registration(str(p))["v"] == 2
    p.write_text('{"public_key": "not a key"}')
    assert site.load_registration(str(p)) is None


def _serve(directory):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    handler.log_message = lambda *a: None
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/"


def test_register_in_the_browser_then_sign_in(browser, tmp_path):
    """The whole flow: first visit registers, the bot encrypts a run for that account, sign-in decrypts it."""
    ctx = browser.new_context()
    page = ctx.new_page()
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))

    live = tmp_path / "live"                                               # one address, rebuilt by each "run"
    _build(tmp_path / "a", None, live)
    httpd, url = _serve(live)
    page.goto(url)
    page.wait_for_selector("#register-form:not([hidden])")
    assert page.is_hidden("#lock")
    page.fill("#reg-user", USER)
    page.fill("#reg-pass", PASSWORD)
    page.fill("#reg-pass2", "something else entirely")
    page.click("#reg-create")
    assert "do not match" in page.inner_text("#reg-error")
    page.fill("#reg-pass2", PASSWORD)
    page.click("#reg-create")
    page.wait_for_selector("#register-save:not([hidden])", timeout=30000)
    reg = json.loads(page.input_value("#reg-code"))
    link = page.get_attribute("#reg-github", "href")
    assert link.startswith("https://github.com/acme/jobbot/new/main?filename=dashboard%2Fregistration.json&value=")
    assert PASSWORD not in json.dumps(reg) and USER not in json.dumps(reg)   # nothing readable in the file
    page.reload()                                                          # not saved yet: still on the save step
    page.wait_for_selector("#register-save:not([hidden])")

    _build(tmp_path / "b", reg, live)                                      # the next run, after the commit
    page.goto(url)
    page.wait_for_selector("#lock:not([hidden])")
    assert page.is_hidden("#register") and page.input_value("#username") == USER
    page.fill("#password", "wrong password!!")
    page.click("#unlock")
    page.wait_for_selector("#lock-error:not([hidden])", timeout=30000)
    page.fill("#username", "someone-else")
    page.fill("#password", PASSWORD)
    page.click("#unlock")
    page.wait_for_function("document.querySelector('#lock-error').textContent.includes('Wrong')", timeout=30000)
    assert page.is_hidden("#app")

    page.fill("#username", USER.upper())                                   # usernames are case-insensitive
    page.fill("#password", PASSWORD)
    page.check("#remember")
    page.click("#unlock")
    page.wait_for_selector("#app:not([hidden]) .card", timeout=30000)
    assert page.locator(".card .company").all_inner_texts() == ["Initech", "Globex"]
    assert "What is your favourite colour?" in page.inner_text(".card")
    page.click("button.chip:has-text('All')")
    assert page.locator(".card").count() == 3
    page.fill("#search", "acme")
    assert page.locator(".card .company").all_inner_texts() == ["Acme"]
    page.fill("#search", "")
    page.locator(".card", has_text="Acme").locator("button:text-is('Resume')").click()
    page.wait_for_selector("#viewer-body iframe", timeout=20000)
    src = page.get_attribute("#viewer-body iframe", "src")
    assert page.evaluate("async u => await (await fetch(u)).text()", src) == "%PDF-1.4 resume for Acme"
    assert page.get_attribute("#viewer-download", "download").endswith("_Resume_Acme.pdf")
    page.keyboard.press("Escape")
    assert "OldCo" in page.inner_text("#waiting")

    _build(tmp_path / "c", reg, live)                                      # a later run: new content key
    page.goto(url)                                                         # remembered device: no password
    page.wait_for_selector("#app:not([hidden]) .card", timeout=30000)
    page.click("#lock-btn")
    assert page.is_visible("#lock")
    httpd.shutdown()
    assert not [e for e in errors if "Content Security Policy" in e or "Uncaught" in e], errors
    ctx.close()


def test_register_page_closes_as_soon_as_the_account_is_committed(browser, tmp_path):
    """Before the bot rebuilds the site, a browser that finds the committed registration in the repo
    must not offer the sign-up form again."""
    live = tmp_path / "live"
    _build(tmp_path / "a", None, live)
    httpd, url = _serve(live)
    for committed, expect in ((True, "#registered"), (False, "#register-form")):
        ctx = browser.new_context()
        page = ctx.new_page()
        def handler(route, ok=committed):  # (Playwright passes the request as a 2nd argument: keep `ok` keyword-only)
            if ok:
                route.fulfill(status=200, content_type="application/json", body=json.dumps(_register_like_the_browser()))
            else:
                route.fulfill(status=404, body="404: Not Found")
        page.route("https://raw.githubusercontent.com/**", lambda route: handler(route))
        page.goto(url)
        page.wait_for_selector(f"{expect}:not([hidden])", timeout=20000)
        assert page.is_hidden("#register-form") if committed else page.is_hidden("#registered")
        ctx.close()
    httpd.shutdown()
