"""The web page's side: signing in, radios made without waiting, reviews, listening."""

import contextlib
import http.client
import io
import json
import socket
import threading
import time

import pytest
from test_limits import Nav
from test_radio import START, Library, ctx, web, youtube  # noqa: F401 - fixtures

from reckonerr import api, config, gather, previews, radio, signin, station
from reckonerr.state import State
from reckonerr.util import HttpError

HEAD = {"X-Reckonerr-Request": "1"}


class Slow:
    """A trawlerr that gets songs when it's told to."""

    def __init__(self):
        self.jobs, self.blocked, self.decided, self.down, self.checks = {}, set(), [], None, 0

    def check(self, entry, user=None):
        self.checks += 1
        return {"in_library": False, "blocked": entry.title in self.blocked}

    def request(self, tracks, settings=None):
        if self.down:
            raise self.down
        job = f"{len(self.jobs):x}"
        self.jobs[job], self.settings = (
            [{"state": "queued", "artist": t["artist"], "title": t["title"]} for t in tracks],
            settings,
        )
        return job

    def status(self, job):
        if job not in self.jobs:
            raise HttpError(404, "x")
        return {"tracks": self.jobs[job]}

    def decide(self, job, index, body):
        self.decided.append((job, index, body))

    def set(self, state, *which, job="0", **more):
        for i in which:
            self.jobs[job][i].update(state=state, **more)
            if state == "fetched":
                self.jobs[job][i]["server_song_id"] = f"got-{job}-{i}"


class Home(Library, Nav):
    def __init__(self, owner, *owned):
        Library.__init__(self, *owned)
        self.lists, self.owner, self.comment = {}, owner, None
        self.played, self.stars = [], []

    def played_lately(self):
        return self.played

    def starred(self):
        return self.stars

    def username(self):
        return self.owner

    def playlist_songs(self, pid):
        return self.lists[pid]

    def describe(self, pid, comment):
        self.comment = comment

    def delete(self, pid):
        self.lists.pop(pid, None)

    def search(self, text, count):
        return [{"artist": a, "title": t, "album": "A", "server_song_id": f"nd-{t}"} for a, t in self.owned][:count]

    def stream(self, song, part=None):
        if song != "nd-Song":
            raise HttpError(400, "x")
        out = io.BytesIO(b"0123456789"[2:5] if part else b"0123456789")
        out.status = 206 if part else 200
        out.headers = {"Content-Type": "audio/flac", "Content-Length": "3" if part else "10"}
        if part:
            out.headers["Content-Range"] = "bytes 2-4/10"
        return out


class Site:
    def __init__(self, state, monkeypatch):
        self.t, self.state, self.trawlerr = time.time(), state, Slow()
        self.cfg = config.Config(users=[config.User("me", "k1"), config.User("other", "k2")])
        self.cfg.import_.name_only = "fetch"
        self.homes = {
            "me": Home("me", ("Example Band", "Night Drive"), ("Artist 02", "Song 01"), ("Artist 02", "Rare One")),
            "other": Home("Other", ("Someone", "Song")),
        }
        self.api = api.Api(self.cfg, state, self.trawlerr, lambda u: self.homes[u.name], now=lambda: self.t)
        self.passwords = {"me": "secret", "other": "word", "guest": "guest"}
        self.api.signin.check = lambda name, pw: next(
            (n for n, p in self.passwords.items() if n == name.lower() and p == pw), None
        )
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.stop, self.cookies = threading.Event(), {}
        self.thread = threading.Thread(target=api.run, args=(self.api, "127.0.0.1", self.port, self.stop))
        self.thread.start()
        open_ = False
        while not open_:  # (the clock's sleep is switched off here)
            with socket.socket() as s:
                open_ = s.connect_ex(("127.0.0.1", self.port)) == 0

    def raw(self, path, body=None, *, who=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        head = dict(HEAD if headers is None else headers)
        if who:
            head["Cookie"] = f"{signin.COOKIE}={self.cookies[who]}"
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), head)
        r = c.getresponse()
        return r.status, r.read(), dict(r.getheaders())

    def ask(self, path, body=None, who="me", **kw):
        status, said, _ = self.raw("/api/v1" + path, body, who=who, **kw)
        return status, json.loads(said)

    def login(self, name, password):
        status, _, head = self.raw("/api/v1/login", {"username": name, "password": password})
        if status == 200:
            self.cookies[name.lower()] = head["Set-Cookie"].split(";")[0].split("=", 1)[1]
            assert "HttpOnly" in head["Set-Cookie"] and "SameSite=Strict" in head["Set-Cookie"]
        return status

    def tick(self, seconds=60):
        self.t += seconds
        self.api.follower.tick()

    def settle(self):
        """Until the songs were asked for."""
        for t in threading.enumerate():
            if t.name.startswith("radio "):
                t.join(20)
                assert not t.is_alive()


@pytest.fixture
def site(ctx, tmp_path, monkeypatch):  # noqa: F811
    s = Site(State(str(tmp_path / "w.db")), monkeypatch)
    s.login("me", "secret")
    s.login("Other", "word")
    yield s
    s.settle()
    s.stop.set()
    s.thread.join(5)


ARTIST, TITLE = START.split(" - ")
RADIO = {"start": [{"artist": ARTIST, "title": TITLE}], "settings": {"new": 50, "length": 10}, "seed": 4}


def saved(site, name="Sunday", **more):
    _, list_ = site.ask("/radio/preview", RADIO)
    status, out = site.ask("/radio/save", {"preview": list_["id"], "name": name, **more})
    assert status == 202, out
    site.settle()
    return list_, out["playlist"]


def test_signing_in(site):
    assert site.ask("/me") == (200, {"name": "me", "users": ["me"], "everyone": False, "manage": False,
                                     "signed_in": True})  # fmt: skip
    assert site.ask("/me", who="other")[1]["users"] == ["other"]  # whatever the config calls them
    assert site.raw("/api/v1/me")[0] == 401
    assert site.login("me", "wrong") == 401
    assert site.login("guest", "guest") == 401  # an account, but not one of reckonerr's people
    assert site.ask("/logout", {})[0] == 200
    assert site.ask("/me")[0] == 401 and site.ask("/me", who="other")[0] == 200
    site.t += signin.SESSION_S + 1
    assert site.ask("/me", who="other")[0] == 401
    assert "secret" not in str(site.state.all("SELECT * FROM web_sessions"))


def test_guessing_is_stopped(site):
    for _ in range(signin.FAILURES):
        assert site.login("me", "wrong") == 401
    assert site.login("me", "secret") == 429 and site.login("other", "word") == 429  # from here
    site.t += signin.WINDOW_S + 1
    assert site.login("me", "secret") == 200


def test_whose_key_it_is_decides(site):
    site.homes["me"].owner = "somebody"  # the config's "me" holds another account's key
    site.t += 1
    assert site.login("me", "secret") == 401


def test_someone_who_left_is_out(site):
    site.cfg.users.pop()
    assert site.ask("/me", who="other")[0] == 401
    site.state.memory.forget("me", everything=False)
    assert site.ask("/me")[0] == 401


def test_changes_only_come_from_the_page(site):
    for path in ("/radio/preview", "/login", "/logout"):
        assert site.ask(path, {}, headers={})[0] == 403
    status, body, head = site.raw("/")
    assert status == 200 and b"/web/app.js" in body and "frame-ancestors 'none'" in head["Content-Security-Policy"]
    assert all(site.raw(f"/web/{f}")[0] == 200 for f in ("app.js", "app.css", "logo.svg"))
    assert site.raw("/web/../api.py")[0] == 404 and site.raw("/web/nothing")[0] == 404
    site.cfg.server.web = False
    assert site.raw("/")[0] == 401 and site.ask("/me")[0] == 401


def test_a_preview_changes_quickly(site, monkeypatch):
    _, a = site.ask("/radio/preview", RADIO)
    assert len(a["songs"]) == 10 and a["songs"][0]["start"] and a["songs"][0]["server_song_id"] == "nd-Night Drive"
    assert all(s["reason"] for s in a["songs"]) and a["seed"] == 4
    asked = site.trawlerr.checks
    monkeypatch.setattr(gather, "ask", lambda *x, **k: 1 / 0)
    out = a["songs"][3]["key"]
    _, b = site.ask("/radio/preview", RADIO | {"left_out": [out]})
    assert out not in [s["key"] for s in b["songs"]] and len(b["songs"]) == 10
    assert site.trawlerr.checks == asked  # nobody was asked again
    _, c = site.ask("/radio/preview", RADIO)
    assert [s["title"] for s in c["songs"]] == [s["title"] for s in a["songs"]]
    _, d = site.ask("/radio/preview", RADIO | {"settings": {"new": 0, "length": 10}})
    assert all(s["server_song_id"] for s in d["songs"])


def test_what_a_preview_wont_take(site):
    for wrong in ({"start": []}, {"start": [{"artist": "x"}]}, {"start": [{"artist": "a", "title": "b"}] * 6},
                  {"settings": {"nonsense": 1}}, {"settings": {"distance": 101}}, {"settings": ["x"]}, {"seed": "x"},
                  {"left_out": "x"}, {"style": 3}, {"style": "disco"}):  # fmt: skip
        status, said = site.ask("/radio/preview", RADIO | wrong)
        assert status == 400 and said["error"], wrong


def test_a_playlist_at_once_and_the_rest_as_it_arrives(site):
    list_, pid = saved(site)
    have = [s for s in list_["songs"] if s["server_song_id"]]
    get = 10 - len(have)
    lists = site.homes["me"].lists
    assert lists["Sunday"] == [s["server_song_id"] for s in have] and get > 3
    p = site.ask(f"/playlists/{pid}")[1]
    assert (p["songs_there"], p["coming"], p["songs_asked"]) == (len(have), get, 10)
    assert p["radio"]["starts"] == [[ARTIST, TITLE]] and p["radio"]["seed"] == 4
    assert site.ask("/limits")[1]["limits"][0]["used"] == get
    assert site.trawlerr.settings["on_timeout"] == "skip" and site.trawlerr.settings["user"] == "me"
    site.tick()
    assert len(lists["Sunday"]) == len(have)
    site.trawlerr.set("fetched", 0, 1)
    site.trawlerr.set("not_found", 2, reason="nobody has it")
    site.tick()
    assert len(lists["Sunday"]) == len(have) + 2
    wanted = [s["title"] for s in list_["songs"]]
    p = site.ask(f"/playlists/{pid}")[1]
    assert [s["title"] for s in p["songs"]] == [t for t in wanted if t in {s["title"] for s in p["songs"]}]  # in order
    assert p["missing"] == 1 and site.ask("/limits")[1]["limits"][0]["used"] == get - 1
    site.trawlerr.set("fetched", *range(3, get))
    site.tick()
    p = site.ask(f"/playlists/{pid}")[1]
    assert p["coming"] == 0 and p["songs_there"] == 9
    assert not site.api.follower.seen  # nothing to follow any more
    assert len(site.ask("/runs")[1]["runs"]) == 1  # all of that is one run
    # what wasn't found can be asked for again
    assert site.ask(f"/playlists/{pid}/more", {})[0] == 202
    site.settle()
    assert len(site.trawlerr.jobs) == 2 and len(site.trawlerr.jobs["1"]) == 1
    site.trawlerr.set("fetched", 0, job="1")
    site.tick()
    assert len(lists["Sunday"]) == 10 and site.ask(f"/playlists/{pid}")[1]["missing"] == 0
    assert site.ask(f"/playlists/{pid}/more", {})[0] == 409


def test_a_restart_in_between(site, monkeypatch):
    monkeypatch.setattr(station, "ask_for_rest", lambda *a: None)  # it stopped before it asked
    _, pid = saved(site)
    monkeypatch.undo()
    assert not site.trawlerr.jobs and site.ask(f"/playlists/{pid}")[1]["coming"] > 3
    # another process, with nothing but what's on disk
    site.api = api.Api(site.cfg, State(site.state.path), site.trawlerr, site.api.server_for, now=lambda: site.t)
    site.tick()
    assert len(site.trawlerr.jobs) == 1
    site.api.follower.seen.clear()
    site.trawlerr.set("fetched", 0)
    site.tick()
    site.tick()
    assert "got-0-0" in site.homes["me"].lists["Sunday"] and len(site.trawlerr.jobs) == 1


def test_trawlerr_is_down(site):
    site.trawlerr.down = OSError("no route")
    _, pid = saved(site)
    p = site.ask(f"/playlists/{pid}")[1]
    assert p["coming"] == 0 and p["missing"] > 3 and p["songs_there"] > 0
    assert "couldn't be asked" in next(s for s in p["left_out"] if s["status"] == "missing")["why_not"]
    assert site.ask("/limits")[1]["limits"][0]["used"] in (0, p["missing"])  # it may have got the request
    site.trawlerr.down = None
    assert site.ask(f"/playlists/{pid}/more", {})[0] == 202
    site.settle()
    assert site.ask(f"/playlists/{pid}")[1]["coming"] == p["missing"]


def test_a_forgotten_request_takes_nothing_away(site):
    saved(site)
    site.trawlerr.set("fetched", 0)
    site.tick()
    before = list(site.homes["me"].lists["Sunday"])
    site.trawlerr.jobs.clear()
    site.tick()
    assert site.homes["me"].lists["Sunday"] == before and not site.api.follower.seen


def test_the_limit_and_blocks(site):
    site.cfg.limits.downloads_per_run = 2
    site.trawlerr.blocked = {"Song 01"}
    _, pid = saved(site)
    p = site.ask(f"/playlists/{pid}")[1]
    assert p["coming"] == 2 and p["over_limit"] > 1 and "nd-Song 01" not in site.homes["me"].lists["Sunday"]


def test_saving_over_one(site):
    list_, pid = saved(site)
    status, said = site.ask("/radio/save", {"preview": list_["id"], "name": " sunday "})
    assert status == 409 and "already have" in said["error"]
    assert site.ask("/radio/save", {"preview": list_["id"], "name": "Sunday"}, who="other")[0] == 410  # not theirs
    assert saved(site, replace=True)[1] == pid and list(site.homes["me"].lists) == ["Sunday"]
    assert site.ask("/radio/save", {"preview": "nope", "name": "x"})[0] == 410
    assert site.ask("/radio/save", {"preview": list_["id"], "name": " "})[0] == 400
    # taken out, it isn't offered for this playlist again, until it's let back in
    gone = site.homes["me"].lists["Sunday"].pop(1)
    site.api._delivery(site.cfg.users[0]).look("radio:sunday")
    (removed,) = site.ask(f"/playlists/{pid}")[1]["removed"]
    ids = lambda: [s["server_song_id"] for s in site.ask("/radio/preview", RADIO | {"playlist": pid})[1]["songs"]]  # noqa: E731
    assert gone not in ids()
    assert site.ask(f"/playlists/{pid}/restore", {"id": removed["id"]})[0] == 200
    assert gone in ids() and site.ask(f"/playlists/{pid}/restore", {"id": removed["id"]})[0] == 404


def test_to_each_their_own(site):
    _, pid = saved(site)
    assert site.ask("/playlists", who="other")[1]["playlists"] == []
    for path, body in ((f"/playlists/{pid}", None), (f"/playlists/{pid}/delete", {}), (f"/playlists/{pid}/more", {}),
                       (f"/playlists/{pid}/keep-added", {"keep": True})):  # fmt: skip
        assert site.ask(path, body, who="other")[0] == 404
    assert site.ask("/radio/preview", RADIO | {"playlist": pid}, who="other")[0] == 404
    assert site.ask("/playlists?user=me", who="other")[0] == 403
    assert site.ask(f"/playlists/{pid}/keep-added", {"keep": True})[1]["keep_added"] is True
    assert site.ask(f"/playlists/{pid}/keep-added", {"keep": "yes"})[0] == 400
    assert site.ask(f"/playlists/{pid}/delete", {})[0] == 200
    assert site.ask("/playlists")[1]["playlists"] == [] and not site.homes["me"].lists
    site.tick()
    assert not site.homes["me"].lists  # and it doesn't come back


def test_reviews(site):
    _, pid = saved(site)
    review = {
        "candidates": [{"candidate": 0, "file": "a/b.flac", "secret": 1}],
        "alternatives": [{"mbid": "m", "chosen": True}],
    }
    site.trawlerr.set("awaiting_review", 1, review=review, recording={"artist": "A", "title": "B"})
    site.tick()
    (r,) = site.ask("/reviews")[1]["reviews"]
    assert r["playlist"] == pid and "secret" not in r["candidates"][0] and r["alternatives"] == []
    assert site.ask("/reviews", who="other")[1]["reviews"] == []
    where = f"/reviews/{r['plan']}/{r['row']}"
    assert site.ask(where, {"action": "accept"}, who="other")[0] == 404
    assert site.ask(where, {"action": "reject"})[0] == 400  # that deletes files: not from here
    assert site.ask(where, {"action": "pick", "candidate": 0, "user": "x"})[0] == 202
    assert site.trawlerr.decided == [("0", 1, {"action": "pick", "candidate": 0})]
    site.trawlerr.set("fetched", 1)
    site.tick()
    assert "got-0-1" in site.homes["me"].lists["Sunday"] and site.ask("/reviews")[1]["reviews"] == []


def test_listening(site, monkeypatch):
    status, body, head = site.raw("/api/v1/listen/nd-Song", who="other")
    assert (status, body, head["Content-Type"]) == (200, b"0123456789", "audio/flac")
    status, body, head = site.raw("/api/v1/listen/nd-Song", who="other", headers={"Range": "bytes=2-4"})
    assert (status, body, head["Content-Range"]) == (206, b"234", "bytes 2-4/10")
    assert site.raw("/api/v1/listen/nope", who="other")[0] == 404 and site.raw("/api/v1/listen/nd-Song")[0] == 401
    where = "https://cdnt-preview.dzcdn.net/x.mp3?hdnea=1"
    monkeypatch.setattr(gather, "clip", lambda *a: where)
    status, _, head = site.raw("/api/v1/clip?artist=a&title=b", who="me")
    assert status == 302 and head["Location"] == where
    for bad in (None, "http://cdn.dzcdn.net/x", "https://example.org/x.dzcdn.net/"):
        monkeypatch.setattr(gather, "clip", lambda *a, bad=bad: bad)
        assert site.raw("/api/v1/clip?artist=a&title=b", who="me")[0] == 404
    assert site.raw("/api/v1/clip?artist=a&title=b")[0] == 401


def test_a_clip_is_of_the_right_song(monkeypatch):
    def deezer(url, q=None, **kw):
        if "isrc:" in url:
            return {"error": {"code": 800}} if url.endswith("NONE") else {"preview": "by-isrc"}
        songs = (("Tribute", "Night Drive", "wrong"), ("Example Band", "Night Drive (Remastered 2011)", "right"))
        return {"data": [{"artist": {"name": a}, "title": t, "preview": p} for a, t, p in songs]}

    monkeypatch.setattr(gather, "ask", deezer)
    assert gather.clip("Example Band", "Night Drive", "ABC123") == "by-isrc"
    assert gather.clip("Example Band", "Night Drive", "NONE") == "right" == gather.clip("Example Band", "Night Drive")
    assert gather.clip("Example Band", "Other") is None


def test_searching(site, monkeypatch):
    found = [("Example Band", "Night Drive (Remastered)", "X"), ("New", "One", None)]
    monkeypatch.setattr(gather, "catalogue", lambda text: found)
    songs = site.ask("/search?q=night")[1]["songs"]
    assert [(s["title"], bool(s["server_song_id"])) for s in songs] == [
        ("Night Drive", True), ("Song 01", True), ("Rare One", True), ("One", False),
    ]  # fmt: skip
    monkeypatch.setattr(gather, "catalogue", lambda text: 1 / 0)
    assert len(site.ask("/search?q=night")[1]["songs"]) == 3
    assert site.ask("/search?q=n")[1]["songs"] == []


def test_their_own_defaults(site):
    assert site.ask("/radio/settings")[1]["settings"]["distance"] == 10
    assert site.ask("/radio/settings", {"settings": {"distance": 40, "new": None}})[1]["settings"]["distance"] == 40
    assert site.ask("/radio/settings", {"settings": {"distance": 400}})[0] == 400
    assert site.ask("/radio/settings", who="other")[1]["settings"]["distance"] == 10
    assert site.api.previews.settings(site.cfg.users[0], {"length": 7}).distance == 40


def test_a_run_from_the_terminal_is_followed_too(site):
    """What waits in an uploader's queue joins by itself."""
    list_, _ = saved(site)
    site.trawlerr.set("waiting_for_uploader", 0)
    site.tick()
    site.api.follower.seen.clear()
    site.trawlerr.set("fetched", 0)
    site.tick()
    site.tick()
    assert "got-0-0" in site.homes["me"].lists["Sunday"]


def test_a_key_without_manage_deletes_nothing(site):
    _, pid = saved(site)
    keys = api.Keys(site.state)
    use, manage = keys.create("app", ["me"]), keys.create("boss", ["me"], manage=True)
    ask = lambda key: site.raw(f"/api/v1/playlists/{pid}/delete", {}, headers={"X-Api-Key": key})[0]  # noqa: E731
    assert ask(use) == 403 and ask(manage) == 200


@pytest.mark.parametrize("where", ["here", "in the music app"])
def test_a_deleted_playlist_stays_deleted(site, where):
    _, pid = saved(site)
    if where == "here":
        assert site.ask(f"/playlists/{pid}/delete", {})[0] == 200
    else:
        site.homes["me"].lists.clear()
    site.trawlerr.set("fetched", 0, 1)
    site.tick()
    site.tick()
    assert not site.homes["me"].lists and not (where == "here" and site.ask("/playlists")[1]["playlists"])


def test_deleted_while_its_songs_are_asked_for(site, monkeypatch):
    real = site.trawlerr.request

    def request(*args, **kw):
        (p,) = site.api.playlists({"me"})["playlists"]
        site.api.delete({"me"}, p["id"])
        return real(*args, **kw)

    monkeypatch.setattr(site.trawlerr, "request", request)
    saved(site)
    site.tick()
    assert not site.homes["me"].lists


def test_only_so_much_at_once(site, monkeypatch):
    makes, go = site.api.previews, threading.Event()
    monkeypatch.setattr(radio.Radio, "prepare", lambda self, starts, *a, **k: go.wait(10) and 1 / 0)
    me, out = site.cfg.users[0], []

    def one(n):
        try:
            makes.make(me, [["Example Band", f"Song {n}"]])
        except (previews.Busy, ZeroDivisionError) as e:
            out.append(type(e).__name__)

    asked = [threading.Thread(target=one, args=(n,)) for n in range(previews.WAITING + 2)]
    for t in asked:
        t.start()
    while out.count("Busy") < 2:
        pass
    go.set()
    for t in asked:
        t.join(10)
    assert out.count("ZeroDivisionError") == previews.WAITING and not +makes.waiting
    with contextlib.ExitStack() as playing:
        for _ in range(api.MOST_STREAMS):
            playing.enter_context(site.api.playing("other"))
        assert site.raw("/api/v1/listen/nd-Song", who="other")[0] == 429
    assert site.raw("/api/v1/listen/nd-Song", who="other")[0] == 200


def test_navidrome_away_isnt_a_wrong_password(site):
    check, site.api.signin.check = site.api.signin.check, lambda *a: (_ for _ in ()).throw(OSError("away"))
    for _ in range(signin.FAILURES + 1):
        assert site.login("me", "secret") == 502
    site.api.signin.check = check
    assert site.login("me", "secret") == 200


def test_runs_of_one_playlist(site):
    _, pid = saved(site)
    saved(site, name="Monday")
    assert [r["name"] for r in site.ask("/runs")[1]["runs"]] == ["Monday", "Sunday"]
    assert [r["name"] for r in site.ask("/runs?count=1")[1]["runs"]] == ["Monday"]
    assert [r["name"] for r in site.ask(f"/runs?playlist={pid}")[1]["runs"]] == ["Sunday"]
    assert site.ask("/runs?playlist=000000000000")[1]["runs"] == [] == site.ask("/runs", who="other")[1]["runs"]
