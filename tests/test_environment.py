"""Settings from the environment, on top of the config file or instead of it."""

import pytest

from reckonerr import config


@pytest.fixture
def load(monkeypatch, tmp_path):
    path = tmp_path / "r.toml"

    def go(text="", **env):
        path.write_text(text)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        return config.load(str(path) if text else str(tmp_path / "none.toml"))

    return go


def test_no_file_at_all(load):
    cfg = load(RECKONERR_TRAWLERR_API_KEY="k", RECKONERR_USER="me", RECKONERR_USER_NAVIDROME_API_KEY="n",
               RECKONERR_USER_LISTENBRAINZ_USER="")  # fmt: skip
    assert config.problems(cfg) == []
    assert (cfg.user().name, cfg.user().navidrome_api_key, cfg.user().listenbrainz_user) == ("me", "n", "")


def test_on_top_of_the_file(load):
    cfg = load(
        '[trawlerr]\nurl = "http://file:1"\napi_key = "f"\n[renew]\nchange = 20\n[[users]]\nname = "her"\n',
        RECKONERR__TRAWLERR__URL="http://env:2", RECKONERR__IMPORT__GOOD="review", RECKONERR__SERVER__WEB="FALSE",
        RECKONERR__LIMITS__DOWNLOADS_PER_RUN="unlimited", RECKONERR__LIMITS__DOWNLOADS_PER_DAY="7",
        RECKONERR__RADIO__NEW="mixed", RECKONERR__RADIO__LENGTH="40", RECKONERR__REVIEW__HOURS="1.5",
        RECKONERR__RENEW__AT="05:00", RECKONERR__RENEW__CHANGE="", RECKONERR_USER="me",
    )  # fmt: skip
    assert (cfg.trawlerr.url, cfg.trawlerr.api_key, cfg.import_.good, cfg.server.web) == (
        "http://env:2", "f", "review", False)  # fmt: skip
    assert (cfg.limits.downloads_per_run, cfg.limits.downloads_per_day) == ("unlimited", 7)
    assert (cfg.radio.new, cfg.radio.length, cfg.review.hours) == (50, 40, 1.5)
    assert (cfg.renew.at, cfg.renew.change) == ("05:00", 20)
    assert [u.name for u in cfg.users] == ["her"]  # the file's people are the people


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RECKONERR__TRAWLERR__ULR", "x"),
        ("RECKONERR__TRAWLERR", "x"),
        ("RECKONERR__USERS__NAME", "x"),
        ("RECKONERR__SERVER__PORT", "many"),
        ("RECKONERR__SERVER__WEB", "perhaps"),
        ("RECKONERR__LIMITS__DOWNLOADS_PER_DAY", "-1"),
        ("RECKONERR__RADIO__LENGTH", "x"),
    ],
)
def test_what_cant_be(load, name, value):
    with pytest.raises(ValueError):
        load(**{name: value})


def test_skips(load):
    cfg = load('[skips]\nsong_days = 7\n[[users]]\nname = "me"\nskips = { artist_times = 0, artist_hours = 1.5 }\n'
               '[[users]]\nname = "her"\n', RECKONERR__SKIPS__FORGIVE="false")  # fmt: skip
    mine, hers = (cfg.skips_for(u) for u in cfg.users)
    assert (mine.song_days, mine.forgive, mine.artist_times, mine.artist_hours) == (7, False, 0, 1.5)
    assert (hers.song_days, hers.forgive, hers.artist_times) == (7, False, 2)


@pytest.mark.parametrize("bad", ["song_days = -1", "song_day = 1", "played_percent = 100", 'forgive = "no"'])
def test_skips_that_cant_be(load, bad):
    with pytest.raises(ValueError, match="skips"):
        load(f"[skips]\n{bad}\n")
    with pytest.raises(ValueError, match="skips"):
        load(f'[[users]]\nname = "me"\nskips = {{ {bad} }}\n')
