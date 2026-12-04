"""Add what radio stations played to one Spotify playlist per station.

Stations are listed in stations.json. Runs without third-party packages.
Environment variables:

    SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, SPOTIFY_REFRESH_TOKEN
    SPOTIFY_PLAYLIST_ID   (optional: existing playlist for stations with "playlist_id_env")

Usage:
    python radio_sync.py --mode daily              # stations with a day archive: yesterday
    python radio_sync.py --mode recent             # stations that only list recent plays
    python radio_sync.py --station kink 2026-12-01 # one station, one day
    python radio_sync.py --dry-run                 # show what would be added, change nothing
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

SPOTIFY_ACCOUNTS = "https://accounts.spotify.com/api/token"
SPOTIFY_API = "https://api.spotify.com/v1"
USER_AGENT = "kink-spotify-sync/1.0 (personal playlist tool)"
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
SEARCH_PAUSE = 1.0          # seconds between Spotify searches
MAX_SEARCHES = 150          # per run, shared fairly between stations; the rest waits for the next run (cache keeps progress)


# --------------------------------------------------------------------------- HTTP


class RateLimited(Exception):
    """Spotify asked us to wait longer than is sensible inside one run."""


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
            if e.code == 429:
                wait = int(e.headers.get("Retry-After") or 2 ** attempt)
                if wait > 30 or attempt >= retries:
                    raise RateLimited(f"rate limited for {wait}s on {url.split('?')[0]}") from None
                time.sleep(wait)
                continue
            if attempt < retries and e.code >= 500:
                time.sleep(2 ** attempt)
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
    spotify_uri: str = ""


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


def fetch_angrybytes(station: dict, day: dt.date) -> list[Play]:
    """KINK, CREAM and other sites built on the same platform (api.<site>/v2/played-tracks)."""
    params = {"date": day.isoformat(), "limit": 1000}
    if station.get("stream") is not None:
        params["stream"] = station["stream"]
    url = f"{station['api_base'].rstrip('/')}/v2/played-tracks?{urllib.parse.urlencode(params)}"
    return parse_kink(http("GET", url))


def http_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


_PAIR_RES = [
    re.compile(r'"artist"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"title"\s*:\s*"((?:[^"\\]|\\.)*)"'),
    re.compile(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"artist"\s*:\s*"((?:[^"\\]|\\.)*)"'),
]


def parse_played_html(html: str) -> list[tuple[str, str]]:
    """Pull (artist, title) pairs out of the data a Next.js page embeds for its track list."""
    text = html
    for _ in range(2):  # the embedded payload is JSON inside a JS string: undo one or two escapes
        text = text.replace('\\"', '"').replace("\\\\", "\\")
    pairs: list[tuple[str, str]] = []
    for i, rx in enumerate(_PAIR_RES):
        for m in rx.finditer(text):
            a, t = (m.group(1), m.group(2)) if i == 0 else (m.group(2), m.group(1))
            try:
                a, t = json.loads(f'"{a}"'), json.loads(f'"{t}"')
            except ValueError:
                pass
            pairs.append((a.strip(), t.strip()))
    return pairs


def fetch_angrybytes_html(station: dict, day: dt.date) -> list[Play]:
    """Sites like creamradio.nl whose API is not public: read the /gedraaid/<date> pages.

    A day page may show only part of the day, so the day-part pages are read too.
    """
    base = f"{station['site'].rstrip('/')}/gedraaid/{day.isoformat()}"
    plays: list[Play] = []
    seen: set[tuple[str, str]] = set()
    pages = 0
    for suffix in ("", "/nacht", "/ochtend", "/middag", "/avond"):
        try:
            html = http_text(base + suffix)
        except urllib.error.HTTPError as e:
            print(f"  {base + suffix}: HTTP {e.code}")
            continue
        pages += 1
        found = parse_played_html(html)
        if suffix == "" and not found:
            kw = {k: html.count(k) for k in ("__next_f", "__NEXT_DATA__", "artist", "title",
                                              "start_datetime", "track_images")}
            print(f"  No tracks recognised in {base} ({len(html)} bytes). Markers: {kw}")
            snippet = re.search(r".{0,200}track_images.{0,400}", html)
            if snippet:
                print("  Sample: " + snippet.group(0).replace("\n", " ")[:600])
        for artist, title in found:
            key = (normalize(artist), normalize(title))
            if artist and title and key not in seen:
                seen.add(key)
                plays.append(Play(artist, title))
    if not pages:
        raise RuntimeError(f"could not read any page under {base}")
    return plays


def spotify_uri_from_url(url: str | None) -> str:
    m = re.search(r"open\.spotify\.com/(?:intl-[a-z]+/)?track/([A-Za-z0-9]+)", url or "")
    return f"spotify:track:{m.group(1)}" if m else ""


def parse_npo(payload: dict) -> list[Play]:
    plays: list[Play] = []
    seen: set[tuple[str, str]] = set()
    for item in payload.get("data") or []:
        artist = (item.get("artist") or "").strip()
        title = (item.get("title") or "").strip()
        if not artist or not title:
            continue
        key = (normalize(artist), normalize(title))
        if key in seen:
            continue
        seen.add(key)
        plays.append(Play(artist, title, item.get("startdatetime") or "",
                          spotify_uri_from_url(item.get("spotify_url"))))
    plays.sort(key=lambda p: p.played_at)
    return plays


def fetch_npo(station: dict, day: dt.date | None) -> list[Play]:
    """NPO sites (3FM, Radio 2, ...) only list the last ~50 plays, so this runs every few hours."""
    return parse_npo(http("GET", station["url"]))


SOURCES = {"angrybytes": fetch_angrybytes, "angrybytes_html": fetch_angrybytes_html,
           "npo": fetch_npo}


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


# --------------------------------------------------------------------------- match cache


def play_key(artist: str, title: str) -> str:
    return f"{normalize(main_artist(artist))}|{normalize(title)}"


class MatchCache:
    """Remembers which Spotify track belongs to an artist+title, so each song is searched once.

    Songs that were not found are retried after RETRY_DAYS.
    """
    RETRY_DAYS = 14

    def __init__(self, path: str | None):
        self.path = path
        self.data: dict[str, dict] = {}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.data = json.load(f)
            except (OSError, ValueError):
                self.data = {}

    def get(self, play: Play) -> tuple[bool, str | None]:
        """(known, uri). known=False means: search for it."""
        hit = self.data.get(play_key(play.artist, play.title))
        if not hit:
            return False, None
        if hit.get("uri"):
            return True, hit["uri"]
        age = (dt.date.today() - dt.date.fromisoformat(hit.get("t", "2000-01-01"))).days
        return (age < self.RETRY_DAYS), None

    def put(self, artist: str, title: str, uri: str | None, overwrite: bool = True) -> None:
        key = play_key(artist, title)
        if not overwrite and key in self.data:
            return
        self.data[key] = {"uri": uri, "t": dt.date.today().isoformat()}

    def save(self) -> None:
        if not self.path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, sort_keys=True, indent=0)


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
        self.searches = 0
        self.blocked: RateLimited | None = None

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

    def playlist_uris(self, playlist_id: str, cache: "MatchCache | None" = None) -> set[str]:
        uris: set[str] = set()
        page = self._playlist_items("GET", playlist_id, params={"limit": 50, "offset": 0})
        while True:
            for it in page.get("items", []):
                obj = it.get("item") or it.get("track") or {}
                if obj.get("uri"):
                    uris.add(obj["uri"])
                    if cache is not None and obj.get("name") and obj.get("artists"):
                        cache.put(obj["artists"][0].get("name", ""), obj["name"], obj["uri"],
                                  overwrite=False)
            nxt = page.get("next")
            if not nxt:
                return uris
            page = self.call("GET", nxt)

    def add(self, playlist_id: str, uris: list[str]) -> None:
        for i in range(0, len(uris), 100):
            self._playlist_items("POST", playlist_id, body={"uris": uris[i:i + 100]})

    def playlist_by_name(self, name: str, create: bool) -> str | None:
        page = self.call("GET", "/me/playlists", params={"limit": 50})
        me = None
        while True:
            for pl in page.get("items", []):
                if pl and pl.get("name") == name:
                    if me is None:
                        me = self.call("GET", "/me")["id"]
                    if (pl.get("owner") or {}).get("id") == me:
                        return pl["id"]
            if not page.get("next"):
                break
            page = self.call("GET", page["next"])
        if not create:
            return None
        details = {"name": name, "public": False,
                   "description": "Automatisch gevuld met wat de zender draaide, zonder gepraat."}
        try:
            pl = self.call("POST", "/me/playlists", body=details)
        except HttpError:
            me = me or self.call("GET", "/me")["id"]
            pl = self.call("POST", f"/users/{me}/playlists", body=details)
        print(f"Created playlist '{name}': {pl.get('external_urls', {}).get('spotify', pl['id'])}")
        return pl["id"]

    def find(self, play: Play) -> dict | None:
        if self.blocked:
            raise self.blocked
        try:
            return self._find(play)
        except RateLimited as e:
            self.blocked = e  # don't keep poking Spotify for the rest of this run
            raise

    def _find(self, play: Play) -> dict | None:
        title, artist = clean_query(play.title), clean_query(play.artist)
        queries = list(dict.fromkeys([
            f'track:"{title}" artist:"{artist}"',
            f'track:"{title}" artist:"{main_artist(artist)}"',
            f"{main_artist(artist)} {title}",
        ]))
        for q in queries:
            self.searches += 1
            time.sleep(SEARCH_PAUSE)
            res = self.call("GET", "/search", params={"q": q, "type": "track", "limit": 10,
                                                      "market": "NL"})
            items = (res.get("tracks") or {}).get("items") or []
            ranked = sorted(((score(play, t), -i, t) for i, t in enumerate(items)),
                            key=lambda x: (x[0], x[1]), reverse=True)
            if ranked and ranked[0][0] > 0:
                return ranked[0][2]
        return None


# --------------------------------------------------------------------------- main


def sync(station: dict, day: dt.date | None, spotify: Spotify, playlist_id: str | None,
         dry_run: bool, cache: MatchCache | None = None, budget: int | None = None) -> int:
    cache = cache or MatchCache(None)
    budget = MAX_SEARCHES if budget is None else budget
    start_searches = spotify.searches
    plays = SOURCES[station["source"]](station, day)
    when = f" on {day}" if day else " (recent plays)"
    print(f"{station['name']}{when}: {len(plays)} unique tracks")
    if not plays:
        print("Nothing found. Stopping for this station.")
        return 0

    existing = spotify.playlist_uris(playlist_id, cache) if playlist_id else set()
    print(f"Playlist already holds {len(existing)} tracks")

    to_add: list[str] = []
    missing: list[Play] = []
    postponed = 0
    stopped: Exception | None = None
    for play in plays:
        uri = play.spotify_uri
        if not uri:
            known, uri = cache.get(play)
            if not known:
                if stopped or spotify.searches - start_searches >= budget:
                    postponed += 1
                    continue
                try:
                    track = spotify.find(play)
                except RateLimited as e:
                    stopped = e
                    postponed += 1
                    continue
                uri = track["uri"] if track else None
                cache.put(play.artist, play.title, uri)
            if not uri:
                missing.append(play)
                continue
        if uri in existing or uri in to_add:
            continue
        to_add.append(uri)
        print(f"  + {play.artist} - {play.title}")

    if missing:
        print(f"Not found on Spotify ({len(missing)}):")
        for p in missing:
            print(f"  ? {p.artist} - {p.title}")
    if postponed:
        why = f"Spotify {stopped}" if stopped else f"search limit of {budget} for this station this run"
        print(f"Postponed {postponed} tracks to the next run ({why})")

    if dry_run:
        print(f"Dry run: would add {len(to_add)} tracks")
    elif to_add:
        spotify.add(playlist_id, to_add)
        print(f"Added {len(to_add)} new tracks")
    else:
        print("No new tracks to add")
    return len(to_add)


def env(name: str, required: bool = True) -> str:
    value = os.environ.get(name, "").strip()
    if not value and required:
        sys.exit(f"Missing environment variable {name}. In GitHub: Settings > Secrets and "
                 "variables > Actions > tab 'Secrets' > 'New repository secret' (not an "
                 "environment secret, variable, Codespaces or Dependabot secret).")
    return value


def load_stations(path: str = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                           "stations.json")) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)["stations"]


def resolve_playlist(station: dict, spotify: Spotify, dry_run: bool) -> str | None:
    env_name = station.get("playlist_id_env")
    if env_name and env(env_name, required=False):
        return env(env_name)
    return spotify.playlist_by_name(station["playlist"], create=not dry_run)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("date", nargs="?", help="YYYY-MM-DD for daily stations (default: yesterday)")
    ap.add_argument("--mode", choices=["daily", "recent", "all"], default="all")
    ap.add_argument("--station", help="only this station key from stations.json")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    stations = [s for s in load_stations() if s.get("enabled", True)]
    if args.station:
        stations = [s for s in stations if s["key"] == args.station]
        if not stations:
            sys.exit(f"Unknown station '{args.station}'")
    elif args.mode != "all":
        stations = [s for s in stations if s["mode"] == args.mode]

    if args.date:
        days = [dt.date.fromisoformat(args.date)]
    else:  # today so far first (fresh music), then yesterday to catch up what was missed
        today = dt.datetime.now(AMSTERDAM).date()
        days = [today, today - dt.timedelta(days=1)]
    spotify = Spotify(env("SPOTIFY_CLIENT_ID"), env("SPOTIFY_CLIENT_SECRET"),
                      env("SPOTIFY_REFRESH_TOKEN"))

    cache = MatchCache(os.environ.get("MATCH_CACHE") or ".cache/matches.json")
    print(f"Match cache: {len(cache.data)} known songs")
    # Stations that only list recent plays go first: what they don't get now is gone later.
    stations.sort(key=lambda st: st["mode"] != "recent")
    failed = []
    for i, station in enumerate(stations):
        print(f"\n=== {station['name']} -> '{station['playlist']}' ===")
        try:
            playlist_id = resolve_playlist(station, spotify, args.dry_run)
            for day in (days if station["mode"] == "daily" else [None]):
                # share what is left of the search budget fairly over the remaining stations
                budget = max(0, MAX_SEARCHES - spotify.searches) // (len(stations) - i)
                if station["mode"] == "daily" and len(days) > 1 and day == days[0]:
                    budget = max(1, budget // 2)
                sync(station, day, spotify, playlist_id, args.dry_run, cache, budget)
        except Exception as e:  # keep going with the other stations
            print(f"FAILED: {e}")
            failed.append(station["key"])
        finally:
            cache.save()
    print(f"\nSpotify searches this run: {spotify.searches}")
    if failed:
        sys.exit(f"\nFailed stations: {', '.join(failed)}")


if __name__ == "__main__":
    main()
