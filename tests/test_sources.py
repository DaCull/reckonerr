import json

import pytest

from reckonerr import config, sources, tools

# Public-domain recordings and placeholder names only.
CSV = """Track URI,Track Name,Artist URI(s),Artist Name(s),Album Name,Track Duration (ms),ISRC
spotify:track:1,Maple Leaf Rag,spotify:artist:1,Scott Joplin,Classic Rags,190000,USAB10000001
spotify:track:2,Sunflower Slow Drag,spotify:artist:1;spotify:artist:2,"Scott Joplin;Scott Hayden",Classic Rags,212000,
spotify:track:3,,spotify:artist:3,Nobody,,1000,
"""


def load(ref, **user):
    """As an import does it: through the tool, its answer checked."""
    return tools.make_list(config.Config(), config.User("me", **user), ref)


def test_exportify_csv(tmp_path):
    f = tmp_path / "Ragtime Night.csv"
    f.write_text(CSV, encoding="utf-8")
    src = load(str(f))
    assert src.title == "Ragtime Night" and src.key == "file:ragtime night"
    a, b = src.entries
    assert (a.position, a.artist, a.title, a.album, a.isrc, a.length) == (
        1,
        "Scott Joplin",
        "Maple Leaf Rag",
        "Classic Rags",
        "USAB10000001",
        190.0,
    )
    assert b.artist == "Scott Joplin, Scott Hayden" and b.isrc is None and b.position == 2


def test_m3u_and_text(tmp_path):
    m = tmp_path / "mix.m3u8"
    m.write_text(
        "#EXTM3U\n#EXTINF:190,Scott Joplin - Maple Leaf Rag\n/music/a.flac\n"
        "/music/Example Band/02 - Example Band - Night Drive.mp3\n",
        encoding="utf-8",
    )
    e = load(str(m)).entries
    assert [(x.artist, x.title, x.length) for x in e] == [
        ("Scott Joplin", "Maple Leaf Rag", 190.0),
        ("Example Band", "Night Drive", None),
    ]
    t = tmp_path / "wanted.txt"
    t.write_text("# a comment\nScott Joplin - The Entertainer\nnot a track\n", encoding="utf-8")
    assert [x.title for x in load(str(t)).entries] == ["The Entertainer"]


def test_jspf(tmp_path):
    data = {
        "playlist": {
            "title": "Rags",
            "track": [
                {
                    "title": "Maple Leaf Rag",
                    "creator": "Scott Joplin",
                    "duration": 190000,
                    "identifier": ["https://musicbrainz.org/recording/aaaaaaaa-0000-0000-0000-000000000001"],
                }
            ],
        }
    }
    f = tmp_path / "x.jspf"
    f.write_text(json.dumps(data))
    src = load(str(f))
    assert src.title == "Rags" and src.entries[0].mbid == "aaaaaaaa-0000-0000-0000-000000000001"


def test_listenbrainz_ref(monkeypatch):
    seen = {}

    def fake(method, url, headers=None, **kw):
        seen.update(url=url, headers=headers)
        return {"playlist": {"title": "Weekly", "track": [{"title": "Maple Leaf Rag", "creator": "Scott Joplin"}]}}

    monkeypatch.setattr(sources, "http_json", fake)
    pid = "bbbbbbbb-1111-2222-3333-444444444444"
    src = load(f"https://listenbrainz.org/playlist/{pid}/", listenbrainz_token="tok")
    assert src.key == f"lb:{pid}" and src.title == "Weekly"
    assert seen["url"].endswith(f"/1/playlist/{pid}") and seen["headers"] == {"Authorization": "Token tok"}


def test_bad_inputs(tmp_path):
    with pytest.raises(ValueError):
        load(str(tmp_path / "missing.csv"))
    f = tmp_path / "empty.txt"
    f.write_text("nothing here\n")
    with pytest.raises(ValueError):
        load(str(f))


def test_import_policy_config(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[import]\nlikely = "fetch"\nname_only = "skip"\n[[users]]\nname = "me"\nnavidrome_api_key = "k"\n')
    cfg = config.load(str(f))
    assert cfg.import_.policy() == {
        "exact": "fetch",
        "good": "fetch",
        "likely": "fetch",
        "doubtful": "review",
        "name only": "skip",
    }
    f.write_text('[import]\nexact = "maybe"\n')
    assert any("must be fetch, review or skip" in p for p in config.problems(config.load(str(f))))
