# job_crawler

![applications](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/EnsuretechInsuranceBrokers/job_crawler/bot-state/badge.json)
![ci](https://github.com/EnsuretechInsuranceBrokers/job_crawler/actions/workflows/ci.yml/badge.svg)

A bot that runs for free on GitHub Actions: it crawls job boards, tailors your
resume to each matching job, and applies for you where the application form
allows it. Whatever it cannot submit lands in a short report with the tailored
PDF and the link, so finishing by hand takes a minute.

```mermaid
flowchart LR
    A[Company boards<br/>Greenhouse · Lever · Ashby] --> C
    B[Aggregators<br/>Remotive · RemoteOK · Arbeitnow] --> C
    C{Match<br/>title · location · skills} --> D[Tailor resume<br/>+ cover letter]
    M[(Encrypted memory<br/>bot-state branch)] <--> C
    P[(profile.enc)] --> D
    D --> E{Open application<br/>form?}
    E -- yes --> F[Fill form]
    F --> G{Every required<br/>question answered?}
    G -- yes --> H[Submit]
    G -- no / CAPTCHA --> I[Hand to you]
    E -- no --> I
    H --> R[Encrypted report<br/>+ dashboard]
    I --> R
    R --> N[Email via GitHub<br/>Telegram · ntfy · WhatsApp]
```

## What it does on every run

1. **Crawl** – public JSON APIs of company boards on Greenhouse, Lever and Ashby
   (list in `config.yml`), plus the Remotive, RemoteOK and Arbeitnow aggregators.
2. **Match** – job title must contain one of your target titles, location must
   fit, then jobs are ranked by overlap with your skills. Jobs handled before
   (or the same role in another city) are skipped.
3. **Resume** – if the profile has `resume_tex` (your own LaTeX resume, kept
   encrypted), the only tailoring is bold: between `% JOBBOT-SKILLS-BEGIN` and
   `% JOBBOT-SKILLS-END` the skills this posting mentions are bolded instead of
   your usual emphasis, and matching technologies in your bullets are bolded too.
   Nothing is added or reworded; if bolding would push it past one page the
   original is used. Without `resume_tex`, or if LaTeX fails, the HTML resume
   below is used.
4. **Tailor** – reorders your skills and picks the most relevant bullets for
   each job, and rewrites the two-line summary. It can only *select and reorder
   what is already in your profile*; a summary that mentions anything your
   profile lacks is thrown away. Works by keyword matching out of the box, and
   with an AI model if you add a free API key (below).
5. **Cover letter** – written per job under the same rule (facts from your
   profile only; anything else falls back to a plain template), as PDF and text.
6. **Apply** – opens the Greenhouse/Lever/Ashby form in headless Chromium, fills
   it from your profile and your `answers`, uploads the tailored resume and
   cover letter and submits – but only if every required question has an answer.
7. **Remember** – every handled job is recorded (encrypted) so it is not applied
   to twice within `reapply_after_days`; multiple-choice answers the AI gave are
   reused so the same question always gets the same answer; questions that stop
   forms are counted so the report can tell you which one to teach it next.
8. **Notify** – a phone alert (Telegram, ntfy or WhatsApp) the moment a form
   needs you (CAPTCHA, verification code), a daily log after every run, an encrypted zip
   (workflow artifact) and, optionally, an email with the PDFs attached.

## Setup (about 10 minutes, once)

Your profile (resume, search criteria, answers, notification tokens) can live in
either of two places. Both keep it out of public view.

**Option A – encrypted file in the repo (recommended).** The profile is committed
as `profile.enc`, which is unreadable without a key; the key is the only secret.

```bash
python -m jobbot.seal new-key
```

Store the printed key as the repository secret **`JOBBOT_KEY`**
(Settings → Secrets and variables → Actions). Then, with `profile.yml` filled in
from `profile.example.yml`:

```bash
JOBBOT_KEY=<key> python -m jobbot.seal seal
```

Commit `profile.enc`. To change the profile later, `seal open`, edit, `seal seal`,
commit. `profile.yml` is git-ignored and must never be committed.

**Option B – everything in a secret.** Paste the whole `profile.yml` into a
secret named **`PROFILE_YAML`**. Nothing personal is in the repo at all.

A secret gist is *not* an option: gists are only unlisted, anyone with the link
can read them, and they are not encrypted.

Then:

1. Run the **jobbot** workflow from the Actions tab. It starts in dry-run mode:
   forms are filled but nothing is submitted.
2. Download the `jobbot-report` artifact from the run and open it with your
   `state_key` as the zip password (use 7-Zip / Keka / `7z x`; the zip is
   AES-encrypted). Check the tailored PDFs and the "Teach the bot" list.
3. When it looks right, go live (next section). It runs every day by itself.

That is the only required manual input. Optional: phone alerts (below) and your
own company lists in `config.yml`.

### Notifications

**Works with no setup:** the bot keeps an issue called "jobbot inbox" in this
repository and comments on it – the daily log after each run, and immediately
when an application needs you. GitHub emails you each comment. Because the
repository is public, comments contain counts only ("submitted 4, need you 2
(1 captcha)") plus a link to the run's encrypted report; set
`github_inbox: {details: true}` in your profile if you would rather have job
titles and links right in the email.

For richer alerts add any of these to your profile (all free):

| Channel | Setup | Notes |
|---|---|---|
| **Telegram** (recommended) | In Telegram, message **@BotFather** → `/newbot` → copy the token. Then send your new bot any message (e.g. "hi"). Add `telegram: {token: "..."}` to the profile. | Instant, reliable, and the alert includes the tailored resume and cover letter as PDFs. |
| **ntfy** | Install the ntfy app, subscribe to a long random topic name. Add `ntfy: {topic: "that-name"}`. | No account at all. Anyone who knows the topic can read it, so make it unguessable. |
| **WhatsApp** | Send `I allow callmebot to send me messages` to the number on [CallMeBot](https://www.callmebot.com/blog/free-api-whatsapp-messages/), add `whatsapp: {phone, apikey}`. | CallMeBot is the only free WhatsApp route and is often full ("check back in a few days"). |
| **Email** | `smtp:` block with a Gmail **app password** (Google Account → Security → 2-Step Verification → App passwords). Your normal password will not work. | Alerts and the daily report arrive with the PDFs attached. |

There is no free, dependable SMS route (Indian carriers have no email-to-SMS
gateway and the free SMS APIs are US-only or one message a day).

You then get:

- **an alert as soon as a form stops at a CAPTCHA or asks for an emailed code**,
  with the job and the link to finish it;
- **a daily log** after each run: what was submitted, what needs you (with
  links), and which questions to add to `answers:`.

A CAPTCHA cannot be solved *through* a chat app: it is bound to the browser
session on GitHub's runner, which is gone by the time you read the message. The
alert is your cue to open the link and finish that one application yourself,
with the tailored PDFs already on your phone (Telegram or email).

## Going live

The bot ships in dry-run mode: it fills real forms and stops before the submit
button. To let it submit:

1. Read one dry-run report first. `dashboard.html` shows what it would have sent
   and to whom; open two or three of the tailored PDFs.
2. Set `apply.dry_run: false` in `config.yml` and commit.
3. For the first live days consider `target_per_day: 5`, then raise it. The
   default of 29 completed applications a day is about 203 a week.

Things worth knowing before you do:

- **Nothing is sent twice in a week.** A job is recorded before its form is
  submitted, and becomes eligible again only after `reapply_after_days` (7).
  Recruiters do see repeat applications; set it to 0 to apply once only.
- **The AI never answers questions with legal or personal weight** – work
  authorisation, visas, citizenship, pay, criminal record, demographics,
  agreements, attestations. Those come only from your own `answers`, and a form
  that asks one you have not answered waits for you.
- **Forms that ask whether AI was used** are left for you. If you use the AI
  option, the honest answer is yes.
- **A form that rules you out is not submitted.** If a required "are you located
  in ...?" must truthfully be answered no, the bot skips that job and says so.
- **To pause**, disable the *jobbot* workflow in the Actions tab, or set
  `dry_run: true` again. Closing the "jobbot inbox" issue stops the emails.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Run says "Neither the JOBBOT_KEY nor the PROFILE_YAML secret is set" | Add the `JOBBOT_KEY` secret (or variable) under Settings → Secrets and variables → Actions. |
| "JOBBOT_KEY does not open profile.enc" | The profile was sealed with a different key. Re-seal it with the key stored in the secret. |
| "Cannot decrypt saved state" | `state_key` in the profile changed. Restore it, or delete the `bot-state` branch to start with an empty memory. |
| No emails | Watch the repository, or make sure GitHub emails you for @mentions; the comments are on the "jobbot inbox" issue either way. |
| "LLM disabled for this run" in the log | The AI key is wrong or the free quota is used up. The run continues with keyword tailoring; essay questions wait for you. |
| "source skipped - .../name: HTTPError 404" | That company no longer has a board under that name. Remove it from `config.yml` (harmless if left). |
| Few or no matches | Loosen `search.titles` / `exclude_titles`, raise `max_required_years` or `match.max_age_days`, add companies to `config.yml`. |
| A scheduled run did not happen | GitHub delays or drops scheduled runs; the next of the day's four slots picks up the same quota, and "Run workflow" in the Actions tab starts one immediately. |

## What is in the report

Each run uploads `jobbot-report` (an AES-encrypted zip; the password is your
`state_key`):

- `dashboard.html` – totals, applications per day, outcome of every job in the
  run with how many of the posting's keywords your resume covers, a **skills
  gap** panel (what matching jobs ask for most, and what they ask for that your
  profile never mentions), the questions that stop forms most often, and the
  full history.
- `report.md` – the same run as text, with a "Teach the bot" list.
- one folder per job with the tailored resume and cover letter (PDF and text),
  and for any form that stopped or was not accepted, `form.png` – a screenshot
  of the form exactly as the bot left it.

## When an application needs you

The bot never waits. A form that stops (unanswered question, CAPTCHA,
verification code) is recorded with everything needed to finish it, and the bot
moves straight on to the next job. Stopped forms do not count towards the daily
quota: `target_per_day` is a number of **completed** applications, and the bot
keeps going down the list until it reaches it, runs out of matching jobs, or has
made `attempt_factor` times as many attempts. The workflow is scheduled four
times a day because GitHub sometimes delays or drops a scheduled run; the runs
share the one daily quota, so a later run only does what is still missing and
exits at once when the day is already done.

To see and finish the stopped ones, open the run's report (`report.md` or
`dashboard.html` inside the `jobbot-report` artifact; the zip password is the
`state_key` in your profile). Each job under "Needs you" lists the direct link
to its application form, the reason it stopped, the exact questions left open,
a screenshot of the form as the bot left it, and a folder with the tailored
resume and cover letter. Then either:

1. **Let the bot finish it** – add the missing answer to `answers:` in your
   profile and re-seal it. The form is tried again on the next run, not a week
   later.
2. **Finish it yourself** – open the link, upload the two PDFs, answer the
   questions, submit.

### Picking up where the bot stopped

A link cannot carry a half-filled form: uploads and answers exist only in the
browser that typed them. To continue without retyping anything, run this on
your own computer (once: `pip install -r requirements.txt && playwright install chromium`):

```bash
JOBBOT_KEY=<your key> python -m jobbot.finish
```

It fetches the bot's memory and, for each waiting application, opens a real
browser window, fills the whole form again in a few seconds with a freshly
tailored resume and cover letter, and hands you the window at the exact point
the bot could not pass - the emailed security code, the CAPTCHA, or a question
only you can answer. You do that part and press Submit; the bot records it so
it is not attempted again. `--only verification,captcha` narrows it to those
reasons and `--limit 10` to a batch. Do not run it while a scheduled run is in
progress.

**If the AI stops working** (provider busy, free quota used up, key revoked) the
bot does not guess and does not stop. Resumes fall back to keyword tailoring,
cover letters to the template, and every open-ended question is handed to you
like any other stopped form; the report and the daily email say so. Those forms
are tried again automatically on the first run where the AI answers again. To
make a question independent of the AI altogether, put your own answer in
`answers:` – your answers always take priority over the model.

The email from GitHub carries counts only, because this repository is public.
For job titles and links in the email itself, set `github_inbox: {details: true}`
(public), or add an `smtp:` block (private email with the PDFs attached).

## What will still need you

No bot can honestly promise 100% unattended applications:

| Situation | What the bot does |
|---|---|
| Form shows a CAPTCHA, or emails a code "to confirm you're a human" (Greenhouse does this on every application) | Stops, puts the job in "Needs you". These checks exist to make a person confirm, so the bot does not answer them itself; `python -m jobbot.finish` refills the form and leaves just that step to you. |
| Required question it cannot answer from your profile | Stops and lists the question under "Teach the bot". Add one regex to `answers:` and that question is automated from then on. |
| The form itself rules you out ("are you located in the US?") | Skips the job without submitting and lists it as skipped. |
| Aggregator job that links to some other website | Tailors the resume and gives you the link. |
| LinkedIn, Naukri, Glassdoor, Indeed and other login-walled sites | Not automated, on purpose – see below. |

### Big-company career sites (run on your computer)

Microsoft, Google, Apple, Amazon, the Workday companies (Nvidia, Salesforce, Adobe,
Intel, PayPal, Walmart, Mastercard) and the SmartRecruiters companies (Swiggy,
Freshworks, ServiceNow, Bosch, ...) need an account on each site, so on GitHub
the bot only prepares packets for them. To have the bot apply there for you:

1. Once, sign in to every site in the bot's own browser:

   ```bash
   JOBBOT_KEY=<key> python -m jobbot.careers login
   ```

   It opens one tab per site. Sign in, or press *Create Account* (on Workday every
   company is a separate account; use a password manager). The browser keeps the
   sign-ins in `~/.jobbot/browser`.

2. Whenever you like (once a day is plenty):

   ```bash
   JOBBOT_KEY=<key> python -m jobbot.careers apply --limit 20
   ```

   It finds the matching postings itself, opens each one, presses Apply, and goes
   through the application page by page: tailored resume upload, answers from your
   profile, Next, Submit. It stops only for a sign-in, a CAPTCHA, an emailed code
   or a question it has never seen. Type the answer to such a question once in the
   terminal. From then on it is answered automatically, both here and by the
   scheduled bot on GitHub. `--only workday,amazon` limits the sites; `--confirm`
   asks before each final Submit.

Expect the first run to ask the most questions (each site has its own forms) and
later runs to need little more than an occasional sign-in.

### Naukri.com and Internshala (run on your computer)

These two need your account, so they cannot run on GitHub. Run them yourself:

```bash
pip install -r requirements.txt && python -m playwright install chromium
JOBBOT_KEY=<key> python -m jobbot.portals naukri --limit 30 --location Mumbai
JOBBOT_KEY=<key> python -m jobbot.portals internshala --limit 20            # --kind internships for internships
```

A browser window opens with its own saved profile (`~/.jobbot/browser`). Log in
once yourself (password / OTP); later runs reuse the session. The bot then
searches your `search.titles`, keeps postings your profile matches, presses
Apply and answers Naukri's recruiter questionnaire or Internshala's form
(cover letter, availability, assessment questions) from your `answers:`, the
salary estimate and its memory. A question it cannot answer is asked once in
the terminal and remembered for every later run, on every site. A CAPTCHA or a
login prompt hands the window back to you. "Apply on company site" postings
are skipped. It waits 25 seconds between applications and writes everything to
the same encrypted memory, so the scheduled bot never applies to the same role twice.

Both sites' terms restrict automated use and Naukri caps daily applies, so keep
the limits modest: the account, and the risk of it being restricted, are yours.

### Why the bot does not log in to LinkedIn or Glassdoor

These sites forbid automated accounts and applications in their terms, verify
sign-ups by phone OTP, and actively detect bots. Getting past that means
disguising the bot, and the usual result is a restricted or banned account –
on LinkedIn that would cost you far more than the applications gain. The bot
therefore applies only where a company publishes its own open application form,
and for everything else prepares the tailored resume and cover letter so the
manual step is a one-minute upload.

Expect the manual share to shrink over the first week as your `answers:` grow.

### Private dashboard (GitHub Pages)

Each run publishes its postings to a password-protected page: posting and apply links,
the tailored resume and cover letter (view, download or copy), the questions that stopped
a form, a screenshot of where it stopped, and everything still waiting on you from the
last 14 days. Each run replaces it, so nothing piles up and you never need to clone the
repository or download artifacts.

GitHub Pages has no server and cannot keep accounts, so everything is **encrypted** and
decrypted only in your browser. Your account is a key pair created in the browser the first
time you open the site; its private half is locked with your username and password
(PBKDF2-SHA256, 600,000 iterations). Each run encrypts its data (AES-256-GCM) for that key.
Visitors without the password see a sign-in box and unreadable files.

One-time setup:

1. Settings → Pages → Build and deployment → Source: **GitHub Actions**.
2. Open the site after the next run. The first visit asks you to **create your account**
   (username + password), then opens GitHub with a pre-filled file
   `dashboard/registration.json` - press **Commit changes**. The file holds nothing readable.
   Only someone who can write to the repository can register, and once the file exists the
   site offers sign-in only; to start over, delete that file.
3. For the address `https://<owner>.github.io/jobbot`, rename the repository to `jobbot`
   (Settings → General). Under its current name it is `https://<owner>.github.io/job_crawler`.

The daily-log issue and the encrypted report artifact work as before; the dashboard is an
extra, so nothing needs downloading.

**Answer questions on the dashboard.** Every question that stopped a form - in this run or
in the "still waiting" list - has an answer box. Choose *This job only* (e.g. "Why Acme?")
or *Every job asking this*. Drafts are kept in the browser; **Send to the bot** encrypts
them to a key only the bot has and opens GitHub with a pre-filled file under
`dashboard/answers/` - press **Commit changes**. The next run uses them and retries the
forms that stopped on those questions. "Your answers" lists what the bot already knows;
answering a question again replaces the old answer.

Extras: "remember this device" (30 days, the key is stored so it can't be read back),
auto-lock after 30 idle minutes, search, status filters, sort, "mark done", CSV export,
light/dark theme, works on phones and can be added to the home screen, and keyboard
shortcuts (press `?`).

### Free AI, never billed

Every free AI tier has a small daily limit (OpenRouter's free models: about 50 requests a
day). The bot combines several free providers and moves to the next one when a provider's
daily limit is used up:

- **GitHub Models** - built in. Each run uses the token GitHub gives it (`models: read`),
  so there is nothing to set up. It has its own daily limit and is never billed unless
  the organization explicitly turns on paid usage.
- **Gemini** (Google AI Studio) and **Groq** - optional, both free without a card. Create a
  key and add it as a repository secret named `GEMINI_API_KEY` or `GROQ_API_KEY`; each
  one adds its own daily allowance.

The AI is used only where it decides whether an application can be sent: answering a
form's open questions from your profile. With the LaTeX resume, cover letters use the
template (set `apply.ai_cover_letters: true` to change that). Pull-request previews never
use the AI.

### Emailed security codes (optional)

Some forms (Greenhouse especially) email you a code after you press Submit and wait
until it is typed in. The bot can read that code from your mailbox and finish the
application itself:

1. Gmail: turn on 2-Step Verification, then create an **app password**
   (Google Account → Security → App passwords). It is a 16-letter password for this
   one use, separate from your real password, and you can revoke it any time.
2. In the repository: Settings → Secrets and variables → Actions → New secret:
   `JOBBOT_IMAP_USER` = your Gmail address, `JOBBOT_IMAP_PASSWORD` = the app password.

The mailbox is opened read-only; only recent messages from the form's sender are read;
nothing is deleted or marked as read; the code and the messages are never logged.
Pull-request previews never get these secrets. Without them, such applications wait for
you as before (`python -m jobbot.finish`). This only confirms that you own the email
address you applied with - a CAPTCHA still stops for you.

## Privacy in a public repo

- Your resume, search criteria and answers exist only encrypted (`profile.enc`) or in the `PROFILE_YAML` secret.
- The bot's memory (`bot-state` branch) and the report artifact are encrypted
  with your `state_key`.
- Workflow logs contain counts only – no names, companies or questions.
- Pull requests from forks never receive the secrets. Pull requests from
  branches of this repository run a preview that is forced into dry-run mode.
- If you add an AI key, your resume text is sent to that provider.

## Cost

$0. Actions minutes are free for public repositories and all job sources are
free public APIs. The AI is optional and uses a free-tier key you supply; if its
quota runs out mid-run the bot carries on with keyword tailoring. Use is still
subject to GitHub's Actions terms and each site's terms; the pace is deliberate
(`target_per_day`, `max_per_company`, `delay_seconds`).

### Optional: AI tailoring (one free API key)

GitHub Models, which the bot first used, was retired in July 2026. Any
OpenAI-compatible API with a free tier works instead – Google Gemini, Groq or
OpenRouter. Create a key (links in `profile.example.yml`), add

```yaml
llm:
  provider: gemini
  api_key: "your-key"
```

to your profile and re-seal it. The bot asks the provider which models exist and
picks one, so there is no model name to keep up to date.

Free tiers are small, so the bot is frugal: one model call covers a job's resume
and cover letter, "apply yourself" packets use keyword tailoring
(`ai_for_manual: false`), and a busy or rate-limited provider is paused for a few
minutes and tried again later in the run. To add headroom, list more than one
provider; the next is used whenever the first cannot answer:

```yaml
llm:
  - {provider: gemini, api_key: "..."}
  - {provider: groq, api_key: "..."}
  - {provider: openrouter, api_key: "..."}
```

OpenRouter's free models allow only a few dozen requests a day, which a full
run exhausts quickly; it works better as a backup than as the only provider. With a model, resumes
and cover letters read better and the bot can answer open-ended questions
("Why do you want to work here?") from your real experience – the main reason
forms otherwise stop for manual input. Your resume text is sent to that provider.

## Roadmap

- More sources with public APIs: SmartRecruiters, Workable, Recruitee, Teamtailor.
- Job-alert emails (LinkedIn, Naukri, Glassdoor alerts sent to your inbox) read
  over IMAP and queued with tailored documents – coverage of those sites
  without automating them.
- Automatic discovery of which applicant-tracking system a company uses.
- Outcome tracking: reply and rejection detection from the inbox.

## Running locally

```bash
pip install -r requirements.txt pytest && playwright install chromium
python -m pytest -q                 # unit tests + form-filling tests on local fixtures
python -m jobbot --demo --limit 3   # fake profile against live boards, never submits
python -m jobbot --dry-run          # your profile.yml (git-ignored), never submits
```

## Layout

| Path | Purpose |
|---|---|
| `config.yml` | sources, thresholds, caps, dry-run switch |
| `profile.example.yml` | template for your profile |
| `profile.enc` | your profile, encrypted |
| `jobbot/sources.py` | job board API clients |
| `jobbot/match.py` | filtering and scoring |
| `jobbot/tailor.py` | truthful resume tailoring |
| `jobbot/apply.py` | label-driven form filler and submitter |
| `jobbot/cover.py` | cover letters |
| `jobbot/notify.py` | phone alerts and daily log (Telegram, ntfy, WhatsApp) |
| `jobbot/finish.py` | reopen stopped applications in your own browser, refilled |
| `jobbot/seal.py` | encrypt / decrypt the in-repo profile |
| `jobbot/state.py`, `jobbot/report.py` | encrypted memory, report, email |
| `.github/workflows/jobbot.yml` | the scheduled run |
| `.github/workflows/ci.yml` | tests plus a dry-run canary against live boards |
