"""The download limit on automatic runs, and the numbered database layout."""

import contextlib
import sqlite3
import threading
import urllib.error

import pytest

from reckonerr import cli, config, limits, subscriptions, tools
from reckonerr.sources import Entry, Source
from reckonerr.state import LAYOUT, SCHEMA, State
from reckonerr.util import HttpError

DAY = 86400


class Trawlerr:
    """Fetches everything, but for the titles given another outcome."""

    def __init__(self):
        self.jobs, self.owned, self.states = [], {}, {}
        self.down = self.check_down = None

    def check(self, entry, user=None):
        if self.check_down:
            raise self.check_down
        song = self.owned.get(entry.title)
        return {"in_library": bool(song), "server_song_id": song}

    def request(self, tracks, settings=None):
        if self.down:
            raise self.down
        self.jobs.append([t["title"] for t in tracks])
        for title in self.jobs[-1]:
            if self.states.get(title, "fetched") == "fetched":
                self.owned[title] = f"nd-{title}"
        return len(self.jobs) - 1

    def status(self, job):
        return {
            "tracks": [
                {"state": self.states.get(t, "fetched"), "server_song_id": self.owned.get(t)} for t in self.jobs[job]
            ]
        }

    def wait(self, job, progress):
        return self.status(job)

    @property
    def asked(self):
        return [t for job in self.jobs for t in job]


class Nav:
    def __init__(self):
        self.lists = {}

    def exists(self, pid):
        return pid in self.lists

    def create(self, name, songs):
        self.lists[name] = list(songs)
        return name

    def replace(self, pid, songs):
        self.lists[pid] = list(songs)
        return pid

    def playlist_entries(self, pid):
        return [{"server_song_id": s} for s in self.lists[pid]]

    def song_there(self, song):
        return True

    def describe(self, *a):
        pass


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.cfg = config.Config()
        self.cfg.import_.name_only = "fetch"
        self.cfg.users = [config.User("me", "k")]
        self.state = State(str(tmp_path / "s.db"))
        self.trawlerr, self.nav, self.t = Trawlerr(), Nav(), 10**9
        self.lists = {}
        monkeypatch.setattr(
            tools,
            "make_list",
            lambda cfg, user, ref: Source(
                ref, ref, ref, [Entry(i, "Example Band", t) for i, t in enumerate(self.lists[ref], 1)]
            ),
        )

    def subscribe(self, source, count, **kw):
        self.lists[source] = [f"{source}{i}" for i in range(1, count + 1)]
        self.cfg.subscriptions.append(config.Subscription(source, **kw))

    def tick(self, seconds=0):
        self.t += seconds
        subscriptions.run_due(self.cfg, self.trawlerr, self.state, lambda u: self.nav, now=lambda: self.t)

    def last(self, i=0):
        return self.state.last_sync(subscriptions.key_of(self.cfg.subscriptions[i], self.cfg.users[0]))


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_a_big_playlist_arrives_over_several_days(world):
    world.subscribe("a", 120, every="weekly")
    seen = []
    for _ in range(6 * 24):
        world.tick()
        seen.append(len(world.trawlerr.asked))
        world.t += 3600
    assert seen[0] == 50 and seen[23] == 50 and seen[24] == 100 and seen[48] == 120 and seen[-1] == 120
    assert world.trawlerr.asked == world.lists["a"]  # in order, none twice
    assert len(world.nav.lists["a"]) == 120
    assert world.last()["last_run"] == 10**9  # the weekly turn hasn't moved


def test_the_day_is_shared_by_all_subscriptions(world):
    for name in "abc":
        world.subscribe(name, 40, every="weekly")
    world.tick()
    assert [len(j) for j in world.trawlerr.jobs] == [40, 40, 20]
    assert "20 over the download limit" in world.last(2)["summary"]
    world.tick(DAY - 1)
    assert len(world.trawlerr.asked) == 100
    world.tick(1)
    assert len(world.trawlerr.asked) == 120


def test_songs_that_need_no_download_dont_count(world):
    world.subscribe("a", 60)
    for i in range(1, 21):
        world.trawlerr.states[f"a{i}"] = "not_found"
    world.trawlerr.states["a21"] = "waiting_for_uploader"
    world.tick()
    assert world.state.downloads_used("me", 0)[0] == 30  # 29 fetched and one still on its way


def test_songs_there_without_an_id_are_asked_for_past_the_limit(world):
    world.cfg.limits.downloads_per_run = 0
    world.subscribe("a", 1)
    world.trawlerr.check = lambda e, user=None: {"in_library": True}
    world.tick()
    assert world.trawlerr.asked == ["a1"]  # that costs no download


def test_a_playlist_keeps_its_songs_while_the_new_ones_wait(world):
    world.subscribe("a", 5, every="daily")
    world.tick()
    before = list(world.nav.lists["a"])
    world.cfg.limits.downloads_per_day = 0
    world.lists["a"] = ["new1", "new2"]
    world.tick(DAY)
    assert world.nav.lists["a"] == before
    assert world.last()["retry_at"] is None  # 0 means never: no use in trying again
    world.trawlerr.owned["new2"] = "nd-new2"
    world.tick(DAY)
    assert world.nav.lists["a"] == ["nd-new2"]


def test_a_song_over_the_limit_isnt_noted_as_missing(world):
    world.subscribe("a", 60)
    world.tick()
    assert not world.state.recent_miss("me", "a", "example band - a60", world.t, DAY)


def test_songs_that_couldnt_be_checked_dont_leave_the_playlist(world):
    """trawlerr is away for a moment, and the limit is reached: the songs may well be there."""
    world.subscribe("a", 5, every="daily")
    world.tick()
    world.cfg.limits.downloads_per_run = 2
    world.trawlerr.check_down = OSError("restarting")
    world.tick(DAY)
    assert len(world.nav.lists["a"]) == 5
    assert world.last()["summary"].startswith("failed") and world.last()["retry_at"] == world.t + 3600
    assert world.state.downloads_used("me", world.t - 1)[0] == 0


@pytest.mark.parametrize(
    ("error", "counted"),
    [
        (HttpError(403, "x"), 0),
        (urllib.error.URLError(ConnectionRefusedError()), 0),
        (HttpError(502, "x"), 5),  # it may have taken the request
        (urllib.error.URLError(TimeoutError()), 5),
    ],
)
def test_a_request_that_never_arrived_doesnt_count(world, error, counted):
    world.subscribe("a", 5)
    world.trawlerr.down = error
    world.tick()
    assert world.state.downloads_used("me", 0)[0] == counted


def test_the_nearest_setting_applies(world):
    cfg, me = world.cfg, world.cfg.users[0]
    sub = config.Subscription("a")
    assert cfg.downloads_for(sub) == (50, 100)
    me.downloads_per_run, me.downloads_per_day = "unlimited", 0
    assert cfg.downloads_for(sub) == (None, 0)
    sub.downloads_per_run = 0
    assert cfg.downloads_for(sub) == (0, 0)


def test_unlimited_and_by_hand(world):
    world.cfg.limits.downloads_per_run = world.cfg.limits.downloads_per_day = "unlimited"
    world.subscribe("a", 300)
    world.tick()
    assert len(world.trawlerr.asked) == 300
    world.cfg.limits.downloads_per_run = 1
    world.subscribe("b", 3)
    args = (world.cfg, world.trawlerr, world.state, lambda u: world.nav, world.cfg.subscriptions[1])
    _, result = subscriptions.sync(*args, now=lambda: world.t)
    assert result["over_limit"] == [2, 3]
    _, result = subscriptions.sync(*args, now=lambda: world.t, limited=False)
    assert result["over_limit"] == [] and result["tracks_in_playlist"] == 3


@pytest.mark.parametrize("value", ["-1", "true", "2.5", '"lots"', '"0"'])
@pytest.mark.parametrize("section", ["[limits]", "[[users]]\nname = 'me'", "[[subscriptions]]\nsource = 'a'"])
def test_limits_are_checked(tmp_path, section, value):
    (tmp_path / "c.toml").write_text(f"{section}\ndownloads_per_run = {value}\n")
    with pytest.raises(ValueError, match="downloads_per_run"):
        config.load(str(tmp_path / "c.toml"))


def test_two_runs_cant_both_have_the_last_places(tmp_path):
    states = [State(str(tmp_path / "s.db")) for _ in range(6)]
    got, start = [], threading.Barrier(len(states))

    def run(state, i):
        a = limits.Allowance(state, "me", f"list{i}", None, per_run=50, per_day=100, tool="t", now=lambda: 10**9)
        start.wait()
        got.append(len(a.take([{"n": n} for n in range(40)])))

    runs = [threading.Thread(target=run, args=(s, i)) for i, s in enumerate(states)]
    [t.start() for t in runs]
    [t.join() for t in runs]
    assert sorted(got) == [0, 0, 0, 20, 40, 40]


def test_the_command_shows_what_is_used(tmp_path, capsys):
    (tmp_path / "c.toml").write_text(
        f'[state]\ndatabase = "{tmp_path}/s.db"\n[limits]\ndownloads_per_day = 3\n[[users]]\nname = "me"\n'
        '[[users]]\nname = "other"\ndownloads_per_day = "unlimited"\n'
    )
    limits.Allowance(State(f"{tmp_path}/s.db"), "me", "a", None, per_run=None, per_day=3, tool="t").take(
        [{"n": 1}, {"n": 2}]
    )
    cli.main(["--config", str(tmp_path / "c.toml"), "limits"])
    out = capsys.readouterr().out
    assert "me: 2 of 3 " in out and "other: 0 of unlimited " in out


def old_database(path):
    """As 0.7 leaves it."""
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            SCHEMA + "ALTER TABLE syncs ADD COLUMN retry_at REAL;"
            "ALTER TABLE syncs ADD COLUMN tries INTEGER NOT NULL DEFAULT 0;"
            "ALTER TABLE plans ADD COLUMN trawlerr_request TEXT;"
            "INSERT INTO playlists VALUES ('me', 'lb:x', 'p1', 'Mine', 5);"
        )


def test_an_upgrade_keeps_a_copy_and_happens_once(tmp_path):
    path = str(tmp_path / "s.db")
    old_database(path)
    states = []
    runs = [threading.Thread(target=lambda: states.append(State(path))) for _ in range(5)]
    [t.start() for t in runs]
    [t.join() for t in runs]
    assert len(states) == 5 and all(s.playlist_for("me", "lb:x")["playlist_id"] == "p1" for s in states)
    copy = tmp_path / f"s.db.before-layout-{LAYOUT}"
    with contextlib.closing(sqlite3.connect(copy)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute("SELECT playlist_id FROM playlists").fetchall() == [("p1",)]
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'downloads'").fetchone()


def test_a_new_database_has_no_copy_and_a_newer_one_is_left_alone(tmp_path):
    path = str(tmp_path / "s.db")
    state = State(path)
    assert not list(tmp_path.glob("*before*"))
    state.conn.execute("PRAGMA user_version = 99")
    assert State(path)._layout() == 99
