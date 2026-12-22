"""Claude token counts for the Server page, read from Claude Code's own transcripts on the PC. Counts only: no chat text
leaves the PC, except which job a workflow run was for."""
import glob, json, os, re, threading
from collections import defaultdict
from datetime import datetime

BUCKET = 600  # seconds; fine enough for a rolling 5-hour window
# $ per million tokens: input, 5-minute cache write, 1-hour cache write, cache read, output (Anthropic's price list, Dec 2026)
PRICES = (("opus-5-6", (4, 5, 8, .20, 20)), ("opus-5-5", (4, 5, 8, .20, 20)), ("opus", (5, 6.25, 10, .50, 25)), ("sonnet-5-6", (2, 2.5, 4, .10, 10)),
          ("sonnet-5-5", (2, 2.5, 4, .10, 10)),          ("sonnet-5", (2, 2.5, 4, .20, 10)), ("sonnet", (3, 3.75, 6, .30, 15)), ("haiku-5-5", (.1, .125, .2, .01, .5)),
          ("haiku", (1, 1.25, 2, .10, 5)), ("fable-5-2", (8, 10, 16, .20, 40)), ("fable", (10, 12.5, 20, 1, 50)))
TASKS = ((r"Application questions\.", "Application answers"), ("Tailor ", "Resume: first draft"), ("Fix only these problems", "Resume: fixes"), ("The fact checker could not", "Resume: fact fixes"),
         (r"House rule: the resume must run|This resume JSON (prints|leaves)", "Resume: fitting the page"),
         (r"Write the cover letter|.*<command-args>cover ", "Cover letter"), (r"(?:Score|Judge) each job posting|/career-ops triage|.*<command-args>triage", "Job scoring"),
         (r".*<command-args>URL: ", "Evaluation + resume"))


def cost(model, n, searches=0):
    p = next((v for k, v in PRICES if k in model), PRICES[0][1])
    if "haiku-5-5" in model and sum(n[:4]) > 100_000:  # the one model with a long-prompt price
        p = [x * 5 for x in p]
    return sum(a * b for a, b in zip(n, p)) / 1e6 + searches * .01


def stamp(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


class Meter:
    """Follows every transcript under root, reading only what was added since the last look."""
    def __init__(self, root, workflow):
        self.root, self.workflow = root, workflow  # workflow: the folder name career-ops' runs are kept under
        self.pos, self.calls, self.prompt, self.lock = {}, {}, {}, threading.Lock()

    def read(self, since):
        for f in glob.glob(os.path.join(self.root, "*", "**", "*.jsonl"), recursive=True):
            try:
                if os.path.getmtime(f) < since or os.path.getsize(f) == self.pos.get(f, 0):
                    continue
                with open(f, "rb") as h:
                    h.seek(self.pos.get(f, 0))
                    data = h.read()
            except OSError:
                continue
            data = data[:data.rfind(b"\n") + 1]  # a half-written last line waits for the next look
            self.pos[f] = self.pos.get(f, 0) + len(data)
            for line in data.splitlines():
                if b'"usage"' in line or f not in self.prompt and b'"user"' in line:
                    try:
                        self.add(f, json.loads(line))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue

    def add(self, f, d):
        m = d.get("message") or {}
        if d.get("type") == "user":
            self.prompt.setdefault(f, (stamp(d["timestamp"]), m["content"] if isinstance(m["content"], str) else json.dumps(m["content"])))
        u, model = m.get("usage"), m.get("model") or ""
        if d.get("type") != "assistant" or not u or not model.startswith("claude"):
            return  # "<synthetic>" lines are Claude Code's own error notes, not model calls
        folder = os.path.relpath(f, self.root).split(os.sep)[0]
        # shortcut: apart from application answers, Opus in that folder is your own chats; tag the runs if that changes
        source = "workflow" if folder == self.workflow and ("opus" not in model or self.task(f) == "Application answers") else "memory plugin" if "observer" in folder else "chats"
        cc, made = u.get("cache_creation") or {}, u.get("cache_creation_input_tokens") or 0
        hour = cc.get("ephemeral_1h_input_tokens") or 0
        n = [u.get("input_tokens") or 0, made - hour, hour, u.get("cache_read_input_tokens") or 0, u.get("output_tokens") or 0]
        s = (u.get("server_tool_use") or {}).get("web_search_requests") or 0
        self.calls[m["id"]] = (stamp(d["timestamp"]), source, model, n, cost(model, n, s), f)  # by id: resumed chats repeat old calls

    def task(self, f):
        text = self.prompt.get(f, (0, ""))[1]
        return next((t for k, t in TASKS if re.match(k, text[:400], re.S)), "Other")

    def spent(self, since, task=None):
        """Dollars the job workflow used since then: on one task, or on CVs and cover letters."""
        if not os.path.isdir(os.path.join(self.root, self.workflow)):
            raise OSError("Claude's transcripts are not at " + os.path.join(self.root, self.workflow))
        with self.lock:  # a CV run and a scoring batch can ask at the same time
            self.read(since)
            return sum(x[4] for x in self.calls.values() if x[1] == "workflow" and x[0] >= since
                       and (self.task(x[5]) == task if task else self.task(x[5]) not in ("Job scoring", "Application answers")))

    def report(self, since):
        """What the server stores: 10-minute totals per source and model, and one line per workflow run."""
        since = int(since) // BUCKET * BUCKET
        self.read(since)
        rows, runs = defaultdict(lambda: [0] * 6), defaultdict(list)
        for at, source, model, n, usd, f in self.calls.values():
            if source == "workflow":
                runs[f].append((at, model, n, usd))
            if at >= since:
                r = rows[int(at) // BUCKET * BUCKET, source, model]
                for i, v in enumerate((1, n[0], n[1] + n[2], n[3], n[4], usd)):
                    r[i] += v
        out = []
        for f, calls in runs.items():
            end = max(x[0] for x in calls)
            if end < since:
                continue
            start, text = self.prompt.get(f, (min(x[0] for x in calls), ""))
            task = self.task(f)
            job = re.search(r"^Role: (.+)\nCompany: (.+)", text, re.M)
            tot = [sum(x[2][i] for x in calls) for i in range(5)]
            out.append([os.path.basename(f)[:-6], int(end), int(end - start), calls[-1][1], task,
                        f"{job[1]} at {job[2]}"[:120] if job and task != "Job scoring" else "", len(calls),
                        tot[0], tot[1] + tot[2], tot[3], tot[4], round(sum(x[3] for x in calls), 5)])
        return {"since": since, "rows": [[*k, *v[:5], round(v[5], 5)] for k, v in sorted(rows.items())],
                "runs": sorted(out, key=lambda r: r[1])[-500:]}
