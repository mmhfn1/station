"""Checks Cloudflare Access's signed login token, so a wrong setting at Cloudflare can't open Station by itself.
Settings in .env: ACCESS_TEAM (you.cloudflareaccess.com), ACCESS_AUD (the application's audience tag), ACCESS_EMAIL."""
import base64, hashlib, hmac, json, os, threading, time, urllib.request

KEYS, LOCK, LAST = {}, threading.Lock(), [0.0]  # Cloudflare's public keys by id; they rotate every few weeks
SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")  # the fixed prefix of an RS256 signature


def settings():
    return [os.environ.get(k, "").strip() for k in ("ACCESS_TEAM", "ACCESS_AUD", "ACCESS_EMAIL")]


def b64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def key(team, kid):
    with LOCK:
        if kid not in KEYS and time.time() - LAST[0] > 30:  # made-up ids can't make Station hammer Cloudflare
            LAST[0] = time.time()
            with urllib.request.urlopen(f"https://{team}/cdn-cgi/access/certs", timeout=10) as r:
                fresh = {k["kid"]: (int.from_bytes(b64(k["n"])), int.from_bytes(b64(k["e"])))
                         for k in json.load(r)["keys"] if k.get("kty") == "RSA"}
            KEYS.clear()
            KEYS.update(fresh)
        return KEYS[kid]


def allowed(token):
    """True only for an unexpired login to this application, signed by Cloudflare, by the owner."""
    team, aud, email = settings()
    if not (team and aud and email and token):
        return False
    try:
        head, body, sig = token.split(".")
        h = json.loads(b64(head))
        if h["alg"] != "RS256":
            return False
        n, e = key(team, h["kid"])
        size, raw = (n.bit_length() + 7) // 8, b64(sig)
        digest = SHA256 + hashlib.sha256(f"{head}.{body}".encode()).digest()
        want = b"\0\1" + b"\xff" * (size - len(digest) - 3) + b"\0" + digest
        if len(raw) != size or not hmac.compare_digest(pow(int.from_bytes(raw), e, n).to_bytes(size), want):
            return False
        d, t = json.loads(b64(body)), time.time()
        auds = d["aud"] if isinstance(d["aud"], list) else [d["aud"]]
        return (aud in auds and d["iss"] == f"https://{team}" and d["exp"] > t and d.get("nbf", 0) <= t + 60
                and d["email"].lower() == email.lower())
    except Exception as e:  # anything odd is a refusal, never a crash that skips the check
        print("login token refused:", type(e).__name__, flush=True)
        return False
