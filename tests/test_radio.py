"""The radio: what the services are asked, and what each knob does."""

import json
import re
import statistics
import sys
import threading
import types
from types import SimpleNamespace

import pytest

from reckonerr import cli, config, gather, radio, servers, sound, tools
from reckonerr.gather import NotFound, artist_key, credited, is_it, title_key
from reckonerr.sources import Entry
from reckonerr.state import State
from reckonerr.util import HttpError

START = "Example Band - Night Drive"
M = "aaaaaaaa-0000-0000-0000-0000000000{:02d}"


# -- names -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("Night Drive (feat. Someone)", "Night Drive", True),
        ("Night Drive - 2011 Remaster", "night drive", True),
        ("Night Drive (Remastered)", "Night Drive ft. Someone", True),
        ("Night Drive (Live)", "Night Drive", False),
        ("Night Drive (Example Remix)", "Night Drive", False),
        ("Night Drive - Live at Home", "Night Drive", False),
        ("(I Can't Get) No Example", "No Example", False),
        ("Übermut", "Ubermut", True),
        ("夜", "昼", False),
    ],
)
def test_titles(one, other, same):
    assert (title_key(one) == title_key(other)) is same


def test_credits():
    assert credited("The Example Band & Someone feat. Third") >= {"example band", "someone", "third"}
    assert artist_key("The The") == "the" and artist_key("The Example Band") == artist_key("Example Band")
    assert is_it("Example Band", "Night Drive", "Example Band, Someone", "Night Drive (feat. Someone)")
    assert not is_it("Example Band", "Night Drive", "Example Band", "Night Drive (Live)")
    assert radio.version_of("Live Forever") == set() and radio.version_of("X (Live at Y)") == {"live"}


# -- the gatherers, against answers shaped like the real ones --------------------------------------


class Web:
    """Deezer and ListenBrainz: a town of artists, each related to the next ones."""

    def __init__(self, monkeypatch):
        self.asked, self.broken, self.partners = [], {}, []
        monkeypatch.setattr(gather, "http_json", self)
        monkeypatch.setattr(gather, "PAUSE_S", dict.fromkeys(gather.PAUSE_S, 0) | {"labs": 0})
        monkeypatch.setattr(gather, "_last", {})
        monkeypatch.setattr(gather.time, "sleep", lambda s: None)

    def __call__(self, method, url, *, params=None, body=None, headers=None, timeout=None, retries=2):
        self.asked.append((url, params, headers))
        for part, broken in self.broken.items():
            if part in url:
                what = broken.pop(0) if isinstance(broken, list) and broken else broken
                if isinstance(what, Exception):
                    raise what
                return what
        if "deezer" in url:
            return self.deezer(url.removeprefix(gather.DEEZER + "/"), params)
        if "musicbrainz.org" in url:
            return {"artists": [{"id": M.format(0), "name": "Example Band"}]}
        if "lb-radio" in url:
            first = {"easy": 1, "medium": 13, "hard": 25}[params["mode"]]
            who = [0, *range(first, first + 12)]
            return {M.format(n): [{"recording_mbid": M.format(99), "similar_artist_name": self.name(n)}] for n in who}
        if "top-recordings-for-artist" in url:
            n = int(url[-2:])
            rows = [{"recording_mbid": M.format(i), "recording_name": f"Song {i:02d}", "artist_name": self.name(n),
                     "length": 200_000} for i in range(40)]  # fmt: skip
            return [rows[0], {**rows[1], "recording_name": "Song 00 (Remastered)"}, {"artist_name": None}, *rows[1:]]
        if url.endswith("/metadata/recording/"):
            who = {"artists": [{"artist_mbid": M.format(0), "name": "Example Band"}]}
            return {m: {"artist": who} for m in body["recording_mbids"]}
        raise AssertionError(url)

    @staticmethod
    def name(n):
        return "Example Band" if n == 0 else f"Artist {n:02d}"

    def deezer(self, path, q):
        def artist(n):
            return {"id": n, "name": self.name(n)}

        if path.startswith("track/"):
            return {"id": 7, "contributors": [artist(n) for n in [0, *self.partners]]}
        if path == "search":
            other = {"title": "Night Drive (Live)", "artist": artist(0)}
            return {"data": [other, {"id": 7, "title": "Night Drive", "artist": artist(0)}]}
        if path == "search/artist":
            return {"data": [artist(3), artist(0)]}
        _, n, what = path.split("/")
        n = int(n)
        if what == "related":
            return {"data": [artist(i) for i in range(n + 1, n + 1 + q["limit"])]}
        return {"data": [{"title": f"Song {i:02d}", "artist": artist(n), "duration": 200, "album": {"title": "A"}}
                         for i in range(q["limit"])]}  # fmt: skip


@pytest.fixture
def web(monkeypatch):
    return Web(monkeypatch)


def asked(depth=1, **kw):
    return {"interface": 1, "artist": "Example Band", "title": "Night Drive", "mbid": None, "depth": depth,
            "listenbrainz_url": "https://lb", "listenbrainz_token": "", **kw}  # fmt: skip


def test_deezer(web):
    a = gather.deezer(asked())
    assert a["matched"] == "Example Band - Night Drive" and a["notes"] == []
    assert [x["name"] for x in a["artists"][:2]] == ["Artist 01", "Artist 02"] and len(a["artists"]) == 20
    assert len(a["songs"]) == 21 * gather.KNOWN and a["songs"][0]["place"] == 0 and a["songs"][0]["named"] is None
    far = gather.deezer(asked(2))
    assert {x["hop"] for x in far["artists"]} == {1, 2} and len(far["artists"]) == 25


def test_deezer_with_a_song_it_doesnt_have(web):
    a = gather.deezer(asked(title="Unknown"))
    assert a["matched"] == "Example Band (the artist only)" and a["artists"]
    with pytest.raises(NotFound):
        gather.deezer(asked(artist="Nobody"))


def test_deezer_too_busy_or_half_broken(web):
    web.broken["deezer"] = {"error": {"code": 4, "message": "Quota limit exceeded"}}  # said with a 200
    with pytest.raises(ValueError, match="Quota"):
        gather.deezer(asked())
    assert len(web.asked) == 3
    web.broken = {"/top": OSError("x")}
    web.asked.clear()
    a = gather.deezer(asked())
    assert a["songs"] == [] and "21 artists' songs" in a["notes"][0]
    assert sum("/top" in u for u, _, _ in web.asked) == gather.BROKEN  # it isn't pestered on


def test_listenbrainz(web):
    a = gather.listenbrainz(asked(listenbrainz_token="tok"))
    assert [x["name"] for x in a["artists"]] == [f"Artist {n:02d}" for n in range(1, 25)]
    own = [x for x in a["songs"] if x["by"] == "Example Band"]
    assert [x["title"] for x in own[:3]] == ["Song 00", "Song 01", "Song 02"] and len(own) == gather.KNOWN
    assert own[0]["length"] == 200 and own[0]["ids"]["mbid"] and own[1]["place"] == 1
    assert any("musicbrainz.org" in u for u, _, _ in web.asked)
    assert all((h or {}).get("Authorization") == "Token tok" for u, _, h in web.asked if u.startswith("https://lb"))
    assert not any((h or {}).get("Authorization") for u, _, h in web.asked if "musicbrainz" in u)
    web.asked.clear()
    gather.listenbrainz(asked(mbid=M.format(0)))  # with the song's ID, MusicBrainz isn't needed
    assert not any("musicbrainz.org" in u for u, _, _ in web.asked)
    assert {x["hop"] for x in gather.listenbrainz(asked(2))["artists"]} == {1, 2}


@pytest.fixture
def youtube(monkeypatch):
    class YTMusic:
        hits = [{"videoId": "v0", "title": "Night Drive", "artists": [{"name": "Example Band", "id": "c0"}]}]  # noqa: RUF012
        page = {  # noqa: RUF012
            "related": {"results": [{"title": "Artist 01"}, {"title": "Artist 40"}]},
            "songs": {"results": [{"title": "Night Drive", "artists": [{"name": "Example Band"}]}]},
        }

        lists = {  # noqa: RUF012
            "v0": [("Example Band", "Night Drive", "v0"), ("Artist 05", "Song 01", "v1"),
                   ("Artist 02", "Song 02", "v2"),
                   ("Artist 05", "Song 09", "v9")],
            "v1": [("Artist 05", "Song 01", "v1"), ("Example Band", "Night Drive", "v0"),
                   ("Artist 02", "Song 02", "v2"),
                   ("Artist 41", "New One", "v3"), ("Artist 42", "Once", "v4")],
            "v2": [("Artist 02", "Song 02", "v2"), ("Artist 41", "New One", "v3")],
        }  # fmt: skip

        def search(self, q, filter, limit):  # noqa: A002
            return self.hits if filter == "songs" else []

        def get_watch_playlist(self, videoId, radio, limit):  # noqa: N803
            rows = self.lists.get(videoId, [])
            return {"tracks": [{"title": t, "videoId": v, "length": "3:20", "artists": [{"name": a}, {"name": "Guest"}],
                                "album": None} for a, t, v in rows] + [{"title": None, "artists": None}]}  # fmt: skip

        def get_artist(self, channel):
            if isinstance(self.page, Exception):
                raise self.page
            return self.page

    monkeypatch.setitem(sys.modules, "ytmusicapi", types.SimpleNamespace(YTMusic=YTMusic))
    return YTMusic


def test_youtube(youtube):
    a = gather.youtube(asked())
    assert [x["name"] for x in a["artists"]] == ["Artist 01", "Artist 05", "Artist 40", "Artist 02", "Artist 41"]
    said = {x["title"]: (x["named"], x["echoes"]) for x in a["songs"]}
    # what follows Song 01 and Song 02 is read too: what comes back in both counts, even new
    assert said == {
        "Song 01": (1, 0),
        "Song 02": (2, 0.5),
        "Song 09": (3, 0),
        "New One": (None, 1),
        "Night Drive": (None, None),
    }
    s = a["songs"][0]
    assert (s["artist"], s["by"], s["title"], s["length"], s["named"]) == (
        "Artist 05, Guest",
        "Artist 05",
        "Song 01",
        200,
        1,
    )
    youtube.page = KeyError("changed again")
    a = gather.youtube(asked())
    assert len(a["artists"]) == 3 and "KeyError" in a["notes"][0]
    youtube.hits = []
    with pytest.raises(NotFound):
        gather.youtube(asked())


def test_without_the_youtube_library(monkeypatch):
    monkeypatch.setitem(sys.modules, "ytmusicapi", None)
    with pytest.raises(RuntimeError, match="isn't installed"):
        gather.youtube(asked())


def test_a_gatherers_odd_songs_are_left_out():
    good = gather.song("A", "T")
    bad = [None, {}, good | {"title": 5}, good | {"by": " "}, good | {"named": "1"}, good | {"place": -1}]
    a = {"interface": 1, "matched": 5, "artists": [{"name": "A", "hop": 9}, {"name": None}, 3], "songs": [*bad, good],
         "notes": ["x", 5]}  # fmt: skip
    got = tools.checked_gathering(tools.GATHERERS["deezer"], a)
    assert (
        len(got["songs"]) == 1 and got["artists"] == [{"name": "A", "hop": 1, "place": None}] and got["notes"] == ["x"]
    )
    assert got["songs"][0]["ids"] == {} and got["matched"] is None
    for broken in (None, [], {}, {**a, "interface": 2}, {**a, "songs": None}, {**a, "notes": object()}):
        with pytest.raises(ValueError, match="can't be used"):
            tools.checked_gathering(tools.GATHERERS["deezer"], broken)


# -- the engine ------------------------------------------------------------------------------------


def town(owned=()):
    """Thirty artists, 01 the closest; Deezer knows them all, YouTube Music every other one."""
    names = [f"Artist {n:02d}" for n in range(1, 31)]
    deezer = gather.answer("x", [{"name": n, "hop": 1} for n in names], [
        gather.song(n, f"Song {n[-2:]}-{i:02d}", place=i, of=20)
        for n in ["Example Band", *names] for i in range(20)])  # fmt: skip
    youtube = gather.answer("x", [{"name": n, "hop": 1} for n in names[::2]], [
        gather.song(n, f"Song {n[-2:]}-03", named=i) for i, n in enumerate(names[::2])])  # fmt: skip
    artists, songs = radio.pool(Entry(1, "Example Band", "Night Drive"), {"deezer": deezer, "youtube": youtube})
    for key, s in songs.items():
        if key[0] in owned:
            s.owned = {"server_song_id": s.title, "rating": 0, "starred": 0, "plays": 0}
    return radio.Prepared(
        [Entry(1, "Example Band", "Night Drive")], [None], artists, songs, ["deezer", "youtube"], [], [artists]
    )


def play(p=None, seed=1, **knobs):
    p = p or town()
    songs, notes = radio.play(p, radio.Settings(**knobs), seed)
    return p, songs, notes


def mean(what, seeds=range(12), prepared=town, **knobs):
    values = []
    for seed in seeds:
        p, songs, _ = play(prepared(), seed, **knobs)
        values += [what(p, s) for s in songs]
    return statistics.mean(values)


def far(p, s):
    return p.artists[s.by].far


def rising(values, least):
    assert all(b - a > least for a, b in zip(values, values[1:], strict=False)), values


def test_a_plain_run():
    _, songs, notes = play()
    assert len(songs) == 24 and notes == []
    count = {}
    for s in songs:
        count[s.by] = count.get(s.by, 0) + 1
    assert count.pop("example band", 0) <= 2 and max(count.values()) <= 2  # the starting song is the third
    assert len({(s.by, s.title) for s in songs}) == 24
    for a, b in zip(songs, songs[1:], strict=False):
        assert a.by != b.by


def test_the_same_luck_gives_the_same_songs():
    def titles(p, seed):
        return [s.title for s in play(p, seed)[1]]

    assert titles(town(), 5) == titles(town(), 5) != titles(town(), 6)
    shuffled = town()
    shuffled.songs = dict(reversed(shuffled.songs.items()))
    assert titles(shuffled, 5) == titles(town(), 5)
    again = town()
    play(again, 9, distance=90)  # one preparation can be played over and over
    assert titles(again, 5) == titles(town(), 5)


def test_each_knob_does_what_it_says():
    rising([mean(far, distance=d) for d in (0, 20, 40, 65, 100)], 0.02)
    rising([mean(lambda p, s: s.known, familiarity=f) for f in (0, 50, 100)], 0.1)
    rising([mean(lambda p, s: bool(s.named), weight_named=w, distance=100) for w in (0, 100)], 0.05)
    rising([mean(lambda p, s: len(p.artists[s.by].places) == 2, agreement=a, distance=20, artist_only=100)
            for a in (0, 100)], 0.05)  # fmt: skip
    rising([-mean(lambda p, s: s.score, randomness=r) for r in (0, 50, 100)], 0.005)
    rising([mean(lambda p, s: bool(p.artists[s.by].places.get("youtube") is not None), weight_deezer=w, distance=30,
                 per_start_artist=1, least=0) for w in (100, 0)], 0.05)  # fmt: skip


def test_without_luck_the_best_are_taken():
    runs = {tuple(s.title for s in play(seed=n, randomness=0)[1]) for n in range(5)}
    assert len(runs) == 1


def test_no_signal_at_all_still_plays():
    _, songs, _ = play(weight_named=0, weight_familiarity=0, weight_taste=0, new=50)
    assert len(songs) == 24


def test_ignoring_the_library_means_that():
    plain = [s.title for s in play()[1]]
    p = town(owned=[f"artist {n:02d}" for n in range(1, 31, 3)])
    for s in p.songs.values():
        if s.owned:
            s.owned.update(rating=1, plays=50)
    assert [s.title for s in play(p)[1]] == plain


def test_the_quota_of_new_songs():
    owned = [f"artist {n:02d}" for n in range(1, 31, 2)]
    for new, count in ((0, 0), (25, 6), (50, 12), (100, 24)):
        _, songs, notes = play(town(owned), new=new, distance=60)
        assert (sum(not s.owned for s in songs), len(songs), notes) == (count, 24, [])


def test_too_few_of_one_kind():
    few = ["artist 02"]
    _, songs, notes = play(town(few), new=0, least=0)
    assert len(songs) == 2 and "3 of 25 songs" in notes[0]  # shorter, never filled with what isn't owned
    _, songs, notes = play(town(few), new=50, least=0)
    assert len(songs) == 24 and "only 2 owned songs fit" in notes[0]
    far = town(["artist 30"])  # owned, but nowhere near as good as what isn't
    _, songs, notes = play(far, new=50)
    assert len(songs) == 24 and not any(s.owned for s in songs) and notes[0].startswith("no owned songs fit")
    _, songs, notes = play(town(), new=None, least=100, randomness=100)
    assert len(songs) == 24 and not notes  # the bar never leaves too few when either kind will do
    everything = [a for a in town().artists]
    _, songs, notes = play(town(everything), new=100)
    assert songs == [] and "1 of 25" in notes[0]


def test_taste_and_repeats():
    def rated(rating):
        def make():
            p = town([f"artist {n:02d}" for n in range(1, 31)])
            for s in p.songs.values():
                if s.owned and s.title.endswith("-05"):
                    s.owned["rating"] = rating
            return p

        return make

    def special(p, s):
        return s.title.endswith("-05")

    loved, plain, hated = (mean(special, prepared=rated(r), new=0, distance=50) for r in (5, 0, 1))
    assert loved > plain + 0.03 and plain >= hated

    def lately():
        p = town()
        for s in p.songs.values():
            s.recent = s.title.endswith(("0", "1", "2", "3", "4"))
        return p

    shares = [mean(lambda p, s: s.recent, prepared=lately, avoid_repeats=a) for a in (100, 50, 0)]
    assert shares[0] == 0
    rising(shares, 0.05)


def test_what_never_gets_in():
    a = gather.answer("x", [{"name": "Artist 01", "hop": 1}], [
        gather.song("Artist 01", "Fine", place=0, of=5), gather.song("Artist 01", "Fine (Remastered 2011)", named=2),
        gather.song("Artist 01", "Fine (Live)", place=1, of=5), gather.song("Artist 01", "Other (Karaoke)", named=1),
        gather.song("Example Band", "Night Drive - Remaster", place=0, of=5),
        gather.song("Unlisted", "X", place=0, of=1),
        gather.song("Artist 01", "???", place=3, of=5)])  # fmt: skip
    _, songs = radio.pool(Entry(1, "Example Band", "Night Drive"), {"deezer": a})
    assert [s.title for s in songs.values()] == ["Fine"]
    (s,) = songs.values()
    assert s.named == {"deezer": 2} and s.known == 1.0  # both mentions are one song
    _, songs = radio.pool(Entry(1, "Example Band", "Night Drive (Live)"), {"deezer": a})
    assert any("(Live)" in s.title for s in songs.values())  # wanted, when the start is one


def test_a_start_by_two_artists():
    a = gather.answer("x", [{"name": "Second", "hop": 1}, {"name": "Artist 01", "hop": 1}], [
        gather.song("Second", "Own Song", place=0, of=2), gather.song("Artist 01", "Song", place=0, of=2)])  # fmt: skip
    artists, songs = radio.pool(Entry(1, "First & Second", "Night Drive"), {"deezer": a})
    assert set(artists) == {"first and second", "artist 01"}
    assert ("first and second", "own song") in songs


def test_settings_are_checked(tmp_path):
    assert radio.setting("new", "ignore") is None and radio.setting("new", "Mixed") == 50
    assert radio.setting("new", "70") == 70 and radio.setting("length", 3) == 3
    for name, value in (("new", "some"), ("new", 101), ("distance", "-1"), ("distance", True), ("length", 0),
                        ("distance", "²"), ("distance", 1.5), ("nonsense", 1), ("__class__", 1)):  # fmt: skip
        with pytest.raises(ValueError, match="radio"):
            radio.setting(name, value)
    (tmp_path / "c.toml").write_text('[radio]\nnew = "mixed"\ndistance = 30\n')
    cfg = config.load(str(tmp_path / "c.toml"))
    assert (cfg.radio.new, cfg.radio.distance, cfg.radio.length) == (50, 30, 25)
    (tmp_path / "c.toml").write_text("[radio]\ndistance = 300\n")
    with pytest.raises(ValueError, match="distance"):
        config.load(str(tmp_path / "c.toml"))


# -- all of it -------------------------------------------------------------------------------------


class Library:
    def __init__(self, *owned):
        self.owned, self.down = owned, None
        self.can, self.alike = frozenset(), {}  # song ID -> what sounds like it
        self.name = "Navidrome"

    def sounds_like(self, song_id, count):
        found = self.alike.get(song_id, [])
        if isinstance(found, Exception):
            raise found
        return found

    def songs_by(self, artist):
        if self.down:
            raise self.down
        return [{"server_song_id": f"nd-{t}", "artist": a, "title": t, "album": "A", "length": 200, "mbid": M.format(0),
                 "plays": 0, "rating": 5, "starred": 0}
                for a, t in self.owned if credited(a) & credited(artist)]  # fmt: skip


@pytest.fixture
def ctx(tmp_path, monkeypatch, web, youtube):
    (tmp_path / "c.toml").write_text(f'[state]\ndatabase = "{tmp_path}/s.db"\n[[users]]\nname = "me"\n')
    lib = Library(
        ("Example Band", "Night Drive"), ("Artist 02", "Song 01"), ("Artist 02", "Rare One"), ("Someone Else", "Song")
    )
    trawlerr = SimpleNamespace(check=lambda e, user: {"in_library": True, "server_song_id": "nd-start"})
    monkeypatch.setattr(cli.Ctx, "server", lambda self, user: lib)
    monkeypatch.setattr(cli, "Trawlerr", lambda url, key: trawlerr)

    def run(*args):
        return cli.main(["--config", str(tmp_path / "c.toml"), "radio", START, *args])

    return SimpleNamespace(run=run, web=web, lib=lib, trawlerr=trawlerr, youtube=youtube, db=str(tmp_path / "s.db"))


def test_a_preview(ctx, capsys):
    ctx.run(*["--seed", "4", "--artists", "3", "--explain", "--set", "per-artist=1", "--set", "listenbrainz_songs=1"])
    out = capsys.readouterr().out
    assert "*  1. Example Band - Night Drive" in out and "25 songs," in out and "--seed 4" in out
    assert "artist related on Deezer (1st)" in out and "artists, closest first" in out and "score 0." in out
    (runs,) = State(ctx.db).all("SELECT count(*) AS n FROM runs")
    assert runs["n"] == 0  # nothing is written down but the services' answers


def test_the_services_are_asked_once(ctx, capsys):
    ctx.run()
    asked_ = len(ctx.web.asked)
    ctx.run("--distance", "40", "--new", "local")
    assert len(ctx.web.asked) == asked_
    ctx.run("--fresh")
    assert len(ctx.web.asked) == 2 * asked_
    ctx.run("--distance", "80")  # further out, there's more to ask
    assert len(ctx.web.asked) > 2 * asked_
    state = State(ctx.db)
    assert state.all("SELECT * FROM gathered")
    state.gathered("x", 1, 10**12)
    assert not state.all("SELECT * FROM gathered")  # and it doesn't stay


def test_comparing(ctx, capsys):
    ctx.run("--compare", "distance=0,50", "--length", "5", "--json")
    runs = json.loads(capsys.readouterr().out)
    assert [(r["label"], r["settings"]["distance"], len(r["songs"])) for r in runs] == [
        ("distance = 0", 0, 4), ("distance = 50", 50, 4)]  # fmt: skip
    ctx.run("--compare", "distance=0,50", "--length", "5")
    assert "in common with the one before" in capsys.readouterr().out


def test_owned_songs(ctx, capsys):
    ctx.run("--new", "local", "--json")
    (run,) = json.loads(capsys.readouterr().out)
    assert {s["title"] for s in run["songs"]} == {"Song 01", "Rare One"}
    assert all(s["server_song_id"] for s in run["songs"]) and "you like it" in run["songs"][0]["reason"]
    ctx.run("--new", "ignore", "--set", "length=500", "--set", "per_artist=500", "--json")
    (run,) = json.loads(capsys.readouterr().out)
    assert "Rare One" not in {s["title"] for s in run["songs"]}  # only the library knows it


def test_what_can_fail(ctx, capsys):
    ctx.lib.down = OSError("away")
    ctx.youtube.hits = []
    ctx.web.broken = {"lb-radio": OSError("down")}
    ctx.trawlerr.check = lambda e, user: 1 / 0
    ctx.run()
    out = capsys.readouterr().out
    for said in (
        "trawlerr couldn't look up",
        "YouTube Music doesn't have",
        "ListenBrainz didn't answer",
        "aren't marked",
    ):
        assert said in out
    assert "25 songs" in out
    with pytest.raises(SystemExit):
        ctx.run("--new", "local")
    ctx.web.broken = {"deezer": OSError("down"), "lb-radio": OSError("down")}
    with pytest.raises(SystemExit) as e:
        ctx.run("--fresh")
    assert "no service has anything" in str(e.value.code) and "to go on" in str(e.value.code)


@pytest.mark.parametrize("bad", [["--set", "x"], ["--set", "x=1"], ["--compare", "distance"], ["--distance", "far"],
                                 ["--set", "weight_deezer=0", "--set", "weight_youtube=0", "--set",
                                  "weight_listenbrainz=0"]])  # fmt: skip
def test_bad_options(ctx, bad):
    with pytest.raises(SystemExit) as e:
        ctx.run(*bad)
    assert str(e.value.code).startswith("reckonerr: ")


def test_songs_offered_lately_are_known(tmp_path):
    state = State(str(tmp_path / "s.db"))
    rows = [
        {"n": i, "entry": {"artist": "Artist 01 & Guest", "title": t}}
        for i, t in enumerate(("Song (Remastered)", "Gone"), 1)
    ]
    p = {"id": "p", "user": "me", "source_key": "k", "name": "n", "rows": rows}
    state.memory.record(p, {"missing": [2]}, 100)
    assert ("artist 01", "song") in state.memory.offered_since("me", 50)
    assert not any(t == "gone" for _, t in state.memory.offered_since("me", 50))
    assert state.memory.offered_since("me", 101) == set() == state.memory.offered_since("other", 0)


# -- what the first real runs showed ---------------------------------------------------------------


def test_an_owned_starts_id_comes_from_the_library(ctx, capsys):
    """trawlerr doesn't look up what's there already; without the ID, ListenBrainz went
    through a MusicBrainz search that's often too busy."""
    ctx.run()
    assert not any("musicbrainz.org" in u for u, _, _ in ctx.web.asked)
    assert "*  1. Example Band - Night Drive" in capsys.readouterr().out


def test_a_song_by_two_artists_is_related_to_both(web, youtube):
    web.partners = [10]
    a = gather.deezer(asked(artist="Example Band & Artist 10"))
    assert [x["name"] for x in a["artists"][:4]] == ["Artist 01", "Artist 11", "Artist 02", "Artist 12"]
    assert "Artist 10" in {s["by"] for s in a["songs"]} and "Artist 10" not in {x["name"] for x in a["artists"]}
    web.partners = [10, 11]  # a producer or a guest the start doesn't name doesn't count
    assert gather.deezer(asked())["artists"][1]["name"] == "Artist 02"
    both = [{"name": "Example Band", "id": "c0"}, {"name": "Artist 10", "id": "c1"}]
    youtube.hits = [{**youtube.hits[0], "artists": both}]
    lists = {"c0": ["One", "Two"], "c1": ["Three"]}
    pages = {c: {"related": {"results": [{"title": n} for n in names]}} for c, names in lists.items()}
    youtube.get_artist = lambda self, channel: pages[channel]
    a = gather.youtube(asked(artist="Example Band & Artist 10"))
    assert [x["name"] for x in a["artists"]] == ["One", "Artist 05", "Three", "Artist 02", "Two", "Artist 41"]


def test_listenbrainz_puts_its_artists_in_no_order(web):
    a = gather.listenbrainz(asked())
    assert {x["place"] for x in a["artists"]} == {4, 12}
    artists, _ = radio.pool(Entry(1, "Example Band", "Night Drive"), {"listenbrainz": a})
    radio.rank(artists, {"example band"}, ["listenbrainz"], radio.Settings())
    fits = {round(x.fit, 6) for k, x in artists.items() if k != "example band"}
    assert len(fits) == 2
    song = radio.Song("Artist 01", "artist 01", "Song")
    assert radio.why(song, artists["artist 01"], {"example band"}) == "artist related on ListenBrainz"


def test_an_empty_page_is_asked_for_again(web):
    empty = json.JSONDecodeError("Expecting value", "", 0)
    fine = {"artists": [{"id": M.format(0), "name": "Example Band"}]}
    web.broken["musicbrainz.org"] = [empty, empty, fine]
    assert gather.listenbrainz(asked())["artists"]
    web.broken["musicbrainz.org"] = empty
    with pytest.raises(ValueError, match=r"musicbrainz\.org sent something that isn't JSON"):
        gather.listenbrainz(asked())


def test_guests_dont_pass_for_the_artist():
    """An artist's best known songs can be someone else's, with them as a guest."""
    a = gather.answer("x", [{"name": "Artist 01", "hop": 1}, {"name": "Artist 02", "hop": 1}], [
        gather.song("Stranger", "Hit", by="Artist 01", place=0, of=9),
        gather.song("Artist 02", "Theirs", by="Artist 01", place=0, of=9),
        gather.song("Example Band", "Ours", by="Artist 01", place=0, of=9),
        gather.song("Artist 01 & Stranger", "Shared", by="Artist 01", place=8, of=9)])  # fmt: skip
    _, songs = radio.pool(Entry(1, "Example Band", "Night Drive"), {"deezer": a})
    assert set(songs) == {("artist 02", "theirs"), ("example band", "ours"), ("artist 01", "shared")}
    assert songs["artist 02", "theirs"].known is None  # best known of Artist 01's says nothing here


@pytest.mark.parametrize("title", ["Have a Merry Little Christmas", "Winter Wonderland", "Noelle", "Song (Rework)",
                                   "Song (Re-Recorded)", "Song (piano version)"])  # fmt: skip
def test_out_of_season_and_other_versions(title):
    a = gather.answer("x", [{"name": "Artist 01", "hop": 1}], [gather.song("Artist 01", title, place=0, of=5)])
    kept = title == "Noelle"
    assert bool(radio.pool(Entry(1, "Example Band", "Night Drive"), {"deezer": a})[1]) is kept
    if "(" not in title:
        assert radio.pool(Entry(1, "Example Band", "Christmas Drive"), {"deezer": a})[1]


def test_a_songs_luck_is_its_own():
    """Going further out brings in more songs; the ones that were there keep their luck."""
    small, large = town(), town()
    for key in [k for k in small.songs if k[0] > "artist 25"]:
        del small.songs[key]
    near = {s.title for s in play(small, 3)[1]} & {s.title for s in play(large, 3)[1]}
    assert len(near) >= 20


def test_youtube_is_asked_once_whatever_the_distance(ctx, monkeypatch):
    asked_ = []
    real = ctx.youtube.search
    monkeypatch.setattr(ctx.youtube, "search", lambda self, *a, **k: asked_.append(1) or real(self, *a, **k))
    ctx.run("--compare", "distance=0,80,100")
    assert len(asked_) == 1  # its answers differ from one time to the next


def test_a_related_ones_related_artists_are_said_to_be_that(ctx, capsys):
    ctx.run("--distance", "100", "--length", "200", "--seed", "1")
    assert "related to a related artist on Deezer" in capsys.readouterr().out


# -- what the listener's notes on them showed --------------------------------------------------------


def test_a_song_that_fits_beats_a_song_whose_artist_does():
    """The misfits were songs by a fitting artist that no service had named."""
    a = gather.answer("x", [{"name": "Artist 01", "hop": 1}], [
        gather.song("Artist 01", "Best Known", place=0, of=25), gather.song("Artist 01", "Named", named=1),
        gather.song("Artist 01", "Back Again", echoes=0.5), gather.song("Artist 01", "Both", named=1, echoes=0.5),
        gather.song("Artist 01", "Once More", echoes=0.25)])  # fmt: skip
    artists, songs = radio.pool(Entry(1, "Example Band", "Night Drive"), {"youtube": a})
    p = radio.Prepared([Entry(1, "Example Band", "Night Drive")], [None], artists, songs, ["youtube"], [], [artists])

    def order(**knobs):
        play(p, per_artist=9, **knobs)
        return sorted((s.title for s in songs.values()), key=lambda t: -songs["artist 01", title_key(t)].score)

    assert order()[0] == "Both" and order()[-2:] == ["Once More", "Best Known"]
    assert order(weight_named=0, weight_echoes=0)[0] == "Best Known"
    assert order(weight_echoes=0)[-1] in {"Back Again", "Once More"}
    assert "keeps coming back" in radio.why(songs["artist 01", "both"], artists["artist 01"], {"example band"})


@pytest.mark.parametrize(
    ("title", "other"),
    [("Song (2009 Mix)", True), ("Song (Someone version)", True), ("Interview, Part 2 (Someone Interviewed)", True),
     ("Song (Example Revision)", True), ("Song (Album Version)", False), ("Song (Original Mix)", False),
     ("Song (From the Series)", False), ("Mix It Up", False)],
)  # fmt: skip
def test_other_versions(title, other):
    assert bool(radio.version_of(title)) is other


def test_everything_gathered(ctx, capsys):
    ctx.run("--gathered")
    got = json.loads(capsys.readouterr().out)
    assert got["starts"][0]["title"] == "Night Drive" and got["services"] == ["deezer", "listenbrainz", "youtube"]
    songs = [radio.Song(**s) for s in got["songs"]]
    all_, one = (
        {k: radio.Artist(**a | {"unordered": set(a["unordered"])}) for k, a in some.items()} for some in got["artists"]
    )
    start = Entry(1, got["starts"][0]["artist"], got["starts"][0]["title"])
    keyed = {(s.by, title_key(s.title)): s for s in songs}
    p = radio.Prepared([start], [None], all_, keyed, got["services"], [], [one])
    ctx.run("--json", "--seed", "3")
    (run,) = json.loads(capsys.readouterr().out)
    assert [s.title for s in play(p, 3)[1]] == [s["title"] for s in run["songs"]]  # it can be replayed elsewhere


# -- several starting songs ------------------------------------------------------------------------


def corner(start, artists, named=()):
    """What one service says of one starting song."""
    a = gather.answer("x", [{"name": n, "hop": 1} for n in artists], [
        *(gather.song(n, f"{n} hit {i}", place=i, of=9) for n in [start.artist, *artists] for i in range(9)),
        *(gather.song(n, t, named=1) for n, t in named)])  # fmt: skip
    return (start, *radio.pool(start, {"youtube": a}))


def several(*pools):
    starts = [p[0] for p in pools]
    return radio.Prepared(starts, [None] * len(pools), *radio.join(pools), ["youtube"], [], [p[1] for p in pools])


ONE, TWO, THREE = (Entry(1, f"Start {n}", f"Song {n}") for n in "ABC")


def test_what_the_starting_songs_have_in_common_comes_first():
    p = several(
        corner(ONE, ["Only A 1", "Only A 2", "Only A 3", "Common"], [("Common", "Shared"), ("Only A 1", "Alone")]),
        corner(TWO, ["Only B 1", "Only B 2", "Only B 3", "Common"], [("Common", "Shared")]),
        corner(THREE, ["Only C 1", "Only C 2", "Common", "Start A"]),
    )
    order = radio.rank_all(p, radio.Settings())
    assert order[0].name == "Common" and order[0].starts == [0, 1, 2]  # last on each one's list
    assert {p.artists[k].far for k in p.homes} == {0.0}  # also as another's related artist
    _, songs, _ = play(p, randomness=0)
    assert songs[0].title == "Shared" and songs[0].after == [0, 1]
    assert p.songs["common", "shared"].score > p.songs["only a 1", "alone"].score
    said = radio.why(songs[0], p.artists["common"], p.homes, p.titles)
    assert said.startswith(
        "artist goes with Song A, Song B and Song C; YouTube Music would play it after Song A and Song B"
    )


def test_several_starting_artists_share_their_places():
    p = several(*(corner(s, [f"X {s.title} {i}" for i in range(9)]) for s in (ONE, TWO, THREE)))
    _, songs, _ = play(p)
    assert len(songs) == 22 and not {s.by for s in songs} & p.homes  # the starting songs are theirs
    p = several(corner(ONE, ["X"]), corner(TWO, ["Y"]))
    _, songs, notes = play(p)
    assert sum(s.by in p.homes for s in songs) == 2 and "8 of 25" in notes[0]


def test_each_starting_song_has_an_equal_say():
    """One that several services know well mustn't drown one that only one knows."""
    loud = corner(ONE, [f"Loud {i}" for i in range(5)])
    for a in loud[1].values():
        a.places |= {s: p for s in ("deezer", "listenbrainz") for p in a.places.values()}
    p = several(loud, corner(TWO, [f"Quiet {i}" for i in range(5)]))
    p.services = ["deezer", "listenbrainz", "youtube"]
    first = [a.name.split()[0] for a in radio.rank_all(p, radio.Settings())[:4]]
    assert sorted(first) == ["Loud", "Loud", "Quiet", "Quiet"]


def test_the_starting_songs_arent_offered():
    a = corner(ONE, ["Start B"], [("Start B", "Song B")])
    p = several(a, corner(TWO, ["Start A"], [("Start A", "Song A")]))
    assert ("start b", "song b") not in p.songs and ("start a", "song a") not in p.songs


def test_starting_from_several(ctx, capsys):
    more = ("--with", "Artist 03 - Song 01", "--with", "Example Band - Night Drive")  # one of them twice
    ctx.run(*more, "--artists", "5")
    out = capsys.readouterr().out
    assert "  1. Example Band - Night Drive" in out and "  2. Artist 03 - Song 01" in out and "  3. " in out
    assert "goes with 2 of 2" in out and "artist goes with Night Drive and Song 01" in out and "25 songs" in out
    ctx.run(*more, "--json")
    (run,) = json.loads(capsys.readouterr().out)
    assert [s["title"] for s in run["starts"]] == ["Night Drive", "Song 01"] and len(run["songs"]) == 23
    with pytest.raises(SystemExit) as e:
        ctx.run(*(x for n in range(5) for x in ("--with", f"Artist {n:02d} - Song 01")))
    assert "too many" in str(e.value.code)


def test_one_starting_song_nobody_knows(ctx, capsys):
    ctx.run("--with", "Nobody - Nothing")
    out = capsys.readouterr().out
    assert "note: Nothing: no service has anything for this song" in out and "25 songs" in out


def test_a_song_only_its_artist_speaks_for_comes_after_the_rest():
    def bare(**knobs):
        return mean(lambda p, s: not s.named and not s.echoes, **knobs)

    rising([bare(artist_only=n) for n in (0, 35, 100)], 0.03)
    # with nothing else to go by they still fill the list, and the knob makes no difference
    without = {"weight_named": 0, "weight_echoes": 0}
    assert bare(artist_only=0, **without) == bare(artist_only=100, **without)


def test_an_answer_with_holes_is_kept_for_a_while(tmp_path, monkeypatch):
    now, asked, notes = [10**6], [], ["2 lists couldn't be read (HTTP 503)"]

    def gather_(cfg, user, name, start, depth, **_):
        asked.append(name)
        return gather.answer("x", [{"name": "Artist 01", "hop": 1}], [], notes)

    monkeypatch.setattr(radio.tools, "gather", gather_)
    state = State(tmp_path / "r.db")
    r = radio.Radio(None, state, None, None, user=None, now=lambda: now[0])
    start = Entry(1, "Example Band", "Night Drive")
    for later, times in ((0, 1), (radio.HOLES_S - 5, 1), (10, 2)):
        now[0] += later
        _, said = r.gather(start, ["deezer"], 1)
        assert len(asked) == times and "HTTP 503" in said[0]
    notes.clear()
    now[0] += radio.HOLES_S + 5
    r.gather(start, ["deezer"], 1)
    now[0] += radio.CACHE_S - 5
    r.gather(start, ["deezer"], 1)
    assert len(asked) == 3


def test_a_note_says_which_error_it_was():
    several = gather.Several("lists")

    def busy():
        raise HttpError(503, "https://example.org/x")

    several.get(busy)
    assert several.notes() == ["1 lists couldn't be read (HTTP 503)"]


# -- by sound --------------------------------------------------------------------------------------


def alike(*songs):
    return [{"server_song_id": f"nd-{t}", "artist": a, "title": t, "album": "A", "length": 200, "mbid": M.format(0),
             "plays": 0, "rating": 0, "starred": 0} for a, t in songs]  # fmt: skip


@pytest.fixture
def listening(ctx):
    ctx.lib.can = frozenset({servers.SOUND})
    ctx.lib.alike["nd-start"] = alike(
        ("Example Band", "Same Album"), ("Artist 04", "Loud One (Live)"), ("Artist 04", "Loud One"),
        ("Artist 04", "Loud Two"), ("Far Away", "Similar"), ("Third", "Jingle Bells"), ("Fourth", "Other"),
    )  # fmt: skip
    return ctx


def test_songs_that_sound_alike_help(listening, capsys, monkeypatch):
    real, usual = tools.gather, Entry(1, "Example Band", "Night Drive")
    monkeypatch.setattr(
        radio.tools, "gather", lambda cfg, user, name, start, depth, **_: real(cfg, user, name, usual, depth)
    )
    listening.run("--set", "sound_starts=2", "--artists", "40")
    out = capsys.readouterr().out
    # by other artists, one each, and neither a live version nor out of season
    assert "helped by songs of yours that sound alike: Artist 04 - Loud One, Far Away - Similar" in out
    assert "goes with 3 of 3" in out and "artist goes with Night Drive, Loud One and Similar" in out
    assert "sounds like" not in out  # the library isn't looked at, and no service named those
    listening.run("--set", "sound_starts=2", "--json", "--set", "sound_starts=0")
    (run,) = json.loads(capsys.readouterr().out)
    assert run["helpers"] == [] and "goes with" not in json.dumps(run["songs"])


def test_songs_that_sound_alike_are_played(listening, capsys):
    listening.run("--new", "local", "--json", "--set", "randomness=0")
    (run,) = json.loads(capsys.readouterr().out)
    said = {s["title"]: s["reason"] for s in run["songs"]}
    assert {"Same Album", "Loud One", "Loud Two", "Similar", "Other"} <= set(said)
    assert "sounds like Night Drive" in said["Similar"] and not {"Loud One (Live)", "Jingle Bells"} & set(said)
    listening.run("--new", "local", "--json", "--set", "weight_sound=0")
    (run,) = json.loads(capsys.readouterr().out)
    assert "sounds like" not in json.dumps(run["songs"]) and run["helpers"] == []


def test_a_song_no_service_knows_still_has_a_radio(listening, capsys, monkeypatch):
    real = tools.gather

    def gather_(cfg, user, name, start, depth, **_):
        if start.title == "Night Drive":
            raise NotFound("no")
        return real(cfg, user, name, start, depth)

    monkeypatch.setattr(radio.tools, "gather", gather_)
    listening.run()
    out = capsys.readouterr().out
    assert "note: Night Drive: no service has anything for this song" in out and "25 songs" in out


@pytest.mark.parametrize(
    ("found", "says"),
    [
        (None, "can't say what sounds alike"),
        ([], "hasn't been analysed yet"),
        (HttpError(500, "https://example.org"), "couldn't say what sounds like it (HttpError)"),
    ],
)
def test_without_an_answer_the_services_carry_on(listening, capsys, found, says):
    listening.lib.alike["nd-start"] = found
    listening.run()
    out = capsys.readouterr().out
    assert says in out and "25 songs" in out and "helped by" not in out


def test_sounding_like_more_of_the_starting_songs_counts_more():
    songs = {("x", t): radio.Song("X", "x", t, heard=h) for t, h in (("both", {0: 0.8, 1: 0.8}), ("one", {0: 0.9}))}
    each = [{"start a": radio.Artist("Start A")}, {"start b": radio.Artist("Start B")}]
    artists = {k: radio.Artist(k) for k in ("start a", "start b", "x")}
    p = radio.Prepared([ONE, TWO], ["a", "b"], artists, songs, [], [], each, listened=[0, 1])
    for s in songs.values():
        s.owned = {"rating": 0}
    _, out, _ = play(p, new=0, randomness=0)
    assert songs["x", "both"].score > songs["x", "one"].score and len(out) == 2


def test_navidrome_says_what_sounds_alike(monkeypatch):
    found = [{"entry": {"id": i, "title": f"Song {i}", "artist": "X"}, "similarity": 0.9} for i in ("a", "b")]
    answers = [{"status": "ok", "sonicMatch": found}]
    asked = []

    def web(method, url, *, params=None, retries=0):
        asked.append((url, params["id"], params["count"]))
        if not answers:
            raise HttpError(404, url)
        return {"subsonic-response": answers.pop()}

    monkeypatch.setattr(servers, "http_json", web)
    nav = servers.Navidrome("http://nd", "k")
    assert [e["title"] for e in nav.sounds_like("a", 60)] == ["Song b"]  # not itself
    assert asked == [("http://nd/rest/getSonicSimilarTracks", "a", 60)]
    assert nav.sounds_like("a", 60) is None  # no plugin


def test_songs_that_sound_alike_play_on_when_every_service_is_down(listening, capsys, monkeypatch):
    monkeypatch.setattr(radio.tools, "gather", lambda *a, **k: 1 / 0)
    listening.run("--new", "local")
    out = capsys.readouterr().out
    assert "Far Away - Similar" in out and "didn't answer" in out
    with pytest.raises(SystemExit) as e:  # without looking at the library there's nothing to go on
        listening.run()
    assert "no service has anything to go on" in str(e.value.code)


# -- AudioMuse-AI itself ---------------------------------------------------------------------------


class Muse:
    """AudioMuse-AI's API. near: {model: {song ID: distance}}, or the error it answers with."""

    def __init__(self, monkeypatch, musicnn, dclap):
        self.musicnn, self.dclap, self.words, self.asked = musicnn, dclap, {}, []
        monkeypatch.setattr(sound, "http_json", self)

    def __call__(self, method, url, *, headers, params=None, body=None):
        self.asked.append((method, url, headers, params or body))
        said = self.words if url.endswith("clap/search") else self.dclap if "clap" in url else self.musicnn
        if isinstance(said, Exception):
            raise said
        rows = [{"item_id": i, "distance": d, "similarity": 1 - d} for i, d in said.items()]
        return {"results": [*rows, {"item_id": None}, "odd"]} if "clap" in url else rows


def test_both_models_together(monkeypatch):
    m = Muse(monkeypatch, {"a": 0.1, "b": 0.2, "c": 0.9, "self": 0}, {"d": 0.50, "b": 0.51, "a": 0.59, "self": 0})
    muse = sound.AudioMuse("http://am:8000/", "tok")
    assert muse.alike("self", 60, 60) == (["b", "d", "a", "c"], [])  # what both find close comes first
    assert [a[:2] for a in m.asked] == [
        ("GET", "http://am:8000/api/similar_tracks"), ("POST", "http://am:8000/api/clap/search_by_song"),
    ]  # fmt: skip
    assert all(a[2] == {"Authorization": "Bearer tok"} and a[3]["item_id"] == "self" for a in m.asked)
    m.asked.clear()
    assert muse.alike("self", 2, 0)[0] == ["a", "b"] and muse.alike("self", 1, 100)[0] == ["d"]
    assert len(m.asked) == 2  # a model without a share isn't asked


def test_one_model_is_enough(monkeypatch):
    m = Muse(monkeypatch, {"a": 0.1, "b": 0.2}, HttpError(503, "u"))
    muse = sound.AudioMuse("http://am")
    assert muse.alike("s", 60, 60) == (["a", "b"], ["AudioMuse-AI's DCLAP didn't answer (HTTP 503)"])
    m.dclap = HttpError(404, "u")  # not analysed by that one
    assert muse.alike("s", 60, 60) == (["a", "b"], [])
    m.musicnn = HttpError(404, "u")
    assert muse.alike("s", 60, 60) == ([], [])
    m.musicnn = HttpError(500, "u")
    with pytest.raises(HttpError):
        muse.alike("s", 60, 60)


def test_audiomuse_first_then_the_servers_plugin(listening, capsys, monkeypatch, tmp_path):
    with open(tmp_path / "c.toml", "a") as f:
        f.write('[audiomuse]\nurl = "http://am"\napi_token = "tok"\n')
    m = Muse(monkeypatch, {"x1": 0.1, "x2": 0.2}, {"x1": 0.1, "x2": 0.2})
    listening.lib.songs = lambda ids: [
        {**alike(("Fifth", "Heard Directly"))[0], "server_song_id": i} for i in ids if i == "x1"
    ]
    listening.run("--set", "sound_starts=2", "--new", "local")
    out = capsys.readouterr().out
    assert "helped by songs of yours that sound alike: Fifth - Heard Directly" in out and "Loud One" not in out
    m.musicnn = m.dclap = HttpError(401, "http://am")
    listening.run("--set", "sound_starts=2", "--new", "local")
    out = capsys.readouterr().out
    assert "note: AudioMuse-AI didn't answer (HTTP 401)" in out and "Loud One" in out


def test_a_songs_copies_have_one_say():
    start = [Entry(1, "Example Band", "Night Drive")]
    found = alike(("Closest", "One"), ("Often", "Owned"), ("Often", "Owned"), ("Often", "Owned"))
    assert [e.title for e in radio.helpers({0: found}, start, 1)] == ["One"]


def test_a_helper_nobody_knows_gives_way_to_the_next(listening, capsys, monkeypatch):
    real = tools.gather

    def gather_(cfg, user, name, start, depth, **_):
        if start.title == "Loud One":
            raise NotFound("no")
        return real(cfg, user, name, Entry(1, "Example Band", "Night Drive"), depth)

    monkeypatch.setattr(radio.tools, "gather", gather_)
    listening.run("--set", "sound_starts=2")
    out = capsys.readouterr().out
    assert "sound alike: Far Away - Similar, Fourth - Other" in out
    assert "note: no service knows Loud One, so it didn't help" in out


def test_navidrome_looks_songs_up(monkeypatch):
    def web(method, url, *, params=None, retries=0):
        if params["id"] == "gone":
            return {"subsonic-response": {"status": "failed", "error": {"code": 70, "message": "not found"}}}
        return {"subsonic-response": {"status": "ok", "song": {"id": params["id"], "title": "T", "artist": "X"}}}

    monkeypatch.setattr(servers, "http_json", web)
    assert [e["server_song_id"] for e in servers.Navidrome("http://nd", "k").songs(["b", "gone", "a"])] == ["b", "a"]


@pytest.mark.parametrize(
    ("title", "by", "becomes"),
    [
        ("Example Band - Night Drive (1995 CLASSIC)", "Some Uploader", ("Example Band", "Night Drive")),
        ("Example Band - Part One - Night Drive", "Some Uploader", ("Example Band", "Part One - Night Drive")),
        ('EXAMPLE BAND "NIGHT DRIVE"', "Example Band", ("Example Band", "NIGHT DRIVE")),
        ("Night Drive", "Artist 05", ("Artist 05", "Night Drive")),  # known to be an artist
        ("Example Band Night Drive", "Some Uploader", None),  # who made it can't be told
    ],
)
def test_a_listeners_upload_isnt_by_the_listener(title, by, becomes):
    t = {"title": title, "artists": [{"name": by}], "videoType": gather.UPLOADED}
    got = gather.uploaded(t, {"artist 05"})
    assert (got and (got["artists"][0]["name"], got["title"])) == becomes
    t = {"title": "Example Band - Night Drive", "artists": [{"name": by}], "videoType": "MUSIC_VIDEO_TYPE_ATV"}
    assert gather.uploaded(t, set()) == t


def test_a_style_steers_what_sounds_alike(monkeypatch):
    m = Muse(monkeypatch, {"a": 0.1, "b": 0.2, "c": 0.3}, {"a": 0.1, "b": 0.2, "c": 0.3})
    m.words = {"c": 0.1, "b": 0.5, "a": 0.9, "s": 0}
    muse = sound.AudioMuse("http://am")
    assert muse.alike("s", 60, 60)[0] == ["a", "b", "c"] and len(m.asked) == 2
    assert muse.alike("s", 60, 60, "disco", 80)[0] == ["c", "b", "a"]
    assert m.asked[-1][:2] == ("POST", "http://am/api/clap/search") and m.asked[-1][3]["query"] == "disco"
    m.asked.clear()
    assert muse.alike("s", 60, 60, "disco", 100)[0] == ["c", "b", "a"] and len(m.asked) == 1
    m.words = {}
    assert muse.alike("s", 60, 60, "disco") == (["a", "b", "c"], ["AudioMuse-AI found nothing for the style 'disco'"])


def test_a_radio_with_a_style(listening, capsys, monkeypatch, tmp_path):
    with pytest.raises(SystemExit) as e:
        listening.run("--style", "disco")
    assert "a style needs AudioMuse-AI" in str(e.value.code)
    with open(tmp_path / "c.toml", "a") as f:
        f.write('[audiomuse]\nurl = "http://am"\n')
    near = {f"x{n}": n / 10 for n in range(6)}
    m = Muse(monkeypatch, near, near)
    m.words = {"x0": 0.1}
    listening.lib.songs = lambda ids: [{**alike((f"By {i}", f"Song {i}"))[0], "server_song_id": i} for i in ids]
    real, usual = tools.gather, Entry(1, "Example Band", "Night Drive")
    monkeypatch.setattr(
        radio.tools, "gather", lambda cfg, user, name, start, depth, **_: real(cfg, user, name, usual, depth)
    )
    listening.run("--style", " disco ")
    out = capsys.readouterr().out
    assert "By x0 - Song x0, By x1 - Song x1, By x2 - Song x2, By x3 - Song x3\n" in out
    assert "Night Drive, disco  (" in out
    m.musicnn = m.dclap = m.words = HttpError(500, "http://am")
    listening.run("--style", "disco")
    assert "so the style isn't used" in capsys.readouterr().out


def test_an_artists_own_video_loses_the_quotes():
    t = {"title": 'EXAMPLE BAND "NIGHT DRIVE"', "artists": [{"name": "Example Band"}]}
    assert gather.uploaded(t, set())["title"] == "NIGHT DRIVE"
    assert gather.uploaded({**t, "title": 'Another "Night Drive"'}, set())["title"] == 'Another "Night Drive"'


# -- speed -----------------------------------------------------------------------------------------


def test_listenbrainz_is_asked_for_songs_only_if_it_has_to(ctx, capsys):
    def tops():
        n = sum("top-recordings" in u for u, _, _ in ctx.web.asked)
        ctx.web.asked.clear()
        return n

    ctx.run()
    assert tops() == 0 and "ListenBrainz" in capsys.readouterr().out
    ctx.run("--set", "listenbrainz_songs=1")  # what's kept has no songs, so it's asked again
    assert tops() == 25
    ctx.run("--set", "weight_deezer=0", "--fresh")  # nobody else knows the artists' best known songs
    assert tops() == 25


def test_songs_are_looked_up_side_by_side(listening, capsys, monkeypatch):
    together, usual = threading.Barrier(2, timeout=5), Entry(1, "Example Band", "Night Drive")
    real = tools.gather

    def gather_(cfg, user, name, start, depth, **kw):
        if name == "deezer" and start.title != "Night Drive":
            together.wait()  # passes only if both helpers are being looked up
        return real(cfg, user, name, usual, depth, **kw)

    monkeypatch.setattr(radio.tools, "gather", gather_)
    listening.run("--set", "sound_starts=2")
    out = capsys.readouterr().out
    assert "sound alike: Artist 04 - Loud One, Far Away - Similar\n" in out and "didn't answer" not in out
    assert re.search(r"\ntook \d+ s", out) and "slowest answer of each service" in out
    listening.run("--set", "sound_starts=2", "--json")
    (run,) = json.loads(capsys.readouterr().out)
    assert set(run["took"]) == {"starting songs", "sound", "services", "library", "slowest"}


def test_a_numbered_take_is_another_version():
    assert radio.version_of("Night Drive (Take 4)") == {"take"} and not radio.version_of("Night Drive (Take Me)")


# -- what links a song to the starting one ---------------------------------------------------------


def test_a_song_no_service_links_to_the_start_counts_for_less(listening):
    """Three owned songs that sound exactly as close: only the related artist's keeps its score."""
    cfg = radio.Settings(new=50)
    song = radio.Song("Example Band", "x", "One", heard={0: 0.6}, owned={})
    related, stranger = radio.Artist("X", places={"deezer": 3}, far=1.0), radio.Artist("X", far=1.0)

    def points(artist, **kw):
        return radio.score(song, artist, ["deezer"], cfg, listened=[0], **kw)

    assert points(related, vouching={0}) == points(stranger) == points(related)
    assert points(stranger, vouching={0}) == pytest.approx(points(related, vouching={0}) * 0.25)
    # with a style the helpers have to vouch, or the sound, and for the starting artist's songs too
    home = radio.Artist("X", starts=[0], fit=1.0)
    plain = radio.Song("Example Band", "x", "One", named={"youtube": 0}, after=[0])
    counts = {"counts": [1.0, 1.0], "vouching": {1}, "styled": True}
    assert points(stranger, vouching={1}, styled=True) == points(stranger)
    usual = radio.score(plain, home, ["youtube"], cfg, counts=[1.0, 1.0])
    assert radio.score(plain, home, ["youtube"], cfg, **counts) == pytest.approx(usual * 0.25)


def test_a_song_picked_for_its_sound_alone_isnt_as_near_as_the_starting_artist():
    artists = {"start": radio.Artist("Start"), "far": radio.Artist("Far")}
    radio.in_order(artists, {"start"})
    song = radio.Song("Far", "far", "One", heard={0: 0.4}, owned={})
    radio.score(song, artists["far"], [], radio.Settings(), listened=[0])
    assert song.parts["near"] == 0.4 and artists["start"].far == 0


def test_helpers_are_only_asked_about_when_they_have_to_be(listening, capsys, monkeypatch):
    listening.run()
    assert "helped by" not in capsys.readouterr().out  # the services know the starting song
    real, usual = tools.gather, Entry(1, "Example Band", "Night Drive")

    def gather_(cfg, user, name, start, depth, **kw):
        if start.title == "Night Drive":
            raise NotFound("no")
        return real(cfg, user, name, usual, depth, **kw)

    monkeypatch.setattr(radio.tools, "gather", gather_)
    listening.run("--fresh")
    assert "helped by songs of yours that sound alike" in capsys.readouterr().out
