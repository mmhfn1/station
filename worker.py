"""PC side of Station: run career-ops (Claude Code, Sonnet 5.5) for jobs the server queued.

- Jobs that passed the phone's pre-evaluation get career-ops triage: a score only, no files.
- Jobs where you pressed "Create CV + cover letter" get the full auto-pipeline, then the cover letter;
  the PDFs are uploaded back to the server so the dashboard links them.
Task Scheduler starts this every 15 minutes (one instance at a time); each run keeps checking every minute,
and CV requests always go first. Settings come from .env next to it:
STATION_URL, WORKER_TOKEN, CAREEROPS (career-ops folder), CLAUDE_MODEL.
"""
import glob, json, os, re, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
for line in open(os.path.join(HERE, ".env"), encoding="utf-8"):
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
STATION = os.environ["STATION_URL"].rstrip("/")
TOKEN = os.environ["WORKER_TOKEN"]
CO = os.environ.get("CAREEROPS", os.path.join(HERE, "..", "career-ops"))
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
CLAUDE = os.environ.get("CLAUDE_CMD", "claude")


def api(path, data=None, raw=None):
    body = raw if raw is not None else json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(STATION + path, data=body, headers={
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/octet-stream" if raw is not None else "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def claude(prompt, extra, timeout, watch=None):
    """Run one headless Claude Code call in the career-ops folder; returns (ok, output).
    watch(), if given, is called every 10 s while it runs (progress reporting)."""
    # The prompt goes in on stdin: several full job ads overflow Windows' 32k command-line limit.
    p = subprocess.Popen([CLAUDE, "-p", "--strict-mcp-config", "--model", MODEL, *extra], cwd=CO,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace",
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # no console flashing up
    end = time.time() + timeout
    out = [None]
    def talk():  # communicate() in a thread so watch() can run while Claude works
        out[0] = p.communicate(prompt)[0]
    t = threading.Thread(target=talk, daemon=True)
    t.start()
    while t.is_alive():
        t.join(10)
        if watch and t.is_alive():
            try:
                watch()
            except Exception as e:  # progress is cosmetic: never let it break a run
                print("progress update failed:", e)
        if time.time() > end and t.is_alive():
            p.kill(); t.join(30)
            return False, f"timed out after {timeout}s: {(out[0] or '')[-500:]}"
    return p.returncode == 0, out[0] or ""


def progress(job, start, stage_floor):
    """Watch career-ops' output files and tell Station which step the CV run is on (Evaluate, Resume, Cover letter, Checks)."""
    sent = {}
    def newer(pattern):
        return [p for p in glob.glob(os.path.join(CO, pattern)) if os.path.getmtime(p) >= start]
    def watch():
        step, detail = stage_floor, ""
        if step == 1:
            detail = "career-ops is reading the job and writing its report"
            if newer("reports/*.md"):
                step, detail = 2, "report written; starting the resume"
        logs = sorted(newer("output/resume-*/run.log"), key=os.path.getmtime)
        if step <= 2 and logs:
            step = 2
            lines = [l.strip("= \n") for l in open(logs[-1], encoding="utf-8", errors="replace") if l.startswith("==")]
            detail = "resume: " + (lines[-1][:150] if lines else "starting")
            if lines and lines[-1].startswith("done"):
                detail = "resume ready; finishing the evaluation"
        if step == 3:
            detail = "career-ops is writing the cover letter"
        if (step, detail) != (sent.get("step"), sent.get("detail")):
            api("/api/go", {"id": job["id"], "status": "running", "step": step, "detail": detail})
            sent.update(step=step, detail=detail)
    return watch


def posting(job):
    # The JD is pasted inline: background career-ops workers can't read LinkedIn pages themselves.
    return (f"URL: {job['url']}\nRole: {job['title']}\nCompany: {job['company']}\nLocation: {job['location']}\n"
            f"Seniority: {job['seniority']} · {job['emp_type']} · posted {job['posted']} · {job['applicants']}\n\n"
            f"{job['jd']}")


TRIAGE = r"\[li-{id}\]\s*TRIAGE:\s*(PASS|MARGINAL|FAIL|SKIP)\s*\|[^|\n]*\|[^|\n]*\|\s*([\d.]+)\s*/\s*5\s*\|\s*(.+)"


def score(jobs):
    parts = [f"=== Posting li-{j['id']} ===\n{posting(j)}" for j in jobs]
    prompt = ("/career-ops triage\n\nTriage each posting below. For each one output exactly two lines, both starting "
              "with its label. First the verdict in triage mode's format, e.g. "
              "`[li-123] TRIAGE: PASS | Company | Role | 3.8/5 | reason`. Then `[li-123] WHY: ` and, on the same line, "
              "4 to 6 plain sentences explaining the score: the archetype fit, comp, location and CV match scores "
              "(1-5) and why, any hard disqualifier or red flag, and what decided the verdict.\n\n"
              + "\n\n".join(parts))
    ok, out = claude(prompt, ["--allowedTools", "Read"], 1800)
    if not ok:
        print("triage run failed, jobs stay queued:", out[-300:])
        return
    for j in jobs:
        m = re.search(TRIAGE.format(id=j["id"]), out)
        if m:
            why = re.search(rf"\[li-{j['id']}\]\s*WHY:\s*(.+)", out)
            api("/api/score", {"id": j["id"], "verdict": m[1], "score": float(m[2]), "reason": m[3].strip(),
                               "why": why[1].strip() if why else ""})
        else:
            api("/api/score", {"id": j["id"], "reason": "career-ops returned no TRIAGE line for this job"})
        print(j["id"], m[1] if m else "no line")


def needs(out):
    return "\n".join(re.findall(r"needs_confirmation:.*", out))


def cover_prompt(slug):
    # claude -p doesn't tell the model nobody is watching; without this the cover mode asks its questions and waits
    return (f"/career-ops cover {slug}\n\nThis is an unattended run (claude -p) that I asked for: nobody can answer, so "
            "never ask, offer or wait. Read modes/_custom.md first and use its standing answers at every gate "
            "(research, keywords, gaps, the four prompts, draft approval). Facts only from cv.md and config/profile.yml; "
            "a fact neither file has is left out, never a reason to stop. State that I need Skilled Worker sponsorship. "
            "Render the PDF on A4 (config/profile.yml page_format: a4), exactly one page.")


def pdf_problems(path, cover):
    """House rules every delivered PDF must meet: one A4 page with extractable text."""
    try:
        import pymupdf
        doc = pymupdf.open(path)
    except Exception as e:  # shortcut: no PyMuPDF means no check, install it if checks matter here
        return [f"could not check {os.path.basename(path)}: {e}"]
    bad = []
    if doc.page_count != 1:
        bad.append(f"{doc.page_count} pages")
    w, h = doc[0].rect.width, doc[0].rect.height
    if abs(w - 595.3) > 2 or abs(h - 841.9) > 2:
        bad.append(f"page is {w:.0f}x{h:.0f}pt, not A4")
    if len(doc[0].get_text().split()) < (150 if cover else 300):
        bad.append("text does not extract cleanly")
    text = doc[0].get_text().lower()
    if cover and "sponsor" not in text:
        bad.append("cover letter does not state the Skilled Worker sponsorship need")
    if "ligo" in text and "synthetic" not in text:  # gwanomaly ran on synthetic data only
        bad.append("mentions LIGO without saying the data was synthetic")
    return [f"{os.path.basename(path)}: {b}" for b in bad]


# A bare "/career-ops <job>" let Claude summarise an old report and offer a rerun, which nobody here can answer
GO_RULES = ("This is an unattended run (claude -p) that I asked for: nobody can answer, so never ask, offer or wait. "
            "Read modes/_custom.md first and follow it. Run the whole auto-pipeline even if this job was evaluated "
            "before: write a NEW report (do not just point to an old one), then build the resume with "
            "local/resume/make_resume.sh, whatever the score or verdict. A low score or Skip is reported, never a "
            "reason to stop. The cover letter is made in a separate run after this one.")


def go(job):
    api("/api/go", {"id": job["id"], "status": "running", "step": 1, "detail": "starting career-ops"})
    start = time.time() - 5
    full = ["--dangerously-skip-permissions"]  # what career-ops' own batch runner uses for unattended runs
    ok, out = claude(f"/career-ops {posting(job)}\n\n{GO_RULES}", full, 3600, progress(job, start, 1))
    reports = sorted((p for p in glob.glob(os.path.join(CO, "reports", "*.md")) if os.path.getmtime(p) >= start),
                     key=os.path.getmtime)
    if not reports:
        status = "needs_input" if needs(out) else "error"
        return api("/api/go", {"id": job["id"], "status": status, "note": needs(out) or out[-600:]})
    slug = os.path.splitext(os.path.basename(reports[-1]))[0]
    api("/api/go", {"id": job["id"], "status": "running", "step": 3, "detail": "career-ops is writing the cover letter"})
    ok2, out2 = claude(cover_prompt(slug), full, 2400, progress(job, start, 3))
    api("/api/go", {"id": job["id"], "status": "running", "step": 4, "detail": "checking the PDFs (one A4 page, readable text)"})
    files = [p for p in glob.glob(os.path.join(CO, "output", "*.pdf")) if os.path.getmtime(p) >= start]
    for p in files:
        with open(p, "rb") as f:
            api(f"/api/file?name={os.path.basename(p)}", raw=f.read())
    cover = any("-cover" in os.path.basename(p) for p in files)  # generator names it NNN-company-cover-name-date.pdf
    problems = [x for p in files for x in pdf_problems(p, "-cover" in os.path.basename(p))]
    # a cover run that ends without a PDF or an error was left waiting on a question: show it
    note = needs(out + out2) or ("" if ok and ok2 and cover else (out2 or out)[-600:])
    if problems:  # a file that breaks the house rules is not "done", whatever the runs said
        note = "; ".join(problems)
    api("/api/go", {"id": job["id"], "status": "error" if problems else "done" if cover else "needs_input" if needs(out2) or ok2 else "error",
                    "note": note or f"report {slug}", "files": [os.path.basename(p) for p in files]})


def adzuna(lookups):
    """Adzuna refuses the phone's address, so Station hands its salary lookups to this PC (keys in .env)."""
    for q in lookups:
        try:
            p = urllib.parse.urlencode({"app_id": os.environ["ADZUNA_APP_ID"], "app_key": os.environ["ADZUNA_APP_KEY"], **q["params"]})
            with urllib.request.urlopen(f"https://api.adzuna.com/v1/api/jobs/{q['cc']}/{q.get('path', 'search/1')}?{p}", timeout=30) as r:
                api("/api/adzuna", {"key": q["key"], "result": json.load(r)})
        except (OSError, ValueError, KeyError) as e:
            api("/api/adzuna", {"key": q["key"], "error": f"{type(e).__name__} {getattr(e, 'code', '')}".strip()})
        time.sleep(4)  # back-to-back calls got 503s


LI_PAUSE = [0]  # after a 429 the PC leaves LinkedIn alone for 15 minutes


def linkedin(work):
    """Read LinkedIn searches and job pages from the PC's own connection, so the phone's throttle doesn't hold them up."""
    if time.time() < LI_PAUSE[0]:
        return
    items = [("search", x) for x in work.get("search", [])] + [("page", x) for x in work.get("pages", [])]
    for kind, x in items:
        url = x["url"] if kind == "search" else f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{x}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36", "Accept-Language": "en-GB,en;q=0.8"})
        body = {"kind": kind, **({"name": x["name"], "q": x["q"]} if kind == "search" else {"id": x})}
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body["html"] = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                LI_PAUSE[0] = time.time() + 15 * 60
                print("LinkedIn throttled the PC too; pausing it for 15 minutes")
                return
            body["status"] = e.code
        except OSError as e:
            print("LinkedIn:", e)
            return
        api("/api/linkedin", body)
        time.sleep(20)  # same pace as the server's gate
    if items:
        print(f"LinkedIn: {len(items)} pages read for the server")


def main():
    if "--log" in sys.argv:  # Task Scheduler runs pythonw, which has no console: write to worker.log
        sys.stdout = sys.stderr = open(os.path.join(HERE, "worker.log"), "a", encoding="utf-8", buffering=1)
    # Task Scheduler starts this every 15 minutes; it keeps checking every minute until the next start, so a CV request
    # waits a minute at most (Windows wants your password to shorten the task's own interval).
    until = time.time() + 14 * 60
    while True:
        try:
            did = cycle()
        except OSError as e:  # server or network blip: try again next minute
            print("cycle failed:", e)
            did = False
        if time.time() > until:
            return
        if not did:
            time.sleep(60)


def cycle():
    work = api("/api/work")
    if not (work["score"] or work["go"] or work.get("adzuna") or (work.get("linkedin") or {}).get("search")
            or (work.get("linkedin") or {}).get("pages")):
        return False
    print(time.strftime("%Y-%m-%d %H:%M"), f"{len(work['score'])} to score, {len(work['go'])} CV requests")
    for job in work["go"]:  # you asked for these, so they go first
        go(job)
    adzuna(work.get("adzuna", []))  # seconds each
    rest = threading.Thread(target=lambda: (linkedin(work.get("linkedin", {})), work["score"] and score(work["score"])))
    rest.start()
    while rest.is_alive():  # a CV request made during a long triage run starts within 30 s, alongside it
        rest.join(30)
        for job in api("/api/work?only=go")["go"]:
            go(job)
    return True


if __name__ == "__main__":
    sys.exit(main())
