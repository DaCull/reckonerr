"""reckonerr's own API: what it answers, and to whom."""

import http.client
import json
import socket
import threading
import time

import pytest
from test_memory import DAY, Remembering

from reckonerr import api, cli, config, subscriptions
from reckonerr.keys import Keys


class Served:
    """Two listeners with a playlist each, and the API over them."""

    def __init__(self, world):
        self.w = world
        world.cfg.users.append(config.User("other", "k2"))
        world.subscribe("a", 3, user="me", every="daily")
        world.subscribe("b", 2, user="other", name="Theirs")
        world.tick()
        self.api = api.Api(world.cfg, world.state, world.trawlerr, lambda u: world.nav, now=lambda: world.t)
        self.keys = Keys(world.state, lambda: world.t)
        self.key = {u: self.keys.create(f"{u} app", [u]) for u in ("me", "other")}
        self.key["admin"] = self.keys.create("admin app", None, manage=True)
        self.stop = threading.Event()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.thread = threading.Thread(target=api.run, args=(self.api, "127.0.0.1", self.port, self.stop, 0.02))
        self.thread.start()
        for _ in range(200):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    break
            time.sleep(0.01)

    def ask(self, path, who="me", method="GET", headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        key = {"X-Api-Key": self.key[who]} if who else {}
        conn.request(method, "/api/v1" + path, body=body, headers={**key, **(headers or {})})
        r = conn.getresponse()
        text = r.read()
        conn.close()
        return r.status, json.loads(text)

    def get(self, path, who="me"):
        status, answer = self.ask(path, who)
        assert status == 200, (path, status, answer)
        return answer


@pytest.fixture
def served(tmp_path, monkeypatch):
    s = Served(Remembering(tmp_path, monkeypatch))
    yield s
    s.stop.set()
    s.thread.join(5)
    assert not s.thread.is_alive()


def test_who_is_asking(served):
    assert served.ask("/health", None) == (200, {"status": "ok", "version": api.__version__})
    assert served.get("/me") == {"name": "me app", "users": ["me"], "everyone": False, "manage": False,
                                  "signed_in": False}  # fmt: skip
    assert served.get("/me", "admin") == {
        "name": "admin app", "users": ["me", "other"], "everyone": True, "manage": True, "signed_in": False,
    }  # fmt: skip


@pytest.mark.parametrize("key", [None, "", "rck_wrong", "x", "é" * 5])
def test_nothing_without_a_key(served, key):
    headers = {} if key is None else {"X-Api-Key": key.encode("latin-1")}
    for path in ("/me", "/playlists", "/runs/1", "/nowhere", "/subscriptions/000000000000/sync"):
        for method in ("GET", "POST"):
            assert served.ask(path, None, method, headers)[0] == 401
    assert served.ask(f"/me?apikey={served.key['me']}", None)[0] == 401  # an address ends up in logs


def test_a_playlist_with_its_songs(served):
    w = served.w
    w.nav.files["nd-a1"].update(plays=2, rating=5)
    w.nav.lists["a"].remove("nd-a2")
    w.nav.lists["a"].append("nd-mine")
    w.look(DAY)
    (p,) = served.get("/playlists")["playlists"]
    assert (p["name"], p["user"], p["server_playlist_id"], p["source"], p["keep_added"]) == ("a", "me", "a", "a", False)
    assert p["subscription"] == served.get("/subscriptions")["subscriptions"][0]["id"]
    p = served.get(f"/playlists/{p['id']}")
    first = p["songs"][0]
    assert (first["title"], first["server_song_id"], first["status"]) == ("a1", "nd-a1", "offered")
    assert first["reactions"] == {"plays": 2, "rating": 5, "starred": None, "last": w.t}
    assert [r["title"] for r in p["removed"]] == ["a2"]
    assert [(a["title"], a["server_song_id"]) for a in p["added"]] == [("mine", "nd-mine")]
    w.tick(DAY)
    p = served.get(f"/playlists/{p['id']}")
    assert [s["title"] for s in p["songs"]] == ["a1", "a3"]
    assert [(s["title"], s["status"]) for s in p["left_out"]] == [("a2", "removed")]


def test_runs(served):
    w = served.w
    for i in range(3):
        w.lists["a"].append(f"new{i}")
        w.tick(DAY)
    runs = served.get("/runs")["runs"]
    assert [r["songs"] for r in runs] == [6, 5, 4, 3] and all(r["user"] == "me" for r in runs)
    assert [r["id"] for r in served.get("/runs?count=2")["runs"]] == [r["id"] for r in runs[:2]]
    assert [r["id"] for r in served.get(f"/runs?before={runs[1]['id']}")["runs"]] == [r["id"] for r in runs[2:]]
    assert len(served.get(f"/runs/{runs[0]['id']}")["songs"]) == 6
    theirs = served.get("/playlists", "other")["playlists"][0]["id"]
    assert served.get(f"/runs?playlist={theirs}")["runs"] == []
    assert len(served.get(f"/runs?playlist={theirs}", "admin")["runs"]) == 1


@pytest.mark.parametrize("path", ["count=0", "count=101", "count=x", "before=-1", "count=%C2%B2"])
def test_bad_numbers(served, path):
    assert served.ask(f"/runs?{path}")[0] == 400


def test_one_listener_never_sees_anothers(served):
    """Every address that holds something of `other`, asked for with `me`'s key."""
    w = served.w
    w.nav.lists["Theirs"].remove("nd-b1")
    w.look(DAY)
    pid = served.get("/playlists", "other")["playlists"][0]["id"]
    run = served.get("/runs", "other")["runs"][0]["id"]
    sid = served.get("/subscriptions", "other")["subscriptions"][0]["id"]
    for path in (f"/playlists/{pid}", f"/runs/{run}"):
        assert served.ask(path, "other")[0] == 200 and served.ask(path, "admin")[0] == 200
        assert served.ask(path)[0] == 404
    before = len(w.trawlerr.jobs)
    assert served.ask(f"/subscriptions/{sid}/sync", method="POST")[0] == 404
    assert len(w.trawlerr.jobs) == before and not served.api.started
    for path in ("/playlists", "/runs", "/subscriptions", "/limits"):
        mine = json.dumps(served.get(path))
        assert "other" not in mine and "Theirs" not in mine and "b1" not in mine
        assert served.ask(path + "?user=other")[0] == 403
        assert served.get(path + "?user=me") == served.get(path)
        assert served.get(path + "?user=other", "admin") == served.get(path, "other")
        assert served.ask(path + "?user=nobody", "admin")[0] == 403


def test_what_is_answered_holds_no_keys(served):
    served.w.cfg.trawlerr.api_key = "secret-t"
    served.w.cfg.users[0].navidrome_api_key = served.w.cfg.users[0].listenbrainz_token = "secret-u"
    pid = served.get("/playlists")["playlists"][0]["id"]
    for path in ("/me", "/playlists", f"/playlists/{pid}", "/runs", "/runs/1", "/subscriptions", "/limits"):
        assert "secret" not in json.dumps(served.get(path, "admin"))


def wait_until(what):
    for _ in range(500):
        if what():
            return
        time.sleep(0.01)
    raise AssertionError("it never happened")


def test_starting_a_run(served, monkeypatch):
    w = served.w
    (sub,) = served.get("/subscriptions")["subscriptions"]
    assert (sub["name"], sub["every"], sub["running"]) == ("a", "daily", False)
    assert sub["next_run"] == w.t + DAY
    w.lists["a"].append("new")
    go, entered = threading.Event(), threading.Event()
    real = w.trawlerr.request

    def slow(*a, **k):
        entered.set()
        assert go.wait(5)
        return real(*a, **k)

    w.trawlerr.request = slow
    w.t += 3600
    path = f"/subscriptions/{sub['id']}/sync"
    assert served.ask(path, method="POST") == (202, {"started": sub["id"]})
    assert entered.wait(5) and served.get("/subscriptions")["subscriptions"][0]["running"]
    assert served.ask(path, method="POST")[0] == 409
    go.set()
    wait_until(lambda: not subscriptions.running)
    assert w.songs == ["a1", "a2", "a3", "new"]
    assert served.ask(path, method="POST")[0] == 429
    w.t += 60
    assert served.ask(path, method="POST")[0] == 202
    wait_until(lambda: not subscriptions.running and len(served.get("/runs")["runs"]) == 2)


def test_a_started_run_is_held_to_the_limit(served):
    w = served.w
    w.cfg.limits.downloads_per_day = 4
    w.lists["a"] += ["n1", "n2", "n3"]
    sid = served.get("/subscriptions")["subscriptions"][0]["id"]
    served.ask(f"/subscriptions/{sid}/sync", method="POST")
    wait_until(lambda: "over the download limit" in w.last()["summary"])
    assert served.get("/limits") == {"limits": [{"user": "me", "used": 4, "limit": 4, "more_at": 10**9 + DAY}]}


def test_a_started_run_that_fails_says_so(served):
    w = served.w
    before = w.last()
    w.nav.trouble = OSError("away")
    sid = served.get("/subscriptions")["subscriptions"][0]["id"]
    served.ask(f"/subscriptions/{sid}/sync", method="POST")
    wait_until(lambda: served.get("/subscriptions")["subscriptions"][0]["summary"].startswith("failed"))
    assert w.last()["last_run"] == before["last_run"]  # the schedule is as it was


def test_odd_requests(served):
    assert served.ask("/nowhere")[0] == 404 and served.ask("/playlists", method="POST")[0] == 404
    assert served.ask("/me", method="POST", body="x" * 60_000)[0] == 413
    with socket.create_connection(("127.0.0.1", served.port), timeout=5) as s:
        s.sendall(b"POST /api/v1/me HTTP/1.1\r\nHost: x\r\nContent-Length: -5\r\n\r\n")
        assert b" 400 " in s.recv(200)


def test_an_unexpected_error_keeps_its_details_in_the_log(served, monkeypatch, caplog):
    monkeypatch.setattr(served.api, "limits", lambda user: {}["/config/secret-path"])
    status, answer = served.ask("/limits")
    assert status == 500 and "secret-path" not in json.dumps(answer) and "secret-path" in caplog.text


def test_keys(served, tmp_path, capsys):
    rows = served.w.state.all("SELECT * FROM api_keys")
    assert not any(served.key["me"] in str(r) or served.key["me"][4:] in str(r) for r in rows)
    (tmp_path / "c.toml").write_text(f'[state]\ndatabase = "{tmp_path}/s.db"\n[[users]]\nname = "me"\n')
    args = ["--config", str(tmp_path / "c.toml"), "keys"]
    for bad in (["--add", "x"], ["--add", "x", "--user", "me", "--everyone"], ["--add", "x", "--user", "nobody"],
                ["--add", "me app", "--user", "me"], ["--add", "\x1b[2J", "--everyone"],
                ["--revoke", "nothing"]):  # fmt: skip
        with pytest.raises(SystemExit):
            cli.main([*args, *bad])
    cli.main([*args, "--add", "player", "--user", "me"])
    served.key["new"] = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("rck_"))
    assert served.get("/me", "new")["name"] == "player"
    cli.main(args)
    out = capsys.readouterr().out
    assert (
        "player: for me, may use," in out and "admin app: for everyone, may use and manage" in out and "rck_" not in out
    )
    cli.main([*args, "--revoke", "player"])
    assert served.ask("/me", "new")[0] == 401


def test_a_key_of_someone_who_left(served):
    served.w.cfg.users.pop()
    assert served.ask("/playlists", "other")[0] == 401
    served.w.memory.forget("other", everything=True)
    assert [k["name"] for k in served.keys.list()] == ["me app", "admin app"]


def test_it_doesnt_listen_without_a_key(tmp_path, monkeypatch):
    w = Remembering(tmp_path, monkeypatch)
    stop, port = threading.Event(), 0
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    w.cfg.server.web = False
    answers = api.Api(w.cfg, w.state, None, None)
    t = threading.Thread(target=api.run, args=(answers, "127.0.0.1", port, stop, 0.02))
    t.start()

    def open_():
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", port)) == 0

    time.sleep(0.2)
    assert not open_()
    Keys(w.state).create("first", None)
    wait_until(open_)
    stop.set()
    t.join(5)
    assert not open_()


def test_a_service_for_several_people(served):
    w = served.w
    w.cfg.users.append(config.User("third", "k3"))
    served.key["two"] = served.keys.create("web page", ["me", "other"])
    assert served.get("/me", "two")["users"] == ["me", "other"]
    assert {p["user"] for p in served.get("/playlists", "two")["playlists"]} == {"me", "other"}
    assert served.get("/playlists?user=other", "two") == served.get("/playlists", "other")
    assert served.ask("/playlists?user=third", "two")[0] == 403
    assert {u["user"] for u in served.get("/limits", "two")["limits"]} == {"me", "other"}
    w.memory.forget("me", everything=True)
    assert served.get("/me", "two")["users"] == ["other"]


def test_keys_from_the_version_before(tmp_path):
    from reckonerr.state import State

    state = State(str(tmp_path / "s.db"))
    state.conn.executescript(
        "ALTER TABLE api_keys DROP COLUMN people; ALTER TABLE api_keys DROP COLUMN manage; DROP TABLE gathered;"
        "DROP TABLE web_sessions; DROP TABLE radios; DROP TABLE radio_defaults; DROP TABLE hidden_artists;"
        "DROP TABLE skip_rules;"
        "DROP TABLE plays; DROP TABLE facts; DROP TABLE unsure_choices; ALTER TABLE playlists DROP COLUMN unsure;"
        "INSERT INTO api_keys (id, name, user, hash, created) "
        "VALUES ('1', 'mine', 'me', 'a', 1), ('2', 'all', NULL, 'b', 2);"
        "PRAGMA user_version = 5;"
    )
    keys = Keys(State(str(tmp_path / "s.db")))
    assert [(k["name"], k["people"], k["manage"]) for k in keys.list()] == [
        ("mine", ["me"], False),
        ("all", None, True),
    ]
    keys.create("several", ["me", "other"])
    # going back to 0.11, which only reads `user`: never more than it may
    assert keys.state.all("SELECT user FROM api_keys WHERE name = 'several'") == [{"user": "me"}]
