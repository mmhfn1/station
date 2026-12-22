"""The Home Office's register of licensed sponsors (GOV.UK, updated on working days): which employers can sponsor a Skilled Worker visa."""
import csv, functools, io, json, os, re, time, urllib.request

PAGE = "https://www.gov.uk/api/content/government/publications/register-of-licensed-sponsors-workers"
FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sponsors.txt")
FILLER = {"ltd", "limited", "plc", "llp", "lp", "llc", "inc", "incorporated", "corp", "corporation", "co", "company", "the", "uk", "gb",
          "group", "holdings", "holding", "international", "europe", "emea", "global", "services", "gmbh", "ag", "sa", "bv", "and", "of"}


def words(name):
    s = re.sub(r"[’'`.]", "", (name or "").lower()).replace("&", " and ").replace("united kingdom", "uk").replace("great britain", "gb")
    return re.findall(r"[^\W_]+", s)


def key(name):
    w = words(name)
    return " ".join(x for x in w if x not in FILLER) or " ".join(w)


def refresh(days=7):
    """Fetch the register when the saved copy is over a week old; a failed fetch keeps the old copy."""
    if os.path.exists(FILE) and time.time() - os.path.getmtime(FILE) < days * 86400:
        return
    get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read()
    url = next(a["url"] for a in json.loads(get(PAGE))["details"]["attachments"] if a["url"].endswith(".csv"))
    if not url.startswith("https://assets.publishing.service.gov.uk/"):
        raise ValueError("unexpected address for the register")
    rows = csv.DictReader(io.StringIO(get(url).decode("utf-8-sig", "replace")))
    # a B-rated sponsor can't take on new people
    names = sorted({" ".join(r["Organisation Name"].split()) for r in rows if r["Route"].strip() == "Skilled Worker" and "(B" not in r["Type & Rating"]})
    if len(names) < 50000:
        raise ValueError(f"only {len(names)} sponsors in the register, keeping the old copy")
    with open(FILE + ".new", "w", encoding="utf-8") as f:
        f.write("\n".join(names))
    os.replace(FILE + ".new", FILE)


class Register:
    def __init__(self, names):
        self.by = {}
        for n in names:
            for part in re.split(r"\bt/a\b|\btrading as\b", n, flags=re.I):
                if part.strip():
                    self.by.setdefault(key(part), n)
        self.first = {}
        for k in self.by:
            self.first.setdefault(k.split()[0], []).append(k)

    def find(self, company):
        """(the licensed name or None, similar names worth a look)"""
        k = key(company)
        if not k:
            return None, []
        near = [x for x in self.first.get(k.split()[0], []) if (x + " ").startswith(k + " ") or (k + " ").startswith(x + " ")]
        return self.by.get(k), [self.by[x] for x in sorted(near, key=len)[:8]]

    def legal(self, name):
        """A legal name Claude gave: on the register as it is, or as the start of exactly one name ("Lendable" Operations Ltd)."""
        hit, near = self.find(name)
        longer = [n for n in near if key(n).startswith(key(name) + " ")]
        return hit or (longer[0] if len(longer) == 1 else None)

    def hint(self, company):
        hit, near = self.find(company)
        return f"licensed as {hit}" if hit else "not under this name" + (f"; similar names: {'; '.join(near)}" if near else "")


@functools.lru_cache(1)
def load():
    """The register, or None if there is no copy yet."""
    try:
        refresh()
    except Exception as e:
        print("sponsor register not refreshed:", type(e).__name__, e)
    if not os.path.exists(FILE):
        return None
    with open(FILE, encoding="utf-8") as f:
        return Register(f.read().split("\n"))
