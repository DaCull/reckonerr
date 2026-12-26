"""A radio saved as a playlist."""

import pytest
from test_limits import Nav, Trawlerr
from test_radio import START, Library, ctx, web, youtube  # noqa: F401 - fixtures

from reckonerr import cli, station
from reckonerr.state import State


class Shop(Trawlerr):
    """trawlerr, that knows none of the songs and gets them all, but for the blocked ones."""

    def __init__(self):
        super().__init__()
        self.blocked, self.settings = set(), None

    def check(self, entry, user=None):
        return {"in_library": False, "blocked": entry.title in self.blocked}

    def request(self, tracks, settings=None):
        self.settings = settings
        return super().request(tracks, settings)


class Home(Library, Nav):
    def __init__(self, *owned):
        Library.__init__(self, *owned)
        self.lists = {}

    def playlist_songs(self, pid):
        return self.lists[pid]

    def describe(self, pid, comment):
        self.comment = comment


@pytest.fixture
def home(ctx, monkeypatch):  # noqa: F811
    lib = Home(("Example Band", "Night Drive"), ("Artist 02", "Song 01"), ("Artist 02", "Rare One"))
    shop = Shop()
    monkeypatch.setattr(cli.Ctx, "server", lambda self, user: lib)
    monkeypatch.setattr(cli, "Trawlerr", lambda url, key: shop)
    ctx.lib, ctx.trawlerr = lib, shop
    return ctx


NAME = f"{START} radio"
SURE = ("--seed", "4", "--length", "10")


@pytest.fixture(autouse=True)
def fetch_all(ctx, tmp_path):  # noqa: F811
    with open(tmp_path / "c.toml", "a") as f:
        f.write('[import]\nname_only = "fetch"\n')


def test_a_preview_makes_nothing(home, capsys):
    home.run(*SURE)
    assert "--seed 4 --save" in capsys.readouterr().out
    assert not home.lib.lists and not home.trawlerr.jobs


def test_saved_as_a_playlist(home, capsys):
    home.run(*SURE, "--save", "--new", "mixed")
    out = capsys.readouterr().out
    (songs,) = home.lib.lists.values()
    assert list(home.lib.lists) == [NAME] and len(songs) == 10 and "10 of 10 tracks" in out
    # what the library has isn't asked for, though trawlerr doesn't know it by that name
    assert songs[0] == "nd-Night Drive" and "nd-Song 01" in songs
    rows = State(home.db).latest_applied("me", station.key_for(NAME))["rows"]
    owned = [r["entry"]["title"] for r in rows if r["status"] == "owned"]
    assert {r["entry"]["artist"] for r in rows if r["status"] == "owned"} == {"Example Band", "Artist 02"}
    assert owned[0] == "Night Drive" and len(home.trawlerr.asked) == 10 - len(owned)
    assert "the radio of Example Band - Night Drive, seed 4" in home.lib.comment
    assert home.trawlerr.settings["user"] == "me"
    state = State(home.db)
    (run,) = state.memory.runs("me")
    reasons = [s["reason"] for s in state.memory.run(run["id"])["songs"]]
    assert reasons[0] == "A starting song" and all(reasons)
    assert state.downloads_used("me", 0)[0] == len(home.trawlerr.asked)


def test_the_download_limit_holds(home, capsys, tmp_path):
    with open(tmp_path / "c.toml", "a") as f:
        f.write("[limits]\ndownloads_per_run = 3\n")
    home.run(*SURE, "--save")
    out = capsys.readouterr().out
    assert len(home.trawlerr.asked) == 3 and "over the download limit" in out and "--again --when-sure" in out
    home.run(*SURE, "--save", "--no-limit")
    assert len(home.trawlerr.asked) > 6


def test_the_same_name_replaces_and_removed_songs_stay_out(home, capsys):
    home.run(*SURE, "--save", "Sunday")
    home.run(*SURE, "--save", "sunday")
    assert list(home.lib.lists) == ["Sunday"]
    state = State(home.db)
    (run, *_) = state.memory.runs("me")
    gone = state.memory.run(run["id"])["songs"][3]
    home.lib.lists["Sunday"].pop(3)
    home.run(*SURE, "--save", "Sunday")
    (removal,) = State(home.db).memory.removals("me")
    assert removal["title"] == gone["title"]
    rows = State(home.db).latest_applied("me", "radio:sunday")["rows"]
    assert (gone["artist"], gone["title"]) not in [(r["entry"]["artist"], r["entry"]["title"]) for r in rows]
    assert len(rows) == len(home.lib.lists["Sunday"]) == 10  # another has its place
    home.run(*SURE, "--save", "Monday")
    assert set(home.lib.lists) == {"Sunday", "Monday"}


def test_a_blocked_song_stays_out_even_if_it_is_there(home):
    home.trawlerr.blocked = {"Song 01"}
    home.run(*SURE, "--save", "--new", "mixed")
    (songs,) = home.lib.lists.values()
    assert "nd-Song 01" not in songs and "nd-Night Drive" in songs


def test_what_does_not_go_together(home):
    for args in (["--save", "--json"], ["--save", "--compare", "distance=1,2"], ["--no-limit"], ["--keep-added"]):
        with pytest.raises(SystemExit, match="--save"):
            home.run(*args)
    assert (
        station.key_for("Sunday  Ragtime!") == station.key_for("sunday ragtime") and station.key_for("???") != "radio:"
    )
