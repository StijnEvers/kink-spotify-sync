import datetime as dt
import unittest
from unittest import mock

import radio_sync as ks

ks.SEARCH_PAUSE = 0

KINK_SAMPLE = {
    "data": [
        {"start_datetime": "2026-12-01T09:04:00+01:00",
         "track": {"data": {"artist": "Arctic Monkeys", "title": "505"}}},
        {"start_datetime": "2026-12-01T08:00:00+01:00",
         "track": {"data": {"artist": "Bruce Springsteen", "title": "Glory Days"}}},
        {"start_datetime": "2026-12-01T15:30:00+01:00",
         "track": {"data": {"artist": "Arctic Monkeys", "title": "505"}}},  # repeat
        {"start_datetime": "2026-12-01T10:00:00+01:00", "track": {"data": {"artist": "", "title": "Jingle"}}},
        {"start_datetime": "2026-12-01T11:00:00+01:00", "track": None},
    ]
}


def sp_track(name, artist, uri):
    return {"name": name, "artists": [{"name": artist}], "uri": uri}


class ParseTests(unittest.TestCase):
    def test_parse_dedupes_sorts_and_skips_incomplete(self):
        plays = ks.parse_kink(KINK_SAMPLE)
        self.assertEqual([(p.artist, p.title) for p in plays],
                         [("Bruce Springsteen", "Glory Days"), ("Arctic Monkeys", "505")])


class MatchTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(ks.normalize("Glory Days - 2015 Remaster"), "glory days")
        self.assertEqual(ks.normalize("Héroes (feat. X)"), "heroes")

    def test_main_artist(self):
        self.assertEqual(ks.main_artist("Queens of the Stone Age"), "Queens of the Stone Age")
        self.assertEqual(ks.main_artist("David Guetta feat. Sia"), "David Guetta")
        self.assertEqual(ks.main_artist("Simon & Garfunkel"), "Simon")

    def test_score_prefers_studio_version(self):
        play = ks.Play("Bruce Springsteen", "Glory Days")
        studio = sp_track("Glory Days", "Bruce Springsteen", "a")
        live = sp_track("Glory Days - Live", "Bruce Springsteen", "b")
        other = sp_track("Glory Days", "Someone Else", "c")
        self.assertGreater(ks.score(play, studio), ks.score(play, live))
        self.assertEqual(ks.score(play, other), 0)


class FuzzyMatchTests(unittest.TestCase):
    def test_misses_from_first_real_run(self):
        cases = [
            (("Marilyn Manson", "Dope Show"), ("The Dope Show", "Marilyn Manson")),
            (("Guns N' Roses", "Sweet Child of Mine"), ("Sweet Child O' Mine", "Guns N' Roses")),
            (("Garbage", "I Think I\u2019m Paranoid"), ("I Think I'm Paranoid", "Garbage")),
            (("Franz Ferdinand", "Matin\u00e9e"), ("The Dark Of The Matin\u00e9e", "Franz Ferdinand")),
        ]
        for (artist, title), (name, sp_artist) in cases:
            self.assertGreater(ks.score(ks.Play(artist, title), sp_track(name, sp_artist, "u")), 0, title)

    def test_unrelated_title_still_rejected(self):
        self.assertEqual(ks.score(ks.Play("Blur", "Universal"), sp_track("Song 2", "Blur", "u")), 0)

    def test_clean_query(self):
        self.assertEqual(ks.clean_query("How Dare You (live @ KINK)"), "How Dare You")
        self.assertEqual(ks.clean_query("Who\u2019s That"), "Who's That")


class FakeSpotify:
    def __init__(self, existing, catalog, rate_limit_after=None):
        self.existing = set(existing)
        self.catalog = catalog
        self.added = []
        self.searches = 0
        self.rate_limit_after = rate_limit_after

    def playlist_uris(self, _, cache=None):
        return set(self.existing)

    def find(self, play):
        if self.rate_limit_after is not None and self.searches >= self.rate_limit_after:
            raise ks.RateLimited("rate limited for 3600s")
        self.searches += 1
        return self.catalog.get(play.title)

    def add(self, _, uris):
        self.added.extend(uris)


KINK_STATION = {"key": "kink", "name": "KINK", "playlist": "K", "source": "angrybytes",
                "api_base": "https://api.kink.nl", "stream": 1, "mode": "daily"}
NPO_STATION = {"key": "3fm", "name": "3FM", "playlist": "3", "source": "npo",
               "url": "https://www.npo3fm.nl/api/tracks", "mode": "recent"}
NPO_SAMPLE = {"success": True, "data": [
    {"artist": "My Baby", "title": "Jump", "startdatetime": "2026-12-02T15:22:05"},
    {"artist": "Eric Prydz", "title": "Call On Me", "startdatetime": "2026-12-02T15:15:16",
     "spotify_url": "https://open.spotify.com/track/1xNcBAoUw8Hz6LqK2jt4Ff"},
]}


class SyncTests(unittest.TestCase):
    def run_sync(self, station, payload, existing, catalog, dry_run=False):
        fake = FakeSpotify(existing, catalog)
        with mock.patch.object(ks, "http", return_value=payload) as h:
            n = ks.sync(station, dt.date(2026, 12, 1) if station["mode"] == "daily" else None,
                        fake, "pl", dry_run)
        return n, fake, h

    def test_adds_only_new_tracks(self):
        catalog = {"Glory Days": sp_track("Glory Days", "Bruce Springsteen", "spotify:track:gd"),
                   "505": sp_track("505", "Arctic Monkeys", "spotify:track:505")}
        n, fake, h = self.run_sync(KINK_STATION, KINK_SAMPLE, {"spotify:track:gd"}, catalog)
        self.assertEqual(n, 1)
        self.assertEqual(fake.added, ["spotify:track:505"])
        url = h.call_args[0][1]
        self.assertIn("api.kink.nl/v2/played-tracks", url)
        self.assertIn("stream=1", url)
        self.assertIn("date=2026-12-01", url)

    def test_missing_and_dry_run(self):
        catalog = {"505": sp_track("505", "Arctic Monkeys", "spotify:track:505")}
        n, fake, _ = self.run_sync(KINK_STATION, KINK_SAMPLE, set(), catalog, dry_run=True)
        self.assertEqual(n, 1)
        self.assertEqual(fake.added, [])

    def test_stream_omitted_when_null(self):
        station = dict(KINK_STATION, api_base="https://api.creamradio.nl", stream=None)
        _, _, h = self.run_sync(station, KINK_SAMPLE, set(), {})
        self.assertNotIn("stream=", h.call_args[0][1])

    def test_npo_uses_spotify_url_when_present(self):
        catalog = {"Jump": sp_track("Jump", "My Baby", "spotify:track:jump")}
        n, fake, _ = self.run_sync(NPO_STATION, NPO_SAMPLE, set(), catalog)
        self.assertEqual(fake.added, ["spotify:track:1xNcBAoUw8Hz6LqK2jt4Ff", "spotify:track:jump"])


class HtmlSourceTests(unittest.TestCase):
    def test_parse_rsc_escaped_payload(self):
        html = ('<script>self.__next_f.push([1,"{\\"start_datetime\\":\\"2026-08-20T23:56:00\\",'
                '\\"track\\":{\\"data\\":{\\"artist\\":\\"Donny Hathaway\\",'
                '\\"title\\":\\"A Song For You\\"}}}"])</script>'
                '<script>{"title":"Daydreaming","artist":"Harry Styles"}</script>')
        self.assertEqual(ks.parse_played_html(html),
                         [("Donny Hathaway", "A Song For You"), ("Harry Styles", "Daydreaming")])

    def test_fetch_reads_day_parts_and_dedupes(self):
        page = '{"artist":"Queen","title":"It\\u0027s A Hard Life"}'
        with mock.patch.object(ks, "http_text", return_value=page) as h:
            plays = ks.fetch_angrybytes_html({"site": "https://creamradio.nl"}, dt.date(2026, 12, 1))
        self.assertEqual([(p.artist, p.title) for p in plays], [("Queen", "It's A Hard Life")])
        self.assertEqual(h.call_count, 5)
        self.assertEqual(h.call_args_list[0][0][0], "https://creamradio.nl/gedraaid/2026-12-01")


class CacheTests(unittest.TestCase):
    def test_cache_avoids_second_search_and_remembers_misses(self):
        import os, tempfile
        catalog = {"505": sp_track("505", "Arctic Monkeys", "spotify:track:505")}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "m.json")
            cache = ks.MatchCache(path)
            fake = FakeSpotify(set(), catalog)
            with mock.patch.object(ks, "http", return_value=KINK_SAMPLE):
                ks.sync(KINK_STATION, dt.date(2026, 12, 1), fake, "pl", True, cache)
            self.assertEqual(fake.searches, 2)
            cache.save()
            cache2 = ks.MatchCache(path)
            fake2 = FakeSpotify(set(), catalog)
            with mock.patch.object(ks, "http", return_value=KINK_SAMPLE):
                n = ks.sync(KINK_STATION, dt.date(2026, 12, 1), fake2, "pl", False, cache2)
            self.assertEqual(fake2.searches, 0)
            self.assertEqual(fake2.added, ["spotify:track:505"])
            self.assertEqual(n, 1)

    def test_station_budget_limits_searches(self):
        catalog = {"Glory Days": sp_track("Glory Days", "Bruce Springsteen", "spotify:track:gd"),
                   "505": sp_track("505", "Arctic Monkeys", "spotify:track:505")}
        fake = FakeSpotify(set(), catalog)
        with mock.patch.object(ks, "http", return_value=KINK_SAMPLE):
            ks.sync(KINK_STATION, dt.date(2026, 12, 1), fake, "pl", False, ks.MatchCache(None), 1)
        self.assertEqual(fake.searches, 1)
        self.assertEqual(fake.added, ["spotify:track:gd"])

    def test_rate_limit_still_adds_what_was_found(self):
        catalog = {"Glory Days": sp_track("Glory Days", "Bruce Springsteen", "spotify:track:gd")}
        fake = FakeSpotify(set(), catalog, rate_limit_after=1)
        with mock.patch.object(ks, "http", return_value=KINK_SAMPLE):
            n = ks.sync(KINK_STATION, dt.date(2026, 12, 1), fake, "pl", False, ks.MatchCache(None))
        self.assertEqual(fake.added, ["spotify:track:gd"])
        self.assertEqual(n, 1)

    def test_http_raises_rate_limited_on_long_retry_after(self):
        import io, urllib.error
        err = urllib.error.HTTPError("https://api.spotify.com/v1/search", 429, "Too many",
                                     {"Retry-After": "3600"}, io.BytesIO(b"{}"))
        with mock.patch.object(ks.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(ks.RateLimited):
                ks.http("GET", "https://api.spotify.com/v1/search?q=x")


class StationsFileTests(unittest.TestCase):
    def test_stations_json_is_valid(self):
        stations = ks.load_stations()
        keys = [s["key"] for s in stations]
        self.assertEqual(len(keys), len(set(keys)))
        for s in stations:
            self.assertIn(s["source"], ks.SOURCES)
            self.assertIn(s["mode"], ("daily", "recent"))
            self.assertTrue(s["playlist"])


class SpotifyClientTests(unittest.TestCase):
    def test_playlist_by_name_finds_own_or_creates(self):
        responses = [{"access_token": "t"},
                     {"items": [{"id": "p1", "name": "CREAM zonder gepraat", "owner": {"id": "someone"}},
                                {"id": "p2", "name": "CREAM zonder gepraat", "owner": {"id": "me"}}],
                      "next": None},
                     {"id": "me"}]
        sp, calls, fake_http = self.make(responses)
        with mock.patch.object(ks, "http", side_effect=fake_http):
            self.assertEqual(sp.playlist_by_name("CREAM zonder gepraat", create=True), "p2")
        responses += [{"items": [], "next": None}, {"id": "new", "external_urls": {}}]
        with mock.patch.object(ks, "http", side_effect=fake_http):
            self.assertEqual(sp.playlist_by_name("3FM zonder gepraat", create=True), "new")
        self.assertEqual(calls[-1], ("POST", "https://api.spotify.com/v1/me/playlists"))

    def make(self, responses):
        calls = []

        def fake_http(method, url, **kw):
            calls.append((method, url))
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        with mock.patch.object(ks, "http", side_effect=fake_http):
            sp = ks.Spotify("id", "secret", "refresh")
        return sp, calls, fake_http

    def test_playlist_falls_back_to_tracks_and_pages(self):
        responses = [{"access_token": "t"},
                     ks.HttpError(404, "", "x"),
                     {"items": [{"track": {"uri": "u1"}}], "next": "https://api.spotify.com/next"},
                     {"items": [{"item": {"uri": "u2"}}], "next": None}]
        sp, calls, fake_http = self.make(responses)
        with mock.patch.object(ks, "http", side_effect=fake_http):
            uris = sp.playlist_uris("pl")
        self.assertEqual(uris, {"u1", "u2"})
        self.assertIn("/playlists/pl/tracks", calls[2][1])

    def test_rate_limit_blocks_rest_of_run(self):
        responses = [{"access_token": "t"}, ks.RateLimited("rate limited for 9999s")]
        sp, calls, fake_http = self.make(responses)
        with mock.patch.object(ks, "http", side_effect=fake_http):
            with self.assertRaises(ks.RateLimited):
                sp.find(ks.Play("A", "B"))
            with self.assertRaises(ks.RateLimited):
                sp.find(ks.Play("C", "D"))
        self.assertEqual(len(calls), 2)  # token + one search; the second find never hit Spotify

    def test_find_uses_fallback_query(self):
        responses = [{"access_token": "t"},
                     {"tracks": {"items": []}},
                     {"tracks": {"items": []}},
                     {"tracks": {"items": [sp_track("Titanium", "David Guetta", "u")]}}]
        sp, calls, fake_http = self.make(responses)
        with mock.patch.object(ks, "http", side_effect=fake_http):
            t = sp.find(ks.Play("David Guetta feat. Sia", "Titanium"))
        self.assertEqual(t["uri"], "u")


if __name__ == "__main__":
    unittest.main()
