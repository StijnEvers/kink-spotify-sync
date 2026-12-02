"""Add the tracks KINK played on a given day to a Spotify playlist.

Runs without third-party packages. Configuration comes from environment variables:

    SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, SPOTIFY_REFRESH_TOKEN, SPOTIFY_PLAYLIST_ID
    KINK_STREAM   (optional, default 1 = KINK main channel)

Usage:
    python kink_sync.py                # yesterday (Amsterdam time)
    python kink_sync.py 2026-12-01     # a specific day
    python kink_sync.py --dry-run      # show what would be added, change nothing
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import difflib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from zoneinfo import ZoneInfo

KINK_URL = "https://api.kink.nl/v2/played-tracks"
SPOTIFY_ACCOUNTS = "https://accounts.spotify.com/api/token"
SPOTIFY_API = "https://api.spotify.com/v1"
USER_AGENT = "kink-spotify-sync/1.0 (personal playlist tool)"
AMSTERDAM = ZoneInfo("Europe/Amsterdam")


# --------------------------------------------------------------------------- HTTP


class HttpError(Exception):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} for {url}: {body[:300]}")
        self.status = status
        self.body = body


def http(method: str, url: str, *, headers: dict | None = None, data: bytes | None = None,
         retries: int = 4) -> dict:
    """Do a request and return parsed JSON ({} for empty bodies). Retries 429/5xx."""
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if attempt < retries and (e.code == 429 or e.code >= 500):
                wait = int(e.headers.get("Retry-After") or 2 ** attempt)
                time.sleep(min(wait, 60))
                continue
            raise HttpError(e.code, body, url) from None
        except urllib.error.URLError:
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise
    raise RuntimeError("unreachable")


# --------------------------------------------------------------------------- KINK


@dataclass(frozen=True)
class Play:
    artist: str
    title: str
    played_at: str = ""


def parse_kink(payload: dict) -> list[Play]:
    """Turn the KINK played-tracks response into Plays, oldest first, de-duplicated."""
    items = payload.get("data") if isinstance(payload, dict) else payload
    plays: list[Play] = []
    seen: set[tuple[str, str]] = set()
    for item in items or []:
        track = item.get("track") or {}
        info = track.get("data") if isinstance(track.get("data"), dict) else track
        artist = (info.get("artist") or item.get("artist") or "").strip()
        title = (info.get("title") or item.get("title") or "").strip()
        if not artist or not title:
            continue
        key = (normalize(artist), normalize(title))
        if key in seen:
            continue
        seen.add(key)
        plays.append(Play(artist, title, item.get("start_datetime") or ""))
    plays.sort(key=lambda p: p.played_at)
    return plays


def fetch_kink(day: dt.date, stream: int) -> list[Play]:
    query = urllib.parse.urlencode({"stream": stream, "date": day.isoformat(), "limit": 1000})
    return parse_kink(http("GET", f"{KINK_URL}?{query}"))


# --------------------------------------------------------------------------- matching


def clean_query(text: str) -> str:
    """Strip curly quotes and bracketed extras like '(live @ KINK)' for Spotify search."""
    text = text.translate(str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'}))
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", text)
    return re.sub(r"\s+", " ", text.replace('"', "")).strip()


def normalize(text: str) -> str:
    text = text.translate(str.maketrans({"\u2019": "'", "\u2018": "'"}))
    text = re.sub(r"\bo'", "of", text, flags=re.I)                     # Child O' Mine
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", text)              # (Remastered 2011), [Live]
    text = re.sub(r"\s-\s.*$", " ", text)                      # " - Radio Edit"
    text = re.sub(r"\b(feat|ft|featuring)\b.*$", " ", text)    # feat. X
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def main_artist(artist: str) -> str:
    return re.split(r"\s*(?:,|&|\bx\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\band\b|\+|/)\s*",
                    artist, maxsplit=1, flags=re.I)[0].strip() or artist


def score(play: Play, candidate: dict) -> int:
    """0 = no match. Higher is better."""
    want_title = normalize(play.title)
    got_title = normalize(candidate.get("name", ""))
    want_artist = normalize(main_artist(play.artist))
    got_artists = [normalize(a.get("name", "")) for a in candidate.get("artists", [])]
    if not want_title or not got_title:
        return 0
    if not any(want_artist and (want_artist in a or a in want_artist) for a in got_artists if a):
        return 0
    if got_title == want_title:
        s = 100
    elif got_title.startswith(want_title) or want_title.startswith(got_title):
        s = 70
    elif re.sub(r"^the ", "", got_title) == re.sub(r"^the ", "", want_title):
        s = 90                                                         # Dope Show / The Dope Show
    elif f" {want_title} " in f" {got_title} " and len(want_title) >= 6:
        s = 50                                                         # Matinee / The Dark of the Matinee
    elif difflib.SequenceMatcher(None, got_title, want_title).ratio() >= 0.85:
        s = 60
    else:
        return 0
    raw = candidate.get("name", "").lower()
    if any(w in raw for w in ("live", "karaoke", "instrumental", "cover")) and \
            not any(w in play.title.lower() for w in ("live", "instrumental")):
        s -= 30
    return s


# --------------------------------------------------------------------------- Spotify


class Spotify:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        body = urllib.parse.urlencode({"grant_type": "refresh_token",
                                       "refresh_token": refresh_token}).encode()
        tok = http("POST", SPOTIFY_ACCOUNTS, data=body, headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded"})
        self.token = tok["access_token"]

    def call(self, method: str, path: str, params: dict | None = None, body=None) -> dict:
        url = path if path.startswith("http") else SPOTIFY_API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Authorization": f"Bearer {self.token}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        return http(method, url, headers=headers, data=data)

    def _playlist_items(self, method: str, playlist_id: str, **kw) -> dict:
        # Spotify renamed /tracks to /items in 2026; try the new path first.
        try:
            return self.call(method, f"/playlists/{playlist_id}/items", **kw)
        except HttpError as e:
            if e.status not in (403, 404, 405):
                raise
            return self.call(method, f"/playlists/{playlist_id}/tracks", **kw)

    def playlist_uris(self, playlist_id: str) -> set[str]:
        uris: set[str] = set()
        page = self._playlist_items("GET", playlist_id, params={"limit": 50, "offset": 0})
        while True:
            for it in page.get("items", []):
                obj = it.get("item") or it.get("track") or {}
                if obj.get("uri"):
                    uris.add(obj["uri"])
            nxt = page.get("next")
            if not nxt:
                return uris
            page = self.call("GET", nxt)

    def add(self, playlist_id: str, uris: list[str]) -> None:
        for i in range(0, len(uris), 100):
            self._playlist_items("POST", playlist_id, body={"uris": uris[i:i + 100]})

    def find(self, play: Play) -> dict | None:
        title, artist = clean_query(play.title), clean_query(play.artist)
        queries = list(dict.fromkeys([
            f'track:"{title}" artist:"{artist}"',
            f'track:"{title}" artist:"{main_artist(artist)}"',
            f"{main_artist(artist)} {title}",
        ]))
        for q in queries:
            res = self.call("GET", "/search", params={"q": q, "type": "track", "limit": 10,
                                                      "market": "NL"})
            items = (res.get("tracks") or {}).get("items") or []
            ranked = sorted(((score(play, t), -i, t) for i, t in enumerate(items)),
                            key=lambda x: (x[0], x[1]), reverse=True)
            if ranked and ranked[0][0] > 0:
                return ranked[0][2]
        return None


# --------------------------------------------------------------------------- main


def sync(day: dt.date, stream: int, spotify: Spotify, playlist_id: str, dry_run: bool) -> int:
    plays = fetch_kink(day, stream)
    print(f"KINK stream {stream} on {day}: {len(plays)} unique tracks")
    if not plays:
        print("Nothing played (or the KINK API returned nothing). Stopping.")
        return 0

    existing = spotify.playlist_uris(playlist_id)
    print(f"Playlist already holds {len(existing)} tracks")

    to_add: list[str] = []
    missing: list[Play] = []
    for play in plays:
        track = spotify.find(play)
        if not track:
            missing.append(play)
            continue
        uri = track["uri"]
        if uri in existing or uri in to_add:
            continue
        to_add.append(uri)
        print(f"  + {play.artist} - {play.title}")

    if missing:
        print(f"Not found on Spotify ({len(missing)}):")
        for p in missing:
            print(f"  ? {p.artist} - {p.title}")

    if dry_run:
        print(f"Dry run: would add {len(to_add)} tracks")
    elif to_add:
        spotify.add(playlist_id, to_add)
        print(f"Added {len(to_add)} new tracks")
    else:
        print("No new tracks to add")
    return len(to_add)


def env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Missing environment variable {name}. In GitHub: Settings > Secrets and "
                 "variables > Actions > tab 'Secrets' > 'New repository secret' (not an "
                 "environment secret, variable, Codespaces or Dependabot secret).")
    return value


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("date", nargs="?", help="YYYY-MM-DD (default: yesterday, Amsterdam time)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    day = (dt.date.fromisoformat(args.date) if args.date
           else dt.datetime.now(AMSTERDAM).date() - dt.timedelta(days=1))
    stream = int(os.environ.get("KINK_STREAM") or 1)
    spotify = Spotify(env("SPOTIFY_CLIENT_ID"), env("SPOTIFY_CLIENT_SECRET"),
                      env("SPOTIFY_REFRESH_TOKEN"))
    sync(day, stream, spotify, env("SPOTIFY_PLAYLIST_ID"), args.dry_run)


if __name__ == "__main__":
    main()
