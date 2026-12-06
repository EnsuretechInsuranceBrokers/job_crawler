import json
import re
import os

import pytest

from jobbot import sources
from jobbot.apply import apply_url, pick_option, rule_answer
from jobbot.match import score_job, select
from jobbot.models import Job
from jobbot.state import State
from jobbot.tailor import tailor


class FakeLLM:
    enabled = True

    def __init__(self, reply):
        self.reply = reply

    def ask(self, system, user, as_json=False):
        return self.reply


def test_score_requires_title_and_location(profile, job):
    assert score_job(job, profile) > 0.8
    assert score_job(Job("x", "1", "A", "Engineering Manager, Backend", "Remote", ""), profile) == 0
    assert score_job(Job("x", "1", "A", "Account Executive", "Remote", ""), profile) == 0
    berlin = Job("x", "1", "A", "Software Engineer", "Berlin, Germany", "", "python")
    assert score_job(berlin, profile) == 0
    berlin.remote = True
    assert score_job(berlin, profile) > 0


def test_select_dedupes_same_role_and_skips_seen(profile, job):
    cfg = {"match": {"min_score": 0.55, "max_age_days": 0}}
    twin = Job("greenhouse", "124", "Initech", "Senior Backend Engineer", "Austin", "", job.description, board="initech")
    assert len(select([job, twin], profile, cfg, lambda j: False)) == 1
    assert select([job, twin], profile, cfg, lambda j: True) == []


def test_keyword_tailoring_only_reorders(profile, job):
    out, used = tailor(profile, job, None)
    assert not used
    assert out["skills"][:3] == ["Python", "PostgreSQL", "Kubernetes"]
    assert set(out["skills"]) == set(profile["skills"])
    original = {b for e in profile["experience"] for b in e["bullets"]}
    assert all(b in original for e in out["experience"] for b in e["bullets"])
    assert "Kafka" in out["experience"][0]["bullets"][0]
    assert len(out["experience"][0]["bullets"]) == 5


def test_llm_cannot_fabricate(profile, job):
    reply = {"skills": ["Rust", "Elixir", "Python", "Kafka", "Go", "AWS", "Docker", "Redis"],
             "bullets": {"0": [2, 0, 99], "1": ["x"]},
             "summary": "Backend engineer with 12 years of Rust and Elixir experience."}
    out, used = tailor(profile, job, FakeLLM(reply))
    assert used
    assert "Rust" not in out["skills"] and out["skills"][0] == "Python"
    assert out["experience"][0]["bullets"] == [profile["experience"][0]["bullets"][2], profile["experience"][0]["bullets"][0]]
    assert out["summary"] == profile["summary"]  # fabricated summary rejected
    good = dict(reply, summary="Backend engineer with 6 years of experience building Python and Kafka services on AWS.")
    out, _ = tailor(profile, job, FakeLLM(good))
    assert out["summary"] == good["summary"]


def test_state_roundtrip_is_encrypted(tmp_path, job):
    path = str(tmp_path / "s.enc")
    s = State(path, "secret")
    assert not s.seen(job)
    s.record(job, "submitted")
    s.save()
    assert b"Initech" not in open(path, "rb").read()
    assert State(path, "secret").seen(job)
    with pytest.raises(SystemExit):
        State(path, "other")


def test_state_retries_errors_once(tmp_path, job):
    s = State(str(tmp_path / "s.enc"), "k")
    s.record(job, "error")
    assert not s.seen(job)
    s.record(job, "error")
    assert s.seen(job)


def test_rule_answers(profile):
    assert rule_answer("First Name", profile) == "Jane"
    assert rule_answer("Last Name", profile) == "Doe"
    assert rule_answer("Full name", profile) == "Jane Doe"
    assert rule_answer("Current company", profile) == "Acme Payments"
    assert rule_answer("Are you legally authorized to work in the country where this job is located?", profile) == "Yes"
    assert rule_answer("Will you require visa sponsorship?", profile) == "No"
    assert rule_answer("What is your favourite colour?", profile) is None


def test_pick_option():
    yn = [{"text": "Yes, I am authorized"}, {"text": "No, I am not"}]
    assert pick_option("Yes", yn) == 0 and pick_option("No", yn) == 1
    eeo = [{"text": "Male"}, {"text": "Female"}, {"text": "I don't wish to answer"}]
    assert pick_option("decline", eeo) == 2
    assert pick_option("Maybe", yn) is None
    assert pick_option("engineer", [{"text": "Software engineer"}, {"text": "Data engineer"}]) is None


def test_apply_url():
    assert "for=acme&token=42" in apply_url(Job("greenhouse", "42", "Acme", "t", "", "https://acme.com/careers?gh_jid=42", board="acme"))
    lever = Job("lever", "x", "a", "t", "", "https://jobs.lever.co/acme/0a1b2c3d-0000-4000-8000-000000000000")
    assert apply_url(lever).endswith("/apply")
    agg = Job("remotive", "1", "a", "t", "", "https://job-boards.greenhouse.io/acme/jobs/777?src=x")
    assert "for=acme&token=777" in apply_url(agg)
    assert apply_url(Job("remotive", "1", "a", "t", "", "https://remotive.com/remote-jobs/x")) is None


def test_source_parsers(monkeypatch):
    payloads = {
        "greenhouse": {"jobs": [{"id": 1, "title": "Dev ", "location": {"name": "Remote"}, "absolute_url": "u",
                                 "updated_at": "2026-01-02T03:04:05-05:00", "content": "&lt;p&gt;Use &lt;b&gt;Go&lt;/b&gt;&lt;/p&gt;"}]},
        "lever": [{"id": "a", "text": "Dev", "categories": {"location": "NYC"}, "hostedUrl": "u", "createdAt": 1767000000000,
                   "descriptionPlain": "d", "lists": [{"text": "Reqs", "content": "<li>Python</li>"}]}],
        "ashby": {"jobs": [{"id": "b", "title": "Dev", "location": "SF", "isRemote": True, "jobUrl": "u",
                            "publishedAt": "2026-01-02T03:04:05.000+00:00", "descriptionPlain": "d"},
                           {"id": "c", "title": "Hidden", "isListed": False}]},
        "remoteok": [{"legal": "x"}, {"id": 5, "position": "Dev", "company": "C", "url": "u", "epoch": 1767000000}],
    }
    for name, payload in payloads.items():
        monkeypatch.setattr(sources, "_get", lambda url, p=payload: p)
        fn = {**sources.ATS, **sources.AGGREGATORS}[name]
        jobs = list(fn("board"))
        assert len(jobs) == 1 and jobs[0].title == "Dev" and jobs[0].posted > 1.7e9, name
    monkeypatch.setattr(sources, "_get", lambda url: payloads["greenhouse"])
    assert list(sources.greenhouse("b"))[0].description == "Use Go"


def test_crawl_survives_bad_source(monkeypatch):
    def boom(url):
        raise ValueError("bad json")
    monkeypatch.setattr(sources, "_get", boom)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    assert sources.crawl({"greenhouse": ["x"], "remotive": True}) == []


def test_cover_letter_template_and_llm_guard(profile, job):
    from jobbot.cover import cover_letter
    tailored, _ = tailor(profile, job, None)
    text, by_llm = cover_letter(profile, tailored, job, None)
    assert not by_llm and text.startswith("Dear Initech hiring team,") and text.endswith("Sincerely,\nJane Doe")
    assert "Senior Backend Engineer" in text and "Kafka" in text
    job.named = False
    assert cover_letter(profile, tailored, job, None)[0].startswith("Dear hiring team,")
    job.named = True
    body = ("I have spent six years building Python services on AWS, including a payment reconciliation pipeline "
            "with Kafka that cut settlement delays dramatically. " * 3)
    honest = f"Dear Initech hiring team,\n\n{body}\n\nThe Senior Backend Engineer role fits that work.\n\nSincerely,\nJane Doe"
    assert cover_letter(profile, tailored, job, FakeLLM(honest)) == (honest, True)
    lying = honest.replace("Python services", "Rust and Elixir services")
    assert cover_letter(profile, tailored, job, FakeLLM(lying))[1] is False
    assert cover_letter(profile, tailored, job, FakeLLM(honest.replace("six years", "15 years")))[1] is False


def test_location_dependent_answers(profile, job):
    profile["answers"] = {"authori[sz]ed to work": {"india|mumbai|bengaluru": "Yes", "default": "No"},
                          "sponsor": {"india|mumbai|bengaluru": "No", "default": "Yes"}}
    q = "Are you authorized to work in the country for which you applied?"
    assert rule_answer(q, profile, job) == "No"                       # job is in the United States
    assert rule_answer("Will you require sponsorship?", profile, job) == "Yes"
    job.location = "Bengaluru, Karnataka"
    assert rule_answer(q, profile, job) == "Yes"
    assert rule_answer("Will you require sponsorship?", profile, job) == "No"
    assert rule_answer("Please provide the name of your current (or most recent) company", profile) == "Acme Payments"
    assert rule_answer("What is your current country of residence?", profile) == "United States"


def test_pick_option_ranges_consent_synonyms():
    years = [{"text": "0-2 years"}, {"text": "3-5 years"}, {"text": "6-10 years"}, {"text": "10+ years"}]
    assert [pick_option(str(n), years) for n in (1, 2, 4, 6, 15)] == [0, 0, 1, 2, 3]
    assert pick_option("3", [{"text": "Less than 1 year"}, {"text": "1 to 4 years"}, {"text": "More than 4 years"}]) == 1
    assert pick_option("consent", [{"text": "Select..."}, {"text": "I agree"}]) == 1
    assert pick_option("consent", [{"text": "No"}, {"text": "Maybe"}]) is None
    assert pick_option("Male", [{"text": "Woman"}, {"text": "Man"}, {"text": "Non-binary"}]) == 1
    heard = [{"text": "Careers Website"}, {"text": "LinkedIn"}, {"text": "Glassdoor"}, {"text": "Twilio Blog"}]
    assert pick_option("Company careers page", heard) == 0
    assert pick_option("A friend told me", heard) is None


def test_remote_regions(profile):
    profile["search"].update(locations=["india"], remote_ok=True, remote_regions=["india", "apac", "asia"])
    mk = lambda loc: Job("x", "1", "A", "Software Engineer", loc, "", "python", remote=True)  # noqa: E731
    assert score_job(mk("Remote - US"), profile) == 0
    assert score_job(mk("Remote, Canada"), profile) == 0
    assert score_job(mk("Remote"), profile) > 0
    assert score_job(mk("Remote (APAC)"), profile) > 0
    assert score_job(mk("Pune, India"), profile) > 0
    del profile["search"]["remote_regions"]
    assert score_job(mk("Remote - US"), profile) > 0


def test_llm_json_tolerance():
    from jobbot.llm import _json_part
    assert json.loads(_json_part('```json\n{"a": 1}\n```')) == {"a": 1}
    assert json.loads(_json_part('Here you go: {"a": {"b": 2}} hope it helps')) == {"a": {"b": 2}}


def test_telegram_and_ntfy(monkeypatch, profile, job, tmp_path):
    from jobbot import notify
    from jobbot.models import Outcome
    calls = []

    class Resp:
        status_code = 200

        def json(self):
            return {"result": [{"message": {"chat": {"id": 42, "type": "private"}}}]}

    monkeypatch.setattr(notify.requests, "get", lambda url, **kw: calls.append(("get", url, kw)) or Resp())
    monkeypatch.setattr(notify.requests, "post", lambda url, **kw: calls.append(("post", url, kw)) or Resp())
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-")
    state = State(str(tmp_path / "s.enc"), "k")
    profile["telegram"] = {"token": "T"}
    profile["ntfy"] = {"topic": "secret-topic"}
    assert notify.alert(profile, job, Outcome("captcha"), [str(pdf)], state)
    urls = [c[1] for c in calls]
    assert urls == ["https://api.telegram.org/botT/getUpdates", "https://api.telegram.org/botT/sendMessage",
                    "https://api.telegram.org/botT/sendDocument", "https://ntfy.sh/secret-topic"]
    assert calls[1][2]["json"]["chat_id"] == 42 and state.meta["telegram_chat_id"] == 42
    calls.clear()
    notify.send(profile, "again", state=state)
    assert "getUpdates" not in calls[0][1]  # chat id remembered


def test_whatsapp_log_and_alert(monkeypatch, profile, job):
    from jobbot import notify
    from jobbot.models import Outcome
    sent = []

    class Resp:
        status_code = 200

    monkeypatch.setattr(notify.requests, "get", lambda url, timeout, params: sent.append(params) or Resp())
    profile.pop("smtp", None)
    assert notify.daily_log(profile, [], False, 0) is False  # not configured -> silent no-op
    profile["whatsapp"] = {"phone": "+1 555 010 0199", "apikey": "k"}
    assert notify.alert(profile, job, Outcome("captcha"))
    assert sent[0]["phone"] == "+15550100199" and "CAPTCHA" in sent[0]["text"] and job.url in sent[0]["text"]
    assert not notify.alert(profile, job, Outcome("submitted"))
    results = [(job, Outcome("submitted"), None, True), (job, Outcome("needs_answers", unanswered=["Shoe size?"]), None, False)]
    sent.clear()
    assert notify.daily_log(profile, results, False, 1)
    text = "\n".join(p["text"] for p in sent)
    assert "Submitted: 1 | Need you: 1" in text and "Shoe size?" in text and job.url in text
    sent.clear()
    many = [(job, Outcome("manual"), None, False)] * 80
    notify.daily_log(profile, many, True, 0)
    assert len(sent) == 4 and all(len(p["text"]) < 1000 for p in sent) and "DRY RUN" in sent[0]["text"]


def test_no_duplicate_applications(tmp_path, job):
    path = str(tmp_path / "s.enc")
    s = State(path, "k")
    s.record(job, "attempting")   # written before submit
    s.save()
    assert State(path, "k").seen(job)          # a crash mid-submit still blocks a second application
    s.record(job, "submitted")
    s.save()
    again = State(path, "k")
    assert again.jobs[job.key]["status"] == "submitted" and again.jobs[job.key]["tries"] == 1
    # same role seen through another source, city or company spelling
    for twin in (Job("remotive", "9", "Initech Inc.", "Senior Backend Engineer (Remote)", "Anywhere", "u"),
                 Job("ashby", "z", "initech", "Senior Backend Engineer - Berlin", "Berlin", "u"),
                 Job("greenhouse", "555", "Initech", "Senior Backend Engineer", "Pune", "u", board="initech")):
        assert again.seen(twin), twin
    assert not again.seen(Job("greenhouse", "7", "Initech", "Data Engineer", "Pune", "u", board="initech"))


def test_sealed_profile_roundtrip(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    from jobbot import config, seal
    key = Fernet.generate_key().decode()
    text = open(os.path.join(config.ROOT, "profile.example.yml")).read().replace("change-me-to-a-long-random-passphrase", "real-key")
    sealed = tmp_path / "profile.enc"
    sealed.write_bytes(Fernet(key.encode()).encrypt(text.encode()))
    assert b"Jane" not in sealed.read_bytes()
    assert seal.unseal(key, str(sealed)) == text
    with pytest.raises(SystemExit):
        seal.unseal(Fernet.generate_key().decode(), str(sealed))
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(seal, "SEALED", str(sealed))
    monkeypatch.delenv("PROFILE_YAML", raising=False)
    monkeypatch.setenv("JOBBOT_KEY", key)
    monkeypatch.setattr(seal, "unseal", lambda k, path=str(sealed), _u=seal.unseal: _u(k, path))
    assert config.load_profile()["name"] == "Jane Doe"


def test_llm_picks_model_and_degrades_gracefully(monkeypatch):
    from jobbot import llm as llm_mod
    assert not llm_mod.LLM({"enabled": True}, {}).enabled                 # no provider configured -> off
    assert not llm_mod.LLM({"enabled": False}, {"llm": {"provider": "gemini", "api_key": "k"}}).enabled
    calls = []

    class Resp:
        def __init__(self, status, payload):
            self.status_code, self.payload, self.headers, self.text = status, payload, {}, ""

        def raise_for_status(self):
            if self.status_code >= 400:
                raise llm_mod.requests.HTTPError("x")

        def json(self):
            return self.payload

    models = {"data": [{"id": "llama-3.1-8b-instant"}, {"id": "llama-3.3-70b-versatile"}, {"id": "llama-guard-4"},
                       {"id": "whisper-large-v3"}]}
    monkeypatch.setattr(llm_mod.requests, "get", lambda url, **kw: Resp(200, models))

    def post(url, json, timeout, headers, allow_redirects=None):
        calls.append((url, json, headers))
        if "generateContent" in url:
            return Resp(200, {"candidates": [{"content": {"parts": [{"text": '{"ok": '}, {"text": "true}"}]}}]})
        if "response_format" in json:
            return Resp(400, {})                      # this model has no JSON mode
        return Resp(200, {"choices": [{"message": {"content": 'Sure: {"ok": true}'}}]})

    monkeypatch.setattr(llm_mod.requests, "post", post)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    gem = llm_mod.LLM({"enabled": True}, {"llm": {"provider": "gemini", "api_key": "k"}})
    assert gem.ask("s", "u", as_json=True) == {"ok": True}
    url, body, headers = calls[-1]
    assert url.endswith("/v1beta/models/gemini-flash-latest:generateContent") and headers["x-goog-api-key"] == "k"
    # an overloaded or retired model: fall through to the next one and stay there
    tried = []

    def flaky(url, json, timeout, headers, allow_redirects=None):
        model = url.split("/models/")[1].split(":")[0]
        tried.append(model)
        if model == "gemini-flash-latest":
            return Resp(503, {})
        return Resp(200, {"candidates": [{"content": {"parts": [{"text": "hello"}]}}]})

    monkeypatch.setattr(llm_mod.requests, "post", flaky)
    gem2 = llm_mod.LLM({"enabled": True}, {"llm": {"provider": "gemini", "api_key": "k"}})
    assert gem2.ask("s", "u") == "hello" and gem2.ask("s", "u") == "hello"
    assert tried == ["gemini-flash-latest", "gemini-flash-lite-latest", "gemini-flash-lite-latest"]
    monkeypatch.setattr(llm_mod.requests, "post", post)
    assert (gem.calls, gem.answered) == (1, 1)
    assert body["generationConfig"]["responseMimeType"] == "application/json" and "Authorization" not in headers
    calls.clear()
    bot = llm_mod.LLM({"enabled": True}, {"llm": {"provider": "groq", "api_key": "k"}})
    assert bot.ask("s", "u", as_json=True) == {"ok": True}
    assert bot.model == "llama-3.3-70b-versatile" and calls[0][0] == "https://api.groq.com/openai/v1/chat/completions"
    assert len(calls) == 2 and "response_format" not in calls[1][1]
    custom = llm_mod.LLM({}, {"llm": {"base_url": "https://x.test/v1/", "api_key": "k", "model": "m"}})
    assert custom.ask("s", "u") == 'Sure: {"ok": true}' and calls[-1][0] == "https://x.test/v1/chat/completions"
    monkeypatch.setattr(llm_mod.requests, "post", lambda *a, **k: Resp(401, {}))
    assert bot.ask("s", "u") is None and not bot.enabled   # bad key: give up for the run, bot carries on


def test_list_answers_durations_and_address(profile, job):
    profile["answers"] = {"how did you (hear|get to know|learn)": ["Company careers page", "Job site", "Other"],
                          "notice period": "2 weeks"}
    assert rule_answer("How did you get to know about this role?", profile, job) == ["Company careers page", "Job site", "Other"]
    sites = [{"text": "Linkedin"}, {"text": "Meesho Job Site"}, {"text": "Naukri"}]
    assert [pick_option(a, sites) for a in rule_answer("How did you hear?", profile, job)] == [None, 1, None]
    notice = [{"text": "0 to 30 days"}, {"text": "30 to 60 days"}, {"text": "60+ days"}]
    assert pick_option("2 weeks", notice) == 0 and pick_option("10 weeks", notice) == 2
    assert pick_option("2 months", [{"text": "Less than 1 month"}, {"text": "1-3 months"}]) == 1
    assert rule_answer("Home Address", profile) == "Austin, TX, United States"
    profile["address"] = "1 Main St, Austin"
    assert rule_answer("Address", profile) == "1 Main St, Austin"
    assert rule_answer("Zip/Postal Code", profile) is None
    profile["address"] = "1 Main St, Austin, TX 78701"
    assert rule_answer("Zip/Postal Code", profile) == "78701" and rule_answer("PIN code", profile) == "78701"


def test_workflow_files_are_valid():
    """A mis-indented workflow fails silently on GitHub; catch it here."""
    import glob

    import yaml
    from jobbot.config import ROOT
    files = glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml"))
    assert len(files) >= 3
    for path in files:
        wf = yaml.safe_load(open(path))
        assert wf.get("jobs"), path
        for name, job in wf["jobs"].items():
            assert job.get("runs-on") and job.get("steps"), f"{path}:{name}"
            for step in job["steps"]:
                assert ("run" in step) != ("uses" in step), f"{path}:{name}: {step}"
                assert all(isinstance(v, str) for v in (step.get("env") or {}).values()), f"{path}:{name}"
    # Secrets must stay out of reach of outsiders: never pull_request_target, and the
    # pull_request preview is restricted to branches of this repository and forced to dry-run.
    bot = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", "jobbot.yml")))
    assert set(bot[True]) <= {"schedule", "workflow_dispatch", "pull_request"}
    assert "head.repo.full_name == github.repository" in bot["jobs"]["run"]["if"]
    run_step = next(s for s in bot["jobs"]["run"]["steps"] if s.get("name") == "Crawl, tailor, apply")
    assert "github.event_name == 'pull_request'" in run_step["env"]["JOBBOT_DRY_RUN"]
    note = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", "notify.yml")))
    assert set(note[True]) <= {"workflow_dispatch"}


def test_github_inbox_keeps_details_private(monkeypatch, profile, job, tmp_path):
    from jobbot import notify
    from jobbot.models import Outcome
    posts = []

    class Resp:
        def __init__(self, status, payload):
            self.status_code, self.payload = status, payload

        def json(self):
            return self.payload

    monkeypatch.setattr(notify.requests, "get",
                        lambda url, **kw: Resp(200, {"state": "open"} if url.endswith("/issues/7") else []))

    def post(url, **kw):
        posts.append((url, kw["json"]))
        return Resp(201, {"number": 7})

    monkeypatch.setattr(notify.requests, "post", post)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    profile.pop("smtp", None)
    state = State(str(tmp_path / "s.enc"), "k")
    results = [(job, Outcome("submitted"), None, True), (job, Outcome("captcha"), None, False)]
    assert notify.daily_log(profile, results, False, 1, state)
    assert posts[0][0].endswith("/repos/me/repo/issues") and posts[0][1]["title"] == "jobbot inbox"
    comment = posts[1][1]["body"]
    assert posts[1][0].endswith("/issues/7/comments") and state.meta["inbox_issue"] == 7
    assert comment.startswith("@janedoe-example ") and "submitted 1, need you 1 (1 captcha)" in comment
    assert "/actions/runs/99" in comment
    assert "Initech" not in comment and job.url not in comment and job.title not in comment
    assert notify.alert(profile, job, Outcome("captcha"), state=state)
    assert "needs you now" in posts[-1][1]["body"] and "Initech" not in posts[-1][1]["body"]
    profile["github_inbox"] = {"details": True}
    notify.alert(profile, job, Outcome("captcha"), state=state)
    assert "Initech" in posts[-1][1]["body"]


def test_weekly_reapply(tmp_path, job):
    s = State(str(tmp_path / "s.enc"), "k")
    s.record(job, "attempting")
    s.record(job, "submitted")
    assert s.seen(job) and s.seen(job, reapply_days=7)          # same week: never twice
    s.jobs[job.key]["ts"] -= 8 * 86400
    assert s.seen(job) and not s.seen(job, reapply_days=7)      # a week later: eligible again
    twin = Job("ashby", "z", "initech", "Senior Backend Engineer - Pune", "Pune", "u")
    assert not s.seen(twin, reapply_days=7)
    s.record(job, "attempting")
    s.record(job, "submitted")
    assert s.jobs[job.key]["rounds"] == 2 and s.seen(job, reapply_days=7) and s.seen(twin, reapply_days=7)


def test_education_and_tight_ranges(profile):
    assert rule_answer("School", profile) == "University of Texas at Austin"
    assert rule_answer("Degree", profile)[0] == "Bachelor's Degree"
    assert pick_option("Bachelor's Degree", [{"text": "High School"}, {"text": "Bachelor's Degree"}, {"text": "Master's Degree"}]) == 1
    assert rule_answer("Start date year", profile) == rule_answer("End date year", profile) == "2018"
    profile["education"][0].update(degree="B.S. in Computer Science (4-year program)", year="Aug 2021 - Aug 2025")
    assert rule_answer("Discipline", profile) == "Computer Science"
    assert (rule_answer("Start date year", profile), rule_answer("End date year", profile)) == ("2021", "2025")
    assert rule_answer("What is your current or previous job title?", profile) == "Senior Software Engineer"
    assert rule_answer("Current job location?", profile) == "Austin, TX, United States"
    assert rule_answer("Please select the country where you currently reside.", profile) == "United States"
    notice = [{"text": t} for t in ("90 days or less", "60 days or less", "45 days or less", "30 days or less", "15 days or less", "Immediate")]
    assert pick_option("2 weeks", notice) == 4 and pick_option("5 weeks", notice) == 2 and pick_option("0 days", notice) == 5
    assert pick_option("2", [{"text": "1-3"}, {"text": "3-5"}, {"text": "5+"}]) == 0


def test_answer_memory_and_dashboard(tmp_path, profile, job):
    from jobbot import report
    from jobbot.apply import llm_answers
    from jobbot.models import Outcome

    class Counting:
        enabled, calls = True, 0

        def ask(self, system, user, as_json=False):
            Counting.calls += 1
            return {"q1": "No", "q2": "Because I like queues."}

    memory = {}
    qs = [{"jb": "q1", "label": "Do you smoke?", "options": [{"text": "Yes"}, {"text": "No"}]},
          {"jb": "q2", "label": "Why us?"}]
    assert llm_answers(Counting(), qs, profile, job, memory) == {"q1": "No", "q2": "Because I like queues."}
    assert list(memory.values()) == ["No"]                       # only the multiple-choice answer is remembered
    assert llm_answers(Counting(), [dict(qs[0], jb="x9")], profile, job, memory) == {"x9": "No"} and Counting.calls == 1

    state = State(str(tmp_path / "s.enc"), "k")
    state.record(job, "submitted")
    state.meta["unanswered"] = {"Shoe size?": 3}
    results = [(job, Outcome("submitted"), None, True), (job, Outcome("needs_answers", unanswered=["Shoe size?"]), None, False)]
    report.dashboard(state, results, False, str(tmp_path))
    html = open(tmp_path / "dashboard.html").read()
    assert "Initech" in html and "Shoe size?" in html and "submitted, all time" in html and "<script" not in html
    text = report.build(results, False, str(tmp_path), state.meta["unanswered"])
    assert "seen 3 times" in text


def test_number_boxes_never_guess_units():
    from jobbot.apply import numeric_answer
    assert numeric_answer("2", "Years of experience") == "2"
    assert numeric_answer("12 LPA", "Expected CTC (in LPA)") == "12"
    assert numeric_answer("12 LPA", "Expected annual salary in INR") is None
    assert numeric_answer("2 weeks", "Notice period in weeks") == "2"
    assert numeric_answer("2 weeks", "Notice period (in days)") is None
    assert numeric_answer("Open to discussing", "Expected salary") is None


def test_insights_gap_years_and_badge(tmp_path, profile, job):
    import json as _json

    from jobbot import report
    from jobbot.insights import TERMS, required_years, skills_gap
    assert "spring boot" in TERMS and "c++" in TERMS and "c" not in TERMS and "go" not in TERMS
    job.description = "Need Python, Kafka, Kubernetes, Terraform, Snowflake and Airflow. 8+ years of experience required."
    other = Job("lever", "2", "B", "Backend Engineer", "Remote", "u", "Python and Snowflake; 2 years of relevant experience", remote=True)
    gap = skills_gap([job, other], profile)
    assert dict(gap["missing"])["snowflake"] == 2 and "python" not in dict(gap["missing"]) and dict(gap["wanted"])["python"] == 2
    assert required_years(job.description) == 8 and required_years(other.description) == 2 and required_years("est. 12 years ago") is None
    assert score_job(job, profile) > 0
    profile["search"]["max_required_years"] = 4
    assert score_job(job, profile) == 0 and score_job(other, profile) > 0

    from jobbot.models import Outcome
    state = State(str(tmp_path / "s.enc"), "k")
    report.dashboard(state, [(job, Outcome("needs_answers"), None, False)], True, str(tmp_path), gap)
    html = open(tmp_path / "dashboard.html").read()
    assert "Skills gap across 2 matching jobs" in html and "snowflake" in html and "lacks" in html
    path = str(tmp_path / "badge.json")
    report.badge(state, True, path)
    assert _json.load(open(path))["message"] == "dry run"
    state.record(job, "submitted")
    report.badge(state, False, path)
    b = _json.load(open(path))
    assert b["message"] == "1 this week · 1 total" and "Initech" not in open(path).read() and b["schemaVersion"] == 1


def test_region_restricted_remote_jobs(profile):
    from jobbot.match import restricted_to
    assert restricted_to("This is a remote role. Candidates must be based in the United States.") == "the United States"
    assert restricted_to("Only open to candidates located in Canada") == "Canada"
    assert restricted_to("We are hiring US-based candidates for this role").lower() == "us"
    assert restricted_to("You are authorized to work in the U.S. without sponsorship").lower().startswith("the u.s")
    assert restricted_to("Work with teams based in the US and Europe. Remote anywhere.") is None
    assert restricted_to("Our customers live in Germany and beyond") is None
    assert restricted_to("Join us based candidates welcome; help us only candidates who care") is None
    profile["search"].update(locations=["india"], remote_ok=True, remote_regions=["india", "apac", "asia", "global"])
    mk = lambda desc: Job("x", "1", "A", "Software Engineer", "Remote", "", "python " + desc, remote=True)  # noqa: E731
    assert score_job(mk("Fully remote, work from anywhere."), profile) > 0
    assert score_job(mk("Applicants must be located in the United States."), profile) == 0
    del profile["search"]["remote_regions"]
    assert score_job(mk("Applicants must be located in the United States."), profile) > 0   # no regions set: not filtered


def test_stopped_form_is_retried_once_answers_change(tmp_path, job):
    s = State(str(tmp_path / "s.enc"), "k")
    s.record(job, "needs_answers", "sig-a")
    assert s.seen(job, 7, "sig-a")            # nothing new to offer: do not hammer the same form
    assert not s.seen(job, 7, "sig-b")        # the profile gained an answer: try again now
    s.record(job, "submitted", "sig-b")
    assert s.seen(job, 7, "sig-c")            # a submitted application is never redone early


def test_ai_outage_falls_back_to_manual_input(monkeypatch, tmp_path, profile, job):
    from jobbot import llm as llm_mod, notify, report
    from jobbot.models import Outcome

    class Down:
        status_code, text, headers = 503, "", {}

        def json(self):
            return {}

    monkeypatch.setattr(llm_mod.requests, "post", lambda *a, **k: Down())
    monkeypatch.setattr(llm_mod.requests, "get", lambda *a, **k: Down())
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    bot = llm_mod.LLM({"enabled": True}, {"llm": {"provider": "gemini", "api_key": "k"}})
    out, used = tailor(profile, job, bot)                       # still produces a (keyword-tailored) resume
    assert not used and out["skills"] and not bot.gave_up
    for _ in range(3):
        bot.ask("s", "u")
    assert bot.gave_up and bot.ask("s", "u") is None            # paused: no more calls for now
    calls_while_paused = bot.calls
    bot.ask("s", "u")
    assert bot.calls == calls_while_paused
    bot.paused_until = 0                                         # the pause is over: it tries again
    bot.ask("s", "u")
    assert bot.calls == calls_while_paused + 1 and bot.enabled
    results = [(job, Outcome("needs_answers", unanswered=["Why us?"]), None, False)]
    text = report.build(results, False, str(tmp_path), {}, ai_down=True)
    assert "The AI stopped answering" in text and "Why us?" in text
    sent = []
    monkeypatch.setattr(notify, "send", lambda profile, text, files=(), state=None, max_messages=4, public_text=None:
                        sent.append((text, public_text)) or True)
    notify.daily_log(profile, results, False, 0, None, quota=(0, 29, 1), ai_down=True)
    assert "AI unavailable" in sent[0][0] and "AI was unavailable" in sent[0][1]
    # a form that stopped while the AI was down is retried once it is back
    s = State(str(tmp_path / "s.enc"), "k")
    s.record(job, "needs_answers", "answers+ai-off")
    assert not s.seen(job, 7, "answers+ai-on")


def test_runs_share_one_daily_quota(tmp_path, monkeypatch):
    """A second run on the same day only does what the first left; the next day starts fresh."""
    import time as _time
    s = State(str(tmp_path / "s.enc"), "k")

    def remaining(now, daily=29, offset=5.5):
        today = _time.strftime("%Y-%m-%d", _time.gmtime(now + 3600 * offset))
        day = s.meta.get("day") or {}
        done = int(day.get("completed", 0)) if day.get("date") == today else 0
        return today, done, max(0, daily - done)

    t0 = 1794800000                                  # some morning
    today, done, left = remaining(t0)
    assert (done, left) == (0, 29)
    s.meta["day"] = {"date": today, "completed": 20}
    s.save()
    s = State(str(tmp_path / "s.enc"), "k")          # a later run the same day reloads the state
    assert remaining(t0 + 4 * 3600)[1:] == (20, 9)
    s.meta["day"] = {"date": today, "completed": 29}
    assert remaining(t0 + 8 * 3600)[2] == 0          # quota met: the next slot has nothing to do
    assert remaining(t0 + 30 * 3600)[1:] == (0, 29)  # next day
    import yaml
    from jobbot.config import ROOT, load_config
    wf = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", "jobbot.yml")))
    hours = wf[True]["schedule"][0]["cron"].split()[1]
    m = re.fullmatch(r"(\d+)-(\d+)/(\d+)", hours)
    slots = len(range(int(m.group(1)), int(m.group(2)) + 1, int(m.group(3)))) if m else len(hours.split(","))
    assert slots >= 3
    assert "target_per_day" in load_config()["apply"]


def test_finish_lists_what_is_waiting(tmp_path, job):
    from jobbot import finish
    s = State(str(tmp_path / "s.enc"), "k")
    other = Job("lever", "9", "Globex", "Data Engineer", "Pune", "https://jobs.lever.co/globex/0a1b2c3d-0000-4000-8000-000000000000", board="globex")
    third = Job("ashby", "7", "Hooli", "SRE", "Remote", "u", board="hooli")
    s.record(job, "verification")
    s.record(other, "submitted")
    s.record(third, "captcha")
    s.jobs[third.key]["ts"] += 50
    assert [k for k, _ in finish.waiting(s)] == [third.key, job.key]           # newest first, submitted ones excluded
    assert [k for k, _ in finish.waiting(s, ["verification"])] == [job.key]
    assert finish.job_from_record(job.key, s.jobs[job.key], {job.key: job}) is job
    assert finish.job_from_record(job.key, s.jobs[job.key], {}) is None        # posting closed
    assert "pick up" in finish.__doc__.lower()


def test_one_model_call_covers_resume_and_letter(profile, job):
    from jobbot.cover import cover_letter
    body = ("I have spent six years building Python services on AWS, including a payment reconciliation pipeline "
            "with Kafka that cut settlement delays dramatically. " * 3)
    letter = f"Dear Initech hiring team,\n\n{body}\n\nThe Senior Backend Engineer role fits that work.\n\nSincerely,\nJane Doe"

    class Once:
        enabled, calls = True, 0

        def ask(self, system, user, as_json=False):
            Once.calls += 1
            assert "GREETING: Dear Initech hiring team," in user and "cover_letter" in system
            return {"skills": ["Python", "Kafka", "Go", "AWS", "Docker", "Redis"], "bullets": {"0": [0, 1], "1": [0]},
                    "summary": "Backend engineer with 6 years of experience building Python and Kafka services on AWS.",
                    "cover_letter": letter}

    tailored, used = tailor(profile, job, Once())
    text, by_llm = cover_letter(profile, tailored, job, Once())
    assert used and by_llm and text == letter and Once.calls == 1      # the letter cost no second call
    assert "_cover_letter" not in tailored
    # a letter that invents a skill is dropped in favour of the template, still without another call
    tailored, _ = tailor(profile, job, Once())
    tailored["_cover_letter"] = letter.replace("Python services", "Rust and Elixir services")
    text, by_llm = cover_letter(profile, tailored, job, Once())
    assert not by_llm and text.startswith("Dear Initech hiring team,") and Once.calls == 2


def test_backup_ai_provider(monkeypatch):
    from jobbot import llm as llm_mod
    hits = []

    class Resp:
        def __init__(self, status, payload=None):
            self.status_code, self.payload, self.headers, self.text = status, payload or {}, {}, ""

        def raise_for_status(self):
            if self.status_code >= 400:
                raise llm_mod.requests.HTTPError("x")

        def json(self):
            return self.payload

    def post(url, **kw):
        hits.append(url.split("/")[2])
        if "openrouter" in url:
            return Resp(429)
        return Resp(200, {"choices": [{"message": {"content": "hello"}}]})

    monkeypatch.setattr(llm_mod.requests, "post", post)
    monkeypatch.setattr(llm_mod.requests, "get", lambda url, **kw: Resp(200, {"data": []}))
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    profile = {"llm": [{"provider": "openrouter", "api_key": "a"}, {"provider": "groq", "api_key": "b"}]}
    bot = llm_mod.make_llm({"enabled": True}, profile)
    assert isinstance(bot, llm_mod.Chain) and bot.enabled
    assert bot.ask("s", "u") == "hello" and "api.groq.com" in hits       # first provider is out, second answers
    assert not bot.gave_up and bot.answered == 1
    assert isinstance(llm_mod.make_llm({}, {"llm": {"provider": "groq", "api_key": "b"}}), llm_mod.LLM)


def test_more_built_in_answers(profile, tmp_path, job):
    profile["education"][0]["year"] = "Aug 2021 - May 2025"
    assert rule_answer("Start date month", profile) == ["August", "Aug", "8", "08"]
    assert rule_answer("End date month", profile)[0] == "May"
    months = [{"text": m} for m in ("January", "May", "August")]
    assert pick_option(rule_answer("End date month", profile)[0], months) == 1
    assert rule_answer("State/Province", profile) == "Texas"         # from the example profile
    del profile["state"]
    assert rule_answer("State/Province", profile) is None            # never guessed when the profile has none
    profile["state"] = "Texas"
    assert rule_answer("State/Province", profile) == "Texas" and rule_answer("State", profile) == "Texas"
    wordy = "Please enter your preferred Last Name/Surname (only enter your preferred Last Name/Surname)"
    assert len(wordy) > 70 and rule_answer(wordy, profile) == "Doe"
    assert rule_answer("x" * 80 + " current company", profile) is None          # other built-ins stay strict
    eeo = [{"text": "Asian"}, {"text": "White"}, {"text": "I choose not to disclose"}]
    assert pick_option("decline", eeo) == 2
    notice = [{"text": t} for t in ("Immediate", "15 days", "30 days", "60 days", "90 days")]
    assert pick_option("2 weeks", notice) == 1 and pick_option("5 weeks", notice) == 3
    assert pick_option("3", [{"text": "1"}, {"text": "2"}, {"text": "5"}]) is None   # a plain number is never rounded up
    # a stopped form is retried when the bot can do more, but not endlessly
    s = State(str(tmp_path / "s.enc"), "k")
    for n in range(3):
        assert not s.seen(job, 7, f"sig-{n + 1}")
        s.record(job, "needs_answers", f"sig-{n}")
    assert s.seen(job, 7, "sig-other")


def test_expected_salary_per_job(profile):
    from jobbot.salary import answers_for, estimate, is_expected_salary, posting_range
    assert is_expected_salary("What is your expected fixed CTC?") and is_expected_salary("Salary expectations")
    assert not is_expected_salary("What is your current CTC?") and not is_expected_salary("Expected start date")
    assert posting_range("The base pay range is $120,000 - $150,000 per year.") == (120000, 150000, "USD")
    assert posting_range("CTC: 18 - 24 LPA") == (1_800_000, 2_400_000, "INR")
    assert posting_range("Salary ₹15L – ₹25L") == (1_500_000, 2_500_000, "INR")
    assert posting_range("We have 5-10 years of history") is None
    profile["salary"] = {"expected": "ai", "premium": 0.08, "current_lpa": 5}
    blr = Job("g", "1", "Acme", "Backend Engineer", "Bengaluru, India", "u", "Pay: 18 - 24 LPA")
    est = estimate(blr, profile)                                   # range in the posting: no AI needed
    assert est["currency"] == "INR" and est["amount"] == 2_250_000  # midpoint 21 L + 8%, rounded to 50k
    assert answers_for(est, "What is your expected fixed CTC?", "text")[0] == "22.5 LPA"
    assert answers_for(est, "Expected CTC (in LPA)", "number") == ["22.5"]
    assert answers_for(est, "Expected annual salary in INR", "number")[0] == "2250000"

    class Model:
        enabled, calls = True, 0

        def ask(self, system, user, as_json=False):
            Model.calls += 1
            assert "Bengaluru" in user and as_json
            return {"currency": "INR", "median": 1_400_000, "low": 1e6, "high": 2e6, "basis": "typical for SDE-2"}

    cache = {}
    bare = Job("g", "2", "Acme", "SDE 2", "Bengaluru, India", "u", "No pay listed.")
    est = estimate(bare, profile, Model(), cache)
    assert est["amount"] == 1_500_000 and Model.calls == 1        # 14 L median + 8% -> 15.1 L, rounded
    estimate(bare, profile, Model(), cache)
    assert Model.calls == 1                                        # cached per job
    us = Job("g", "3", "Acme", "SWE", "Remote - US", "u", "")

    class US(Model):
        def ask(self, system, user, as_json=False):
            return {"currency": "USD", "median": 140000}

    assert answers_for(estimate(us, profile, US()), "Desired salary", "text")[0] == "$151,000 per year"
    # no range and no AI: a built-in typical figure for the place (here India), never left blank
    pune = estimate(Job("g", "4", "Acme", "SWE", "Pune", "u", ""), profile, None, cache)
    assert pune["currency"] == "INR" and pune["amount"] == 1_950_000 and "built-in" in pune["basis"]
    assert estimate(Job("g", "5", "Acme", "SWE", "London, UK", "u", ""), profile, None)["currency"] == "GBP"
    assert estimate(Job("g", "6", "Acme", "SWE", "Austin, TX", "u", ""), profile, None)["currency"] == "USD"
    assert "Acme|SWE|Pune" not in cache        # the fallback is not cached: the AI's figure wins once it is back


TEX = r"""\documentclass{moderncv}
\moderncvstyle{banking}
\begin{document}
% JOBBOT-SKILLS-BEGIN
\cvitem[0em]{\skilllabel{Languages}}{\textbf{PHP, Python}, Go, C++, Q\#}
\cvitem[0em]{\skilllabel{Databases}}{\textbf{MySQL}, Postgres, Redis, AWS (EC2, S3)}
% JOBBOT-SKILLS-END
\cventry{2026}{Dev}{Co}{}{}{
\begin{itemize}
    \item Built \textbf{RESTful APIs} in \textit{PHP/Laravel} with Redis caching and Kafka queues; see \href{https://x.y/Kafka}{site}.
\end{itemize}}
\end{document}
"""


def test_latex_bolds_only_what_the_job_asks_for(profile):
    from jobbot.latex import tailor_tex
    job = Job("g", "1", "Acme", "Backend Engineer", "Pune", "u", "Go, PostgreSQL, Redis and Kafka on AWS.")
    profile["skills"] = ["Go", "Redis", "Kafka", "PHP"]
    out, hits = tailor_tex(TEX, job, profile)
    skills = out.split("% JOBBOT-SKILLS-BEGIN")[1].split("% JOBBOT-SKILLS-END")[0]
    assert r"\textbf{PHP, Python}," in skills and r"\textbf{MySQL}," in skills  # the user's own bold always stays
    assert r"\textbf{\textbf" not in out
    assert r"\textbf{Go}" in skills and r"\textbf{Postgres}" in skills and r"\textbf{Redis}" in skills
    assert r"\textbf{AWS (EC2, S3)}" in skills and r"Q\#" in skills
    bullet = [l for l in out.splitlines() if r"\item" in l][0]
    assert r"\textbf{RESTful APIs}" in bullet                              # the user's own emphasis stays
    assert r"\textbf{Redis}" in bullet and r"\textbf{Kafka}" in bullet
    assert r"\href{https://x.y/Kafka}{site}" in bullet                     # never inside commands
    assert r"\textit{PHP/Laravel}" in bullet
    # nothing is added or removed besides bold markers
    strip = lambda t: t.replace(r"\textbf{", "").replace("}", "")
    assert strip(out) == strip(TEX)


def test_latex_compiles_when_available(tmp_path, profile):
    import shutil

    from jobbot.latex import compile_pdf
    if not shutil.which("pdflatex"):
        pytest.skip("LaTeX not installed")
    doc = r"\documentclass{article}\begin{document}Hello \textbf{Go}\end{document}"
    assert compile_pdf(doc, str(tmp_path / "r.pdf")) == 1 and (tmp_path / "r.pdf").read_bytes()[:5] == b"%PDF-"
    assert compile_pdf(r"\documentclass{article}\begin{document}\undefinedcommand\end{document}", str(tmp_path / "x.pdf")) == 0


def test_company_career_site_sources(monkeypatch):
    from jobbot import sources
    from jobbot.apply import apply_url
    pages = {
        "https://api.smartrecruiters.com/v1/companies/Acme/postings?limit=100&offset=0": {"totalFound": 2, "content": [
            {"id": "1", "name": "Backend Engineer", "releasedDate": "2026-11-01T00:00:00Z", "ref": "D1",
             "location": {"country": "in", "fullLocation": "Pune, MH, India"}},
            {"id": "2", "name": "Sales Lead", "releasedDate": "2026-11-01T00:00:00Z", "ref": "D2", "location": {"country": "us"}}]},
        "D1": {"company": {"name": "Acme Corp"}, "applyUrl": "https://jobs.smartrecruiters.com/Acme/1",
               "jobAd": {"sections": {"jobDescription": {"text": "<p>Go and Kafka</p>"}}}},
    }
    monkeypatch.setattr(sources, "_get", lambda url: pages[url] if url in pages else {"jobs": []})
    sr = list(sources.smartrecruiters("Acme"))
    assert [(j.title, j.company, j.description) for j in sr] == [("Backend Engineer", "Acme Corp", "Go and Kafka")]
    assert apply_url(sr[0]) is None                                         # protected page: apply-yourself packet
    amazon_page = {"jobs": [{"id_icims": "77", "title": "SDE I", "normalized_location": "Bengaluru, Karnataka, IND",
                             "job_path": "/en/jobs/77/sde-i", "description": "Java", "basic_qualifications": "CS degree",
                             "posted_date": "November 18, 2026", "company_name": "Amazon Dev Center India"}]}
    monkeypatch.setattr(sources, "_get", lambda url: amazon_page)
    am = list(sources.amazon())
    assert len(am) == 1 and am[0].url == "https://www.amazon.jobs/en/jobs/77/sde-i" and am[0].posted > 1.7e9
    assert "CS degree" in am[0].description and apply_url(am[0]) is None


def test_big_company_sources_parse(monkeypatch):
    from jobbot import sources
    from jobbot.apply import apply_url

    class R:
        def __init__(self, payload=None, text=""):
            self.payload, self.text, self.status_code = payload, text, 200

        def raise_for_status(self):
            pass

        def json(self):
            return self.payload

    def get(url, params=None, headers=None, timeout=None):
        if url.endswith("/search") and "microsoft" in url:
            return R({"data": {"positions": [] if params["start"] or params["query"] != "software engineer" else
                               [{"id": 9, "name": "Software Engineer II", "locations": ["India, Telangana, Hyderabad"],
                                 "postedTs": 1794462347, "positionUrl": "/careers/job/9"}]}})
        if "position_details" in url:
            return R({"data": {"jobDescription": "<p>C# and Azure</p>"}})
        if "google.com" in url:
            html = ('<a href="jobs/results/123456789-software-engineer-cloud">x</a><div>Software Engineer, Cloud\\n'
                    'corporate_fare Google place Bengaluru, Karnataka, India  Minimum qualifications: Python</div>')
            return R(text=html if params["q"] == "software engineer" and params["page"] == 1 else "")
        return R(text="")

    monkeypatch.setattr(sources.requests, "get", get)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    ms = list(sources.microsoft())
    assert [(j.company, j.title, j.description) for j in ms] == [("Microsoft", "Software Engineer II", "C# and Azure")]
    assert ms[0].url == "https://apply.careers.microsoft.com/careers/job/9" and apply_url(ms[0]) is None
    g = list(sources.google())
    assert len(g) == 1 and g[0].id == "123456789" and "Python" in g[0].description and apply_url(g[0]) is None


def test_race_indian_then_asian_never_native_american():
    us_eeo = [{"text": t} for t in ("American Indian or Alaska Native", "Asian (Not Hispanic or Latino)",
                                    "Black or African American", "White", "Two or More Races", "Decline To Self Identify")]
    answers = ["Indian", "Asian Indian", "South Asian", "Asian (Not Hispanic or Latino)", "Asian"]
    first = next(i for i in (pick_option(a, us_eeo) for a in answers) if i is not None)
    assert us_eeo[first]["text"] == "Asian (Not Hispanic or Latino)"
    india = [{"text": t} for t in ("East Asian", "South Asian", "Indian", "White")]
    assert india[next(i for i in (pick_option(a, india) for a in answers) if i is not None)]["text"] == "Indian"
    assert pick_option("Indian", [{"text": "American Indian or Alaska Native"}, {"text": "White"}]) is None
    assert pick_option("American Indian or Alaska Native", [{"text": "American Indian or Alaska Native"}]) == 0
    assert pick_option("No", [{"text": "Yes, Hispanic or Latino"}, {"text": "No, not Hispanic or Latino"}]) == 1


def test_mobile_engineering_is_not_a_phone_question(profile):
    assert rule_answer("Select your experience in mobile engineering.", profile) is None
    assert rule_answer("Mobile Number", profile) == profile["phone"]
    assert rule_answer("Contact Number", profile) == profile["phone"]


def test_target_compensation_counts_as_expected_salary():
    from jobbot.salary import is_expected_salary
    assert is_expected_salary("What is your target base and bonus compensation for the role?")


def test_at_least_years_is_a_yes_no(profile):
    profile = dict(profile, answers={"years of .*experience": "3"})
    assert rule_answer("Do you have at least 3 years of full time relevant working experience?", profile) == "Yes"
    assert rule_answer("Do you have at least 5 years of experience?", profile) == "No"
    assert rule_answer("Please email me about future job openings", profile) is None   # not the email address
    assert rule_answer("Email address", profile) == profile["email"]


def test_dropdown_tries_every_acceptable_answer_before_typing(browser):
    """A react-select menu: the first acceptable answer is not listed, a later one is."""
    from jobbot.apply import FormFiller
    page = browser.new_page()
    page.set_content("""<label for=v>Veteran status *</label>
      <input id=v role=combobox aria-expanded=false required onclick="m.hidden=false" oninput="m.hidden=true">
      <div id=m hidden><div role=option onclick="v.value=this.textContent;m.hidden=true">Active Reserve</div>
      <div role=option onclick="v.value=this.textContent;m.hidden=true">No military service</div></div>""")
    f = {"jb": "x", "label": "Veteran status", "kind": "combobox", "required": True}
    page.evaluate("document.getElementById('v').setAttribute('data-jb', 'x')")
    filler = FormFiller(page, {"name": "A", "email": "a@b.c"}, None, None, {})
    assert filler._combobox(f, ["I am not a protected veteran", "I am not a veteran", "No"])
    assert page.input_value("#v") == "No military service" and f["chosen"] == "No"
    page.close()


def test_date_fields_and_negative_sentence_options():
    import datetime
    from jobbot.apply import date_answer
    t = datetime.date(2026, 11, 19)
    assert date_answer("2 weeks", t) == datetime.date(2026, 12, 3)
    assert date_answer("Currently employed; available 2 weeks after an offer", t) == datetime.date(2026, 12, 3)
    assert date_answer("2026-12-05", t) == datetime.date(2026, 12, 5) and date_answer("soon", t) is None
    never = [{"text": "I have never been employed by Acme"}, {"text": "I am currently an employee"},
             {"text": "I was previously a contractor"}]
    assert pick_option("No", never) == 0
    assert pick_option("No", [{"text": "Not yet"}, {"text": "Not applicable"}]) is None   # ambiguous: not guessed


def test_wrapped_date_picker_gets_its_real_label(browser):
    """Ashby: the label points at a wrapper div, the input inside has no id."""
    from jobbot.apply import SCAN_JS
    page = browser.new_page()
    page.set_content("""<div class="ashby-application-form-field-entry"><label for="w1">When can you start a new role?</label>
      <div id="w1"><div class="react-datepicker-wrapper"><div class="react-datepicker__input-container">
      <input type="text" placeholder="Pick date..." class="ashby-application-form-input-date" required></div></div></div></div>""")
    f = page.evaluate(SCAN_JS)[0]
    assert f["label"] == "When can you start a new role?" and f["date"] == "us"
    page.close()


def test_previews_do_not_spend_the_ai_quota(monkeypatch):
    from jobbot.llm import make_llm
    profile = {"llm": {"provider": "openrouter", "api_key": "k", "model": "m"}}
    monkeypatch.setenv("JOBBOT_LLM", "off")
    assert not make_llm({"enabled": True}, profile).enabled
    monkeypatch.delenv("JOBBOT_LLM")
    assert make_llm({"enabled": True}, profile).enabled


def test_age_question_is_not_an_experience_question(profile):
    profile = dict(profile, answers={"years of .*experience": "3", "over the age of 18|at least 18|18 years": "Yes"})
    assert rule_answer("Are you at least 18 years of age?", profile) == "Yes"
    assert rule_answer("Do you have at least 5 years of experience?", profile) == "No"


def test_label_for_a_missing_id_only_when_it_is_the_one_control(browser):
    from jobbot.apply import SCAN_JS
    page = browser.new_page()
    page.set_content("""<div class=entry><label for="_systemfield_location">Location</label>
      <div><input role=combobox placeholder="Start typing..."></div></div>
      <div class=pane><label for="_gone">Location</label><input type=file><input type=text placeholder="Other"></div>""")
    labels = [f["label"] for f in page.evaluate(SCAN_JS)]
    assert labels[0] == "Location" and "Location" not in labels[1:]
    page.close()


def test_consent_takes_the_single_agreement_option():
    assert pick_option("consent", [{"text": "I will read the arbitration agreement before submitting"}]) == 0
    assert pick_option("consent", [{"text": "Select..."}, {"text": "I have read and acknowledge the policy"}]) == 1
    assert pick_option("consent", [{"text": "I do not agree"}]) is None


def test_hidden_checkbox_in_a_yes_no_pair_is_not_a_question(browser):
    """Ashby: <div><button>Yes</button><button>No</button><input type=checkbox hidden-ish></div>"""
    from jobbot.apply import SCAN_JS
    page = browser.new_page()
    page.set_content("""<div><label>Are you a former employee? *</label>
      <div><button class="_option_ _active_x">No</button><button class="_option_">Yes</button>
      <input type=checkbox style="width:1px;height:1px" required></div></div>""")
    fields = page.evaluate(SCAN_JS)
    assert [f["kind"] for f in fields] == ["buttons"] and fields[0]["filled"]
    page.close()


def test_free_providers_from_the_environment_join_the_chain(monkeypatch):
    from jobbot.llm import Chain, make_llm
    for var in ("GITHUB_TOKEN", "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "JOBBOT_LLM", "JOBBOT_GITHUB_MODELS"):
        monkeypatch.delenv(var, raising=False)
    profile = {"llm": {"provider": "openrouter", "api_key": "k"}}
    assert not isinstance(make_llm({"enabled": True}, profile), Chain)       # nothing extra: unchanged
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_x")
    monkeypatch.setenv("GROQ_API_KEY", "gq")
    chain = make_llm({"enabled": True}, profile)
    assert [m.base for m in chain.members] == ["https://openrouter.ai/api/v1", "https://models.github.ai/inference",
                                                "https://api.groq.com/openai/v1"]
    gh = chain.members[1]
    assert gh.key == "ghs_x" and gh.model == "openai/gpt-4.1-mini"
    monkeypatch.setenv("JOBBOT_LLM", "off")                                   # previews still spend nothing
    assert not make_llm({"enabled": True}, profile).enabled


def test_chain_falls_through_to_the_next_free_provider(monkeypatch):
    from jobbot.llm import Chain
    chain = Chain({"enabled": True}, {"llm": [{"provider": "openrouter", "api_key": "a"}, {"provider": "groq", "api_key": "b"}]})
    monkeypatch.setattr(chain.members[0], "ask", lambda *a, **k: None)        # out of quota today
    monkeypatch.setattr(chain.members[1], "ask", lambda *a, **k: "answer")
    assert chain.ask("s", "u") == "answer"


def test_pull_request_previews_never_message_the_user(monkeypatch):
    from jobbot.__main__ import is_preview
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    assert is_preview()
    for event in ("schedule", "workflow_dispatch"):
        monkeypatch.setenv("GITHUB_EVENT_NAME", event)
        assert not is_preview()
