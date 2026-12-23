"""Guards added after the 0.4.0 review: retries, redirects, stalls, versions, empty playlists."""

import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from reckonerr import config, importer, subscriptions
from reckonerr.clients import Trawlerr, version_tuple
from reckonerr.state import State
from reckonerr.util import HttpError, http_json


def server(handle):
    hits = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _do(self):
            hits.append((self.command, self.path, dict(self.headers)))
            code, headers, body = handle(self)
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _do

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}", hits


def test_a_post_that_failed_with_500_is_not_sent_again(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    httpd, url, hits = server(lambda h: (500, {}, b"{}"))
    try:
        with pytest.raises(HttpError):
            http_json("POST", url + "/api/v1/requests", body={})
        assert len(hits) == 1
        with pytest.raises(HttpError):
            http_json("GET", url + "/x")
        assert len(hits) == 4  # a GET is safe to repeat: 1 + 2 retries
    finally:
        httpd.shutdown()


def test_redirects_are_refused_and_requests_say_who_they_are():
    httpd, url, hits = server(lambda h: (302, {"Location": "http://elsewhere.invalid/steal"}, b""))
    try:
        with pytest.raises(HttpError) as e:
            http_json("GET", url + "/x", headers={"X-Api-Key": "secret"})
        assert e.value.status == 302 and len(hits) == 1
        assert hits[0][2]["User-Agent"].startswith("reckonerr/")
    finally:
        httpd.shutdown()


def test_an_old_trawlerr_is_refused():
    httpd, url, _ = server(lambda h: (200, {}, b'{"status": "ok", "version": "0.4.5"}'))
    try:
        with pytest.raises(RuntimeError, match="too old"):
            Trawlerr(url, "k").require_version()
    finally:
        httpd.shutdown()
    assert version_tuple("0.5.0") >= (0, 5, 0) > version_tuple("0.4.12") and version_tuple("1.2") == (1, 2, 0)


def test_waiting_gives_up_when_nothing_moves():
    t = Trawlerr("http://unused", "k")
    stuck = {"done": False, "settled": False, "tracks": [{"state": "working", "progress": "searching"}]}
    t.status = lambda job_id: stuck
    clock = [0.0]

    def sleep(s):
        clock[0] += s

    with pytest.raises(TimeoutError, match="hasn't moved"):
        t.wait("job", sleep=sleep, stall_s=600, clock=lambda: clock[0])
    assert 600 < clock[0] < 700
    moving = iter(range(1000))
    t.status = lambda job_id: {"done": False, "tracks": [{"state": "working", "progress": f"{next(moving)}%"}]}
    clock[0] = 0.0
    with pytest.raises(StopIteration):  # it keeps waiting while things change (until the fake runs out)
        t.wait("job", sleep=sleep, stall_s=600, clock=lambda: clock[0])


def test_a_playlist_with_nothing_playable_is_emptied_not_left_stale():
    from reckonerr.delivery import Delivery as Base

    class Delivery(Base):
        def __init__(self, known):
            self.k, self.sent = known, []

        def known(self, key):
            return self.k

        def publish(self, key, name, ids, note, songs=()):
            self.sent.append((ids, note))
            return "pl-1"

    p = {"rows": [], "source_key": "k", "source_ref": "a list", "name": "Night Drive", "result": {}}
    existing, fresh = Delivery(True), Delivery(False)
    assert importer.publish(p, existing, None, {}, state=State(":memory:"))["playlist_id"] == "pl-1"
    assert existing.sent == [
        ([], "Imported by reckonerr from a list: 0 of 0 tracks. None of them are playable right now.")
    ]
    importer.publish(p, fresh, None, {}, state=State(":memory:"))
    assert fresh.sent == []  # no empty playlist made from nothing


def test_subscriptions_need_a_user_when_there_are_several(tmp_path):
    cfg = config.Config()
    cfg.users = [config.User("me", "k"), config.User("guest", "k")]
    cfg.subscriptions = [config.Subscription("https://listenbrainz.org/playlist/x")]
    assert any("needs user" in p for p in config.problems(cfg))
    state = State(str(tmp_path / "s.db"))
    stop = threading.Event()
    subscriptions.run_due(cfg, None, state, None, stop=stop)  # skipped with a warning, no exception
    cfg.subscriptions[0].user = "me"
    stop.set()
    subscriptions.run_due(cfg, None, state, None, stop=stop)  # stops before starting anything


def test_state_uses_wal(tmp_path):
    State(str(tmp_path / "s.db"))
    assert sqlite3.connect(tmp_path / "s.db").execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_plans_are_kept_to_a_number_and_found_by_request_quickly(tmp_path):
    from types import SimpleNamespace

    state = State(str(tmp_path / "s.db"), keep_plans=3)
    src = SimpleNamespace(key="lb:x", ref="a list", tool="file", tool_version="1")
    ids = []
    for i in range(6):
        pid = state.save_plan("me", src, "List", [{"n": 1}])
        ids.append(pid)
        if i in (0, 1):  # the two oldest were applied
            state.mark_applied(pid, {"trawlerr_request": f"req{i}"})
    state.mark_applied(ids[-1], {"trawlerr_request": "req5"})  # the newest too: prunes
    left = {r[0] for r in state.conn.execute("SELECT id FROM plans")}
    assert left == set(ids[3:])  # the newest three (the newest applied is among them)
    assert state.plan("req5")["id"] == ids[-1] and state.plan("req0") is None
    plan = state.conn.execute("EXPLAIN QUERY PLAN SELECT * FROM plans WHERE trawlerr_request = 'x'").fetchall()
    assert any("plans_request" in str(tuple(r)) for r in plan)


def test_an_old_state_database_gets_the_request_column_filled(tmp_path):
    db = str(tmp_path / "s.db")
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE plans (id TEXT PRIMARY KEY, user TEXT NOT NULL, source_key TEXT NOT NULL,"
        " source_ref TEXT NOT NULL, name TEXT NOT NULL, created REAL NOT NULL, rows TEXT NOT NULL,"
        " applied REAL, result TEXT);"
        "INSERT INTO plans VALUES ('p1', 'me', 'k', 'r', 'n', 1, '[]', 2, '{\"trawlerr_request\": \"abc\"}');"
    )
    conn.commit()
    conn.close()
    assert State(db).plan("abc")["id"] == "p1"


def test_a_status_with_missing_fields_is_made_safe():
    httpd, url, _ = server(lambda h: (200, {}, b'{"tracks": [{"n": 1}, "junk"]}'))
    try:
        st = Trawlerr(url, "k").status("job")
    finally:
        httpd.shutdown()
    assert st["tracks"] == [{"n": 1, "state": "unknown"}, {"state": "unknown"}] and st["progress"] == ""
    from reckonerr import fetching

    class T:
        def status(self, job):
            return {"tracks": [{"state": "fetched"}], "progress": "1/1"}

    out = fetching.tracks({"1": ["job", 0], "2": ["job", 5]}, T())
    assert out[1]["state"] == "fetched" and out[2]["state"] == "unknown"  # gone from trawlerr: no crash


def test_the_same_song_twice_stays_two_tracks():
    rows = [{"n": n, "entry": {"artist": a, "title": t}} for n, a, t in
            ((1, "Example Band", "Night Drive"), (2, "Other", "Song"), (3, "Example Band", "Night Drive"))]  # fmt: skip
    keys = importer.occurrences(rows)
    assert keys[1] == ("example band - night drive", 1) and keys[3] == ("example band - night drive", 2)


def test_daily_stays_at_the_same_time():
    import time as t

    sub = config.Subscription("lb:weekly-jams", every="daily")
    last = t.mktime((2026, 12, 20, 9, 0, 0, 0, 0, -1))
    run_at = last + 86400 + 90  # ran a minute and a half late
    assert subscriptions.slot(sub, last, run_at) == last + 86400  # recorded on time: no drift
    assert subscriptions.slot(sub, last, last + 3 * 86400) == last + 3 * 86400  # away for days: re-anchor
    assert subscriptions.slot(sub, None, 123.0) == 123.0
    sub.at = "04:30"
    nxt = t.localtime(subscriptions.next_run(sub, last))
    assert (nxt.tm_mday, nxt.tm_hour, nxt.tm_min) == (21, 4, 30)
    cfg = config.Config()
    cfg.users = [config.User("me", "k")]
    cfg.trawlerr.api_key = "k"
    cfg.subscriptions = [
        config.Subscription("lb:weekly-jams", at="25:00"),
        config.Subscription("lb:x", every="6h", at="04:00"),
    ]
    problems = " ".join(config.problems(cfg))
    assert "HH:MM" in problems and "daily or longer" in problems


def test_the_default_fetch_policy_cant_be_changed_by_accident():
    from reckonerr import fetching

    with pytest.raises(TypeError):
        fetching.FETCH_ALL["exact"] = "skip"
