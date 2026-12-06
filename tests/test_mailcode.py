import email.utils
import time
from email.mime.text import MIMEText

from jobbot import mailcode


def _mail(body, subject="Security code for your application to Acme", sender="no-reply@us.greenhouse-mail.io", when=None):
    m = MIMEText(body)
    m["From"], m["Subject"] = sender, subject
    m["Date"] = email.utils.formatdate(when or time.time())
    return m.as_bytes()


class FakeBox:
    def __init__(self, batches):
        self.batches, self.calls, self.readonly, self.flags = batches, 0, None, []

    def search(self, charset, *criteria):
        msgs = self.batches[min(self.calls, len(self.batches) - 1)]
        self.calls += 1
        self.msgs = msgs
        return "OK", [" ".join(str(i + 1) for i in range(len(msgs))).encode()]

    def fetch(self, mid, what):
        assert "PEEK" in what  # never marks a message as read
        return "OK", [(b"1", self.msgs[int(mid) - 1])]

    def logout(self):
        pass


def test_reads_the_newest_code_for_the_company_after_submit(monkeypatch):
    monkeypatch.setenv("JOBBOT_IMAP_USER", "u"); monkeypatch.setenv("JOBBOT_IMAP_PASSWORD", "p")
    since = time.time()
    old = _mail("Copy and paste this code into the security code field on your application: OLD11111", when=since - 3600)
    other = _mail("security code field on your application: Zz9OTHER", subject="Security code for Initech")
    mine = _mail("Copy and paste this code into the security code field on your application: Ab3dE5fG")
    box = FakeBox([[old], [old, other, mine]])          # nothing new on the first look, then the emails arrive
    code = mailcode.fetch_code(since, "Acme", wait=60, poll=1, connect=lambda: box, sleep=lambda s: None)
    assert code == "Ab3dE5fG" and box.calls == 2


def test_no_mail_means_no_code(monkeypatch):
    monkeypatch.setenv("JOBBOT_IMAP_USER", "u"); monkeypatch.setenv("JOBBOT_IMAP_PASSWORD", "p")
    box = FakeBox([[]])
    assert mailcode.fetch_code(time.time(), "Acme", wait=3, poll=1, connect=lambda: box, sleep=lambda s: None) is None


def test_not_configured_does_nothing(monkeypatch):
    monkeypatch.delenv("JOBBOT_IMAP_USER", raising=False)
    assert not mailcode.configured() and mailcode.fetch_code(time.time()) is None


def test_extract_code_ignores_words():
    assert mailcode.extract_code("Please enter the code below in your application field") is None
    assert mailcode.extract_code("Your verification code is 482913.") == "482913"


def test_types_the_code_into_per_character_boxes(browser):
    page = browser.new_page()
    page.set_content("".join(f'<input id="security-input-{i}" maxlength=1>' for i in range(8)) + "<button>Submit application</button>")
    assert mailcode.enter_code(page, "Ab3dE5fG")
    assert "".join(page.input_value(f"#security-input-{i}") for i in range(8)) == "Ab3dE5fG"
    page.close()


def test_submit_finishes_with_the_emailed_code(browser, monkeypatch, profile, job):
    """The whole flow on a mock form: submit -> 'enter the code we emailed' -> code typed -> thank you."""
    from jobbot import apply
    monkeypatch.setenv("JOBBOT_IMAP_USER", "u"); monkeypatch.setenv("JOBBOT_IMAP_PASSWORD", "p")
    monkeypatch.setattr(mailcode, "fetch_code", lambda since, company=None, **k: "Ab3dE5fG")
    page = browser.new_page()
    page.set_content("""<div id=v>Enter the security code we sent to your email
      """ + "".join(f'<input id="security-input-{i}" maxlength=1>' for i in range(8)) + """
      <button onclick="if([...document.querySelectorAll('[id^=security-input]')].map(i=>i.value).join('')==='Ab3dE5fG')
        document.body.innerHTML='<h1>Thank you for applying</h1>'">Submit application</button></div>""")
    assert apply.finish_with_emailed_code(page, job, time.time())
    page.wait_for_timeout(300)
    assert apply.CONFIRM.search(page.inner_text("body"))
    page.close()


def test_the_run_log_says_why_codes_were_not_used(monkeypatch):
    for k in list(mailcode.STATS):
        mailcode.STATS[k] = 0
    assert mailcode.summary() is None
    monkeypatch.setenv("JOBBOT_IMAP_USER", "u"); monkeypatch.setenv("JOBBOT_IMAP_PASSWORD", "p")

    def refuse():
        raise Exception("[AUTHENTICATIONFAILED] Invalid credentials")
    assert mailcode.fetch_code(time.time(), connect=refuse) is None
    assert mailcode.fetch_code(time.time(), wait=1, poll=1, connect=lambda: FakeBox([[]]), sleep=lambda s: None) is None
    line = mailcode.summary()
    assert "1 login failed" in line and "1 no email" in line and "Ab3" not in line
