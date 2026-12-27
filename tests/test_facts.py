"""Radios with limits on the year and the genre: what's asked, what's kept, what's left out."""

import time

import pytest
from test_radio import START, ctx, play, town, web, youtube  # noqa: F401 - fixtures

from reckonerr import cli, config, facts, gather, radio
from reckonerr.state import State
from reckonerr.util import HttpError

DAY = 86400


def song(artist="Example Band", title="Night Drive", **more):
    return radio.Song(artist, gather.artist_key(artist), title, **more)


def test_what_a_genre_covers():
    def fits(genres, wanted):
        return facts.fits(song(genres=genres), radio.Settings(genres=wanted))[0]

    assert fits(["Post-Punk"], "punk") and fits(["punk rock"], "punk") and fits(["Hip-Hop"], "hip hop")
    assert not fits(["cyberpunk"], "punk") and not fits(["rock"], "punk rock")
    assert fits(["rock"], "punk, rock") and not fits(["hard rock", "metal"], "rock, -metal")
    assert fits(["jazz"], "-metal") and fits([], "-metal")
    assert facts.fits(song(), radio.Settings(genres="punk")) == (False, True)


def test_years():
    def fits(year, **kw):
        return facts.fits(song(year=year), radio.Settings(**kw))

    assert fits(1980, from_year=1975, to_year=1980) == (True, False) == fits(2000, from_year=1975)
    assert fits(1981, to_year=1980) == (False, False) and fits(None, to_year=1980) == (False, True)


class Listen:
    """ListenBrainz: knows a year and genres for some songs."""

    def __init__(self, known):
        self.known, self.asked, self.down = known, [], False

    def __call__(self, url, params=None, *, method="GET", headers=None, body=None):
        self.asked.append((url, headers, body))
        if self.down:
            raise HttpError(503, "x")
        if "recording/" in url:
            assert len(body["recording_mbids"]) <= facts.PER_ANSWER
            return {i: self.known[i] for i in body["recording_mbids"] if i in self.known}
        rows = body["recordings"] if "lookup/" in url and "acr" not in url else body
        assert len(rows) <= facts.PER_LOOKUP
        names = [f"{r.get('artist_name') or r.get('artist_credit_name')}|{r['recording_name']}" for r in rows]
        return [{"index": i, "recording_mbid": n if n in self.known else None} for i, n in enumerate(names)]


def about(year, *tags):
    rows = [{"tag": t, "count": n} for t, n in tags]
    return {"release": {"year": year}, "tag": {"recording": rows, "artist": [{"tag": "faint", "count": 0}]}}


@pytest.fixture
def learn(tmp_path, monkeypatch):
    listen = Listen({
        "Example Band|Night Drive": about(1981, ("punk", 10), ("seen live", 1)),
        "Artist 01|Song": about(1999, ("jazz", 1)),
    })  # fmt: skip
    monkeypatch.setattr(gather, "ask", listen)
    state, now = State(str(tmp_path / "f.db")), [time.time()]

    def run(*songs, token=""):
        found = {(s.by, gather.title_key(s.title)): s for s in songs}
        user = config.User("me", "k", listenbrainz_token=token)
        return facts.learn(config.Config(), state, user, found, now=lambda: now[0])

    run.listen, run.now = listen, now
    return run


def test_finding_out(learn):
    a, b, c = song(title="Night Drive (2011 Remaster)"), song("Artist 01 feat. Artist 02", "Song"), song("Nobody", "X")
    assert learn(a, b, c) == []
    assert (a.year, a.genres) == (1981, ["punk"])  # one vote out of ten is too few
    assert (b.year, b.genres, c.year, c.genres) == (1999, ["jazz"], None, [])
    assert all(headers is None for url, headers, _ in learn.listen.asked if "labs" in url)
    learn.listen.asked.clear()
    again = song()
    learn(again, song("Nobody", "X"))
    assert again.year == 1981 and not learn.listen.asked  # it's kept
    learn.now[0] += 15 * DAY
    learn(again, song("Nobody", "X"))
    assert "Nobody" in str(learn.listen.asked) and "Night Drive" not in str(learn.listen.asked)


def test_with_an_account(learn):
    a = song()
    learn(a, token="secret")
    assert a.year == 1981 and all(h == {"Authorization": "Token secret"} for _, h, _ in learn.listen.asked)
    assert not any("labs" in url for url, _, _ in learn.listen.asked)


def test_the_library_knows_some_itself(learn):
    mine = {"year": 2011, "genres": ["Post-Punk"]}
    both, only = song(owned=mine, known=1.0), song("Artist 05", "Rare One", owned=mine)
    learn(both, only)
    assert both.year == 1981 and both.genres == ["punk", "Post-Punk"]  # the library has a reissue
    assert only.year == 2011 and "Rare One" not in str(learn.listen.asked)


def test_when_nobody_answers(learn):
    learn.listen.down = True
    a = song(owned={"year": 1990, "genres": []}, known=1.0)
    (note,) = learn(a, song("Artist 01", "Song"))
    assert "years and genres" in note and a.year == 1990
    learn.listen.down = False
    b = song("Artist 01", "Song")
    assert learn(b) == [] and b.year == 1999  # it wasn't kept as unknown


def test_many_at_once(learn):
    learn.listen.known = {f"Artist 01|Song {n}": about(1970 + n % 50) for n in range(300)}
    songs = [song("Artist 01", f"Song {n}") for n in range(300)]
    assert learn(*songs) == [] and all(s.year for s in songs) and len(learn.listen.asked) == 6 + 2


def dated():
    p = town()
    for (_, title), s in p.songs.items():
        n = int(title[-2:])
        s.year, s.genres = (None if n == 19 else 1970 + n), (["punk rock"] if n % 2 else ["jazz"])
    return p


def test_a_radio_keeps_to_them():
    _, songs, notes = play(dated(), from_year=1975, to_year=1984)
    assert len(songs) == 24 and all(1975 <= s.year <= 1984 for s in songs) and not notes
    _, songs, _ = play(dated(), genres="punk")
    assert songs and all(s.genres == ["punk rock"] for s in songs)
    _, songs, notes = play(dated(), from_year=1987, per_artist=1, distance=0, least=100, length=100)
    assert len(songs) < 99 and "nobody knows their year" in " ".join(notes)


def test_settings():
    assert radio.setting("genres", "  punk,  -metal ") == "punk, -metal" and radio.setting("from_year", "1975") == 1975
    for name, value in (("genres", 5), ("genres", "x" * 201), ("to_year", 3000)):
        with pytest.raises(ValueError):
            radio.setting(name, value)


def test_from_the_terminal(ctx, capsys, tmp_path, monkeypatch):  # noqa: F811
    def learned(cfg, state, user, songs, now):
        for (_, title), s in songs.items():
            s.year = 1980 if title[-1:] in "13579" else 2000
        return []

    monkeypatch.setattr(facts, "learn", learned)

    def run(*more):
        cli.main(["--config", str(tmp_path / "c.toml"), "radio", START, "--seed", "1", *more])
        return capsys.readouterr().out

    listed = [line for line in run("--years", "1975-1985").splitlines() if " - Song " in line]
    assert listed and all(line.rstrip()[-1] in "13579" for line in listed)
    assert run("--years", "1980") and run("--years", "1975-") and run("--years", "-1985") and run("--genres=-metal")
    for bad in ("x", "19751985", "-"):
        with pytest.raises(SystemExit):
            run("--years", bad)
