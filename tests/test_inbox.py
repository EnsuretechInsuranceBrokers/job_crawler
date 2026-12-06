import base64
import json
import secrets
import urllib.parse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from jobbot import inbox
from jobbot.state import State

KEY = "state-key-of-the-bot"


def _seal_like_the_browser(answers, state_key=KEY):
    pub = serialization.load_der_public_key(base64.b64decode(inbox.inbox_public_b64(state_key)))
    eph = ec.generate_private_key(ec.SECP256R1())
    epk = eph.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk, info=inbox.HKDF_INFO).derive(eph.exchange(ec.ECDH(), pub))
    iv = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(iv, json.dumps({"answers": answers}).encode(), b"answers")
    return {"v": 1, "epk": base64.b64encode(epk).decode(), "ct": base64.b64encode(iv + ct).decode()}


def test_answers_reach_the_right_jobs_once(tmp_path):
    folder = tmp_path / "answers"
    folder.mkdir()
    (folder / "1.json").write_text(json.dumps(_seal_like_the_browser([
        {"question": "Why Acme? *", "answer": "Because of the payments work.", "job": "greenhouse:acme:1"},
        {"question": "Notice period", "answer": "2 weeks", "job": None},
        {"question": "", "answer": "ignored"}])))
    (folder / "2.json").write_text(json.dumps(_seal_like_the_browser([{"question": "x", "answer": "y"}], state_key="someone else")))
    s = State(str(tmp_path / "s.enc"), "k")
    assert inbox.collect(str(folder), KEY, s) == 2
    assert s.meta["learned_by_job"] == {"greenhouse:acme:1": {"Why Acme?": "Because of the payments work."}}
    assert s.meta["learned"] == {"Notice period": "2 weeks"}
    assert sorted(s.meta["inbox_seen"]) == ["1.json", "2.json"]   # the unreadable file is skipped, not retried
    assert inbox.collect(str(folder), KEY, s) == 0                  # already read


def test_inbox_key_is_stable_and_secret_dependent():
    assert inbox.inbox_public_b64(KEY) == inbox.inbox_public_b64(KEY)
    assert inbox.inbox_public_b64(KEY) != inbox.inbox_public_b64(KEY + "x")


def test_answer_on_the_site_then_the_bot_reads_it(browser, tmp_path):
    """Sign in, answer a question for one job and one for every job, send, commit -> the bot stores both."""
    import test_site
    from jobbot import site
    reg = test_site._register_like_the_browser()
    live = tmp_path / "live"
    state = State(str(tmp_path / "s.enc"), "k")
    assert site.build(test_site._fake_run(tmp_path), state, {"name": "Jane Doe", "state_key": KEY}, str(live), reg,
                      apply_url=lambda j: j.url, repo="acme/jobbot")
    httpd, url = test_site._serve(live)
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url)
    page.fill("#username", test_site.USER)
    page.fill("#password", test_site.PASSWORD)
    page.click("#unlock")
    page.wait_for_selector("#app:not([hidden]) .card", timeout=30000)
    card = page.locator(".card", has_text="Initech")
    card.locator("textarea").fill("Blue")
    assert card.locator("select").input_value() == "all"            # a general question: every job by default
    card.locator("select").select_option("job")
    assert page.is_visible("#sendbar") and "1 answer ready" in page.inner_text("#send-count")
    page.reload()                                                     # drafts survive a reload (and a sign-in)
    page.fill("#password", test_site.PASSWORD)
    page.click("#unlock")
    page.wait_for_selector("#app:not([hidden]) .card", timeout=30000)
    assert page.locator(".card", has_text="Initech").locator("textarea").input_value() == "Blue"
    with ctx.expect_page() as popup:
        page.click("#send")
    gh = popup.value.url
    assert gh.startswith("https://github.com/acme/jobbot/new/main?filename=dashboard%2Fanswers%2F")
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(gh).query)
    file_text = params["value"][0]
    assert "Blue" not in file_text                                    # encrypted for the bot
    (tmp_path / "answers").mkdir()
    (tmp_path / "answers" / params["filename"][0].split("/")[-1]).write_text(file_text)
    s2 = State(str(tmp_path / "s2.enc"), "k")
    assert inbox.collect(str(tmp_path / "answers"), KEY, s2) == 1
    assert s2.meta["learned_by_job"] == {"greenhouse:initech:1": {"What is your favourite colour?": "Blue"}}
    assert "sent" in page.locator(".card", has_text="Initech").inner_text()
    httpd.shutdown()
    ctx.close()


def test_a_job_specific_answer_is_used_only_on_that_job(profile):
    from jobbot.apply import rule_answer, with_learned
    by_job = {"greenhouse:acme:1": {"Why Acme?": "Payments."}}
    acme = with_learned(profile, by_job.get("greenhouse:acme:1"))
    other = with_learned(profile, by_job.get("greenhouse:initech:2"))
    assert rule_answer("Why Acme? *", acme) == "Payments." and rule_answer("Why Acme? *", other) is None
