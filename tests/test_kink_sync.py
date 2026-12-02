import datetime as dt
import unittest
from unittest import mock

import kink_sync as ks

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
    def __init__(self, existing, catalog):
        self.existing = set(existing)
        self.catalog = catalog
        self.added = []

    def playlist_uris(self, _):
        return set(self.existing)

    def find(self, play):
        return self.catalog.get(play.title)

    def add(self, _, uris):
        self.added.extend(uris)


class SyncTests(unittest.TestCase):
    def run_sync(self, existing, catalog, dry_run=False):
        fake = FakeSpotify(existing, catalog)
        with mock.patch.object(ks, "http", return_value=KINK_SAMPLE):
            n = ks.sync(dt.date(2026, 12, 1), 1, fake, "pl", dry_run)
        return n, fake

    def test_adds_only_new_tracks(self):
        catalog = {"Glory Days": sp_track("Glory Days", "Bruce Springsteen", "spotify:track:gd"),
                   "505": sp_track("505", "Arctic Monkeys", "spotify:track:505")}
        n, fake = self.run_sync({"spotify:track:gd"}, catalog)
        self.assertEqual(n, 1)
        self.assertEqual(fake.added, ["spotify:track:505"])

    def test_missing_and_dry_run(self):
        catalog = {"505": sp_track("505", "Arctic Monkeys", "spotify:track:505")}
        n, fake = self.run_sync(set(), catalog, dry_run=True)
        self.assertEqual(n, 1)
        self.assertEqual(fake.added, [])


class SpotifyClientTests(unittest.TestCase):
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
