"""Big playlists, a slow MusicBrainz, and names made to mislead."""

import threading
import time

import pytest
from test_limits import Trawlerr
from test_radio import START, ctx, web, youtube  # noqa: F401 - fixtures

from reckonerr import cli, fetching, limits
from reckonerr import web as page
from reckonerr.state import State
from reckonerr.util import HttpError


def rows(count):
    return [
        {"n": n, "entry": {"artist": "Example Band", "title": f"Song {n}"}, "skip": False, "status": "fetch",
         "confidence": "exact", "recording": None, "server_song_id": None, "why": ""}
        for n in range(1, count + 1)
    ]  # fmt: skip


class Picky(Trawlerr):
    """Takes 500 songs at once, as the real one does."""

    fails_at = None

    def request(self, tracks, settings=None):
        if len(tracks) > 500:
            raise HttpError(400, "x", "at most 500 tracks per job")
        if len(self.jobs) == self.fails_at:
            raise HttpError(400, "x", "no")
        return super().request(tracks, settings)


@pytest.mark.parametrize("count", [500, 501, 1200])
def test_more_songs_than_trawlerr_takes_at_once(count):
    trawlerr = Picky()
    for wait in (True, False):
        trawlerr.jobs.clear()
        mapping, skipped, over = fetching.fetch(rows(count), trawlerr, fetching.FETCH_ALL, lambda st: None, wait=wait)
        assert len(trawlerr.jobs) == -(-count // 500) and not skipped and not over
        assert set(mapping) == {str(n) for n in range(1, count + 1)}
        found = fetching.tracks(mapping, trawlerr)
        assert all(found[n]["server_song_id"] == f"nd-Song {n}" for n in range(1, count + 1))


def test_the_count_when_only_a_part_was_asked_for(tmp_path):
    state = State(str(tmp_path / "s.db"))

    def used(fails_at):
        trawlerr, user = Picky(), f"user {fails_at}"
        trawlerr.fails_at = fails_at
        a = limits.Allowance(state, user, "a", None, per_run=None, per_day=2000, tool="t")
        with pytest.raises(HttpError):
            fetching.fetch(rows(700), trawlerr, fetching.FETCH_ALL, allowance=a, wait=False)
        return state.downloads_used(user, 0)[0]

    assert used(0) == 0  # refused: nothing was asked for
    assert used(1) == 700  # 500 are on their way


def test_the_services_dont_wait_for_musicbrainz(ctx, capsys):  # noqa: F811
    asked, early = threading.Event(), []
    real = ctx.trawlerr.check
    plain = type(ctx.web).__call__

    def call(self, method, url, **kw):
        if "deezer" in url:
            asked.set()
        return plain(self, method, url, **kw)

    def check(e, user):
        early.append(asked.wait(5))  # Deezer is asked while this is still busy
        return real(e, user)

    type(ctx.web).__call__ = call
    try:
        ctx.trawlerr.check = check
        ctx.run("--fresh")
    finally:
        type(ctx.web).__call__ = plain
    assert early == [True] and "25 songs" in capsys.readouterr().out
    urls = [(u, str(p)) for u, p, _ in ctx.web.asked if "deezer" in u]
    assert len(urls) == len(set(urls))  # and only once, also with --fresh


def test_only_the_facts_that_are_asked_for(tmp_path):
    state, now = State(str(tmp_path / "f.db")), time.time()
    state.keep_facts({f"example band|song {n}": (1980, ["punk"]) for n in range(3000)}, now)
    read = []
    state.conn.set_trace_callback(read.append)
    songs = {f"example band|song {n}" for n in range(2000)} | {"nobody|x"}
    assert len(state.facts(songs, now - 9, now - 9)) == 2000
    assert any("json_each" in q for q in read)


def test_a_name_cant_write_over_its_line(capsys):
    cli.print("  1. Song.flac\r  1. Other.flac, length ok")
    cli.print("\r  checking 1/2", end="")
    assert capsys.readouterr().out == "  1. Song.flac  1. Other.flac, length ok\n\r  checking 1/2"


def test_the_cookie_behind_tls():
    class Handler:
        headers: dict = {}

    assert "Secure" not in page.cookie(Handler, "x")
    Handler.headers = {"X-Forwarded-Proto": "https"}
    assert page.cookie(Handler, "x").endswith("; Secure")
