"""One-time Spotify sign-in for Station. Run on the PC: python spotify_login.py

Reads SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET from .env next to this file, opens Spotify's
approval page, catches the redirect on http://127.0.0.1:8888/callback (must match the app's
Redirect URI), and saves SPOTIFY_REFRESH_TOKEN to the same .env. Read-only scopes.
"""
import base64, json, os, secrets, sys, urllib.parse, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, ".env")
REDIRECT = "http://127.0.0.1:8888/callback"
SCOPES = "user-top-read user-read-recently-played"


def load_env():
    out = {}
    for line in open(ENV, encoding="utf-8"):
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.strip().split("=", 1)
            out[k] = v.strip().strip('"')
    return out


def save_env(key, value):
    lines = [l for l in open(ENV, encoding="utf-8").read().splitlines() if not l.startswith(key + "=")]
    lines.append(f"{key}={value}")
    open(ENV, "w", encoding="utf-8").write("\n".join(lines) + "\n")


def main():
    env = load_env()
    cid, secret = env.get("SPOTIFY_CLIENT_ID"), env.get("SPOTIFY_CLIENT_SECRET")
    if not cid or not secret:
        sys.exit("Add SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET to .env first.")
    state = secrets.token_urlsafe(16)
    got = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ok = q.get("state", [""])[0] == state and "code" in q
            if ok:
                got["code"] = q["code"][0]
            msg = "Signed in. You can close this tab." if ok else "Sign-in failed: " + q.get("error", ["state mismatch"])[0]
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(msg.encode())

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 8888), H)
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode(
        {"client_id": cid, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES, "state": state})
    print("Opening Spotify's approval page. If nothing opens, visit:\n" + url)
    webbrowser.open(url)
    while "code" not in got:
        srv.handle_request()
        if "code" not in got:
            sys.exit("Sign-in did not complete. Check the Redirect URI is exactly " + REDIRECT)
    auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    req = urllib.request.Request("https://accounts.spotify.com/api/token",
                                 data=urllib.parse.urlencode({"grant_type": "authorization_code", "code": got["code"],
                                                              "redirect_uri": REDIRECT}).encode(),
                                 headers={"Authorization": "Basic " + auth})
    tok = json.load(urllib.request.urlopen(req, timeout=20))
    save_env("SPOTIFY_REFRESH_TOKEN", tok["refresh_token"])
    me = urllib.request.Request("https://api.spotify.com/v1/me/top/tracks?limit=1&time_range=short_term",
                                headers={"Authorization": "Bearer " + tok["access_token"]})
    items = json.load(urllib.request.urlopen(me, timeout=20)).get("items", [])
    top = f'{items[0]["name"]} by {items[0]["artists"][0]["name"]}' if items else "none yet"
    print("Saved SPOTIFY_REFRESH_TOKEN to .env. Your top track this month: " + top)


if __name__ == "__main__":
    main()
