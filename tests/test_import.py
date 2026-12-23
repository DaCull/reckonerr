"""Plan and apply against fake trawlerr and Navidrome servers, through the real clients and CLI."""

import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from reckonerr import cli

M1, M4 = "aaaaaaaa-0000-0000-0000-000000000001", "aaaaaaaa-0000-0000-0000-000000000004"
CSV = """Track Name,Artist Name(s),Album Name,Track Duration (ms),ISRC
Maple Leaf Rag,Scott Joplin,Classic Rags,190000,USAB10000001
Sunflower Slow Drag,Scott Joplin;Scott Hayden,Classic Rags,212000,
Night Drive,Example Band,First Album,238000,
The Entertainer,Scott Joplin,Classic Rags,200000,
"""


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def fake_trawlerr():
    state = {"requests": [], "decisions": {}}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            if url.path == "/api/v1/health":
                return self._send(200, {"status": "ok", "version": "0.8.0"})
            assert self.headers["X-Api-Key"] == "t-key"
            if url.path == "/api/v1/me":
                return self._send(200, {"signed_in": True, "how": state.get("how", "fetch")})
            if url.path == "/api/v1/library/check":
                state.setdefault("checks", []).append(q)
                if (q.get("user"), q.get("title")) in state.get("blocked", ()):
                    return self._send(
                        200,
                        {
                            "in_library": True,
                            "navidrome_id": "nd-x",
                            "blocked": True,
                            "blocked_reason": "blocked for me (rated 1)",
                        },
                    )
                if q.get("isrc") == "USAB10000001":
                    rec = {
                        "mbid": M1,
                        "identified_by": "isrc",
                        "artist": "Scott Joplin",
                        "title": "Maple Leaf Rag",
                        "album": "Classic Rags",
                        "length": 190.0,
                        "version": None,
                    }
                    return self._send(200, {"in_library": False, "recording": rec})
                if q["title"] == "Sunflower Slow Drag":
                    rec = {
                        "mbid": "m2",
                        "identified_by": "name",
                        "artist": "Scott Joplin & Scott Hayden",
                        "title": "Sunflower Slow Drag",
                        "length": 212.0,
                    }
                    return self._send(200, {"in_library": True, "recording": rec, "navidrome_id": "nd-2"})
                if q["title"] == "The Entertainer":
                    rec = {
                        "mbid": M4,
                        "identified_by": "name",
                        "artist": "Scott Joplin",
                        "title": "The Entertainer",
                        "length": 320.0,
                    }
                    return self._send(200, {"in_library": False, "recording": rec})
                return self._send(200, {"in_library": False})
            job = int(url.path.rsplit("/", 1)[-1])
            tracks = []
            for i, t in enumerate(state["requests"][job]):
                decision = state["decisions"].get((job, i))
                song = {M1: "nd-1", M4: "nd-4"}.get(t.get("mbid")) or (
                    "nd-3" if t.get("title") == "Night Drive" else None
                )
                if t.get("mbid") in state.get("parked", ()):
                    tracks.append({"n": i, "state": "waiting_for_uploader", "request": t})
                elif decision and decision["action"] == "accept":
                    tracks.append({"n": i, "state": "fetched", "navidrome_id": song, "request": t})
                elif t.get("review"):
                    review = {
                        "expires_at": 2e9,
                        "note": "",
                        "alternatives": [],
                        "candidates": [
                            {
                                "candidate": 0,
                                "user": "u",
                                "file": "x.flac",
                                "format": "FLAC",
                                "length": 238,
                                "length_matches": None,
                                "free_slot": True,
                                "queue": 0,
                                "speed": 1,
                            }
                        ],
                    }
                    tracks.append(
                        {
                            "n": i,
                            "state": "awaiting_review",
                            "review": review,
                            "request": t,
                            "recording": {"artist": t.get("artist"), "title": t.get("title")},
                        }
                    )
                elif t.get("mbid") == M1:
                    tracks.append({"n": i, "state": "fetched", "navidrome_id": "nd-1", "request": t})
                else:
                    tracks.append(
                        {"n": i, "state": "not_found", "reason": "no matching file on Soulseek", "request": t}
                    )
            settled = all(t["state"] != "working" for t in tracks)
            done = all(t["state"] in ("fetched", "not_found") for t in tracks)
            return self._send(
                200,
                {
                    "id": str(job),
                    "done": done,
                    "settled": settled,
                    "progress": "x",
                    "needs_review": [t["n"] for t in tracks if t["state"] == "awaiting_review"],
                    "tracks": tracks,
                },
            )

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            parts = self.path.strip("/").split("/")
            if parts[-2:-1] == ["tracks"]:  # /api/v1/requests/<job>/tracks/<n>
                state["decisions"][(int(parts[3]), int(parts[5]))] = body
                return self._send(202, {"id": parts[3]})
            state["requests"].append(body["tracks"])
            state.setdefault("users", []).append(body.get("user"))
            wanted = ("review_window", "on_timeout", "queue_wait")
            state.setdefault("settings", []).append({k: body.get(k) for k in wanted})
            return self._send(202, {"id": str(len(state["requests"]) - 1)})

    srv, url = serve(H)
    return srv, url, state


def fake_navidrome():
    state = {"playlists": {}, "calls": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(url.query)
            name = url.path.rsplit("/", 1)[-1]
            state["calls"].append(name)
            ok = {"status": "ok"}
            assert q["apiKey"] == ["n-key"]
            pls = state["playlists"]
            if name == "tokenInfo":
                ok["tokenInfo"] = {"username": "me"}
            elif name == "getPlaylists":
                ok["playlists"] = {"playlist": [{"id": k, "name": v["name"]} for k, v in pls.items()]}
            elif name == "getPlaylist":
                pl = pls[q["id"][0]]
                ok["playlist"] = {"id": q["id"][0], "entry": [{"id": s} for s in pl["songs"]]}
            elif name == "createPlaylist":
                if "playlistId" in q:  # like an older server: appends instead of replacing
                    pls[q["playlistId"][0]]["songs"] += q.get("songId", [])
                else:
                    pid = f"pl{len(pls) + 1}"
                    pls[pid] = {"name": q["name"][0], "songs": q.get("songId", [])}
                    ok["playlist"] = {"id": pid}
            elif name == "updatePlaylist":
                pl = pls[q["playlistId"][0]]
                drop = {int(i) for i in q.get("songIndexToRemove", [])}
                pl["songs"] = [s for i, s in enumerate(pl["songs"]) if i not in drop] + q.get("songIdToAdd", [])
                if "comment" in q:
                    pl["comment"] = q["comment"][0]
            body = json.dumps({"subsonic-response": ok}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

    srv, url = serve(H)
    return srv, url, state


@pytest.fixture
def env(tmp_path, monkeypatch):
    t_srv, t_url, t_state = fake_trawlerr()
    n_srv, n_url, n_state = fake_navidrome()
    cfg = tmp_path / "reckonerr.toml"
    cfg.write_text(
        f'[trawlerr]\nurl = "{t_url}"\napi_key = "t-key"\n[navidrome]\nurl = "{n_url}"\n'
        f'[state]\ndatabase = "{tmp_path / "r.db"}"\n[[users]]\nname = "me"\nnavidrome_api_key = "n-key"\n'
    )
    csv = tmp_path / "Ragtime Night.csv"
    csv.write_text(CSV)
    yield str(cfg), str(csv), t_state, n_state
    t_srv.shutdown()
    n_srv.shutdown()


def test_plan_then_apply(env, capsys, monkeypatch):
    cfg, csv, t_state, n_state = env
    cli.main(["--config", cfg, "import", "plan", csv, "--json"])
    p = json.loads(capsys.readouterr().out)
    rows = {r["n"]: r for r in p["rows"]}
    assert (rows[1]["status"], rows[1]["confidence"]) == ("fetch", "exact")
    assert (rows[2]["status"], rows[2]["server_song_id"]) == ("owned", "nd-2")
    assert rows[3]["confidence"] == "name only"
    assert rows[4]["confidence"] == "doubtful" and "5:20 vs 3:20" in rows[4]["why"]
    assert t_state["requests"] == []  # planning downloads nothing
    assert t_state["checks"][0]["length"] == "190.0" and t_state["checks"][0]["isrc"] == "USAB10000001"

    cli.main(["--config", cfg, "import", "show", p["id"]])
    report = capsys.readouterr().out
    assert "? get    4. Scott Joplin - The Entertainer" in report and "import apply" in report

    cli.main(["--config", cfg, "import", "apply", p["id"], "--skip", "4", "--json"])
    result = json.loads(capsys.readouterr().out)
    # exact recordings are asked for by MBID; name-only ones by name with the source's details
    assert t_state["requests"] == [
        [{"mbid": M1}, {"artist": "Example Band", "title": "Night Drive", "album": "First Album", "length": 238.0}]
    ]
    assert result["skipped"] == [4] and result["fetched"] == [1] and result["tracks_in_playlist"] == 2
    assert [m["n"] for m in result["missing"]] == [3]
    pl = n_state["playlists"][result["playlist_id"]]
    assert pl["name"] == "Ragtime Night" and pl["songs"] == ["nd-1", "nd-2"]  # source order kept
    assert "2 of 4 tracks" in pl["comment"]

    # a second import of the same source updates the same playlist, in place
    with pytest.raises(SystemExit):
        cli.main(["--config", cfg, "import", "apply", p["id"]])  # already applied
    cli.main(["--config", cfg, "import", "run", csv, "--json"])
    again = json.loads(capsys.readouterr().out)
    # run: sure tracks fetched, unsure ones (name only, doubtful) held for review
    sent = t_state["requests"][1]
    assert sent[0] == {"mbid": M1} and all(t.get("review") for t in sent[1:]) and len(sent) == 3
    assert again["waiting"] == [3, 4] and again["playlist_id"] == result["playlist_id"]
    # you're at the terminal for reviews; uploaders may take two days either way
    assert t_state["settings"][-1] == {"review_window": 3600, "on_timeout": "expire", "queue_wait": 48 * 3600}
    assert len(n_state["playlists"]) == 1 and n_state["playlists"][result["playlist_id"]]["songs"] == ["nd-1", "nd-2"]

    # review: accept the first, leave the second waiting; the playlist catches up
    answers = iter(["", "s"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    # by the trawlerr request ID the report also shows, not only the plan ID
    cli.main(["--config", cfg, "import", "review", again["trawlerr_request"]])
    out = capsys.readouterr().out
    assert "waiting for your review" in out and "4. Scott Joplin - The Entertainer" in out
    assert t_state["decisions"] == {(1, 1): {"action": "accept"}}
    assert n_state["playlists"][result["playlist_id"]]["songs"] == ["nd-1", "nd-2", "nd-3"]

    # a re-run doesn't ask about track 4 again: it's still waiting in the last run's review
    cli.main(["--config", cfg, "import", "run", csv, "--json"])
    third = json.loads(capsys.readouterr().out)
    assert 4 in third["waiting"]
    assert not any(t.get("mbid") == M4 for t in t_state["requests"][-1])
    # and the older run's review points to the newer one (its playlist snapshot is older)
    with pytest.raises(SystemExit, match="newer run"):
        cli.main(["--config", cfg, "import", "review", again["trawlerr_request"]])

    cli.main(["--config", cfg, "playlists"])
    assert '"Ragtime Night"' in capsys.readouterr().out


def test_check_config(env, capsys):
    cfg, _, t_state, _ = env
    assert cli.main(["--config", cfg, "check-config"]) == 0
    out = capsys.readouterr().out
    assert "trawlerr: 0.8.0" in out and "key for me works (Navidrome user me)" in out
    assert "admin key" not in out
    t_state["how"] = "key"  # given trawlerr's admin key: works, but says so
    assert cli.main(["--config", cfg, "check-config"]) == 0
    assert "this is trawlerr's admin key" in capsys.readouterr().out


def test_subscription_sync_and_schedule(env, capsys):
    from reckonerr import config, subscriptions
    from reckonerr.cli import Ctx

    cfg_path, csv, t_state, n_state = env
    with open(cfg_path, "a") as f:
        f.write(f'[[subscriptions]]\nsource = "{csv}"\nname = "Rags"\nevery = "hourly"\nunsure = "fetch"\n')
    ctx = Ctx(config.load(cfg_path))
    clock = [1_000_000.0]

    def run():
        subscriptions.run_due(ctx.cfg, ctx.trawlerr, ctx.state, ctx.server, now=lambda: clock[0])

    run()
    first = t_state["requests"][-1]
    # unsure = "fetch": everything not owned is asked for, with no review holds
    assert {"mbid": M1} in first and not any(t.get("review") for t in first) and len(first) == 3
    assert t_state["settings"][-1] == {"review_window": 48 * 3600, "on_timeout": "skip", "queue_wait": 48 * 3600}
    (pl,) = n_state["playlists"].values()
    assert pl["name"] == "Rags" and pl["songs"] == ["nd-1", "nd-2"]  # Night Drive and M4 weren't found

    n_requests = len(t_state["requests"])
    clock[0] += 600
    run()  # not due yet
    assert len(t_state["requests"]) == n_requests

    clock[0] += 3600
    run()  # due again: the two misses wait a day before another search
    again = t_state["requests"][-1]
    assert again == [{"mbid": M1}]

    clock[0] += 86400
    run()
    assert len(t_state["requests"][-1]) == 3  # retried after a day

    assert cli.main(["--config", cfg_path, "subscriptions"]) == 0
    out = capsys.readouterr().out
    assert "Rags (me, hourly): last run" in out and "missing" in out


def test_created_for_follows_the_newest(monkeypatch):
    from reckonerr import config, sources, tools

    def fake(method, url, params=None, headers=None, **kw):
        if url.endswith("/playlists/createdfor"):

            def pl(t, d, m):
                return {"playlist": {"title": t, "date": d, "identifier": f"https://listenbrainz.org/playlist/{m}"}}

            return {
                "playlists": [
                    pl(
                        "Weekly Exploration for me, week of 2026-12-07",
                        "2026-12-07T00:00:00",
                        "aaaaaaaa-0000-0000-0000-000000000007",
                    ),
                    pl(
                        "Weekly Exploration for me, week of 2026-12-14",
                        "2026-12-14T00:00:00",
                        "aaaaaaaa-0000-0000-0000-000000000014",
                    ),
                    pl(
                        "Weekly Jams for me, week of 2026-12-14",
                        "2026-12-14T00:00:00",
                        "aaaaaaaa-0000-0000-0000-0000000000a1",
                    ),
                ]
            }
        assert url.endswith("/1/playlist/aaaaaaaa-0000-0000-0000-000000000014")
        return {"playlist": {"title": "x", "track": [{"title": "Maple Leaf Rag", "creator": "Scott Joplin"}]}}

    monkeypatch.setattr(sources, "http_json", fake)
    src = tools.make_list(config.Config(), config.User("me", listenbrainz_user="me"), "lb:weekly-exploration")
    assert src.key == "lb:me:weekly-exploration" and src.title == "Weekly Exploration"
    assert src.entries[0].title == "Maple Leaf Rag"
    with pytest.raises(ValueError):
        tools.make_list(config.Config(), config.User("me"), "lb:weekly-exploration")  # no listenbrainz_user


def test_fetch_progress_is_brief(capsys):
    show = cli._progress_fetch()
    for i in range(26):
        show({"progress": f"{i}/25", "needs_review": ["x"] if i >= 12 else []})
    lines = capsys.readouterr().err.splitlines()
    assert lines == [
        "  trawlerr: 0/25 done",
        "  trawlerr: 10/25 done",
        "  trawlerr: 12/25 done, 1 waiting",
        "  trawlerr: 20/25 done, 1 waiting",
        "  trawlerr: 25/25 done, 1 waiting",
    ]


def test_review_settings_by_kind_user_and_subscription():
    from reckonerr import config

    cfg = config.Config()
    cfg.users = [config.User("me", "k", review_hours=12)]
    plain = config.Subscription("lb:weekly-jams")
    own = config.Subscription("lb:daily-jams", review_hours=2, on_timeout="accept")
    q = 48 * 3600
    assert cfg.review_for() == {"review_window": 3600, "on_timeout": "expire", "queue_wait": q}
    assert cfg.review_for(plain) == {"review_window": 12 * 3600, "on_timeout": "skip", "queue_wait": q}
    own.queue_hours = 6
    assert cfg.review_for(own) == {"review_window": 7200, "on_timeout": "accept", "queue_wait": 6 * 3600}
    cfg.subscriptions = [config.Subscription("lb:weekly-jams", review_hours=400, on_timeout="later")]
    found = " ".join(config.problems(cfg))
    assert "at most 168" in found and "on_timeout must be" in found


def test_tracks_waiting_for_an_uploader(env, capsys):
    cfg, csv, t_state, n_state = env
    t_state["parked"] = {M1}  # its only uploader has it queued
    cli.main(["--config", cfg, "import", "run", csv, "--json"])
    first = json.loads(capsys.readouterr().out)
    assert first["uploading"] == [1] and 1 not in [m["n"] for m in first["missing"]]
    (pl,) = n_state["playlists"].values()
    assert "nd-1" not in pl["songs"]

    # a re-run doesn't ask for it again (nor for the two held for review: no request at all)
    n_requests = len(t_state["requests"])
    cli.main(["--config", cfg, "import", "run", csv])
    out = capsys.readouterr().out
    assert "waiting in an uploader's queue" in out and "1. Scott Joplin - Maple Leaf Rag" in out
    assert len(t_state["requests"]) == n_requests
    plan_id = re.search(r"plan ([0-9a-f]{8})", out).group(1)

    t_state["parked"].clear()  # the file arrived
    cli.main(["--config", cfg, "import", "refresh", plan_id, "--json"])
    done = json.loads(capsys.readouterr().out)
    assert done["uploading"] == [] and 1 in done["fetched"]
    (pl,) = n_state["playlists"].values()
    assert pl["songs"][0] == "nd-1"


def test_blocked_tracks_are_left_out_of_that_users_playlists(env, capsys):
    cfg, csv, t_state, n_state = env
    t_state["blocked"] = {("me", "The Entertainer")}  # owned (someone keeps it), but blocked for me
    cli.main(["--config", cfg, "import", "run", csv, "--json"])
    result = json.loads(capsys.readouterr().out)
    assert [b["n"] for b in result["blocked"]] == [4] and result["blocked"][0]["why"] == "blocked for me (rated 1)"
    assert all(c.get("user") == "me" for c in t_state["checks"])
    assert t_state["users"][-1] == "me"  # requests say whom they're for
    assert not any(t.get("mbid") == M4 for t in t_state["requests"][-1])  # not fetched
    (pl,) = n_state["playlists"].values()
    assert "nd-x" not in pl["songs"]
    cli.main(["--config", cfg, "import", "plan", csv])
    assert "  no     4. Scott Joplin - The Entertainer" in capsys.readouterr().out
