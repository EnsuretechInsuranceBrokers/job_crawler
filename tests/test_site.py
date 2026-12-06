import functools
import http.server
import json
import os
import threading

import pytest

from jobbot import site
from jobbot.models import Job, Outcome
from jobbot.state import State

PASSWORD = "correct horse battery staple"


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


def _build(tmp_path):
    state = State(str(tmp_path / "s.enc"), "k")
    state.record(Job("lever", "x", "OldCo", "Old role", "Pune", "https://example.com/old"), "captcha")
    out = tmp_path / "site"
    assert site.build(_fake_run(tmp_path), state, {"name": "Jane Doe"}, str(out), PASSWORD,
                      run={"submitted": 1, "today": 5, "target": 400}, apply_url=lambda j: j.url + "/apply")
    return out, state


def test_everything_published_is_encrypted(tmp_path):
    out, state = _build(tmp_path)
    meta = json.loads((out / "data" / "meta.json").read_text())
    assert set(meta) == {"format", "kdf", "iterations", "salt", "cipher", "build"} and meta["iterations"] >= 600_000
    blobs = [p for p in (out / "data").rglob("*.bin")]
    assert len(blobs) == 1 + 3 + 3 + 1             # manifest, 3 resumes, 3 letters, 1 screenshot
    for p in blobs:
        raw = p.read_bytes()
        assert b"Acme" not in raw and b"%PDF" not in raw and b"Dear" not in raw
    key = site.derive_key(PASSWORD, __import__("base64").b64decode(meta["salt"]))
    manifest = json.loads(site.unseal(key, "manifest.bin", (out / "data" / "manifest.bin").read_bytes()))
    assert [j["company"] for j in manifest["jobs"]] == ["Acme", "Initech", "Globex"]
    assert manifest["waiting"][0]["company"] == "OldCo"
    with pytest.raises(Exception):                 # a blob cannot be passed off under another name
        site.unseal(key, "manifest.bin", blobs[1].read_bytes() if blobs[1].name != "manifest.bin" else blobs[2].read_bytes())
    assert state.meta["site_salt"] == meta["salt"]  # stable across runs: "remember me" keeps working


def test_not_built_without_a_password(tmp_path):
    assert not site.build([], None, {"name": "x"}, str(tmp_path / "site"), "")
    assert not (tmp_path / "site").exists()


@pytest.fixture
def served(tmp_path):
    out, _ = _build(tmp_path)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
    handler.log_message = lambda *a: None
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/"
    httpd.shutdown()


def test_dashboard_unlocks_and_decrypts_in_the_browser(browser, served):
    ctx = browser.new_context()
    page = ctx.new_page()
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(served)
    page.fill("#password", "wrong password")
    page.click("#unlock")
    page.wait_for_selector("#lock-error:not([hidden])", timeout=20000)
    assert page.is_hidden("#app")

    page.fill("#password", PASSWORD)
    page.check("#remember")
    page.click("#unlock")
    page.wait_for_selector("#app:not([hidden]) .card", timeout=20000)
    # default filter "Needs you": the stopped and apply-yourself postings, needs-answers first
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
    text = page.evaluate("async u => await (await fetch(u)).text()", src)
    assert text == "%PDF-1.4 resume for Acme"            # decrypted in the browser, byte for byte
    assert page.get_attribute("#viewer-download", "download").endswith("_Resume_Acme.pdf")
    page.keyboard.press("Escape")

    assert "OldCo" in page.inner_text("#waiting")
    page.reload()                                         # remembered: opens without the password
    page.wait_for_selector("#app:not([hidden]) .card", timeout=20000)
    page.click("#lock-btn")
    assert page.is_visible("#lock")
    assert not [e for e in errors if "Content Security Policy" in e or "Uncaught" in e], errors
    ctx.close()
