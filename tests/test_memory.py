"""What reckonerr remembers: songs, runs, and what the listener did."""

import contextlib
import json
import sqlite3

import pytest
from test_limits import World, old_database

from reckonerr import cli, config, delivery, importer, memory, subscriptions
from reckonerr.state import LAYOUT, State

DAY = 86400
M1, M2 = "aaaaaaaa-0000-0000-0000-000000000001", "aaaaaaaa-0000-0000-0000-000000000002"


class Server:
    """A music server with files: a missing one disappears from playlists, but isn't gone."""

    def __init__(self):
        self.files, self.lists, self.missing, self.trouble = {}, {}, set(), None
        self.fail_after_change = False

    def file(self, sid):
        title = sid.removeprefix("nd-").split("#")[0]
        new = {"title": title, "artist": "Example Band", "length": 200, "plays": 0, "rating": 0, "starred": 0}
        return self.files.setdefault(sid, {"server_song_id": sid, "mbid": None, **new})

    def exists(self, pid):
        return pid in self.lists

    def playlist_entries(self, pid):
        if self.trouble:
            raise self.trouble
        return [dict(self.file(s)) for s in self.lists[pid] if s not in self.missing]

    def song_there(self, sid):
        return sid in self.files and sid not in self.missing

    def playlist_songs(self, pid):
        return [e["server_song_id"] for e in self.playlist_entries(pid)]

    def create(self, name, songs):
        self.lists[name] = list(songs)
        return name

    def replace(self, pid, songs):
        if self.fail_after_change:
            self.lists[pid] = list(songs)[:1]
            raise OSError("cut off")
        self.lists[pid] = list(songs)
        return pid

    def describe(self, *a):
        pass


class Remembering(World):
    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.nav = Server()
        self.memory = self.state.memory

    @property
    def songs(self):
        return [s.removeprefix("nd-") for s in self.nav.lists["a"]]

    def look(self, seconds=0):
        self.t += seconds
        delivery.look_due(self.cfg, self.state, lambda u: self.nav, now=lambda: self.t)

    def did(self):
        rows = self.state.all("SELECT r.*, s.title FROM reactions r JOIN songs s ON s.id = r.song_id ORDER BY r.id")
        return [(r["title"], r["kind"], r["value"]) for r in rows]


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = Remembering(tmp_path, monkeypatch)
    w.subscribe("a", 4, every="daily")
    w.tick()
    assert w.songs == ["a1", "a2", "a3", "a4"]
    return w


# -- songs taken out and put back ----------------------------------------------


def test_a_removed_song_stays_out(world):
    world.nav.lists["a"].remove("nd-a2")
    for _ in range(3):
        world.tick(DAY)
        assert world.songs == ["a1", "a3", "a4"]
    assert world.did() == [("a2", "removed", None)]
    assert [r["title"] for r in world.memory.removals("me")] == ["a2"]


def test_only_in_that_playlist(world):
    world.subscribe("b", 1, every="daily")
    world.lists["b"] = ["a2"]
    world.tick()
    world.nav.lists["a"].remove("nd-a2")
    world.tick(DAY)
    assert "a2" not in world.songs and world.nav.lists["b"] == ["nd-a2"]


def test_a_removed_song_isnt_downloaded_again(world):
    world.nav.lists["a"].remove("nd-a2")
    world.look(DAY)
    del world.trawlerr.owned["a2"]  # cleaned up since
    asked = len(world.trawlerr.asked)
    world.tick(DAY)
    assert len(world.trawlerr.asked) == asked


def test_adding_it_again_brings_it_back(world):
    world.nav.lists["a"].remove("nd-a2")
    world.tick(DAY)
    world.nav.lists["a"].append("nd-a2")  # by hand, at the end
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a3", "a4"]  # back in its place
    assert world.memory.removals() == [] and [d[1] for d in world.did()] == ["removed", "restored"]
    world.nav.lists["a"].remove("nd-a2")  # and out again
    world.tick(DAY)
    assert world.songs == ["a1", "a3", "a4"]


def test_restoring_by_command(world, tmp_path, capsys):
    world.nav.lists["a"].remove("nd-a2")
    world.tick(DAY)
    (tmp_path / "c.toml").write_text(f'[state]\ndatabase = "{tmp_path}/s.db"\n[[users]]\nname = "me"\n')
    args = ["--config", str(tmp_path / "c.toml")]
    cli.main([*args, "removed"])
    line = capsys.readouterr().out.splitlines()[0]
    assert "Example Band - a2" in line and '''me's "a"''' in line
    cli.main([*args, "restore", line.split(".")[0].strip()])
    with pytest.raises(SystemExit):
        cli.main([*args, "restore", "999"])
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a3", "a4"]


# -- what mustn't be taken for a removal ---------------------------------------


def test_a_missing_file_isnt_a_removal(world):
    world.nav.missing.add("nd-a2")
    world.look(DAY)
    assert world.did() == []
    world.tick(DAY)
    world.nav.missing.clear()
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a3", "a4"] and world.did() == []


def test_a_deleted_file_isnt_a_removal(world):
    world.nav.lists["a"].remove("nd-a2")
    del world.nav.files["nd-a2"]
    world.look(DAY)
    assert world.did() == []


def test_another_file_for_the_same_song_isnt_a_removal(world):
    """trawlerr swaps a loose copy for the album's: the old file may linger a while."""
    world.nav.file("nd-a2#album")["plays"] = 7
    world.nav.lists["a"][1] = "nd-a2#album"
    world.look(DAY)
    assert world.did() == []  # and its seven plays aren't new ones
    world.nav.files["nd-a2#album"]["plays"] = 9
    world.look(DAY)
    assert world.did() == [("a2", "played", 2)]


@pytest.mark.parametrize("left", [0, 5])
def test_many_songs_gone_at_once_is_a_fault(tmp_path, monkeypatch, left):
    world = Remembering(tmp_path, monkeypatch)
    world.subscribe("a", 20)
    world.tick()
    full = list(world.nav.lists["a"])
    world.nav.lists["a"] = full[:left]
    world.tick(DAY)
    assert world.nav.lists["a"] == full and world.memory.removals() == []


def test_a_change_cut_short_isnt_a_removal(world):
    world.nav.fail_after_change = True
    world.tick(DAY)
    assert world.last()["summary"].startswith("failed") and len(world.nav.lists["a"]) == 1
    world.look(DAY)
    world.nav.fail_after_change = False
    world.tick(3600)
    assert world.songs == ["a1", "a2", "a3", "a4"] and world.memory.removals() == []


def test_trouble_reading_leaves_the_playlist_alone(world):
    world.nav.lists["a"].remove("nd-a2")
    world.nav.trouble = OSError("restarting")
    world.tick(DAY)
    assert world.last()["summary"].startswith("failed") and world.songs == ["a1", "a3", "a4"]
    world.nav.trouble = None
    world.tick(3600)  # the hourly retry: the removal still counts
    assert world.songs == ["a1", "a3", "a4"]


def test_a_deleted_playlist_says_nothing_about_its_songs(world):
    del world.nav.lists["a"]
    world.look(DAY)
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a3", "a4"] and world.did() == []


def test_a_song_that_left_the_source_isnt_a_removal(world):
    world.lists["a"] = ["a1", "a3"]
    world.tick(DAY)
    world.lists["a"] = ["a1", "a2", "a3"]
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a3"] and world.did() == []


# -- plays, ratings, stars -----------------------------------------------------


def test_reactions_are_noted_once(world):
    world.nav.files["nd-a1"].update(plays=3, rating=5, starred=1)
    world.look(DAY)
    world.look(DAY)
    world.nav.files["nd-a1"].update(plays=4, rating=0)
    world.tick(DAY)
    assert world.did() == [
        ("a1", "played", 3), ("a1", "rated", 5), ("a1", "starred", 1), ("a1", "played", 1), ("a1", "rated", 0),
    ]  # fmt: skip


def test_the_playlist_is_read_once_a_day(world):
    reads = []
    real = world.nav.playlist_entries
    world.nav.playlist_entries = lambda pid: reads.append(world.t) or real(pid)
    for _ in range(48 * 4):
        world.look(900)
    assert len(reads) == 2
    world.nav.trouble = OSError("away")
    reads.clear()
    for _ in range(48 * 4):
        world.look(900)
    assert 20 <= len(reads) <= 25  # a failed reading is tried again hourly


def test_songs_of_the_listeners_own(world):
    world.nav.lists["a"].append("nd-mine")
    world.look(DAY)
    world.nav.lists["a"].remove("nd-mine")
    world.look(DAY)
    assert world.did() == [("mine", "added", None)] and world.memory.removals() == []


def test_a_server_that_cant_tell_notes_nothing(world):
    for f in world.nav.files.values():
        f.update(plays=None, rating=None, starred=None)
    world.look(DAY)
    for f in world.nav.files.values():
        f.update(plays=5, rating=5, starred=1)
    world.look(DAY)
    assert world.did() == []


# -- runs ------------------------------------------------------------------------


def test_a_run_that_changes_nothing_isnt_a_new_one(world):
    for _ in range(5):
        world.tick(DAY)
    runs = world.memory.runs()
    assert len(runs) == 1 and runs[0]["last_seen"] == world.t and runs[0]["offered"] == 4
    world.lists["a"].append("new")
    world.tick(DAY)
    assert [r["songs"] for r in world.memory.runs()] == [5, 4]


def test_looking_for_a_missing_song_daily_doesnt_fill_the_history(tmp_path, monkeypatch):
    world = Remembering(tmp_path, monkeypatch)
    world.subscribe("a", 3, every="hourly")
    world.trawlerr.states["a3"] = "not_found"
    for _ in range(24 * 5):
        world.tick(3600)
    assert len(world.memory.runs()) == 1


def test_the_history_shows_what_was_done(world, tmp_path, capsys):
    world.nav.files["nd-a1"].update(plays=1, starred=1)
    world.nav.lists["a"].remove("nd-a2")
    world.look(DAY)
    (tmp_path / "c.toml").write_text(f'[state]\ndatabase = "{tmp_path}/s.db"\n[[users]]\nname = "me"\n')
    args = ["--config", str(tmp_path / "c.toml"), "history"]
    cli.main(args)
    assert '1. "a" (me)' in capsys.readouterr().out
    cli.main([*args, "1"])
    out = capsys.readouterr().out
    assert "Example Band - a1  (played 1 time, starred)" in out and "Example Band - a2  (removed by you)" in out
    cli.main([*args, "1", "--json"])
    assert len(json.loads(capsys.readouterr().out)["songs"]) == 4
    with pytest.raises(SystemExit):
        cli.main([*args, "99"])


# -- which songs are the same ----------------------------------------------------


@pytest.fixture
def ident(tmp_path):
    state = State(str(tmp_path / "s.db"))

    def look_up(**kw):
        with state.write() as c:
            return memory.identify(c, **{"artist": "Scott Joplin", "title": "Maple Leaf Rag", **kw})

    look_up.state = state
    return look_up


def test_the_same_song(ident):
    one = ident(length=190)
    assert ident(length=192.5) == one and ident(artist="SCOTT JOPLIN", title="Maple leaf rag!") == one
    assert ident(length=300) != one and ident(title="The Entertainer") != one
    assert ident(length=190, mbid=M1) == one  # its ID is learnt
    assert ident(title="Something else", mbid=M1.upper()) == one
    assert ident(length=190, mbid=M2) != one  # another recording
    assert ident(artist="A & B feat. C", title="x") == ident(artist="A • B, C", title="X")
    nameless = [ident(artist="", title="", mbid=m) for m in ("c" * 8 + M1[8:], "d" * 8 + M1[8:])]
    assert nameless[0] != nameless[1]


def test_two_entries_that_turn_out_to_be_one_are_merged(ident):
    a, b = ident(mbid=M1), ident(title="Maple Leaf (Rag)", artist="Joplin", server_song_id="nd-1")
    with ident.state.write() as c:
        c.execute(
            "INSERT INTO reactions (user, source_key, song_id, kind, at) VALUES ('me', 'x', ?, 'played', 1)", (b,)
        )
        for song in (a, b):
            c.execute("INSERT INTO removed (user, source_key, song_id, at) VALUES ('me', 'x', ?, 1)", (song,))
        kept = memory._link(c, a, "nd-1")
        assert kept == a and memory._now_called(c, b) == a
    assert ident(server_song_id="nd-1") == a
    assert [r["song_id"] for r in ident.state.all("SELECT song_id FROM reactions")] == [a]
    assert ident.state.memory.removed("me", "x") == {a}
    assert ident(title="Something new") not in (a, b)  # a number is never used again


def test_two_recordings_with_one_file_stay_two(ident):
    a, b = ident(mbid=M1), ident(mbid=M2)
    with ident.state.write() as c:
        memory._link(c, a, "nd-1")
        memory._link(c, b, "nd-1")
    assert ident(mbid=M1) == a and ident(mbid=M2) == b


def test_one_file_for_two_songs_asked_for(world):
    """Both leave with it, and it isn't seen as gone while it's there."""
    world.trawlerr.owned["a3"] = "nd-a2"
    world.tick(DAY)
    assert world.nav.lists["a"] == ["nd-a1", "nd-a2", "nd-a2", "nd-a4"]
    world.nav.files["nd-a2"]["plays"] = 1
    world.look(DAY)
    assert [d[1:] for d in world.did()] == [("played", 1)]
    world.nav.lists["a"] = ["nd-a1", "nd-a4"]
    world.tick(DAY)
    assert world.nav.lists["a"] == ["nd-a1", "nd-a4"]


# -- upgrades and forgetting -------------------------------------------------------


def test_old_plans_become_the_first_history(tmp_path):
    path = str(tmp_path / "s.db")
    old_database(path)
    row = {
        "n": 1,
        "entry": {"artist": "Scott Joplin", "title": "Maple Leaf Rag"},
        "navidrome_id": "nd-1",
        "status": "owned",
    }
    lost = {"n": 2, "entry": {"artist": "Example Band", "title": "Night Drive"}, "status": "fetch"}
    result = {"missing": [{"n": 2, "why": "no matching file"}]}
    with contextlib.closing(sqlite3.connect(path)) as conn:
        put = "INSERT INTO plans (id, user, source_key, source_ref, name, created, rows, applied, result) "
        put += "VALUES (?, 'me', 'lb:x', 'x', 'Mine', 1, ?, ?, ?)"
        conn.execute(put, ("p1", json.dumps([row, lost]), 5, json.dumps(result)))
        conn.execute(put, ("odd", "[{}]", 6, "{}"))
        conn.execute(put, ("never", json.dumps([row]), None, None))
        conn.commit()
    state = State(path)
    (run,) = state.memory.runs()
    assert (run["at"], run["tool"], run["offered"], run["songs"]) == (5, "listenbrainz", 1, 2)
    assert state.memory.run(run["id"])["songs"][1]["why"] == "no matching file"
    assert state._layout() == LAYOUT and state.plan("odd")


def test_a_failed_upgrade_changes_nothing(tmp_path, monkeypatch):
    path = str(tmp_path / "s.db")
    old_database(path)
    monkeypatch.setattr(memory, "from_plans", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        State(path)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'songs'").fetchone()
    monkeypatch.undo()
    assert State(path)._layout() == LAYOUT


def test_after_the_upgrade_removals_count_from_the_first_look(world):
    with world.state.write() as c:
        c.execute("DELETE FROM shelf")
    world.look(DAY)
    world.nav.lists["a"].remove("nd-a3")
    world.tick(DAY)
    assert world.songs == ["a1", "a2", "a4"]


def test_forgetting(world, tmp_path, capsys):
    world.cfg.users.append(config.User("other", "k"))
    world.cfg.subscriptions[0].user = "me"
    with world.state.write() as c:
        song = memory.identify(c, artist="Example Band", title="theirs")
        c.execute(
            "INSERT INTO reactions (user, source_key, song_id, kind, at) VALUES ('other', 'x', ?, 'played', 1)", (song,)
        )
    world.nav.files["nd-a1"]["plays"] = 2
    world.nav.lists["a"].remove("nd-a2")
    world.tick(DAY)
    (tmp_path / "c.toml").write_text(f'[state]\ndatabase = "{tmp_path}/s.db"\n[[users]]\nname = "me"\n')
    args = ["--config", str(tmp_path / "c.toml"), "forget", "me"]
    with pytest.raises(SystemExit):
        cli.main(args)
    assert world.memory.runs()
    cli.main([*args, "--yes"])
    left = {t: world.state.all(f"SELECT * FROM {t}") for t in ("runs", "run_songs", "removed", "shelf", "plans")}
    assert not any(left.values()) and world.did() == [("theirs", "played", None)]
    assert len(world.state.all("SELECT * FROM songs")) == 1
    assert world.state.playlist_for("me", "a")  # so the next run updates it, and doesn't make another
    world.tick(DAY)
    assert list(world.nav.lists) == ["a"] and world.songs == ["a1", "a2", "a3", "a4"]
    world.memory.forget("me", everything=True)
    assert world.state.playlists("me") == [] and world.last() is None


def test_an_import_by_hand_respects_removals_too(world, capsys):
    world.nav.lists["a"].remove("nd-a2")
    user = world.cfg.users[0]
    args = (world.cfg, world.trawlerr, world.state, lambda u: world.nav, world.cfg.subscriptions[0])
    p, result = subscriptions.sync(*args, now=lambda: world.t, limited=False)
    assert result["removed"] == [2] and "you took them out" in importer.result_report(p, result)
    d = delivery.ServerPlaylist(world.nav, world.state, user, lambda: world.t)
    world.nav.lists["a"].append("nd-a2")
    assert importer.refresh(p, world.trawlerr, d, world.state)["removed"] == []
    assert world.songs == ["a1", "a2", "a3", "a4"]
