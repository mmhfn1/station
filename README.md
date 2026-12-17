# Station

[![Tests](https://github.com/mmhfn1/station/actions/workflows/tests.yml/badge.svg)](https://github.com/mmhfn1/station/actions/workflows/tests.yml)

A self-hosted job-search assistant and server monitor that runs on a spare Android phone. It finds new roles as
they're posted, judges each one against your profile, suggests a salary to ask for, tracks your applications
through your inbox, and shows how the phone itself is holding up. A small language model runs on the phone for
the always-on work. A Windows PC handles the heavy work: scoring jobs and writing a tailored CV and cover letter
with [career-ops](https://github.com/career-ops-hq/career-ops) and Claude Code.

Nothing is hosted in the cloud. The phone keeps everything in one SQLite file, and the machines talk over a
private [Tailscale](https://tailscale.com) network.

---

## Contents

1. [What it does](#what-it-does)
2. [How it fits together](#how-it-fits-together)
3. [What you need](#what-you-need)
4. [Setup, step by step](#setup-step-by-step)
   - [Part A: the private network](#part-a-the-private-network)
   - [Part B: the phone (server)](#part-b-the-phone-server)
   - [Part C: the PC (worker)](#part-c-the-pc-worker)
   - [Part D: optional extras](#part-d-optional-extras)
   - [Part E: check that it all works](#part-e-check-that-it-all-works)
5. [Making it yours](#making-it-yours)
   - [Adding your own page](#adding-your-own-page)
6. [Security and privacy](#security-and-privacy)
7. [Troubleshooting](#troubleshooting)
8. [Reference](#reference)
9. [Credits and sources](#credits-and-sources)
10. [Licence](#licence)

---

## What it does

The dashboard has three pages. Leave an optional part unconfigured and its card simply stays empty.

| Page | What you see | Where the data comes from |
|---|---|---|
| **Home** | A morning brief written by the local model, the strongest new jobs, where your applications stand, anything that needs attention, GitHub repos picked for you, recent Spotify listening | Everything below, plus the GitHub and Spotify APIs |
| **Jobs** | New postings sorted into buckets (strong, borderline, weak, applied, rejected, CV ready, closed) with a two-stage score, a salary expectation, a search bar, and buttons to create a tailored CV and cover letter | LinkedIn alert emails, LinkedIn's public job pages, company job boards (Greenhouse, Lever, Ashby, SmartRecruiters, Workday, Google Careers), Adzuna salary data |
| **Server** | CPU per core, temperatures, memory, battery, storage, model speed and failures, what the model is doing right now, scoring calibration | The phone itself (`/proc`, `/sys`, Termux:API) and llama-server's metrics |

### How a job moves through Station

1. **Found.** Station reads LinkedIn job-alert emails from Gmail and checks the company boards and LinkedIn
   searches you list under *Job sources*. A fresh find from a company board that passes pre-evaluation sends a push with the link, so you can apply early.
2. **Read.** The phone fetches each posting and checks whether it still accepts applications.
3. **Pre-evaluated.** The local model pulls out the facts: role type, years asked for, visa sponsorship, location,
   pay and skills. Code then turns those facts into a 1–5 score, following career-ops' triage rules. The model
   never sets the score itself.
4. **Scored.** Jobs that pass go to career-ops on the PC for a second, stronger opinion.
5. **Priced.** Plain code reads any pay the ad states. The salary expectation then combines that with the
   employer's other ads, Adzuna market data for the same level and place, and the pay trend. The model only
   chooses where in that range you sit. Every figure the model writes is checked against the evidence it was
   given.
6. **Applied.** Click *Create CV + cover letter*. The PC runs career-ops' full pipeline and uploads the PDFs. Flip
   *Applied* once you've sent them. Station then reads your inbox for replies from that company and tracks the
   outcome: waiting, interviewing (with a count of rounds), rejected, offer, or no response after 30 days.

Every night Station also compares its own early scores with career-ops' verdicts and fits small corrections for
place, role and source. A correction goes live only if it agrees with career-ops more often than no correction
does.

---

## How it fits together

```
                ┌──────────────────────── phone (Termux) ─────────────────────────┐
 Gmail ───────▶ │ station.py serve                                                 │
 Job boards ──▶ │  ├─ net loop: mail, job sources, page reads, closed checks, alerts│ ──▶ dashboard :8085
 Adzuna ──────▶ │  ├─ model loop: calibrate → pre-eval → salary → answers → brief   │ ──▶ ntfy pushes :8086
 Notifications ▶│  └─ monitor.py: device stats                                      │
 (POST /notify) │ llama-server (Gemma) :8087      SQLite: station.db                │
                └──────────────────────────────▲──────────────────────────────────┘
                                               │ /api/work, /api/score, /api/go, /api/file
                ┌──────────────────────────────┴──────── Windows PC ───────────────┐
                │ worker.py (Task Scheduler): career-ops via Claude Code           │
                └──────────────────────────────────────────────────────────────────┘
```

| File | Runs on | Job |
|---|---|---|
| `station.py` | phone | The whole server: collectors, scoring, salary engine, web pages and API. Standard library only. |
| `monitor.py` | phone | Samples CPU, temperatures, memory, battery and the model for the Server page. |
| `worker.py` | PC | Asks the server for work, runs career-ops through Claude Code, uploads scores and PDFs. Also relays LinkedIn and Adzuna requests if the phone gets blocked. |
| `spotify_login.py` | PC | One-time helper that gets a Spotify refresh token. |
| `test_station.py` | either | The test suite. |

A single process, `station.py serve`, does everything on the phone. Nothing runs on a schedule except the 08:00
digest and a watchdog. A network loop and a model loop work through their queues continuously, so the model is
never idle while there is work. The model loop also pauses when the phone is hot or the battery is low.

---

## What you need

**Hardware**

- **An Android phone** that can stay plugged in. Station was built on a mid-range phone with 12 GB of RAM. The
  local model needs about 3 GB free, and more RAM is better.
- **A Windows PC** for career-ops. Without it you still get pre-evaluation scores, salaries and the rest; you
  lose career-ops scoring and CV writing.

**Accounts**

| Service | Needed for | Cost |
|---|---|---|
| [Tailscale](https://tailscale.com) | Connecting the phone and PC privately | Free personal plan |
| Gmail with an [app password](https://myaccount.google.com/apppasswords) | Job alerts and application replies | Free (needs 2-Step Verification) |
| [Claude Code](https://docs.anthropic.com/en/docs/claude-code) | career-ops on the PC | A Claude subscription or API key |
| [Adzuna API](https://developer.adzuna.com) | Salary market data (optional) | Free developer keys |
| [GitHub token](https://github.com/settings/tokens) | Higher rate limit for repo picks (optional) | Free |
| [Spotify app](https://developer.spotify.com/dashboard) | Listening history on Home (optional) | Free |

**Software**

On the phone: Termux, Python 3.12 or newer and llama.cpp. On the PC: Python 3.12 or newer, Node.js (for
career-ops) and Claude Code. All of it is free, and Station itself needs no Python packages.

---

## Setup, step by step

Plan on an hour or two. Each part ends with a check, so you know it worked before moving on.

### Part A: the private network

1. Install Tailscale on the phone ([Play Store](https://play.google.com/store/apps/details?id=com.tailscale.ipn))
   and on the PC ([download](https://tailscale.com/download)). Sign in to the same account on both.
2. In the Tailscale admin console, note the phone's address. It starts with `100.`. The rest of this guide calls
   it `PHONE_IP`.
3. In the console, turn off **key expiry** for the phone so it doesn't drop off the network after 180 days.

✅ **Check:** from the PC, `ping PHONE_IP` gets replies.

### Part B: the phone (server)

#### B1. Install Termux

Install **Termux**, **Termux:Boot** and **Termux:API** from [F-Droid](https://f-droid.org/packages/com.termux/).
The Play Store builds are outdated, and the three apps must come from the same source. Open Termux:Boot once so
Android lets it run at startup.

In Android settings, turn off battery optimisation for Termux (*Apps → Termux → Battery → Unrestricted*).
Otherwise Android will kill the server.

#### B2. Install packages

```sh
pkg update && pkg upgrade
pkg install python git llama-cpp cronie openssh termux-api
```

#### B3. Get the code

```sh
git clone https://github.com/mmhfn1/station.git ~/station
cd ~/station
cp .env.example .env
```

#### B4. Fill in `.env`

Open it with `nano .env`. At minimum, set these:

| Key | Set it to |
|---|---|
| `STATION_HOST` | `PHONE_IP`, so only your tailnet can reach the dashboard |
| `WORKER_TOKEN` | A long random string: `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `GMAIL_ACCOUNTS` | `you@gmail.com:your app password` (several accounts: comma-separated) |
| `CANDIDATE` | One line about you: level, degree, main skills, whether you need visa sponsorship |
| `HOME_CITIES` | Cities you could commute to |

Every other key is explained in the file itself.

#### B5. Download the local model

Station works with any small instruction model served by llama.cpp's OpenAI-compatible server. It was tuned on
**Gemma 4 E2B** at Q4_0, which reads prompts about 9× faster than a 4B model on a phone CPU.

```sh
mkdir -p ~/models
curl -L -o ~/models/gemma-4-E2B-it-Q4_0.gguf \
  https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF/resolve/main/gemma-4-E2B-it-Q4_0.gguf
```

Create `~/models/run.sh`. It keeps the model running and restarts it if it crashes:

```sh
#!/data/data/com.termux/files/usr/bin/sh
while :; do
  llama-server -m $HOME/models/gemma-4-E2B-it-Q4_0.gguf --host 127.0.0.1 --port 8087 \
    -t 2 -c 4096 -np 1 --metrics --cache-ram 0 --reasoning off --reasoning-budget 0
  sleep 15
done
```

```sh
chmod +x ~/models/run.sh
```

Why these flags:

- `--cache-ram 0` matters on a phone. The default prompt cache pushes everything into swap.
- `-t 2` leaves the other cores free for the dashboard.
- `--reasoning off` stops thinking models from spending minutes on hidden reasoning.

✅ **Check:** run `~/models/run.sh &`, wait a minute, then
`curl -s 127.0.0.1:8087/health` prints `{"status":"ok"}`.

#### B6. Run the tests, then start Station

```sh
cd ~/station
python test_station.py     # ends with "all checks passed"
python station.py serve    # Ctrl+C to stop
```

✅ **Check:** `http://PHONE_IP:8085` opens on the PC's browser. The Server page shows live numbers. Within a few
minutes the Jobs page starts filling from your alert emails.

#### B7. Start everything at boot

Create `~/.termux/boot/start.sh`:

```sh
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
sshd
crond
cd ~/station && nohup python -W ignore station.py serve >> log.txt 2>&1 &
nohup ~/models/run.sh >> ~/models/log.txt 2>&1 &
```

```sh
chmod +x ~/.termux/boot/start.sh
```

Then add the two scheduled jobs with `crontab -e`:

```
0 8 * * *   cd $HOME/station && python station.py digest   >> log.txt 2>&1
*/5 * * * * cd $HOME/station && python station.py watchdog >> log.txt 2>&1
```

The digest sends the morning brief to your phone at 08:00. The watchdog restarts the server within five minutes
if it ever dies.

✅ **Check:** reboot the phone, unlock it once, and the dashboard comes back by itself.

> **Tip:** `sshd` lets you manage the phone from the PC: `ssh -p 8022 <termux-user>@PHONE_IP`. Run `whoami` in
> Termux to get the user name, and set a password first with `passwd`.

### Part C: the PC (worker)

#### C1. Install the tools

- **Python 3.12+** from [python.org](https://www.python.org/downloads/). Tick *Add to PATH* during setup.
- **Node.js LTS** from [nodejs.org](https://nodejs.org), for career-ops.
- **Claude Code**: `npm install -g @anthropic-ai/claude-code`, then run `claude` once and sign in.

#### C2. Set up career-ops next to Station

Both folders must sit side by side, or set `CAREEROPS` in `.env` to point at career-ops.

```
git clone https://github.com/mmhfn1/station.git
git clone https://github.com/career-ops-hq/career-ops.git
cd career-ops
npm install
```

Then follow career-ops' own README to set up your profile: your CV, your target roles and
`modes/_profile.md`. Two files matter to Station:

- `modes/_brief.md` (from `_brief.template.md`): the screening rules. Station's pre-evaluation on the phone
  follows the same rules.
- `modes/_custom.md` (from `_custom.template.md`): standing answers. Station's CV runs are unattended, so career-ops
  reads this instead of asking you questions.

✅ **Check:** in the career-ops folder, `claude -p "reply with ok"` prints `ok` without asking you to sign in.

#### C3. Configure the PC side

```
cd ..\station
copy .env.example .env
notepad .env
```

On the PC only the bottom section matters:

| Key | Set it to |
|---|---|
| `STATION_URL` | `http://PHONE_IP:8085` |
| `WORKER_TOKEN` | Exactly the same value as on the phone |

If you use Adzuna and the phone's address gets refused, also put the Adzuna keys here and set `ADZUNA_VIA=pc` on
the phone.

✅ **Check:** `python worker.py` finishes without errors. If jobs are waiting, it scores them.

#### C4. Run it automatically

The worker runs every 15 minutes, and each run keeps checking for work every minute for 14 minutes, with CV
requests first. In **cmd** (use your real paths):

```
schtasks /create /tn "Station worker" /sc minute /mo 15 /tr "\"C:\Path\To\pythonw.exe\" \"C:\Path\To\station\worker.py\" --log"
```

`where pythonw` prints the path to use. The log goes to `worker.log` in the station folder.

✅ **Check:** in Task Scheduler the task shows *Ready* or *Running*, and `worker.log` gains a line every few
minutes.

### Part D: optional extras

<details>
<summary><b>Push notifications (ntfy)</b></summary>

[ntfy](https://ntfy.sh) sends the morning brief and fresh job finds to your phone.

1. Download the `linux_arm64` build from [ntfy's releases](https://github.com/binwiederhier/ntfy/releases) into
   `~/ntfy/` on the phone, then `pkg install proot`. Android's seccomp filter kills the plain binary, and running
   it under `proot` avoids that.
2. Create `~/ntfy/server.yml`:
   ```yaml
   base-url: "http://PHONE_IP:8086"
   listen-http: "PHONE_IP:8086"
   cache-file: "/data/data/com.termux/files/home/ntfy/cache.db"
   cache-duration: "72h"
   ```
3. Create `~/ntfy/run.sh` with `while :; do proot $HOME/ntfy/ntfy serve -c $HOME/ntfy/server.yml; sleep 15; done`,
   make it executable, and add `nohup ~/ntfy/run.sh >> ~/ntfy/log.txt 2>&1 &` to the boot script.
4. Set `NTFY_URL=http://PHONE_IP:8086/station` in `.env`. In the ntfy app, add the server `http://PHONE_IP:8086`
   and subscribe to `station`.

</details>

<details>
<summary><b>Application updates from phone notifications</b></summary>

Some employers reply through apps (LinkedIn messages, recruiter apps) rather than email. To have those count
towards your application tracking, install a notification forwarder such as
[SmsForwarder](https://github.com/pppscn/SmsForwarder) on your everyday phone. Point it at
`http://PHONE_IP:8085/notify` as a webhook (POST). Station accepts JSON or form fields named `app`, `title` and
`text`.

Login codes and anything that looks like a one-time password are dropped before they're stored.

</details>

<details>
<summary><b>Salary data (Adzuna)</b></summary>

Register at [developer.adzuna.com](https://developer.adzuna.com) and put the keys in `ADZUNA_APP_ID` and
`ADZUNA_APP_KEY`. Station stays under 150 calls a day and 2,000 a month, and caches results. Without Adzuna,
salaries use the pay stated in ads and the employer's other ads.

</details>

<details>
<summary><b>Repos of the day and Spotify</b></summary>

- **GitHub:** set `INTERESTS` (topics) and `PROFILE` (one sentence about you). A `GITHUB_TOKEN` with no scopes
  raises the rate limit. Rate the picks on Home, and later picks lean towards what you liked.
- **Spotify:** create an app at the [developer dashboard](https://developer.spotify.com/dashboard) with redirect
  URI `http://127.0.0.1:8888/callback`. Put the ID and secret in the PC's `.env` and run
  `python spotify_login.py`. Copy the three `SPOTIFY_*` lines to the phone's `.env`.

</details>

### Part E: check that it all works

- [ ] `http://PHONE_IP:8085` loads from the PC and from your phone's browser
- [ ] The Server page shows the model as running, and its status strip says what it's working on
- [ ] Jobs appear and get a *Pre* score within a few minutes
- [ ] Jobs that pass get a *career-ops* score within about 15 minutes, while the PC is on and you're logged in
- [ ] *Create CV + cover letter* on a strong job produces two PDFs and a zip
- [ ] (optional) A test push arrives: on Home, *Send to phone*

---

## Making it yours

| To change | Edit |
|---|---|
| Who jobs are judged for | `CANDIDATE`, `CANDIDATE_LEVEL`, `HOME_CITIES` in `.env`, and career-ops' `modes/_brief.md` |
| Which companies and searches are watched | The *Job sources* card on the Jobs page. Paste a careers link from Greenhouse, Lever, Ashby, SmartRecruiters or Workday. The built-in examples (a few companies and LinkedIn searches for data roles) are only a starting point. |
| Countries and currencies | `COUNTRIES`, `CITY_COUNTRY` and the Adzuna country map in `station.py` |
| Repo picks | `INTERESTS`, `PROFILE` |

### Adding your own page

Station can load extra pages without changes to `station.py`. Put a module next to it, say `notes.py`, and list it
in `.env` as `EXTRAS=notes` (several: comma-separated). Every attribute is optional:

| Attribute | Purpose |
|---|---|
| `TAB = (position, "/notes", "Notes")` | Adds a tab to the navigation at that position |
| `render(c, q)` | Returns `(title, chips_html, body_html)` for the page; `c` is the SQLite connection, `q` the query string |
| `SCHEMA` | SQL run at start-up, for the module's own tables |
| `start()` | Starts background threads when the server starts |
| `get(handler, u)` / `post(handler, u, size)` | Extra HTTP routes; return `True` when handled |
| `on_notification(c, app, title, text, at)` | Sees each forwarded phone notification |
| `problems(c, since)`, `owns(problem)`, `quiet(problems)` | Lines for the morning brief and Home's *Needs attention* card |
| `status(health)` | Returns `(href, text, css_class)` for an item in the bottom status bar |
| `digest(c, since)` | Extra lines for the plain-text digest |
| `cli(cmd, c)` | Handles `python station.py <cmd>`; return `True` when handled |

Modules can `import station` to reuse its helpers, such as `station.chip`, `station.bars` and `station.env`. The
test suite has a minimal example.

---

## Security and privacy

- **There is no login.** Anyone who can reach port 8085 can see everything, so bind it to your Tailscale address
  (`STATION_HOST`) and never forward the port on your router.
- **The PC-only endpoints** (`/api/work`, `/api/score`, `/api/go`, `/api/file`, ...) require
  `WORKER_TOKEN`. `/notify` doesn't, so it relies on the tailnet too.
- **Your data stays on your devices.** The database, logs, CVs and `.env` are all gitignored.
  Never commit `.env`.
- **The worker gives Claude Code full permissions inside the career-ops folder**, as career-ops' own batch
  runner does, because nobody is there to approve prompts. Keep that folder free of anything you wouldn't want
  edited.
- **Application tracking reads your mail.** It only looks at messages that mention a company you've marked as
  applied, and it skips job alerts and "jobs you might like" mail. It does read the bodies, though.
- **LinkedIn.** Station reads LinkedIn's public job pages one request every 20 s and backs off for up to an hour
  after a refusal. Automated access may still be against LinkedIn's terms, so use it at your own discretion.

---

## Troubleshooting

| Symptom | Try |
|---|---|
| Dashboard unreachable | Is Tailscale connected on both devices? Is `STATION_HOST` the phone's current Tailscale IP? Check `tail ~/station/log.txt`. |
| Model stuck at 0% CPU | The model loop pauses below 20% battery when unplugged, or above 42 °C. The Server page says which. Check `curl 127.0.0.1:8087/health`. |
| Phone gets very slow | Lower `-c` or `-t` in `run.sh`, and keep `--cache-ram 0`. |
| Jobs never get a career-ops score | The PC must be on and logged in. Check `worker.log`, and run `python worker.py` by hand to see the error. |
| "LinkedIn paused" on the Server page | LinkedIn refused a request (429). Station waits, and the PC worker relays requests in the meantime. Nothing to do. |
| Server dies after a while | Battery optimisation is still on for Termux, or the wake lock is missing. The cron watchdog restarts it within 5 minutes. |

---

## Reference

**Commands** (on the phone, in `~/station`)

| Command | What it does |
|---|---|
| `python station.py serve` | Runs the dashboard and every background loop |
| `python station.py watchdog` | Starts `serve` if it isn't running (for cron) |
| `python station.py digest` | Writes today's brief if needed and pushes it (for cron) |
| `python station.py collect` | One manual pass of the collectors |
| `python station.py daily` | Rebuilds the repo picks and music summary now |

**Ports**: 8085 dashboard, 8086 ntfy, 8087 llama-server (localhost only).

**Files created at runtime** (all gitignored): `station.db` (everything), `log.txt`, `logos/`, `files/` (CVs and
cover letters), `li_gate.json` (LinkedIn pacing), `serve.pid`.

**Tests**

```sh
python test_station.py
```

The tests use temporary databases and fake model and web servers. They never touch real data, need no network
and need no running model. GitHub Actions runs them on every push.

---

## Credits and sources

Station builds on these projects and services:

- [career-ops](https://github.com/career-ops-hq/career-ops) (MIT): job evaluation, CV and cover letter pipeline,
  and the triage rules the phone mirrors
- [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT): `llama-server`, which runs the local model
- [Gemma 4 E2B](https://huggingface.co/google/gemma-4-E2B-it) by Google, GGUF build from
  [ggml-org](https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF), under the
  [Gemma terms of use](https://ai.google.dev/gemma/terms)
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code) by Anthropic, which drives career-ops
- [Termux](https://termux.dev), [Tailscale](https://tailscale.com), [ntfy](https://ntfy.sh)
- Data: [Adzuna API](https://developer.adzuna.com), public job board APIs from
  [Greenhouse](https://developers.greenhouse.io/job-board.html), [Lever](https://github.com/lever/postings-api),
  [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api), [SmartRecruiters](https://developers.smartrecruiters.com/docs/posting-api)
  and Workday, Google Careers, LinkedIn's public job pages, the
  [GitHub REST API](https://docs.github.com/rest) and the [Spotify Web API](https://developer.spotify.com/documentation/web-api)

Station itself uses only Python's standard library.

## Licence

[MIT](LICENSE). The models, data sources and services listed above keep their own licences and terms.
