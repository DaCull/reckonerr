"""Radios that renew themselves: which songs go, where the new ones come, and when."""

import time

import pytest
from test_radio import ctx, web, youtube  # noqa: F401 - fixtures
from test_web import RADIO, saved, site  # noqa: F401 - a fixture

from reckonerr import cli, config, renew, station
from reckonerr.renew import Old
from reckonerr.sources import Entry
from reckonerr.state import State

KEY = ("me", station.key_for("Sunday"))


def old(n, artist, **more):
    return Old(Entry(n, artist, f"Song {n:02}", None, None, None, None), n, more.pop("sid", f"s{n}"), **more)


def test_which_songs_go():
    olds = [
        old(1, "A", since=1),
        old(2, "B", since=1, heard=True),
        old(3, "C", since=2, heard=True),
        old(4, "D", since=1, heard=True, starred=True),
        old(5, "E", since=3, rating=2),
        old(6, "F", since=3, sid=None),
        old(7, "G", since=2, sid=None, coming=True),
    ]

    def gone(keep):
        stay, go = renew.split(olds, keep, 1)
        assert [o for o in olds if o in stay] == stay and len(stay) + len(go) == len(olds)
        return [o.row for o in go]

    assert gone(7) == [6]  # what never came makes way in any case
    assert gone(5) == [5, 6] and gone(4) == [2, 5, 6] and gone(3) == [1, 2, 5, 6]
    assert gone(1) == [1, 2, 3, 5, 6, 7] and gone(0) == [1, 2, 3, 4, 5, 6, 7]


def test_new_songs_take_the_places():
    olds = [old(1, "A"), old(2, "B"), old(3, "C"), old(4, "D")]
    stay = [olds[0], olds[2]]
    by = {"x": "c", "y": "d", "z": "z"}.get
    assert renew.merge(olds, stay, ["x", "y", "z"], by) == [olds[0], "y", olds[2], "z", "x"]
    assert renew.merge(olds, stay, ["z"], by) == [olds[0], "z", olds[2]]
    assert renew.merge([], [], ["x", "y"], by) == ["x", "y"]


def test_how_many_change():
    cfg = config.Config()
    assert [renew.share(cfg, None, n) for n in (24, 9, 1, 0)] == [12, 4, 1, 0]
    assert [renew.share(cfg, c, 9) for c in (1, 9, 50)] == [1, 9, 9]


def finish(site, job="0"):  # noqa: F811
    site.trawlerr.set("fetched", *range(len(site.trawlerr.jobs[job])), job=job)
    site.tick()


def name(s):
    return f"{s['artist']} - {s['title']}"  # several of the artists have a Song 01


def now_in(site, pid):  # noqa: F811
    p = site.ask(f"/playlists/{pid}")[1]
    rows = [*p["songs"], *(s for s in p["left_out"] if s["status"] != "removed")]
    return [name(s) for s in sorted(rows, key=lambda s: s["position"])], p


@pytest.mark.parametrize("change", [1, 3, None, 9])
def test_some_change_and_the_rest_stays(site, change):  # noqa: F811
    _, pid = saved(site, every="weekly", change=change)
    finish(site)
    before, p = now_in(site, pid)
    assert p["songs_there"] == 10 and p["renewal"]["change"] == (change or 4) and p["renewal"]["of"] == 9
    why = {name(s): s["reason"] for s in p["songs"]}
    assert site.ask(f"/playlists/{pid}/renew", {})[0] == 202
    site.settle()
    after, p = now_in(site, pid)
    assert len(after) == 10 == len(set(after)) and after[0] == before[0]
    assert len(set(before) - set(after)) == (change or 4)
    assert all(before[i] == after[i] for i in range(10) if after[i] in before)  # none of them moved
    assert all(s["reason"] == why[name(s)] for s in p["songs"] if name(s) in why)
    assert p["radio"]["starts"] and p["renewal"]["every"] == "weekly" and not p["renewal"]["failed"]
    there = len(site.homes["me"].lists["Sunday"])
    assert there == p["songs_there"] and p["coming"] == 10 - there
    if p["coming"]:
        finish(site, "1")
    assert len(site.homes["me"].lists["Sunday"]) == 10 and len(site.ask("/runs")[1]["runs"]) == 2


def test_songs_under_way_arent_asked_for_again(site):  # noqa: F811
    _, pid = saved(site)
    site.trawlerr.set("not_found", 0)
    site.tick()
    first = [name(t) for t in site.trawlerr.jobs["0"]]
    used = site.ask("/limits")[1]["limits"][0]["used"]
    assert site.ask(f"/playlists/{pid}/renewal", {"every": None, "change": 1})[0] == 200
    site.ask(f"/playlists/{pid}/renew", {})
    site.settle()
    after, p = now_in(site, pid)
    assert first[0] not in after and set(first[1:]) <= set(after)
    asked = [name(t) for job, ts in site.trawlerr.jobs.items() if job != "0" for t in ts]
    assert not set(asked) & set(first) and len(after) == 10
    assert site.ask("/limits")[1]["limits"][0]["used"] == used + len(asked)
    finish(site)  # what was asked for the first time still arrives, in the renewed playlist
    if asked:
        finish(site, "1")
    assert len(site.homes["me"].lists["Sunday"]) == 10


def test_removed_songs_and_their_own(site):  # noqa: F811
    _, pid = saved(site)
    finish(site)
    site.cfg.playlists.keep_added_imports = True
    mine = site.homes["me"].lists["Sunday"]
    before, _ = now_in(site, pid)
    gone = before[4]
    mine[4] = "own"
    site.ask(f"/playlists/{pid}/renewal", {"change": 1})
    for _ in range(3):
        site.ask(f"/playlists/{pid}/renew", {})
        site.settle()
        after, p = now_in(site, pid)
        assert gone not in after and [name(s) for s in p["removed"]] == [gone] and p["renewal"]["failed"] is None
        assert "own" in site.homes["me"].lists["Sunday"] and len(after) == 10


def test_nothing_is_changed_when_it_goes_wrong(site, monkeypatch):  # noqa: F811
    _, pid = saved(site)
    finish(site)
    before = list(site.homes["me"].lists["Sunday"])
    monkeypatch.setattr(renew.radio.Radio, "prepare", lambda *a, **kw: (_ for _ in ()).throw(OSError("no network")))
    site.ask(f"/playlists/{pid}/renew", {})
    site.settle()
    assert site.homes["me"].lists["Sunday"] == before
    assert site.ask(f"/playlists/{pid}")[1]["renewal"]["failed"] == "no network"


def test_deleted_while_new_songs_are_looked_for(site, monkeypatch):  # noqa: F811
    _, pid = saved(site)
    finish(site)
    real = renew.radio.Radio.prepare

    def prepare(*a, **kw):
        site.api.delete({"me"}, pid)
        return real(*a, **kw)

    monkeypatch.setattr(renew.radio.Radio, "prepare", prepare)
    site.ask(f"/playlists/{pid}/renew", {})
    site.settle()
    assert not site.homes["me"].lists and site.ask("/playlists")[1]["playlists"] == []


def due(site):  # noqa: F811
    renew.run_due(site.cfg, site.trawlerr, site.state, site.api.server_for, now=lambda: site.t)
    return len(site.ask("/runs")[1]["runs"])


def test_on_a_schedule(site, monkeypatch):  # noqa: F811
    _, pid = saved(site, every="weekly")
    saved(site, name="Monday")  # doesn't renew itself
    finish(site)
    next_ = site.ask(f"/playlists/{pid}")[1]["renewal"]["next"]
    assert time.strftime("%H:%M", time.localtime(next_)) == "04:30" and 6 * 86400 < next_ - site.t < 8 * 86400
    assert due(site) == 2
    site.t = next_ - 60
    assert due(site) == 2
    site.t = next_ + 60
    assert due(site) == 3 and due(site) == 3
    later = site.ask(f"/playlists/{pid}")[1]["renewal"]["next"]
    assert abs(later - next_ - 7 * 86400) <= 3600
    # one that fails is tried again an hour later, and keeps its days
    real = renew.radio.Radio.prepare
    monkeypatch.setattr(renew.radio.Radio, "prepare", lambda *a, **kw: (_ for _ in ()).throw(OSError("no network")))
    site.t = later + 60
    assert due(site) == 3
    r = site.ask(f"/playlists/{pid}")[1]["renewal"]
    assert r["failed"] == "no network" and r["next"] == site.t + renew.RETRY_S
    for _ in range(renew.RETRIES):
        site.t += renew.RETRY_S
        due(site)
    assert site.ask(f"/playlists/{pid}")[1]["renewal"]["next"] > later + 6 * 86400  # it gave up until next week
    monkeypatch.setattr(renew.radio.Radio, "prepare", real)
    site.t = site.ask(f"/playlists/{pid}")[1]["renewal"]["next"]
    assert due(site) == 4 and not site.ask(f"/playlists/{pid}")[1]["renewal"]["failed"]
    # deleted in the music app: it stays deleted
    del site.homes["me"].lists["Sunday"]
    site.t += 8 * 86400
    assert due(site) == 4 and "Sunday" not in site.homes["me"].lists
    assert site.state.radio(*KEY)["every"] is None


def test_what_a_schedule_can_be(site):  # noqa: F811
    _, pid = saved(site, every="daily", change=2)
    ask = lambda **body: site.ask(f"/playlists/{pid}/renewal", body)  # noqa: E731
    for bad in ({"every": "hourly"}, {"every": "6h"}, {"every": "0d"}, {"every": "400d"}, {"every": 7}, {"every": "x"},
                {"change": 0}, {"change": True}, {"change": "2"}, {"change": 501}):  # fmt: skip
        assert ask(**bad)[0] == 400, bad
    r = site.ask(f"/playlists/{pid}")[1]["renewal"]
    site.t += 3600
    assert ask(every="daily", change=5)[1]["renewal"] | {"change": 2} == r  # its time stays
    assert ask(every=None)[1]["renewal"]["next"] is None
    assert site.ask(f"/playlists/{pid}/renewal", {}, who="other")[0] == 404
    assert site.ask(f"/playlists/{pid}/renew", {}, who="other")[0] == 404
    # made again under the same name, it keeps its schedule unless told otherwise
    ask(every="14d", change=3)
    saved(site, replace=True)
    assert site.state.radio(*KEY)["every"] == "14d" and site.state.radio(*KEY)["change"] == 3
    saved(site, replace=True, every=None)
    assert site.state.radio(*KEY)["every"] is None


def test_a_starting_song_never_goes(site):  # noqa: F811
    _, pid = saved(site)
    finish(site)
    site.ask(f"/playlists/{pid}/renewal", {"change": 500})
    for _ in range(2):
        site.ask(f"/playlists/{pid}/renew", {})
        site.settle()
        assert now_in(site, pid)[0][0] == name(RADIO["start"][0])


def test_a_starting_song_being_fetched(site):  # noqa: F811
    home = site.homes["me"]
    home.owned = home.owned[1:]
    _, pid = saved(site)
    start = name(RADIO["start"][0])
    assert start in [name(t) for t in site.trawlerr.jobs["0"]]
    site.ask(f"/playlists/{pid}/renew", {})
    site.settle()
    assert now_in(site, pid)[0][0] == start
    assert start not in [name(t) for t in site.trawlerr.jobs.get("1", [])]
    finish(site)
    assert "got-0-0" in home.lists["Sunday"]


def test_radios_from_before(tmp_path):
    path = str(tmp_path / "s.db")
    state = State(path)
    state.keep_recipe(*KEY, {"starts": [["Example Band", "Night Drive"]]})
    for column in ("every", "change", "last_run", "retry_at", "tries", "said"):
        state._exec(f"ALTER TABLE radios DROP COLUMN {column}")
    state._exec("DROP TABLE hidden_artists")
    state._exec("DROP TABLE unsure_choices")
    state._exec("DROP TABLE facts")
    state._exec("DROP TABLE plays")
    state._exec("DROP TABLE skip_rules")
    state._exec("ALTER TABLE playlists DROP COLUMN unsure")
    state._exec("PRAGMA user_version = 7")
    r = State(path).radio(*KEY)
    assert r["every"] is None and r["recipe"]["starts"] and renew.next_run(config.Config(), r) is None


def test_config():
    cfg = config.Config()
    assert not [p for p in config.problems(cfg) if "renew" in p]
    cfg.renew.at, cfg.renew.change = "4:30", 0
    assert len([p for p in config.problems(cfg) if "renew" in p]) == 2


def test_from_the_terminal(site, monkeypatch, capsys):  # noqa: F811
    _, pid = saved(site)
    finish(site)
    monkeypatch.setattr(cli.config, "load", lambda path=None: site.cfg)
    monkeypatch.setattr(cli, "State", lambda *a, **kw: site.state)
    monkeypatch.setattr(cli, "Trawlerr", lambda *a, **kw: site.trawlerr)
    monkeypatch.setattr(cli.Ctx, "server", lambda self, u: site.homes[u.name])

    def run(*args):
        cli.main(["renew", "--user", "me", *args])
        return capsys.readouterr().out

    assert "Sunday: never" in run()
    assert "renews itself weekly" in run("Sunday", "--every", "weekly", "--change", "2")
    assert "Sunday: weekly, next" in run() and site.ask(f"/playlists/{pid}")[1]["renewal"]["change"] == 2
    capsys.readouterr()
    assert "Sunday" in run("Sunday") and len(site.ask("/runs")[1]["runs"]) == 2
    site.homes["me"].lists.clear()
    with pytest.raises(SystemExit, match="deleted"):
        run("Sunday")
