"""What the full audit (0.7) found: each of these failed before the fix."""

import json
import os

import pytest
from test_hardening import server

from reckonerr import cli, config, importer, sources, subscriptions
from reckonerr.delivery import ServerPlaylist
from reckonerr.servers import Navidrome
from reckonerr.state import State
from reckonerr.util import HttpError


def subsonic(**data):
    return (200, {}, json.dumps({"subsonic-response": {"status": "ok", **data}}).encode())


def test_a_change_to_a_playlist_is_never_sent_twice(monkeypatch):
    """createPlaylist is a GET in Subsonic: repeated after a 502, it makes a second playlist."""
    monkeypatch.setattr("time.sleep", lambda s: None)
    httpd, url, hits = server(lambda h: (502, {}, b"{}"))
    try:
        nav = Navidrome(url, "k")
        for call in (lambda: nav.create("Mine", ["a"]), lambda: nav.describe("p", "x")):
            hits.clear()
            with pytest.raises(HttpError):
                call()
            assert len(hits) == 1
        hits.clear()
        with pytest.raises(HttpError):
            nav.playlists()
        assert len(hits) == 3
    finally:
        httpd.shutdown()


class Nav:
    def __init__(self):
        self.lists = {}

    def exists(self, pid):
        return pid in self.lists

    def create(self, name, songs):
        pid = f"p{len(self.lists)}"
        self.lists[pid] = list(songs)
        return pid

    def replace(self, pid, songs):
        self.lists[pid] = list(songs)
        return pid

    def playlist_entries(self, pid):
        return [{"server_song_id": s} for s in self.lists[pid]]

    def song_there(self, song):
        return True

    def describe(self, pid, comment):
        raise HttpError(500, "updatePlaylist")


def test_a_comment_that_fails_doesnt_lose_the_playlist(tmp_path):
    nav, state = Nav(), State(str(tmp_path / "s.db"))
    delivery = ServerPlaylist(nav, state, config.User("me"))
    for _ in range(2):
        delivery.publish("lb:x", "Mine", ["a"], "note")
    assert len(nav.lists) == 1


def test_a_playlist_made_without_an_id_is_an_error():
    httpd, url, _ = server(lambda h: subsonic())
    try:
        with pytest.raises(HttpError):
            Navidrome(url, "k").create("Mine", ["a"])
    finally:
        httpd.shutdown()


def row(n, status="owned", song=None):
    return {"n": n, "entry": {"artist": "Example Band", "title": f"Song {n}"}, "status": status, "why": "",
            "server_song_id": song, "skip": False, "confidence": "exact"}  # fmt: skip


class Fixed:
    """trawlerr has the songs, but Navidrome's IDs for them couldn't be found."""

    def __init__(self, state="in_library"):
        self.state_ = state

    def status(self, job):
        return {"tracks": [{"state": self.state_}, {"state": self.state_}]}


def test_songs_without_an_id_dont_empty_the_playlist(tmp_path):
    nav, state = Nav(), State(str(tmp_path / "s.db"))
    nav.describe = lambda *a: None
    delivery = ServerPlaylist(nav, state, config.User("me"))
    delivery.publish("lb:x", "Mine", ["a", "b"], "note")
    p = {"rows": [row(1), row(2)], "source_key": "lb:x", "source_ref": "x", "name": "Mine", "result": None}
    importer.publish(p, delivery, Fixed(), {"1": ["j", 0], "2": ["j", 1]}, state=state)
    assert nav.lists == {"p0": ["a", "b"]}
    importer.publish(p, delivery, Fixed("not_found"), {"1": ["j", 0], "2": ["j", 1]}, state=state)
    assert nav.lists == {"p0": []}  # really gone: the playlist follows, as before


def setup(tmp_path, *subs):
    cfg = config.Config()
    cfg.users = [config.User("me", "k")]
    cfg.subscriptions = [config.Subscription(**s) for s in subs]
    return cfg, State(str(tmp_path / "s.db"))


def test_one_badly_written_subscription_doesnt_stop_the_others(tmp_path):
    cfg, state = setup(tmp_path, {"source": "a", "at": "7.30"}, {"source": "b"}, {"source": "c", "every": 5})
    for sub in cfg.subscriptions:
        state.record_sync(subscriptions.key_of(sub, cfg.users[0]), 0, None, "ok")
    assert [s.source for s, _ in subscriptions.due(cfg, state, 10**7)] == ["b"]


def test_a_failed_weekly_run_is_tried_again_within_the_day(tmp_path, monkeypatch):
    cfg, state = setup(tmp_path, {"source": "lb:x", "every": "weekly"})
    runs, t = [], [10**9]

    def sync(cfg, tr, st, nav, sub, *, now, slot):
        runs.append((now(), slot))
        if len(runs) < 3:
            raise OSError("Navidrome is restarting")
        st.record_sync(subscriptions.key_of(sub, cfg.users[0]), slot, None, "fine")
        return {"id": "x"}, {"waiting": []}

    monkeypatch.setattr(subscriptions, "sync", sync)
    for _ in range(8 * 24 * 4):  # eight days, checked every quarter of an hour
        subscriptions.run_due(cfg, None, state, None, now=lambda: t[0])
        t[0] += 900
    start = 10**9
    assert [at - start for at, _ in runs] == [0, 3600, 7200, 7 * 86400]  # hourly, then back on schedule
    assert [s - start for _, s in runs] == [0, 0, 0, 7 * 86400]


def test_retries_end(tmp_path, monkeypatch):
    cfg, state = setup(tmp_path, {"source": "lb:x", "every": "weekly"})
    runs, t = [], [10**9]
    monkeypatch.setattr(subscriptions, "sync", lambda *a, **k: runs.append(1) or 1 / 0)
    for _ in range(6 * 24):
        subscriptions.run_due(cfg, None, state, None, now=lambda: t[0])
        t[0] += 3600
    assert len(runs) == 1 + subscriptions.RETRIES


def test_a_listenbrainz_name_goes_into_the_address_safely(monkeypatch):
    seen = []
    monkeypatch.setattr(sources, "http_json", lambda m, url, **k: seen.append(url) or {"playlists": []})
    with pytest.raises(ValueError):
        sources.created_for("weekly-jams", "https://lb", "Some One/x?", "lb:weekly-jams")
    assert seen == ["https://lb/1/user/Some%20One%2Fx%3F/playlists/createdfor"]


def test_an_unreachable_service_is_one_line_not_a_traceback(tmp_path, monkeypatch):
    (tmp_path / "c.toml").write_text(
        f'[trawlerr]\nurl = "http://127.0.0.1:9"\napi_key = "x"\n[state]\ndatabase = "{tmp_path}/s.db"\n'
        '[[users]]\nname = "me"\nnavidrome_api_key = "k"\n'
    )
    (tmp_path / "l.txt").write_text("Example Band - Night Drive\n")
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(SystemExit) as e:
        cli.main(["--config", str(tmp_path / "c.toml"), "import", "run", str(tmp_path / "l.txt")])
    assert "reckonerr:" in str(e.value.code)


def test_the_file_checks_types(tmp_path):
    (tmp_path / "c.toml").write_text('[review]\nhours = "2"\n')
    with pytest.raises(ValueError):
        config.load(str(tmp_path / "c.toml"))
    (tmp_path / "c.toml").write_text('[[subscriptions]]\nsource = "a"\nevery = 5\n')
    with pytest.raises(ValueError):
        config.load(str(tmp_path / "c.toml"))


def test_names_cant_drive_the_terminal(capsys):
    cli.print("a\x1b[2Jb\x9bc")
    assert "\x1b" not in capsys.readouterr().out


def test_old_misses_are_forgotten(tmp_path):
    state = State(str(tmp_path / "s.db"))
    state.note_miss("me", "lb:x", "a", 0)
    state.note_miss("me", "lb:x", "b", 90 * 86400)
    assert state._one("SELECT count(*) AS n FROM misses")["n"] == 1


def test_two_processes_making_the_same_playlist_make_one(tmp_path):
    """The service and a `docker exec` run share the state file, not memory."""
    import threading
    import time

    class Slow(Nav):
        def create(self, name, songs):
            time.sleep(0.2)
            return super().create(name, songs)

    nav = Slow()
    nav.describe = lambda *a: None
    states = [State(str(tmp_path / "s.db")) for _ in range(3)]
    runs = [
        threading.Thread(target=ServerPlaylist(nav, s, config.User("me")).publish, args=("lb:x", "Mine", ["a"], "n"))
        for s in states
    ]
    [t.start() for t in runs]
    [t.join() for t in runs]
    assert len(nav.lists) == 1


def test_a_sync_already_running_elsewhere_isnt_run_twice(tmp_path):
    import subprocess
    import sys

    cfg, state = setup(tmp_path, {"source": "lb:x"}, {"source": "lb:y"})
    key = subscriptions.key_of(cfg.subscriptions[0], cfg.users[0])
    code = (
        "import sys; from reckonerr.state import State\n"
        f"with State({str(tmp_path / 's.db')!r}).only_one('sync ' + {key!r}):\n"
        "    print('locked', flush=True); sys.stdin.read()"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    other = subprocess.Popen(
        [sys.executable, "-c", code], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert other.stdout.readline() == "locked\n"
        with pytest.raises(subscriptions.Running):
            subscriptions.sync(cfg, None, state, None, cfg.subscriptions[0])
        subscriptions.run_due(cfg, None, state, None, now=lambda: 10**9)
        assert state.last_sync(key) is None  # no failure noted: it's simply looked at again
    finally:
        other.kill()  # even a killed run lets go
        other.wait()
    with state.only_one("sync " + key):
        pass
