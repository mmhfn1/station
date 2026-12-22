"""Station's own notifications: Web Push straight to your browsers, with no app or service in between. Messages are
encrypted for the one browser that subscribed (RFC 8291), so its push service (Google's for Chrome) only passes them on.
The P-256 and AES-GCM here are plain Python, so there is nothing to install; the tests check them against published examples."""
import base64, hashlib, hmac, json, os, re, secrets, time, urllib.parse, urllib.request

from access import b64

# The push services browsers use. Station posts to an address the browser names, so nothing else is accepted.
SERVICES = re.compile(r"https://(fcm\.googleapis\.com|jmt17\.google\.com|[\w.-]+\.push\.services\.mozilla\.com|"
                      r"[\w.-]+\.push\.apple\.com|[\w.-]+\.notify\.windows\.com)/\S+")
KEEP = 3 * 86400  # how long the push service holds a message for a device that is offline


def enc(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


P = 2**256 - 2**224 + 2**192 + 2**96 - 1  # the P-256 curve: y^2 = x^3 - 3x + B, base point G of order N
N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296, 0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)


def add(p, q):
    if p is None or q is None:
        return p or q
    if p[0] == q[0] and (p[1] + q[1]) % P == 0:
        return None
    m = ((3 * p[0] ** 2 - 3) * pow(2 * p[1], -1, P) if p == q else (q[1] - p[1]) * pow(q[0] - p[0], -1, P)) % P
    x = (m * m - p[0] - q[0]) % P
    return x, (m * (p[0] - x) - p[1]) % P


def times(k, p):
    # shortcut: not constant-time, fine while only this server can time it; use a library if others ever can
    out = None
    while k:
        if k & 1:
            out = add(out, p)
        p, k = add(p, p), k >> 1
    return out


def point(raw):
    """A browser's public key, refused unless it really is a point on the curve."""
    x, y = int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big")
    if len(raw) != 65 or raw[0] != 4 or max(x, y) >= P or (y * y - x ** 3 + 3 * x - B) % P:
        raise ValueError("not a P-256 public key")
    return x, y


def new_key():
    return enc((secrets.randbelow(N - 1) + 1).to_bytes(32, "big"))


def public(key):
    x, y = times(int.from_bytes(b64(key), "big"), G)
    return b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")


def sign(key, data, k=None):
    """ECDSA with SHA-256. k must be secret and new every time; only the tests pass one."""
    k = k or secrets.randbelow(N - 1) + 1
    r = times(k, G)[0] % N
    s = pow(k, -1, N) * (int.from_bytes(hashlib.sha256(data).digest(), "big") + r * int.from_bytes(b64(key), "big")) % N
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _sbox():
    p = q = 1
    box = [0x63] * 256
    while True:
        p ^= (p << 1) ^ (0x11b if p & 0x80 else 0)
        for n in (1, 2, 4):
            q ^= q << n & 0xff
        q ^= 0x09 if q & 0x80 else 0
        x = q * 0x101
        box[p] = (q ^ x >> 7 ^ x >> 6 ^ x >> 5 ^ x >> 4) & 0xff ^ 0x63
        if p == 1:
            return box


SBOX = _sbox()


def aes(key):
    """Returns the AES-128 block encryption for this key."""
    w, rcon = [key[i:i + 4] for i in range(0, 16, 4)], 1
    for i in range(4, 44):
        t = w[-1]
        if i % 4 == 0:
            t = bytes(SBOX[b] for b in t[1:] + t[:1])
            t, rcon = bytes([t[0] ^ rcon]) + t[1:], rcon << 1 ^ (0x11b if rcon & 0x80 else 0)
        w.append(bytes(a ^ b for a, b in zip(w[-4], t)))
    keys = [b"".join(w[i:i + 4]) for i in range(0, 44, 4)]
    dbl = lambda b: b << 1 ^ (0x11b if b & 0x80 else 0)

    def block(b):
        b = [x ^ k for x, k in zip(b, keys[0])]
        for n in range(1, 11):
            b = [SBOX[b[(i + 4 * (i % 4)) % 16]] for i in range(16)]
            if n < 10:
                b = [dbl(c[i]) ^ dbl(c[(i + 1) % 4]) ^ c[(i + 1) % 4] ^ c[(i + 2) % 4] ^ c[(i + 3) % 4]
                     for c in (b[j:j + 4] for j in range(0, 16, 4)) for i in range(4)]
            b = [x ^ k for x, k in zip(b, keys[n])]
        return bytes(b)
    return block


def gcm(key, nonce, data):
    """AES-128-GCM with a 12-byte nonce: the ciphertext, then its 16-byte tag."""
    block = aes(key)
    ctr = lambda n: block(nonce + n.to_bytes(4, "big"))
    out = b"".join(bytes(a ^ b for a, b in zip(data[i:i + 16], ctr(i // 16 + 2))) for i in range(0, len(data), 16))
    h, y = int.from_bytes(block(bytes(16)), "big"), 0
    for part in [out[i:i + 16].ljust(16, b"\0") for i in range(0, len(out), 16)] + [(8 * len(out)).to_bytes(16, "big")]:
        x, z, v = y ^ int.from_bytes(part, "big"), 0, h
        for bit in range(127, -1, -1):
            z ^= v if x >> bit & 1 else 0
            v = v >> 1 ^ (0xe1 << 120 if v & 1 else 0)
        y = z
    return out + (y ^ int.from_bytes(ctr(1), "big")).to_bytes(16, "big")


def hkdf(salt, ikm, info, n):
    return hmac.digest(hmac.digest(salt, ikm, "sha256"), info + b"\x01", "sha256")[:n]


def encrypt(p256dh, auth, data, salt, key):
    """The aes128gcm body for one browser. salt and key must be new for every message."""
    theirs, mine = b64(p256dh), public(key)
    shared = times(int.from_bytes(b64(key), "big"), point(theirs))[0].to_bytes(32, "big")
    ikm = hkdf(b64(auth), shared, b"WebPush: info\0" + theirs + mine, 32)
    sealed = gcm(hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16), hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12), data + b"\x02")
    return salt + (4096).to_bytes(4, "big") + b"\x41" + mine + sealed


def token(key, endpoint):
    """Proves to the push service that this is the server the browser subscribed to (VAPID, RFC 8292)."""
    u = urllib.parse.urlparse(endpoint)
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": "mailto:station@example.com"}
    body = ".".join(enc(json.dumps(p).encode()) for p in ({"typ": "JWT", "alg": "ES256"}, claims))
    return f"{body}.{enc(sign(key, body.encode()))}"


def send(key, sub, data):
    """Hand one message to the browser's push service; raises HTTPError 404 or 410 once that browser has unsubscribed."""
    req = urllib.request.Request(sub["endpoint"], encrypt(sub["p256dh"], sub["auth"], data, os.urandom(16), new_key()), {
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(KEEP), "Urgency": "high",
        "Authorization": f"vapid t={token(key, sub['endpoint'])}, k={enc(public(key))}"})
    urllib.request.urlopen(req, timeout=30).close()
