"""One-time setup: log in to Spotify, get a refresh token and (optionally) create the playlist.

Run this on your own computer:

    python setup_spotify.py

It asks for your app's Client ID and Client Secret, opens Spotify in your browser,
catches the login on http://127.0.0.1:8888/callback and prints the values to store
as GitHub secrets.
"""

from __future__ import annotations

import base64
import getpass
import http.server
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

REDIRECT_URI = "http://127.0.0.1:8888/callback"
SCOPES = "playlist-read-private playlist-modify-private playlist-modify-public"


def post_json(url: str, token: str, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def wait_for_code(state: str) -> str:
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if qs.get("state", [""])[0] == state and "code" in qs:
                result["code"] = qs["code"][0]
                msg = "Gelukt! Je kunt dit venster sluiten en teruggaan naar de terminal."
            else:
                result["error"] = qs.get("error", ["unknown"])[0]
                msg = f"Inloggen mislukt: {result['error']}"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(f"<h2>{msg}</h2>".encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 8888), Handler)
    while not result:
        server.handle_request()
    server.server_close()
    if "code" not in result:
        raise SystemExit(f"Spotify login failed: {result.get('error')}")
    return result["code"]


def main() -> None:
    client_id = input("Spotify Client ID: ").strip()
    client_secret = getpass.getpass("Spotify Client Secret (wordt niet getoond): ").strip()

    state = secrets.token_urlsafe(16)
    auth_url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT_URI,
        "scope": SCOPES, "state": state})
    print("\nBrowser opent Spotify. Lukt dat niet, open dan zelf deze link:\n" + auth_url + "\n")
    webbrowser.open(auth_url)
    code = wait_for_code(state)

    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    body = urllib.parse.urlencode({"grant_type": "authorization_code", "code": code,
                                   "redirect_uri": REDIRECT_URI}).encode()
    req = urllib.request.Request("https://accounts.spotify.com/api/token", data=body, headers={
        "Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        tokens = json.loads(resp.read())
    access, refresh = tokens["access_token"], tokens["refresh_token"]

    playlist_id = input("\nBestaande playlist-ID of -link (leeg = nieuwe playlist maken): ").strip()
    if "playlist/" in playlist_id:
        playlist_id = playlist_id.split("playlist/")[1].split("?")[0]
    if not playlist_id:
        details = {"name": "KINK zonder gepraat", "public": False,
                   "description": "Automatisch gevuld met wat KINK gisteren draaide."}
        try:
            pl = post_json("https://api.spotify.com/v1/me/playlists", access, details)
        except urllib.error.HTTPError:
            me = get_json("https://api.spotify.com/v1/me", access)
            pl = post_json(f"https://api.spotify.com/v1/users/{me['id']}/playlists", access, details)
        playlist_id = pl["id"]
        print(f"Playlist aangemaakt: {pl['external_urls']['spotify']}")

    print("\nZet deze vier waarden als GitHub secrets (Settings > Secrets and variables > Actions):\n")
    print(f"  SPOTIFY_CLIENT_ID      = {client_id}")
    print("  SPOTIFY_CLIENT_SECRET  = (de secret die je net invoerde)")
    print(f"  SPOTIFY_REFRESH_TOKEN  = {refresh}")
    print(f"  SPOTIFY_PLAYLIST_ID    = {playlist_id}")


if __name__ == "__main__":
    main()
