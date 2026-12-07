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

    def noop(self):
        pass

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
    assert mailcode.fetch_code(time.time(), wait=1, poll=1, connect=lambda: FakeBox([[]]), sleep=lambda s: None) is None
    assert mailcode.fetch_code(time.time(), connect=refuse) is None   # after a failed sign-in it stops waiting
    line = mailcode.summary()
    assert "1 login failed" in line and "1 no email" in line and "Ab3" not in line


def test_pick_matches_the_company_and_never_reuses_mail():
    t = time.time()
    codes = [(t + 20, "security code for your application to initech ...", "INI77TCH", "m2"),
             (t + 10, "security code for your application to acme ...", "ACM3C0DE", "m1"),
             (t - 3600, "security code for your application to acme ...", "OLDC0DE1", "m0")]
    assert mailcode.pick(codes, "Acme", t)[2] == "ACM3C0DE"            # named, not merely the newest
    assert mailcode.pick(codes, "Globex", t) is None                    # nothing names it: not guessed
    assert mailcode.pick(codes, "Globex", t, only_one_waiting=True)[2] == "INI77TCH"
    assert mailcode.pick(codes[2:], "Acme", t) is None                  # older than the submission


def _code_form(page, code):
    page.set_content("Enter the security code we sent to your email" + "".join(
        f'<input id="security-input-{i}" maxlength=1>' for i in range(8)) + f"""
        <button onclick="if([...document.querySelectorAll('[id^=security-input]')].map(i=>i.value).join('')==='{code}')
          document.body.innerHTML='<h1>Thank you for applying</h1>'">Submit application</button>""")


def test_waiting_forms_finish_as_their_codes_arrive(browser, monkeypatch, job):
    """Two forms wait at once; the mail for each arrives in a different look; each gets its own code."""
    from jobbot import apply
    from jobbot.models import Job
    monkeypatch.setenv("JOBBOT_IMAP_USER", "u"); monkeypatch.setenv("JOBBOT_IMAP_PASSWORD", "p")
    for k in list(mailcode.STATS):
        mailcode.STATS[k] = 0
    apply.PENDING.clear(); apply.USED_MAIL.clear()
    since = time.time()
    acme, initech = Job("greenhouse", "1", "Acme", "Dev", "Remote", "u"), Job("greenhouse", "2", "Initech", "Dev", "Remote", "u")
    pages = {}
    for j, code in ((acme, "Ab3dE5fG"), (initech, "Zz9yX8wV")):
        pages[j.company] = browser.new_page()
        _code_form(pages[j.company], code)
        apply.PENDING.append({"page": pages[j.company], "job": j, "since": since, "llm": []})
    mail = {"n": 0}

    def fake_fetch(s, seen=(), connect=None):
        mail["n"] += 1
        out = [(since + 5, "security code for your application to initech", "Zz9yX8wV", "m-ini")]
        if mail["n"] >= 2:  # Acme's email only shows up on the second look
            out.insert(0, (since + 30, "security code for your application to acme", "Ab3dE5fG", "m-acme"))
        return [c for c in out if c[3] not in seen]
    monkeypatch.setattr(mailcode, "fetch_codes", fake_fetch)

    first = apply.resolve_pending()                       # after a job: only Initech's code is there
    assert [(j.company, o.status) for j, o in first] == [("Initech", "submitted")]
    assert [p["job"].company for p in apply.PENDING] == ["Acme"]
    rest = apply.resolve_pending(wait=60, poll=1, sleep=lambda s: None)
    assert [(j.company, o.status) for j, o in rest] == [("Acme", "submitted")]
    assert not apply.PENDING and mailcode.STATS["entered"] == 2
    assert apply.USED_MAIL == {"m-ini", "m-acme"}


def test_a_form_whose_code_never_comes_is_given_up(browser, monkeypatch):
    from jobbot import apply
    from jobbot.models import Job
    monkeypatch.setenv("JOBBOT_IMAP_USER", "u"); monkeypatch.setenv("JOBBOT_IMAP_PASSWORD", "p")
    for k in list(mailcode.STATS):
        mailcode.STATS[k] = 0
    apply.PENDING.clear()
    page = browser.new_page()
    _code_form(page, "Ab3dE5fG")
    clock = {"t": time.time()}
    apply.PENDING.append({"page": page, "job": Job("greenhouse", "1", "Acme", "Dev", "Remote", "u"), "since": clock["t"], "llm": []})
    monkeypatch.setattr(mailcode, "fetch_codes", lambda *a, **k: [])
    assert apply.resolve_pending() == [] and len(apply.PENDING) == 1   # still waiting
    clock["t"] += apply.MAX_WAIT_MINUTES * 60 + 1
    out = apply.resolve_pending(now=lambda: clock["t"])
    assert out[0][1].status == "verification" and not apply.PENDING and mailcode.STATS["no_email"] == 1


def test_submit_then_code_screen_queues_the_form_and_a_later_look_finishes_it(browser, monkeypatch, profile, job, tmp_path):
    """The real path: fill, Submit, 'enter the code we emailed' -> queued (no waiting) -> code arrives -> submitted."""
    from jobbot import apply
    monkeypatch.setenv("JOBBOT_IMAP_USER", "u"); monkeypatch.setenv("JOBBOT_IMAP_PASSWORD", "p")
    for k in list(mailcode.STATS):
        mailcode.STATS[k] = 0
    apply.PENDING.clear(); apply.USED_MAIL.clear()
    form = tmp_path / "form.html"
    form.write_text("""<form onsubmit="event.preventDefault(); document.body.innerHTML = 'Enter the security code we sent to your email'
        + [0,1,2,3,4,5,6,7].map(i => '<input id=security-input-' + i + ' maxlength=1>').join('')
        + '<button onclick=&quot;if([...document.querySelectorAll(\\'[id^=security-input]\\')].map(i=>i.value).join(\\'\\')===\\'Ab3dE5fG\\') document.body.innerHTML=\\'<h1>Thank you for applying</h1>\\'&quot;>Submit application</button>'">
      <label for=f>First Name *</label><input id=f name=first_name required>
      <label for=l>Last Name *</label><input id=l name=last_name required>
      <label for=e>Email *</label><input id=e type=email name=email required>
      <button type=submit>Submit application</button></form>""")
    ctx = browser.new_context()
    started = time.time()
    out = apply.apply_to(ctx, job, profile, None, {"llm_answer_questions": False, "memory": {}, "delay_seconds": 0},
                         dry_run=False, url=form.as_uri())
    assert out.status == "verification" and "waiting" in out.detail and time.time() - started < 30
    assert len(apply.PENDING) == 1 and not apply.PENDING[0]["page"].is_closed()
    monkeypatch.setattr(mailcode, "fetch_codes", lambda since, seen=(), connect=None:
                        [(since + 5, f"security code for your application to {job.company.lower()}", "Ab3dE5fG", "m1")])
    done = apply.resolve_pending()
    assert [o.status for _, o in done] == ["submitted"] and not apply.PENDING
    ctx.close()
