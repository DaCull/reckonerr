"""Songs trawlerr isn't sure of: who says what happens to them, and taking all of its picks."""

import pytest
from test_radio import ctx, web, youtube  # noqa: F401 - fixtures
from test_web import saved, site  # noqa: F401 - a fixture

from reckonerr import cli, config, unsure
from reckonerr.state import State
from reckonerr.util import HttpError

KEY = ("me", "radio:sunday")


def test_who_has_a_say(tmp_path):
    cfg, state = config.Config(users=[config.User("me", "k")]), State(str(tmp_path / "s.db"))

    def now(source=None, **kw):
        policy = unsure.policy(cfg, state, *KEY, source, **kw)
        assert policy["exact"] == policy["good"] == "fetch"  # those are sure
        return unsure.word(policy)

    assert now() == "review"
    cfg.import_.likely = "fetch"
    assert now() == "mixed"
    cfg.import_.scheduled = "skip"
    state.keep_recipe(*KEY, {"starts": []})
    assert now() == "mixed"
    state.set_renewal(*KEY, every="daily")
    assert now() == "skip"
    state.choose_unsure("me", "scheduled")
    assert now() == "fetch"
    state.set_renewal(*KEY, every=None)
    assert now() == "review"  # they said where: not here
    state.choose_unsure("me", "fetch")
    assert now() == "fetch"
    cfg.subscriptions = [config.Subscription("lb:x", unsure="review"), config.Subscription("lb:y")]
    assert now("lb:x") == "review" and now("lb:y") == "fetch"
    state.remember_playlist(*KEY, "p1", "Sunday")
    state.set_unsure(*KEY, "skip")
    assert now("lb:x") == "skip" and now("lb:x", own=False) == "review"
    state.choose_unsure("me", None)
    state.set_unsure(*KEY, None)
    assert now() == "mixed"
    cfg.import_.scheduled = "maybe"
    assert any("import.scheduled" in p for p in config.problems(cfg))


def reviewed(site):  # noqa: F811
    """Which songs of each request trawlerr was told to hold for an answer."""
    return [t.get("review", False) for t in site.asked]


@pytest.fixture
def unsure_site(site, monkeypatch):  # noqa: F811
    """trawlerr isn't sure of anything, and what it's asked for is kept."""
    site.cfg.import_.name_only = "review"
    site.asked, ask = [], site.trawlerr.request

    def request(tracks, settings=None):
        site.asked = tracks
        return ask(tracks, settings)

    monkeypatch.setattr(site.trawlerr, "request", request)
    return site


def test_their_choice(unsure_site):
    site = unsure_site  # noqa: F811
    assert site.ask("/unsure")[1] == {"choice": None, "usual": "review", "usual_scheduled": "review"}
    saved(site, "First")
    assert all(reviewed(site)) and reviewed(site)
    assert site.ask("/unsure", {"choice": "scheduled"})[1]["choice"] == "scheduled"
    saved(site, "By hand")
    assert all(reviewed(site))
    saved(site, "Daily", every="daily")
    assert reviewed(site) and not any(reviewed(site))
    site.ask("/unsure", {"choice": "fetch"})
    _, pid = saved(site, "By hand too")
    assert not any(reviewed(site))
    p = site.ask(f"/playlists/{pid}")[1]
    assert p["unsure"] is None and p["unsure_usual"] == "fetch"
    assert site.ask("/unsure", who="other")[1]["choice"] is None
    for where, bad in (("/unsure", {"choice": "skip"}), (f"/playlists/{pid}/unsure", {"unsure": "scheduled"})):
        assert site.ask(where, bad)[0] == 400
    assert site.ask(f"/playlists/{pid}/unsure", {"unsure": "fetch"}, who="other")[0] == 404


def wait(site, *rows, job="0"):  # noqa: F811
    site.trawlerr.set("awaiting_review", *rows, job=job, review={"candidates": []}, recording={})
    site.tick()


def test_those_that_wait_are_taken_too(unsure_site):
    site = unsure_site  # noqa: F811
    _, one = saved(site, "One")
    _, two = saved(site, "Two", every="daily")
    wait(site, 0, 1)
    wait(site, 2, job="1")
    assert len(site.ask("/reviews")[1]["reviews"]) == 3
    assert site.ask("/unsure", {"choice": "scheduled"})[1]["taken"] == 1  # only the one that renews itself
    assert site.trawlerr.decided == [("1", 2, {"action": "accept"})]
    assert site.ask(f"/playlists/{one}/unsure", {"unsure": "skip"})[1]["taken"] == 0
    assert site.ask(f"/playlists/{one}/unsure", {"unsure": "fetch"})[1]["taken"] == 2
    assert ("0", 0, {"action": "accept"}) in site.trawlerr.decided and len(site.trawlerr.decided) == 3
    assert site.ask(f"/playlists/{two}")[1]["unsure"] is None


def test_taking_them_all(unsure_site, monkeypatch):
    site = unsure_site  # noqa: F811
    saved(site, "One")
    wait(site, 0, 1, 2)
    assert site.ask("/reviews/accept", {}, who="other")[1] == {"taken": 0}
    answer = site.trawlerr.decide

    def decide(job, index, body):
        if index == 1:
            raise HttpError(409, "answered already")
        answer(job, index, body)

    monkeypatch.setattr(site.trawlerr, "decide", decide)
    assert site.ask("/reviews/accept", {}) == (202, {"taken": 2})
    site.trawlerr.set("fetched", 0, 2)
    site.tick()
    assert {"got-0-0", "got-0-2"} <= set(site.homes["me"].lists["One"])
    assert len(site.ask("/reviews")[1]["reviews"]) == 1


def test_from_the_terminal(ctx, capsys, tmp_path):  # noqa: F811
    def run(*args):
        cli.main(["--config", str(tmp_path / "c.toml"), "unsure", *args])
        return capsys.readouterr().out.strip()

    assert run() == "me: as the config says" and run("scheduled") == "me: scheduled"
    state = State(ctx.db)
    state.remember_playlist(*KEY, "p1", "Sunday")
    n = str(state.playlists()[0]["number"])
    assert run("--playlist", n) == "Sunday: review" and run("fetch", "--playlist", n) == "Sunday: fetch"
    assert run("default", "--playlist", n) == "Sunday: review" and run("default") == "me: as the config says"
    for bad in (["skip"], ["scheduled", "--playlist", n], ["--playlist", "99"]):
        with pytest.raises(SystemExit):
            run(*bad)
