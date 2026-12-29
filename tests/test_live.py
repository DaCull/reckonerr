"""The radio inside a player: what was played, and the next songs."""

import collections
import json
import pathlib
import threading
from types import SimpleNamespace

import pytest
from test_radio import Library, ctx, town, web, youtube  # noqa: F401 - fixtures
from test_web import site  # noqa: F401 - a fixture

from reckonerr import __version__, cli, config, gather, live, radio
from reckonerr.keys import Keys
from reckonerr.state import State

ALL = {f"artist {n:02}" for n in range(1, 31)}


def song(name, artist="Artist 01", length=200.0):
    return {"id": f"id-{name}", "artist": artist, "title": name, "length": length}


@pytest.fixture
def at(tmp_path):
    """A listener whose clock the test moves."""
    s = SimpleNamespace(t=1_800_000_000.0, state=State(str(tmp_path / "l.db")), user=config.User("me"))
    s.cfg = config.Config(users=[s.user])
    s.owned, s.settings, s.asked, s.lib = ALL, radio.Settings(new=0), [], Library()

    def prepared(user, artist, title, settings, **known):
        s.asked.append((artist, title, known["song_id"]))
        return [threading.Lock(), town(s.owned), s.t]

    shared = SimpleNamespace(settings=lambda user, given: s.settings, prepared=prepared)
    s.live = live.Live(s.cfg, s.state, shared, lambda u: s.lib, person=lambda name: None, now=lambda: s.t)

    def heard(state, what, position=0.0, *, after=0, player="phone", **more):
        s.t += after
        s.live.heard(s.user, player, state, what, position=position, **more)

    s.heard = heard
    s.plays = lambda: [(r["title"], r["how"], round(r["position"])) for r in reversed(s.state.plays("me", 0))]
    s.next = lambda count=25, kind="song", **asked: s.live.next(
        s.user, kind, {"id": "x", "artist": "Example Band", "title": "Night Drive"} | asked, count
    )
    return s


# -- what's being played -----------------------------------------------------------------
def test_played_skipped_or_left(at):
    at.heard("starting", song("one"))
    at.heard("stopped", song("one"), 199, after=199)
    at.heard("starting", song("two"), after=1)
    at.heard("stopped", song("two"), 20, after=20)
    assert at.plays() == [("one", "played", 199), ("two", "left", 20)]  # nobody knows yet
    at.heard("starting", song("three"), after=1)
    assert at.plays()[1] == ("two", "skipped", 20)
    at.heard("stopped", song("three"), 30, after=30)
    at.heard("starting", song("four"), after=3600)  # they had just stopped listening
    assert at.plays()[2] == ("three", "left", 30)


def test_a_player_that_never_says_stopped(at):
    at.heard("starting", song("one"))
    at.heard("playing", song("one"), 10, after=10)
    at.heard("starting", song("two"), after=5)
    at.heard("starting", song("three"), after=150)
    at.heard("paused", song("three"), 20, after=20)
    at.heard("starting", song("four"), after=500)  # the pause doesn't count
    assert at.plays() == [("one", "skipped", 15), ("two", "played", 150), ("three", "skipped", 20)]


def test_odd_reports(at):
    at.heard("stopped", song("never started"), 150)
    at.heard("starting", song("one"), after=60)
    at.heard("starting", song("two"), after=50)
    at.heard("stopped", song("one"), 50)  # late: about the one before
    at.heard("stopped", song("two"), 190, after=190)
    at.heard("stopped", song("two"), 190)  # twice
    at.heard("expired", song("two"))
    at.heard("starting", song("three"), after=100)
    at.heard("starting", song("four"), after=1)  # going through the queue
    at.heard("expired", song("four"), after=9000)  # never heard of again: at most to its end
    assert at.plays() == [
        ("never started", "played", 150), ("one", "skipped", 50), ("two", "played", 190), ("four", "played", 200),
    ]  # fmt: skip


def test_two_players_and_other_people(at):
    at.heard("starting", song("one"))
    at.heard("starting", song("two"), after=20, player="desk")
    at.heard("stopped", song("one"), 195, after=175)
    assert at.plays() == [("one", "played", 195)]
    at.live.heard(config.User("other"), "phone", "starting", song("three"), position=0)
    assert at.plays() == [("one", "played", 195)] and at.state.plays("other", 0) == []


def test_old_plays_are_forgotten(at):
    at.heard("stopped", song("one"), 199)
    at.heard("stopped", song("two"), 199, after=live.KEEP_DAYS * 86400 + 1, player="desk")
    assert at.plays() == [("two", "played", 199)]


# -- the next songs ----------------------------------------------------------------------
def test_as_many_as_asked_for_and_not_the_same_again(at):
    first, second = at.next(), at.next()
    assert len(first) == len(second) == 25 and at.asked[0] == ("Example Band", "Night Drive", "x")
    assert not {s["id"] for s in first} & {s["id"] for s in second}
    most = collections.Counter(s["artist"] for s in first)
    assert max(most.values()) <= 2 and all(s["reason"] for s in first)
    assert len(at.next(100)) == 100  # what the web page of Navidrome asks for


def test_a_small_library_repeats_rather_than_running_dry(at):
    at.owned = {"artist 01"}
    first = at.next(4)
    assert len(first) == 4
    for _ in range(8):
        assert len(at.next(4)) == 4
    at.owned = set()
    assert at.next() == []


def test_what_was_skipped_stays_away(at):
    at.owned = {"artist 01", "artist 02"}
    gone = [s for s in at.next(4) if s["artist"] == "Artist 01"][0]  # noqa: RUF015
    at.heard("starting", song(gone["title"]))
    at.heard("starting", song("Song 02-19", "Artist 02"), after=20)
    at.t += 10 * 86400
    for _ in range(10):
        assert gone["title"] not in [s["title"] for s in at.next(8)]


def test_two_skips_and_the_artist_has_a_rest(at):
    at.owned = {"artist 01", "artist 02", "artist 03"}
    for name in ("a", "b", "c"):
        at.heard("starting", song(name, "Artist 01"), after=20)
    assert "Artist 01" not in {s["artist"] for s in at.next(12)}
    at.t += live.SITTING_S + 60
    assert "Artist 01" in {s["artist"] for s in at.next(12)}


def test_but_not_if_one_was_played(at):
    at.owned = {"artist 01", "artist 02"}
    for name in ("a", "b", "c"):
        at.heard("starting", song(name, "Artist 01"), after=20)
    at.heard("stopped", song("c", "Artist 01"), 180, after=180)
    assert "Artist 01" in {s["artist"] for s in at.next(12)}


def test_a_hidden_artist(at):
    at.owned = {"artist 01", "artist 02"}
    at.state.hide_artist("me", gather.artist_key("Artist 01"), "Artist 01", at.t)
    assert {s["artist"] for s in at.next(12)} == {"Artist 02"}


def test_what_counts_as_a_skip(at):
    at.cfg.skips = config.Skips(played_percent=90, played_seconds=0, ignore_seconds=30, moved_on_seconds=60)
    at.heard("starting", song("one"))
    at.heard("starting", song("two"), after=170)
    at.heard("starting", song("three"), after=29)
    at.heard("stopped", song("three"), 40, after=40)
    at.heard("starting", song("four", length=0.0), after=50)
    at.heard("starting", song("five"), after=250)  # nobody knows how long it is: the usual four minutes
    assert at.plays() == [("one", "skipped", 170), ("three", "skipped", 40), ("four", "played", 250)]
    at.user.skips = {"played_percent": 10}
    at.heard("starting", song("six"), after=21)
    assert at.plays()[-1] == ("five", "played", 21)


def titles(at, times=60):
    return {s["title"] for _ in range(times) for s in at.next(20)}


def skip(at, name, artist="Artist 01", after=20):
    at.heard("starting", song(name, artist))
    at.heard("starting", song("Other", "Someone"), after=after)


def test_how_often_and_how_long_a_song(at):
    at.owned = {"artist 01"}
    at.user.skips = {"song_times": 2, "song_days": 3, "artist_times": 0, "repeat_hours": 0}
    skip(at, "Song 01-00")
    assert "Song 01-00" in titles(at)
    skip(at, "Song 01-00")
    assert "Song 01-00" not in titles(at)
    at.t += 3 * 86400
    assert "Song 01-00" in titles(at)
    at.user.skips["song_days"] = 0
    skip(at, "Song 01-00")
    skip(at, "Song 01-00")
    assert "Song 01-00" in titles(at)


def test_playing_a_song_makes_up_for_it(at):
    at.owned = {"artist 01"}
    at.user.skips = {"artist_times": 0, "repeat_hours": 0}
    skip(at, "Song 01-00")
    skip(at, "Song 01-00", after=190)
    assert "Song 01-00" in titles(at)
    at.user.skips["forgive"] = False
    assert "Song 01-00" not in titles(at)
    at.user.skips["forgive"] = True
    skip(at, "Song 01-00")  # and again
    assert "Song 01-00" not in titles(at)


def test_when_an_artist_has_a_rest(at):
    at.owned = {"artist 01", "artist 02"}
    at.user.skips = {"artist_times": 3, "artist_hours": 48}
    who = lambda: {s["artist"] for s in at.next(12)}  # noqa: E731
    skip(at, "a")
    skip(at, "b")
    assert "Artist 01" in who()
    at.t += 86400
    skip(at, "c")
    assert "Artist 01" not in who()
    at.user.skips["artist_times"] = 0
    assert "Artist 01" in who()


def test_long_memories_are_kept(at):
    at.cfg.users.append(config.User("other", skips={"song_days": 400}))
    skip(at, "one")
    at.t += 300 * 86400
    skip(at, "two")
    assert [p[0] for p in at.plays()] == ["one", "Other", "two"]


def test_only_an_artist_is_named(at):
    at.lib = Library(("Artist 01", "Hit"))
    at.next(kind="artist", artist="Artist 01")
    assert at.asked[-1] == ("Artist 01", "Hit", "nd-Hit")
    at.heard("starting", song("Deep Cut", "Artist 01 feat. Guest"))
    at.next(kind="artist", artist="Artist 01")
    assert at.asked[-1][1:] == ("Deep Cut", "id-Deep Cut")  # what they're at says more
    at.next(kind="artist", artist="Artist 02")
    assert len(at.asked) == 2  # nothing by them, and what's playing isn't theirs
    at.t += live.SITTING_S + 60
    at.next(kind="artist", artist="Artist 01")
    assert at.asked[-1][1] == "Hit"


def test_an_album(at):
    at.lib = Library(("Artist 01", "Hit"))
    assert len(at.next(kind="album", artist="Artist 01", title="A")) == 25 and at.asked[-1][1] == "Hit"


def test_too_late(at, monkeypatch):
    monkeypatch.setattr(live, "ANSWER_S", 0.05)
    wait = threading.Event()
    at.lib.songs_by = lambda artist: wait.wait(5) and []
    with pytest.raises(live.Late):
        at.next(kind="artist")
    wait.set()


# -- the API and the command ---------------------------------------------------------------
def test_over_http(site):  # noqa: F811
    ask = {"account": "ME", "kind": "song", "id": "nd-Night Drive", "artist": "Example Band", "title": "Night Drive"}
    status, said = site.ask("/live/next", ask | {"count": 5})
    assert status == 200 and said["songs"][0]["id"].startswith("nd-") and not site.trawlerr.checks
    assert {s["artist"] for s in said["songs"]} == {"Artist 02"}
    for bad in ({"kind": "mood"}, {"count": "5"}, {"count": True}, {"id": ""}, {"artist": 7}, {"title": None}):
        assert site.ask("/live/next", ask | bad)[0] == 400
    assert site.ask("/live/next", ask | {"account": "guest"})[0] == 404
    assert site.ask("/live/next", ask | {"account": "Other"})[0] == 404  # someone else's
    key = Keys(site.state).create("navidrome", None)
    head = {"X-Api-Key": key}
    assert site.ask("/live/next", ask | {"account": "Other", "count": 1}, who=None, headers=head)[0] == 200

    report = {"account": "me", "player": "p", "state": "stopped", "song": song("one"), "position": 190}
    assert site.ask("/live/heard", report, who=None, headers=head)[0] == 200
    for bad in ({"state": "gone"}, {"song": "one"}, {"song": {}}, {"player": ""}):
        assert site.ask("/live/heard", report | bad)[0] == 400
    assert site.ask("/live/heard", report | {"position": "far", "rate": None, "player": "q"})[0] == 200
    (one,) = site.ask("/live/heard")[1]["plays"]
    assert (one["title"], one["how"], one["position"]) == ("one", "played", 190)
    assert site.ask("/live/heard", who="other")[1] == {"plays": []}


def test_their_own_rules(site):  # noqa: F811
    site.cfg.skips.song_days = 9
    site.cfg.users[0].skips = {"artist_times": 5}
    said = site.ask("/skips")[1]
    assert (said["settings"]["song_days"], said["settings"]["artist_times"], said["own"]) == (9, 5, [])
    said = site.ask("/skips", {"settings": {"song_days": 0, "artist_times": 3, "artist_hours": 1.5}})[1]
    assert said["own"] == ["artist_hours", "artist_times", "song_days"] and said["usual"]["artist_times"] == 5
    said = site.ask("/skips", {"settings": {"artist_times": None, "forgive": False}})[1]
    now = said["settings"]
    assert (now["song_days"], now["artist_times"], now["artist_hours"], now["forgive"]) == (0, 5, 1.5, False)
    for bad in ({"song_days": -1}, {"song_days": "1"}, {"songs": 1}, {"forgive": 1}, [1]):
        assert site.ask("/skips", {"settings": bad})[0] == 400
    assert site.ask("/skips")[1]["settings"] == now
    assert site.ask("/skips", who="other")[1]["settings"]["song_days"] == 9  # theirs alone

    one = {"account": "me", "player": "p", "song": song("one"), "state": "stopped", "position": 30}
    site.ask("/skips", {"settings": {"played_percent": 10}})
    site.ask("/live/heard", one)
    assert site.ask("/live/heard")[1]["plays"][0]["how"] == "played"
    assert site.ask("/skips", {"settings": None})[1]["own"] == []


def test_the_command(ctx, tmp_path, capsys):  # noqa: F811
    args = ["--config", str(tmp_path / "c.toml"), "heard"]
    cli.main(args)
    assert "it takes the plugin" in capsys.readouterr().out
    State(ctx.db).keep_play("me", "p", song("one"), at=1_800_000_000, position=65, how="skipped", since=0)
    cli.main(args)
    assert "skipped  Artist 01 - one, 1:05 of 3:20" in capsys.readouterr().out


def test_the_plugin_has_this_version():
    manifest = pathlib.Path(__file__).parent.parent / "navidrome-plugin" / "manifest.json"
    assert json.loads(manifest.read_text())["version"] == __version__
