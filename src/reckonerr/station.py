"""A radio as a playlist: the songs it picked, handed to the same steps as an import (what's
there already, fetching by policy and within the download limit, the playlist)."""

from . import __version__, importer
from .gather import credited, title_key
from .limits import Allowance
from .radio import why
from .sources import MBID, Entry, Source
from .util import norm


def name_for(p, style=""):
    start = p.starts[0]
    return f"{start.artist} - {start.title} radio" + (f", {style}" if style else "")


def key_for(name):
    """A radio's playlist is known by its name: saving under the same one again replaces it."""
    return "radio:" + (norm(name) or name.strip())


def without_removed(p, state, user, key):
    """Leave out what the listener took out of this playlist, so that others get its places."""
    out = {
        (who, title_key(r["title"]))
        for r in state.memory.removals(user.name)
        if r["source_key"] == key
        for who in credited(r["artist"])
    }
    for k, s in list(p.songs.items()):
        if any((who, title_key(s.title)) in out for who in credited(s.artist) | {s.by}):
            del p.songs[k]


def source(p, songs, name, ref):
    """(the list as a Source, {position: the music server's ID of a song that's there})"""
    entries, there = [], {}
    for start, song_id in zip(p.starts, p.start_ids, strict=True):
        n = len(entries) + 1
        entries.append(
            Entry(n, start.artist, start.title, start.album, None, start.mbid, start.length, "A starting song")
        )
        there[n] = song_id
    for s in songs:
        n, mbid = len(entries) + 1, s.ids.get("mbid")
        mbid = mbid if mbid and MBID.fullmatch(mbid) else None
        reason = why(s, p.artists[s.by], p.homes, p.titles)
        entries.append(Entry(n, s.artist, s.title, s.album, s.ids.get("isrc"), mbid, s.length, reason))
        there[n] = (s.owned or {}).get("server_song_id")
    return Source(name, key_for(name), ref, entries, "radio", __version__), {n: i for n, i in there.items() if i}


def save(cfg, state, trawlerr, delivery, src, *, there, user, limited=True, checking=lambda i, n, row: None,
         progress=lambda st: None):  # fmt: skip
    """Make the playlist; returns (plan, result). there: the songs the radio found in the
    library, which are used as they are, whatever name trawlerr knows them by."""
    rows = importer.plan(src, trawlerr, checking, user=user.name)
    for r in rows:
        if r["n"] in there and r["status"] != "blocked":
            r.pop("unchecked", None)
            r.update(status="owned", server_song_id=there[r["n"]], confidence="exact", why="in the library")
    p = state.plan(state.save_plan(user.name, src, src.title, rows))
    allowance = None
    if limited:
        per_run, per_day = cfg.downloads_for_user(user)
        allowance = Allowance(state, user.name, src.key, p["id"], per_run=per_run, per_day=per_day, tool=src.tool)
    result = importer.apply(
        p,
        trawlerr,
        delivery,
        state,
        policy=cfg.import_.policy(),
        progress=progress,
        settings={**cfg.review_for(), "user": user.name},
        allowance=allowance,
    )
    return p, result
