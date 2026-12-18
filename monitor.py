"""Live device and model stats for the server phone, sampled by a thread inside `station.py serve`.

Android (no root) blocks /proc/stat, loadavg, network and disk counters, the GPU and the battery files, so
this reads what an app may: per-core clocks and limits, thermal zones, meminfo, Termux's own processes,
the battery through Termux:API, a ping, and llama-server's own endpoints. What can't be read is listed
on the page instead of being guessed.
"""
import collections, glob, json, os, platform, re, shutil, statistics, subprocess, threading, time, urllib.request

TICK = 3            # seconds between live samples
KEEP_DAYS = 7       # minute samples kept in SQLite for the history charts
HZ = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100  # Windows only runs the tests
LLAMA = "http://127.0.0.1:8087"

live = collections.deque(maxlen=200)   # ~10 minutes of TICK samples, for the live charts
state = {"slow": {}, "info": {}, "model": {}, "procs": [], "llama_pid": None, "llama_up": None}
_prev = {}


def read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def num(path):
    v = read(path)
    return int(v) if v.lstrip("-").isdigit() else None


ZONES = None


def zones():
    global ZONES
    if ZONES is None:
        ZONES = [(read(z + "/type"), z + "/temp") for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*"))]
    out = {}
    for name, path in ZONES:
        t = num(path)
        if name and t is not None and -30000 < t < 150000 and t != 0:
            out[name] = round(t / 1000, 1)
    return out


def group(temps, pattern):
    vals = [v for k, v in temps.items() if re.fullmatch(pattern, k)]
    return max(vals) if vals else None


def cores():
    out = []
    for i in range(os.cpu_count() or 8):
        d = f"/sys/devices/system/cpu/cpu{i}/cpufreq/"
        cur, lim, top = num(d + "scaling_cur_freq"), num(d + "scaling_max_freq"), num(d + "cpuinfo_max_freq")
        out.append({"cpu": i, "mhz": cur and cur // 1000, "limit": lim and lim // 1000, "max": top and top // 1000,
                    "online": read(f"/sys/devices/system/cpu/cpu{i}/online", "1") == "1"})
    return out


def meminfo():
    m = {}
    for line in read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        m[k] = int(v.split()[0]) // 1024 if v.split() else 0  # MB
    total, avail = m.get("MemTotal", 0), m.get("MemAvailable", 0)
    return {"total": total, "used": total - avail, "available": avail, "cached": m.get("Cached", 0),
            "buffers": m.get("Buffers", 0), "swap_total": m.get("SwapTotal", 0),
            "swap_used": m.get("SwapTotal", 0) - m.get("SwapFree", 0),
            "pressure": round(100 * (1 - avail / total), 1) if total else None}


def procs(dt):
    """Termux's own processes (the only ones an app can see), with CPU % over the last tick."""
    rows, seen = [], {}
    for p in glob.glob("/proc/[0-9]*"):
        stat = read(p + "/stat")
        if not stat:
            continue
        pid = int(p[6:])
        rest = stat[stat.rfind(")") + 2:].split()
        ticks, start = int(rest[11]) + int(rest[12]), int(rest[19])
        seen[pid] = (ticks, start)
        prev = _prev.get(pid)
        cpu = 100 * (ticks - prev[0]) / HZ / dt if prev and prev[1] == start and dt > 0 else 0.0
        status = dict(l.split(":", 1) for l in read(p + "/status").splitlines() if ":" in l)
        cmd = read(p + "/cmdline").replace("\0", " ").strip() or stat[stat.find("(") + 1:stat.rfind(")")]
        rows.append({"pid": pid, "cpu": round(cpu, 1), "rss": int(status.get("VmRSS", "0 kB").split()[0]) // 1024,
                     "swap": int(status.get("VmSwap", "0 kB").split()[0]) // 1024,
                     "threads": int(status.get("Threads", "0")), "cmd": cmd[:120],
                     "name": os.path.basename(cmd.split()[0]) if cmd else "?"})
    _prev.clear()
    _prev.update(seen)
    return sorted(rows, key=lambda r: (-r["cpu"], -r["rss"]))


def http_json(path, timeout=3):
    with urllib.request.urlopen(LLAMA + path, timeout=timeout) as r:
        return json.load(r)


def metrics():
    out = {}
    try:
        with urllib.request.urlopen(LLAMA + "/metrics", timeout=3) as r:
            for line in r.read().decode().splitlines():
                if line and not line.startswith("#"):
                    k, _, v = line.rpartition(" ")
                    out[k.split("{")[0].replace("llamacpp:", "")] = float(v)
    except (OSError, ValueError):
        pass
    return out


def llama():
    try:
        health = http_json("/health").get("status") == "ok"
    except (OSError, ValueError):
        return {"up": False}
    out = {"up": health, "metrics": metrics()}
    try:
        slots = http_json("/slots")
        out["slots"] = [{"id": s["id"], "busy": s.get("is_processing"), "n_ctx": s.get("n_ctx"),
                         "tokens": (s.get("n_prompt_tokens") or 0) + (s.get("next_token", [{}])[0].get("n_decoded", 0)
                                                                     if isinstance(s.get("next_token"), list) else 0)}
                        for s in slots]
    except (OSError, ValueError, KeyError, TypeError):
        out["slots"] = []
    return out


def model_info():
    info = {}
    try:
        props = http_json("/props")
        info.update(path=props.get("model_path"), quant=props.get("model_ftype"), slots=props.get("total_slots"),
                    ctx=(props.get("default_generation_settings") or {}).get("n_ctx"), build=props.get("build_info"))
        data = (http_json("/v1/models").get("data") or [{}])[0]
        meta = data.get("meta") or {}
        info.update(params=meta.get("n_params"), size=meta.get("size"), ctx_train=meta.get("n_ctx_train"),
                    vocab=meta.get("n_vocab"), embd=meta.get("n_embd"))
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass
    if info.get("path"):
        info["file"] = os.path.basename(info["path"])
        info["arch"] = re.split(r"[-_]", info["file"])[0]
    cmd = next((p["cmd"] for p in state["procs"] if p["name"] == "llama-server"), "")
    flags = re.findall(r"(-t|-c|-np|--threads|--ctx-size|--parallel|-ngl)\s+(\S+)", cmd)
    info["flags"] = " ".join(f"{a} {b}" for a, b in flags) + (" --metrics" if "--metrics" in cmd else "")
    info["engine"] = "llama.cpp llama-server (CPU only, Termux build)"
    return info


def device_info():
    def prop(k):
        try:
            return subprocess.run(["getprop", k], capture_output=True, text=True, timeout=5).stdout.strip()
        except OSError:
            return ""
    u = platform.uname()  # os.uname() is Unix-only; this also works on Windows
    return {"model": prop("ro.product.model"), "android": prop("ro.build.version.release"),
            "soc": prop("ro.soc.model"), "kernel": u.release, "arch": u.machine,
            "cores": os.cpu_count(), "python": ".".join(map(str, __import__("sys").version_info[:3]))}


def slow_sample():
    """Every 30 s: battery (Termux:API spawns an Android call), ping, storage."""
    out = {}
    try:
        b = json.loads(subprocess.run(["termux-battery-status"], capture_output=True, text=True, timeout=15).stdout)
        out["battery"] = {"pct": b.get("percentage"), "temp": b.get("temperature"), "status": b.get("status"),
                          "plugged": b.get("plugged"), "health": b.get("health"),
                          "watts": round(abs(b.get("voltage", 0) / 1000 * b.get("current", 0) / 1e6), 2)}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    for host in ("1.1.1.1",):
        try:
            p = subprocess.run(["ping", "-c", "4", "-i", "0.3", "-W", "2", host], capture_output=True, text=True, timeout=10).stdout
            loss = re.search(r"([\d.]+)% packet loss", p)
            rtt = re.search(r"= [\d.]+/([\d.]+)/([\d.]+)", p)
            out["ping"] = {"host": host, "loss": float(loss[1]) if loss else 100.0,
                           "ms": float(rtt[1]) if rtt else None, "max": float(rtt[2]) if rtt else None}
        except (OSError, subprocess.TimeoutExpired):
            out["ping"] = {"host": host, "loss": 100.0, "ms": None}
    home = os.path.expanduser("~")
    st = shutil.disk_usage(home)  # same figures as statvfs, and works on Windows too
    out["disk"] = {"total": st.total // 2**30, "free": st.free // 2**30}
    out["models_gb"] = round(sum(os.path.getsize(f) for f in glob.glob(home + "/models/*.gguf")) / 2**30, 2)
    return out


def sample(dt):
    temps = zones()
    ps = procs(dt)
    state["procs"] = ps
    cs = cores()
    lm = llama()
    termux_cpu = round(sum(p["cpu"] for p in ps) / (os.cpu_count() or 8), 1)
    return {"t": int(time.time()), "cores": cs, "temps": temps,
            "cpu_big": group(temps, r"cpu-1-\d-usr"), "cpu_little": group(temps, r"cpu-0-\d-usr"),
            "gpu": group(temps, r"gpuss-\d-usr"), "ddr": temps.get("ddr-usr"), "board": temps.get("msm_therm"),
            "pmic": temps.get("pm7250b_tz"), "mem": meminfo(), "termux_cpu": termux_cpu,
            "throttled": [c["cpu"] for c in cs if c["limit"] and c["max"] and c["limit"] < c["max"]],
            "llama": lm, "llama_cpu": round(sum(p["cpu"] for p in ps if p["name"] == "llama-server"), 1)}


def uptime():
    return time.clock_gettime(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME") else time.monotonic()


def event(c, kind, detail):
    c.execute("insert into events values(?,?,?)", (int(time.time()), kind, detail))


def watch(c, s):
    """Boots, llama-server restarts and outages become events (unexpected restarts, crash history)."""
    boot = int(time.time() - uptime())
    last = c.execute("select detail from events where kind='boot' order by at desc limit 1").fetchone()
    if not last or abs(int(last[0]) - boot) > 120:
        event(c, "boot", str(boot))
    pid = next((p["pid"] for p in state["procs"] if p["name"] == "llama-server"), None)
    if state["llama_pid"] and pid and pid != state["llama_pid"]:
        event(c, "model restart", f"llama-server pid {state['llama_pid']} -> {pid}")
    up = s["llama"]["up"]
    if state["llama_up"] is not None and up != state["llama_up"]:
        event(c, "model up" if up else "model down", "llama-server /health " + ("ok" if up else "not answering"))
    state["llama_pid"], state["llama_up"] = pid or state["llama_pid"], up


def run(db):
    """Sampler loop; db() makes this thread's own SQLite connection."""
    c = db()
    state["info"] = device_info()
    last_t, last_slow, last_min = time.time(), 0, 0
    while True:
        try:
            now = time.time()
            s = sample(now - last_t)
            last_t = now
            live.append(s)
            watch(c, s)
            if now - last_slow > 30:
                last_slow = now
                threading.Thread(target=lambda: state["slow"].update(slow_sample()), daemon=True).start()
                state["model"] = model_info()
            if now - last_min >= 60:
                last_min = now
                m = s["llama"].get("metrics", {})
                c.execute("insert or replace into samples values(?, ?)", (int(now), json.dumps({
                    "cpu_big": s["cpu_big"], "cpu_little": s["cpu_little"], "gpu": s["gpu"], "ddr": s["ddr"],
                    "mem": s["mem"]["used"], "swap": s["mem"]["swap_used"], "termux_cpu": s["termux_cpu"],
                    "mhz": round(sum(x["mhz"] or 0 for x in s["cores"]) / len(s["cores"])),
                    "batt": (state["slow"].get("battery") or {}).get("temp"),
                    "watts": (state["slow"].get("battery") or {}).get("watts"),
                    "ping": (state["slow"].get("ping") or {}).get("ms"),
                    "tokens": m.get("prompt_tokens_total", 0) + m.get("tokens_predicted_total", 0)})))
                c.execute("delete from samples where at<?", (int(now) - KEEP_DAYS * 86400,))
        except Exception as e:  # the dashboard must keep serving even if one reading breaks
            print("monitor:", type(e).__name__, e, flush=True)
        time.sleep(TICK)


def pct(vals, p):
    if not vals:
        return None
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(round(p / 100 * (len(vals) - 1))))]


def llm_stats(c):
    day = int(time.time()) - 86400
    rows = c.execute("select * from llm_calls where at>=?", (day,)).fetchall()
    ok = [r for r in rows if r["ok"]]
    ms = [r["ms"] for r in ok]
    pp = [r["prompt_n"] / r["prompt_ms"] * 1000 for r in ok if r["prompt_n"] and r["prompt_ms"]]
    tg = [r["gen_n"] / r["gen_ms"] * 1000 for r in ok if r["gen_n"] and r["gen_ms"]]
    hour = [r for r in rows if r["at"] >= time.time() - 3600]
    return {"calls": len(rows), "failed": len(rows) - len(ok),
            "timeouts": sum(r["err"] == "timeout" for r in rows),
            "p50": pct(ms, 50), "p95": pct(ms, 95), "p99": pct(ms, 99),
            "ttft": pct([r["prompt_ms"] for r in ok if r["prompt_ms"]], 50),
            "prompt_tps": round(statistics.median(pp), 1) if pp else None,
            "gen_tps": round(statistics.median(tg), 1) if tg else None,
            "per_min": round(len(hour) / 60, 2),
            "tokens": sum((r["prompt_n"] or 0) + (r["gen_n"] or 0) for r in rows),
            "recent": [dict(r) for r in c.execute("select * from llm_calls order by at desc limit 15")]}


def task_kind(task):
    """The kind of call, without the job or company it was for."""
    return "Pre-evaluating jobs" if (task or "").startswith("Pre-evaluating") else re.sub(r" (for|at|from) .*", "", task or "Other")


def token_stats(c):
    """Token totals for both models on the Server page."""
    t = int(time.time())
    win = {"5h": t - 5 * 3600, "24h": t - 86400, "7d": t - 7 * 86400, "all": 0}
    first = t // 3600 * 3600 - 23 * 3600  # 24 whole hours, the last one still filling
    hours = [first + i * 3600 for i in range(24)]
    one = lambda q, *a: dict(c.execute(q, a).fetchone())
    per_hour = lambda q: {r[0]: list(r)[1:] for r in c.execute(q, (first,))}
    gemma = {k: one("select count(*) calls, coalesce(sum(not ok),0) failed, coalesce(sum(prompt_n),0) read, "
                    "coalesce(sum(gen_n),0) written, coalesce(sum(ms),0) ms from llm_calls where at>=?", s) for k, s in win.items()}
    kinds = {}
    for r in c.execute("select * from llm_calls where at>=?", (win["24h"],)):
        k = kinds.setdefault(task_kind(r["task"]), [0, 0, 0, 0])
        for i, v in enumerate((1, r["prompt_n"], r["gen_n"], r["gen_ms"])):
            k[i] += v or 0
    got = per_hour("select at/3600*3600, sum(prompt_n), sum(gen_n) from llm_calls where at>=? group by 1")
    gemma["hourly"] = [[v or 0 for v in got.get(h, (0, 0))] for h in hours]
    gemma["tasks"] = sorted(({"task": k, "calls": n, "read": a, "written": b, "tps": b / ms * 1000 if ms else None}
                             for k, (n, a, b, ms) in kinds.items()), key=lambda x: -x["read"] - x["written"])
    sums = ", ".join(f"coalesce(sum({x}),0) {x}" for x in ("calls", "input", "cache_write", "cache_read", "output", "usd"))
    total = "coalesce(sum(input+cache_write+cache_read+output),0) total"
    claude = {src: {k: one(f"select {sums}, {total} from claude_use where at>=? and (source='workflow')=?", s, src == "workflow")
                    for k, s in win.items()} for src in ("workflow", "chats")}
    each = "input+cache_write+cache_read+output"
    got = per_hour(f"select at/3600*3600, sum(case when source='workflow' then {each} else 0 end), "
                   f"sum(case when source='workflow' then 0 else {each} end) from claude_use where at>=? group by 1")
    claude["hourly"] = [got.get(h, [0, 0]) for h in hours]
    rows = lambda q, *a: [dict(r) for r in c.execute(q, a)]
    claude["models"] = rows(f"select model, source, {sums}, {total} from claude_use where at>=? group by 1, 2 order by usd desc", win["24h"])
    claude["tasks"] = rows("select task, count(*) runs, sum(input+cache_write+cache_read) read, sum(output) output, sum(usd) usd "
                           "from claude_runs where at>=? group by 1 order by usd desc", win["7d"])
    claude["runs"] = rows("select * from claude_runs order by at desc limit 12")
    claude["cvs"] = rows("select title || ' at ' || company name, go_usd usd from jobs where go_usd is not null order by go_at desc limit 6")
    claude["scoring"] = one("select coalesce(sum(usd),0) n from claude_runs where task='Job scoring' and at>=?", win["5h"])["n"]
    return {"hours": hours, "gemma": gemma, "claude": claude}


def snapshot(c):
    hist = [{"t": s["t"], "termux_cpu": s["termux_cpu"], "llama_cpu": s["llama_cpu"], "cpu_big": s["cpu_big"],
             "cpu_little": s["cpu_little"], "gpu": s["gpu"], "mem": s["mem"]["used"],
             "mhz": [x["mhz"] for x in s["cores"]],
             "busy": sum(1 for x in s["llama"].get("slots", []) if x["busy"])} for s in live]
    day = [dict(t=r["at"], **json.loads(r["data"])) for r in
           c.execute("select * from samples where at>=? order by at", (int(time.time()) - 86400,))]
    return {"now": live[-1] if live else None, "hist": hist, "day": day, "slow": state["slow"],
            "info": state["info"], "model": state["model"], "procs": state["procs"][:25],
            "uptime": uptime(), "llm": llm_stats(c), "tokens": token_stats(c),
            "events": [dict(r) for r in c.execute("select * from events order by at desc limit 30")]}
