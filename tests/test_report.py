"""The bug report: useful, and with nothing private in it."""

import logging

from test_radio import ctx, web, youtube  # noqa: F401 - fixtures
from test_web import ARTIST, TITLE, saved, site  # noqa: F401 - a fixture

from reckonerr import cli, config, report


def test_the_report_holds_nothing_private(site):  # noqa: F811
    cfg = site.cfg
    cfg.trawlerr.url, cfg.trawlerr.api_key = "http://10.9.8.7:1", "key-0123456789"
    cfg.audiomuse.url, cfg.limits.downloads_per_run = "http://private.example.org", 7
    cfg.subscriptions = [config.Subscription("lb:weekly-jams", user="other", name="Quiet Mondays")]
    cfg.users[0].listenbrainz_user = "someone-there"
    saved(site, name="Hidden Name", every="weekly")
    site.state.renewal_said("me", "radio:hidden name", "HTTP 500 for http://10.9.8.7:1: Hidden Name")
    site.homes["me"].ping = lambda: {"serverVersion": "0.66.0 (Hidden)", "type": "Quiet"}
    site.homes["other"].ping = lambda: (_ for _ in ()).throw(OSError("Connection refused by 10.9.8.7"))
    site.trawlerr.health = lambda: {"version": "0.19.0"}
    site.api.recent_log = report.RecentLog()
    log = logging.getLogger("reckonerr.test_report")
    log.addHandler(site.api.recent_log)
    log.warning("renewing %s failed: %s", "Hidden Name", OSError("10.9.8.7 timed out"))
    try:
        raise RuntimeError("Hidden Name")
    except RuntimeError:
        log.exception("reading playlists failed")
    log.removeHandler(site.api.recent_log)
    status, out = site.ask("/report")
    text = out["text"]
    private = [ARTIST, TITLE, "Song 0", "Hidden", "Quiet", "10.9.8.7", "example.org", "key-0", "someone", "Artist 0"]
    assert status == 200 and [x for x in private if x.lower() in text.lower()] == []
    for said in ("trawlerr: ok, 0.19.0", "Navidrome, user 1: ok, 0.66.0\n",
                 "Navidrome, user 2: failed (OSError, Connection refused)",
                 "users: 2", "subscriptions: 1", "trawlerr.url: set", "limits.downloads_per_run: 7",
                 "import.name_only: fetch", "radios: 1, of which renew themselves: 1", "a renewal failed: HTTP 500",
                 "runs in the last 7 days: radio 1", "offered", "renewing %s failed: %s [OSError, timed out]",
                 "reading playlists failed [RuntimeError; at test_report.py:"):  # fmt: skip
        assert said in text, (said, text)
    assert "couldn't be read" not in text


def test_who_gets_it(site):  # noqa: F811
    assert site.raw("/api/v1/report")[0] == 401


def test_from_the_terminal(ctx, capsys, tmp_path):  # noqa: F811
    assert cli.main(["--config", str(tmp_path / "c.toml"), "report"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("reckonerr ") and "playlists: 0" in out and "the container's log" in out
