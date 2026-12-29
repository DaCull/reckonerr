"""Songs a listener adds to a playlist by hand: dropped at the next run, or kept."""

import pytest
from test_memory import DAY, Remembering

from reckonerr import cli, config, delivery
from reckonerr.state import State


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = Remembering(tmp_path, monkeypatch)
    w.subscribe("a", 4, every="daily")
    w.tick()
    return w


@pytest.fixture
def keeping(world):
    world.state.keep_added("me", "a", True)
    return world


def test_dropped_by_default_and_not_brought_back_later(world):
    world.nav.lists["a"].append("nd-mine")
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a3", "a4"]
    world.state.keep_added("me", "a", True)
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a3", "a4"]


def test_kept_where_they_were_put(keeping):
    keeping.nav.lists["a"] = ["nd-first", "nd-a1", "nd-x", "nd-y", "nd-a2", "nd-a3", "nd-a4", "nd-last"]
    for _ in range(3):
        keeping.tick(DAY)
        assert keeping.songs == ["first", "a1", "x", "y", "a2", "a3", "a4", "last"]
    keeping.lists["a"] = ["a3", "b1", "a2"]  # the source changes: a1 goes, the order too
    keeping.tick(DAY)
    assert sorted(keeping.songs) == sorted(["first", "a3", "b1", "a2", "x", "y", "last"])
    assert keeping.songs[0] == "first" and [d[1] for d in keeping.did()] == ["added"] * 4


def test_where_they_go():
    f = delivery.with_added
    assert f(["a", "b"], ["a", "x", "b"], ["x"]) == ["a", "x", "b"]
    assert f(["n1", "n2"], ["a", "b", "x"], ["x"]) == ["n1", "n2", "x"]  # all new: at the end
    assert f(["n1", "n2"], ["x", "a"], ["x"]) == ["x", "n1", "n2"]
    assert f(["a", "b"], ["a", "b"], ["x"]) == ["a", "b", "x"]  # not there just now
    assert f([], ["a", "x", "y"], ["y", "x"]) == ["x", "y"]


def test_taking_your_own_song_out_again(keeping):
    keeping.nav.lists["a"].append("nd-mine")
    keeping.tick(DAY)
    keeping.nav.lists["a"].remove("nd-mine")
    keeping.tick(DAY)
    assert keeping.songs == ["a1", "a2", "a3", "a4"] and keeping.memory.removals() == []


def test_a_song_of_yours_the_source_lists_for_a_while(keeping):
    keeping.nav.lists["a"].append("nd-new")
    keeping.tick(DAY)
    keeping.lists["a"] = ["new", "a1"]
    keeping.tick(DAY)
    assert keeping.songs == ["new", "a1"]  # once
    keeping.lists["a"] = ["a1"]
    keeping.tick(DAY)
    assert sorted(keeping.songs) == ["a1", "new"]


def test_a_removed_song_put_back_stays_though_the_source_dropped_it(keeping):
    keeping.nav.lists["a"].remove("nd-a2")
    keeping.tick(DAY)
    keeping.nav.lists["a"].append("nd-a2")
    keeping.lists["a"] = ["a1", "a3"]
    keeping.tick(DAY)
    keeping.tick(DAY)
    assert keeping.songs == ["a1", "a3", "a2"]


def test_a_missing_file_or_a_failed_change_doesnt_lose_them(keeping):
    keeping.nav.lists["a"].append("nd-mine")
    keeping.tick(DAY)
    keeping.nav.missing.add("nd-mine")
    keeping.look(DAY)
    keeping.tick(DAY)
    keeping.nav.missing.clear()
    keeping.look(DAY)
    keeping.tick(DAY)
    assert keeping.songs == ["a1", "a2", "a3", "a4", "mine"]
    keeping.nav.fail_after_change = True
    keeping.tick(DAY)
    assert keeping.songs == ["a1"]
    keeping.nav.fail_after_change = False
    keeping.look(DAY)
    keeping.tick(3600)
    assert keeping.songs == ["a1", "a2", "a3", "a4", "mine"]
    assert [d[:2] for d in keeping.did()] == [("mine", "added")]


def test_the_nearest_setting_applies(world, tmp_path):
    cfg, me = world.cfg, world.cfg.users[0]
    sub = cfg.subscriptions[0]
    assert not cfg.keep_added(me, "a") and not cfg.keep_added(me, "by hand")
    cfg.playlists.keep_added_imports = True
    assert not cfg.keep_added(me, "a") and cfg.keep_added(me, "by hand")
    sub.keep_added = True
    assert cfg.keep_added(me, "a")
    world.nav.lists["a"].append("nd-mine")
    world.tick(DAY)
    assert world.songs[-1] == "mine"
    world.state.keep_added("me", "a", False)  # the playlist's own setting comes first
    world.tick(DAY)
    assert "mine" not in world.songs
    for text in ("[playlists]\nkeep_added_imports = 1", '[[subscriptions]]\nsource = "a"\nkeep_added = "yes"'):
        (tmp_path / "c.toml").write_text(text)
        with pytest.raises(ValueError, match="true or false"):
            config.load(str(tmp_path / "c.toml"))


def test_an_import_can_set_it(world):
    d = delivery.ServerPlaylist(world.nav, world.state, world.cfg.users[0], lambda: world.t, choice=True)
    world.nav.lists["a"].append("nd-mine")
    d.look("a")
    d.publish("a", "a", ["nd-a1"], "", [("nd-a1", 1)])
    assert world.songs == ["a1", "mine"] and world.state.playlist_for("me", "a")["keep_added"] == 1


def test_the_commands(world, tmp_path, capsys):
    (tmp_path / "c.toml").write_text(
        f'[state]\ndatabase = "{tmp_path}/s.db"\n[playlists]\nkeep_added_imports = true\n[[users]]\nname = "me"\n'
    )
    args = ["--config", str(tmp_path / "c.toml")]
    cli.main([*args, "playlists"])
    out = capsys.readouterr().out
    assert '1. me: "a"' in out and "songs you add: kept (by default)" in out
    cli.main([*args, "keep-added", "1", "off"])
    cli.main([*args, "playlists"])
    assert "dropped at the next run (set for this playlist)" in capsys.readouterr().out
    cli.main([*args, "keep-added", "1", "default"])
    assert world.state.playlist_for("me", "a")["keep_added"] is None
    with pytest.raises(SystemExit):
        cli.main([*args, "keep-added", "9", "on"])


def test_additions_noted_by_the_version_before_are_kept(world, tmp_path):
    world.nav.lists["a"].append("nd-mine")
    world.look(DAY)
    c = world.state.conn
    c.executescript(
        "DROP TABLE api_keys; DROP TABLE gathered; DROP TABLE added;"
        "DROP TABLE web_sessions; DROP TABLE radios; DROP TABLE radio_defaults; DROP TABLE hidden_artists;"
        "DROP TABLE skip_rules;"
        "DROP TABLE plays; DROP TABLE facts; DROP TABLE unsure_choices; ALTER TABLE playlists DROP COLUMN unsure;"
        "ALTER TABLE playlists DROP COLUMN keep_added; PRAGMA user_version = 3;"
    )
    world.state = State(str(tmp_path / "s.db"))
    world.state.keep_added("me", "a", True)
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a3", "a4", "mine"]
