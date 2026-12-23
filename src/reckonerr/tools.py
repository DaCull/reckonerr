"""Tools: what comes up with songs. A tool only suggests; the core asks trawlerr for
songs and writes playlists.

One kind so far: a planner that hands over a ready-made list. It's a function that gets
plain data (what it said it needs, and nothing else) and returns plain data:

    {"interface": 1, "key": ..., "title": ..., "songs": [
        {"artist": ..., "title": ..., "album": ..., "length": seconds,
         "ids": {"mbid": ..., "isrc": ...}, "reason": ...}]}

A song needs a title or an ID; the rest is optional. Everything that comes back is
checked here before it's used, and it has to survive being JSON, so that a tool can
become a program of its own later. This interface is internal and may still change."""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field

from . import sources
from .sources import MBID, Entry, Source

INTERFACE = 1
MAX_SONGS = 20_000
MAX_TEXT = 2000

# what a tool can ask for. Never a key to the music server or to trawlerr: no tool acts
# on those itself
GRANTS = {
    "listenbrainz_url": lambda cfg, user: cfg.listenbrainz.url,
    "listenbrainz_token": lambda cfg, user: user.listenbrainz_token,
    "listenbrainz_user": lambda cfg, user: user.listenbrainz_user,
}


@dataclass(frozen=True)
class Tool:
    name: str
    version: str
    handles: Callable  # (what the user gave) -> is it this tool's?
    make: Callable  # (request) -> the list, as above
    needs: tuple = field(default=())  # names from GRANTS
    tier: int = 1  # the least hardware it's meant for (1: any home server)


def _song(e, reason):
    ids = {k: v for k, v in (("mbid", e.mbid), ("isrc", e.isrc)) if v}
    return {"artist": e.artist, "title": e.title, "album": e.album, "length": e.length, "ids": ids, "reason": reason}


def _as_list(src, reason):
    songs = [_song(e, reason) for e in src.entries]
    return {"interface": INTERFACE, "key": src.key, "title": src.title, "songs": songs}


def _listenbrainz(request):
    src = sources.from_listenbrainz(
        request["source"], request["listenbrainz_url"], request["listenbrainz_token"], request["listenbrainz_user"]
    )
    return _as_list(src, f"In ListenBrainz's {src.title}")


def _file(request):
    src = sources.from_file(request["source"])
    return _as_list(src, f"In the imported list {src.title}")


# asked in this order; the last takes anything
TOOLS = (
    Tool("listenbrainz", "1", sources.is_listenbrainz, _listenbrainz, tuple(GRANTS)),
    Tool("file", "1", lambda ref: True, _file),
)


def make_list(cfg, user, ref):
    """The songs a source stands for, for one user: a checked Source."""
    tool = next(t for t in TOOLS if t.handles(ref))
    request = {"interface": INTERFACE, "source": ref, **{n: GRANTS[n](cfg, user) for n in tool.needs}}
    return checked(tool, tool.make(request), ref)


def checked(tool, answer, ref):
    """A tool's answer as a Source, or ValueError saying what's wrong with it."""

    def bad(what):
        return ValueError(f"the {tool.name} tool's list can't be used: {what}")

    try:
        answer = json.loads(json.dumps(answer, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as e:
        raise bad(f"it isn't plain data ({e})") from None
    if not isinstance(answer, dict) or answer.get("interface") != INTERFACE:
        raise bad(f"it isn't interface {INTERFACE}")

    def text(value, where, required=False):
        if value is None and not required:
            return None
        if not isinstance(value, str) or len(value) > MAX_TEXT or (required and not value.strip()):
            raise bad(f"{where} must be a text" + (", not empty" if required else ""))
        return value

    key, title = text(answer.get("key"), "key", True), text(answer.get("title"), "title", True)
    songs = answer.get("songs")
    if not isinstance(songs, list) or not songs:
        raise bad("it has no songs")
    if len(songs) > MAX_SONGS:
        raise bad(f"{len(songs)} songs is more than {MAX_SONGS}")
    entries = []
    for n, s in enumerate(songs, 1):
        ids = s.get("ids") or {} if isinstance(s, dict) else None
        if not isinstance(ids, dict):
            raise bad(f"song {n} isn't an object with ids")
        length = s.get("length")
        if length is not None and (
            isinstance(length, bool) or not isinstance(length, (int, float)) or not math.isfinite(length) or length < 0
        ):
            raise bad(f"song {n}'s length must be a number of seconds")
        entry = Entry(
            n,
            text(s.get("artist"), f"song {n}'s artist") or "",
            text(s.get("title"), f"song {n}'s title") or "",
            text(s.get("album"), f"song {n}'s album"),
            text(ids.get("isrc"), f"song {n}'s ISRC"),
            text(ids.get("mbid"), f"song {n}'s MusicBrainz ID"),
            length,
            text(s.get("reason"), f"song {n}'s reason"),
        )
        if entry.mbid and not MBID.fullmatch(entry.mbid):
            raise bad(f"song {n}'s MusicBrainz ID isn't one")
        if not (entry.title.strip() or entry.mbid or entry.isrc):
            raise bad(f"song {n} has no title and no ID")
        entries.append(entry)
    return Source(title, key, ref, entries, tool.name, tool.version)
