"""Radios from what someone has been playing, artists they don't want, old favourites, copies."""

import time
from types import SimpleNamespace

import pytest
from test_radio import START, ctx, play, town, web, youtube  # noqa: F401 - fixtures
from test_renew import finish, now_in
from test_web import RADIO, saved, site  # noqa: F401 - a fixture

from reckonerr import cli, mix, previews, radio, servers, station
from reckonerr.gather import credited
from reckonerr.state import State

DAY = 86400
NOW = time.time()


def heard(artist, title, days=1, **more):
    return {"artist": artist, "title": title, "album": "A", "plays": 1, "rating": 0, "starred": 0,
            "played": NOW - days * DAY, "server_song_id": f"nd-{title}"} | more  # fmt: skip


class Player:
    def __init__(self, played=(), stars=()):
        self.played, self.stars = list(played), list(stars)

    def played_lately(self):
        return self.played

    def starred(self):
        return self.stars


@pytest.fixture
def pick(tmp_path):
    state, user = State(str(tmp_path / "m.db")), SimpleNamespace(name="me")

    def run(server, **more):
        return mix.picks(server, state, user, now=lambda: NOW, **more)

    run.state = state
    return run


def test_what_it_starts_from(pick):
    songs = [heard(f"Artist {n:02}", f"Song {i}") for n in range(12) for i in range(3)]
    for seed in range(20):
        found = pick(Player(songs), seed=seed)
        assert len(found) == mix.PICKS == len({a for a, _ in found})
        assert found == pick(Player(songs), seed=seed)
        again = pick(Player(songs), seed=seed, before=found)
        assert not {a for a, _ in found} & {a for a, _ in again}
    odd = [
        heard("Rated Low", "Song", rating=1),
        heard("Long Ago", "Song", days=40),
        heard("Festive", "Christmas Song"),
        heard("Unwanted", "Song"),
        heard("Example Band feat. Unwanted", "Song"),
        heard("Example Band", "Night Drive"),
    ]
    pick.state.hide_artist("me", "unwanted", "Unwanted", 1)
    assert pick(Player(odd)) == [("Example Band", "Night Drive")]


def test_likelier_if_they_like_it(pick):
    songs = [heard(f"Artist {n:02}", "Song", days=20) for n in range(20)]
    songs += [heard("Loved", "Song", plays=9, starred=1)]
    hits = sum("Loved" in dict(pick(Player(songs), seed=n)) for n in range(40))
    assert hits > 30


def test_little_to_go_by(pick):
    one = heard("Example Band", "Night Drive")
    star = heard("Artist 01", "Song", days=300, starred=1)
    assert pick(Player([one], [star])) == [("Example Band", "Night Drive"), ("Artist 01", "Song")]
    assert pick(Player([one]), before=[("Example Band", "Night Drive")]) == [("Example Band", "Night Drive")]
    with pytest.raises(ValueError, match="nothing to go by"):
        pick(Player())


def parts(*artists):
    out = []
    for a in artists:
        p = town()
        for s in p.starts:
            s.artist = a
        out.append(p)
    return out


def test_each_gets_its_share():
    def together():
        ps = parts("Example Band", "Example Band")
        for n, p in enumerate(ps):  # two that share no song
            for k in [k for k in p.songs if int(k[1][-2:]) % 2 != n or k[0] == "example band"]:
                del p.songs[k]
        return mix.Mix(ps, {k: s for p in ps for k, s in p.songs.items()})

    m = together()
    songs, notes = m.play(radio.Settings(length=20), 1)
    assert len(songs) == 20 and not notes
    assert [sum(m.whose[id(s)] is p for s in songs) for p in m.parts] == [10, 10]
    assert m.whose[id(songs[0])] is not m.whose[id(songs[1])]  # mixed, not one after the other
    count = {}
    for s in songs:
        count[s.by] = count.get(s.by, 0) + 1
    assert max(count.values()) <= 2  # the most per artist holds for all of it
    assert m.reason(songs[0]).startswith("because you play Night Drive: ")
    m = together()
    for k in [k for k in m.songs if int(k[1][-2:]) % 2]:
        del m.songs[k]  # one of them has nothing left: the other fills in
    songs, _ = m.play(radio.Settings(length=20), 1)
    assert len(songs) == 20 and {id(m.whose[id(s)]) for s in songs} == {id(m.parts[0])}
    m = together()
    songs, _ = m.play(radio.Settings(length=20), 1, kept={"artist 01": 2})
    assert len(songs) == 18 and "artist 01" not in {s.by for s in songs}


def test_a_song_nothing_goes_with():
    def make():
        def prepare(starts, settings, **kw):
            if starts[0][1] == "Unknown":
                raise ValueError("no service has anything to go on")
            return town()

        return SimpleNamespace(prepare=prepare)

    m = mix.prepare(make, [("A", "Unknown"), ("Example Band", "Night Drive")], radio.Settings())
    assert len(m.parts) == 1 and m.notes == ["Unknown: no service has anything to go on"]
    assert ("example band", "nightdrive") not in m.songs
    with pytest.raises(ValueError, match="Unknown"):
        mix.prepare(make, [("A", "Unknown")], radio.Settings())


# -- on the web page's API ---------------------------------------------------------------------
def test_a_radio_from_what_they_play(site):  # noqa: F811
    assert site.ask("/radio/picks", {})[0] == 409
    home = site.homes["me"]
    home.played = [heard("Example Band", "Night Drive")]
    songs = site.ask("/radio/picks", {})[1]["songs"]
    assert songs == [{"artist": "Example Band", "title": "Night Drive"}]
    assert site.ask("/radio/picks", {"not": "x"})[0] == 400
    ask = {**RADIO, "start": songs, "listening": True}
    status, made = site.ask("/radio/preview", ask)
    assert status == 200 and made["name"] == mix.NAME and len(made["songs"]) == 10
    assert not any(s["start"] or s["title"] == "Night Drive" for s in made["songs"])
    assert all(s["reason"].startswith("because you play Night Drive") for s in made["songs"])
    pid = site.ask("/radio/save", {"preview": made["id"], "name": "Lately", "every": "daily"})[1]["playlist"]
    site.settle()
    finish(site)
    before, p = now_in(site, pid)
    assert len(before) == 10 and p["radio"]["listening"] and p["renewal"]["of"] == 10
    home.played = [heard("Example Band", "Other One")]  # they've moved on
    assert site.ask(f"/playlists/{pid}/renew", {})[0] == 202
    site.settle()
    after, p = now_in(site, pid)
    assert p["renewal"]["failed"] is None and p["radio"]["starts"] == [["Example Band", "Other One"]]
    assert len(set(before) - set(after)) == 5 and len(after) == 10
    assert any(s["reason"].startswith("because you play Other One") for s in [*p["songs"], *p["left_out"]])
    home.played = []
    site.ask(f"/playlists/{pid}/renew", {})
    site.settle()
    assert "nothing to go by" in now_in(site, pid)[1]["renewal"]["failed"] and now_in(site, pid)[0] == after


def test_artists_they_dont_want(site):  # noqa: F811
    _, pid = saved(site, every="weekly", change=1)
    finish(site)
    before, p = now_in(site, pid)
    gone = next(s["artist"] for s in p["songs"][1:] if s["artist"] != "Example Band")
    assert site.ask("/hidden-artists", {"artist": gone}) == (200, {"artists": [gone]})
    assert (
        site.ask("/hidden-artists")[1]["artists"] == [gone]
        and not site.ask("/hidden-artists", who="other")[1]["artists"]
    )
    for bad in ({}, {"artist": ""}, {"artist": "A", "hidden": "no"}):
        assert site.ask("/hidden-artists", bad)[0] == 400
    assert gone not in {s["artist"] for s in site.ask("/radio/preview", RADIO)[1]["songs"]}
    site.ask(f"/playlists/{pid}/renew", {})
    site.settle()
    after, _ = now_in(site, pid)
    assert len(after) == 10 and not any(s.startswith(gone + " - ") for s in after)
    assert site.ask("/hidden-artists", {"artist": "Example Band"})[0] == 200
    site.ask(f"/playlists/{pid}/renew", {})
    site.settle()
    assert now_in(site, pid)[0][0] == before[0]  # the starting song stays, whoever it's by
    assert site.ask("/hidden-artists", {"artist": gone, "hidden": False})[1]["artists"] == ["Example Band"]
    site.state.memory.forget("me", False)
    site.login("me", "secret")
    assert site.ask("/hidden-artists")[1]["artists"] == []


def test_a_copy_that_stays(site):  # noqa: F811
    _, pid = saved(site)
    mine = site.homes["me"].lists
    here = list(mine["Sunday"])
    assert site.ask(f"/playlists/{pid}/copy", {"name": " "})[0] == 400
    assert site.ask(f"/playlists/{pid}/copy", {"name": "Kept"}, who="other")[0] == 404
    assert site.ask(f"/playlists/{pid}/copy", {"name": " Kept  it "}) == (201, {"name": "Kept it", "songs": len(here)})
    finish(site)
    assert mine["Kept it"] == here and len(mine["Sunday"]) == 10
    assert [p["name"] for p in site.ask("/playlists")[1]["playlists"]] == ["Sunday"]
    mine["Sunday"] = []
    assert site.ask(f"/playlists/{pid}/copy", {"name": "Empty"})[0] == 409


# -- the two knobs -------------------------------------------------------------------------------
def test_old_favourites():
    liked = {"rating": 0, "starred": 0, "plays": 5, "played": NOW - 60 * DAY}
    assert radio.old_favourite(liked, NOW) and radio.old_favourite({"starred": 1}, NOW)
    for other in ({"played": NOW - DAY}, {"plays": 1}, {"rating": 2, "starred": 1}):
        assert not radio.old_favourite(liked | other, NOW)
    assert not radio.old_favourite(None, NOW)

    def with_some():
        p = town()
        for (who, _), s in p.songs.items():
            s.old = who in {"artist 05", "artist 06", "artist 07"}
        return p

    for share, there in ((0, None), (25, 6), (100, 6)):  # two per artist at most
        _, songs, notes = play(with_some(), old_favourites=share, least=0)
        assert len(songs) == 24
        if there:
            assert sum(s.old for s in songs) >= there
        assert ("old favourites" in " ".join(notes)) == (share == 100)
    p, songs, _ = play(with_some(), old_favourites=25)
    old = next(s for s in songs if s.old)
    assert "an old favourite of yours" in p.reason(old)
    p, songs, _ = play(with_some())
    assert not any("old favourite" in p.reason(s) for s in songs)


def test_artists_take_turns():
    def met():
        p = town()
        for n in range(1, 9):
            p.artists[f"artist {n:02}"].recent = True
        return p

    def share(value):
        return sum(s.by in {f"artist {n:02}" for n in range(1, 9)} for seed in range(8) for s in
                   play(met(), seed, avoid_artists=value, distance=40, least=0)[1])  # fmt: skip

    assert share(0) > 1.5 * share(80) and share(100) == 0


# -- the rest ----------------------------------------------------------------------------------------
def test_navidrome_says_what_was_played(monkeypatch):
    song = {"id": "1", "title": "Night Drive", "artist": "Example Band", "played": "2026-01-31T12:00:00.123456789Z"}
    said = {
        "getAlbumList2": {"albumList2": {"album": [{"id": "a"}]}},
        "getAlbum": {"album": {"song": [song, {"id": "2", "title": "Other", "artist": "Example Band"}]}},
        "getStarred2": {"starred2": {"song": [song | {"starred": "2026-01-01T00:00:00Z"}]}},
    }
    nav = servers.Navidrome("http://x", "k")
    monkeypatch.setattr(nav, "_call", lambda name, **kw: said[name])
    (played,) = nav.played_lately()
    assert played["title"] == "Night Drive" and played["played"] == 1769860800
    assert nav.starred()[0]["starred"] == 1
    said["getAlbumList2"], said["getStarred2"] = {}, {}
    assert nav.played_lately() == nav.starred() == []
    assert servers.timestamp("yesterday") is None and servers.timestamp(None) is None


def test_from_the_terminal(ctx, capsys, tmp_path):  # noqa: F811
    config = ["--config", str(tmp_path / "c.toml")]
    ctx.lib.played_lately = lambda: [heard("Example Band", "Night Drive")]
    ctx.lib.starred = list
    cli.main([*config, "radio", "--from-listening", "--length", "8", "--seed", "1"])
    out = capsys.readouterr().out
    assert "radio for Example Band - Night Drive" in out and "because you play Night Drive" in out
    assert "8 songs" in out and "a starting song" not in out
    for bad in (["radio"], ["radio", START, "--from-listening"]):
        with pytest.raises(SystemExit):
            cli.main([*config, *bad])
    capsys.readouterr()
    cli.main([*config, "radio", START, "--seed", "1", "--set", "old_favourites=20"])  # owned, rated 5, not played
    out = capsys.readouterr().out
    assert "Artist 02 - Rare One" in out and "an old favourite of yours" in out  # no service named that one
    cli.main([*config, "hide", "Artist 02"])
    assert capsys.readouterr().out == "Artist 02\n"
    cli.main([*config, "radio", START, "--seed", "1"])
    assert "Artist 02 -" not in capsys.readouterr().out
    cli.main([*config, "hide", "artist 02", "--undo"])
    assert "none" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main([*config, "hide", "Artist 02", "--undo"])


def test_guests_are_hidden_too(tmp_path):
    state = State(str(tmp_path / "g.db"))
    state.hide_artist("me", "artist 03", "Artist 03", 1)
    p = town()
    next(s for k, s in p.songs.items() if k[0] == "artist 04").artist = "Artist 04 feat. Artist 03"
    station.without_hidden(p, state, SimpleNamespace(name="me"))
    assert p.songs and not any("artist 03" in credited(s.artist) for s in p.songs.values())
    assert previews.recipe_of(p, "", {}, 1).get("listening") is None
