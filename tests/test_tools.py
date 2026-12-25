"""The interface for tools, and the one for music servers."""

import json
import sqlite3
import urllib.parse

import pytest
from test_audit import row, subsonic
from test_hardening import server

from reckonerr import config, servers, tools
from reckonerr.sources import Source
from reckonerr.state import State
from reckonerr.util import HttpError

MBID = "aaaaaaaa-0000-0000-0000-000000000001"


def answer(*songs, **changes):
    return {"interface": 1, "key": "x:1", "title": "Rags", "songs": list(songs), **changes}


def tool(result, needs=()):
    return tools.Tool("example", "3", lambda ref: True, lambda request: result, needs)


def test_a_list_becomes_a_source():
    a = answer(
        {"artist": "Scott Joplin", "title": "Maple Leaf Rag", "length": 190, "reason": "A classic"},
        {"ids": {"mbid": MBID}, "something_new": 1},  # what the core doesn't know is ignored
    )
    src = tools.checked(tool(a), a, "ref")
    assert (src.key, src.title, src.ref, src.tool, src.tool_version) == ("x:1", "Rags", "ref", "example", "3")
    assert [e.position for e in src.entries] == [1, 2]
    assert src.entries[0].reason == "A classic" and src.entries[1].mbid == MBID


SONG = {"artist": "Scott Joplin", "title": "Maple Leaf Rag"}


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        answer(SONG, interface=2),
        answer(),
        answer(SONG, key=""),
        answer(SONG, title=None),
        answer(SONG, songs="Maple Leaf Rag"),
        answer("Maple Leaf Rag"),
        answer({"artist": "Scott Joplin"}),
        answer({"artist": "Scott Joplin", "title": " "}),
        answer({**SONG, "title": 5}),
        answer({**SONG, "title": "x" * 3000}),
        answer({**SONG, "length": "190"}),
        answer({**SONG, "length": True}),
        answer({**SONG, "length": -1}),
        answer({**SONG, "length": float("nan")}),
        answer({**SONG, "ids": ["a"]}),
        answer({**SONG, "ids": {"mbid": "../../x"}}),
        answer({**SONG, "reason": {}}),
        answer(object()),
        answer(*[SONG] * (tools.MAX_SONGS + 1)),
    ],
)
def test_a_list_that_cant_be_used_is_refused(bad):
    with pytest.raises(ValueError, match="the example tool's list can't be used"):
        tools.checked(tool(bad), bad, "ref")


def test_a_tool_gets_only_what_it_asked_for(monkeypatch):
    seen = []

    def make(request):
        seen.append(request)
        return answer(SONG)

    cfg = config.Config()
    cfg.trawlerr.api_key = "secret-t"
    user = config.User("me", "secret-n", listenbrainz_token="secret-l", listenbrainz_user="someone")
    for needs in ((), ("listenbrainz_user",), tuple(tools.GRANTS)):
        monkeypatch.setattr(tools, "TOOLS", (tools.Tool("example", "1", lambda ref: True, make, needs),))
        tools.make_list(cfg, user, "ref")
        assert set(seen[-1]) == {"interface", "source", *needs}
    assert "secret-t" not in str(seen) and "secret-n" not in str(seen)


def test_each_source_goes_to_its_tool():
    def which(ref):
        return next(t.name for t in tools.TOOLS if t.handles(ref))

    for ref in ("lb:weekly-jams", " LB:Daily-Jams ", f"lb:{MBID}", f"https://listenbrainz.org/playlist/{MBID}/"):
        assert which(ref) == "listenbrainz"
    for ref in (
        "Road Trip.csv",
        "lb:something",
        "weekly-jams",
        "/config/imports/a.m3u",
        "https://example.org/playlist/x",
    ):
        assert which(ref) == "file"


def test_built_in_tools_give_a_reason(tmp_path):
    (tmp_path / "Rags.txt").write_text("Scott Joplin - The Entertainer\n")
    src = tools.make_list(config.Config(), config.User("me"), str(tmp_path / "Rags.txt"))
    assert src.tool == "file" and src.entries[0].reason == "In the imported list Rags"


def test_a_playlist_without_a_proper_title_still_works(tmp_path):
    (tmp_path / "Rags.jspf").write_text(json.dumps({"playlist": {"title": "  ", "track": [SONG]}}))
    assert tools.make_list(config.Config(), config.User("me"), str(tmp_path / "Rags.jspf")).title == "Rags"


def test_stored_plans_keep_the_name_older_versions_read(tmp_path):
    """0.8 reads navidrome_id: without it, going back would drop owned songs from a playlist."""
    state = State(str(tmp_path / "s.db"))
    plan_id = state.save_plan("me", Source("Rags", "x", "x"), "Rags", [row(1, song="nd-1")])
    state.mark_applied(plan_id, {}, [row(1, song="nd-1")])
    stored = json.loads(sqlite3.connect(tmp_path / "s.db").execute("SELECT rows FROM plans").fetchone()[0])
    assert stored[0]["navidrome_id"] == "nd-1" and "server_song_id" not in stored[0]
    for p in (state.plan(plan_id), state.latest_applied("me", "x")):
        assert p["rows"][0]["server_song_id"] == "nd-1" and "navidrome_id" not in p["rows"][0]


def test_a_missing_file_isnt_there(monkeypatch):
    """getSong still knows a song whose file is missing; a playlist and a search leave it out."""
    monkeypatch.setattr("time.sleep", lambda s: None)
    no = '{"subsonic-response": {"status": "failed", "error": {"code": %d, "message": "x"}}}'
    songs = {"here": "Maple Leaf Rag", "missing": "Night Drive", "odd": '"?"'}

    def handle(h):
        url = urllib.parse.urlparse(h.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if url.path.endswith("search3"):
            return subsonic(searchResult3={"song": [{"id": "here"}] if q["query"] == "Maple Leaf Rag" else []})
        if q["id"] in songs:
            return subsonic(song={"id": q["id"], "title": songs[q["id"]], "artist": "Scott Joplin"})
        return {"gone": (200, {}, (no % 70).encode()), "key": (200, {}, (no % 44).encode()), "down": (502, {}, b"")}[
            q["id"]
        ]

    httpd, url, _ = server(handle)
    try:
        nav = servers.Navidrome(url, "k")
        assert [nav.song_there(s) for s in ("here", "missing", "odd", "gone")] == [True, False, False, False]
        for song in ("key", "down"):
            with pytest.raises(HttpError):
                nav.song_there(song)
    finally:
        httpd.shutdown()


def test_every_server_has_what_playlists_need():
    for cls in servers.SERVERS.values():
        for name in (
            "ping",
            "playlists",
            "playlist_songs",
            "playlist_entries",
            "song_there",
            "create",
            "replace",
            "describe",
        ):
            assert getattr(cls, name) is not getattr(servers.MusicServer, name)
        assert cls.can <= {servers.PLAYS, servers.RATINGS, servers.LIBRARIES, servers.SOUND}
