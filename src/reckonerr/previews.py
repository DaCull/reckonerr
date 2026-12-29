"""The radio for the web page: previews that are quick to change, and saving one.

Asking the services takes seconds; choosing from what they said takes none. So what was
gathered for a few radios is kept in memory for a while, and turning a knob, leaving a song
out or rolling again only chooses anew."""

import collections
import contextlib
import dataclasses
import json
import random
import secrets
import threading
import time

from . import facts, mix, radio, station
from .gather import artist_key, credited, title_key

KEEP_S, KEEP = 3600, 12  # gathered radios, and previews that can still be saved
KEEP_LISTS = 200
AT_ONCE, WAITING = 2, 3  # radios gathered side by side, for everyone; and one listener's, waiting included
# the knobs that change what's asked or how it's put together, and not only what's chosen
GATHERING = ("weight_sound", "sound_mix", "weight_style", "sound_starts", "listenbrainz_songs",
             "weight_deezer", "weight_youtube", "weight_listenbrainz")  # fmt: skip


class Gone(Exception):
    """That preview isn't kept any more."""


def settings_for(cfg, state, user, given):
    """The config's knobs, then the listener's own, then this radio's."""
    out = dataclasses.replace(cfg.radio)
    for some in (state.radio_defaults(user.name), given):
        for name, value in some.items():
            setattr(out, name, radio.setting(name, "ignore" if name == "new" and value is None else value))
    return out


class Busy(Exception):
    """This listener has enough radios being gathered already."""


class Previews:
    def __init__(self, cfg, state, trawlerr, server_for, now=time.time):
        self.cfg, self.state, self.trawlerr, self.server_for, self.now = cfg, state, trawlerr, server_for, now
        self.lock = threading.Lock()
        self.gathering, self.waiting = threading.BoundedSemaphore(AT_ONCE), collections.Counter()
        self.gathered = collections.OrderedDict()  # what was asked -> [a lock of its own, Prepared or None, when]
        self.lists = collections.OrderedDict()  # preview ID -> (user name, Source, there, recipe, when)

    # -- settings --------------------------------------------------------------------
    def settings(self, user, given):
        return settings_for(self.cfg, self.state, user, given)

    # -- for a player ------------------------------------------------------------------
    def prepared(self, user, artist, title, settings, *, mbid=None, song_id=None):
        """[its lock, radio.Prepared, when] for a song of the library, about which nothing has
        to be looked up any more. Hold the lock while choosing from it."""
        known = {(artist, title): (mbid, song_id)}
        return self._prepared(user, [(artist, title)], "", settings, listening=False, known=known)

    # -- previews --------------------------------------------------------------------
    def _prepared(self, user, starts, style, settings, *, listening, known=None):
        far, looks = settings.distance >= radio.FAR, radio.looks_at_library(settings)
        knobs = [getattr(settings, k) for k in GATHERING]
        key = json.dumps([user.name, starts, style.casefold(), far, looks, knobs, listening, facts.limited(settings)])
        with self.lock:
            for k in [k for k, e in self.gathered.items() if self.now() - e[2] > KEEP_S]:
                del self.gathered[k]
            entry = self.gathered.setdefault(key, [threading.Lock(), None, self.now()])
            self.gathered.move_to_end(key)
            while len(self.gathered) > KEEP:
                self.gathered.popitem(last=False)
        with entry[0]:  # who asks for the same meanwhile waits for this answer
            if entry[1] is None:
                make = maker(self.cfg, self.state, self.trawlerr, self.server_for(user), user, self.now, known)
                try:
                    with self._a_turn(user.name):
                        entry[1] = prepare(make, starts, settings, style=style, listening=listening)
                except Exception:
                    with self.lock:
                        self.gathered.pop(key, None)
                    raise
        return entry

    @contextlib.contextmanager
    def _a_turn(self, name):
        """The services are asked for a few radios at a time, whoever wants them."""
        with self.lock:
            if self.waiting[name] >= WAITING:
                raise Busy
            self.waiting[name] += 1
        try:
            with self.gathering:
                yield
        finally:
            with self.lock:
                self.waiting[name] -= 1

    def make(self, user, starts, *, style="", given=None, seed=None, left_out=(), playlist=None, listening=False):
        """What the radio would play. left_out: the IDs of songs that aren't wanted;
        listening: the songs are what they've been playing: each has its own part (mix.py);
        playlist: the key of the playlist it's for: what was taken out of that stays out."""
        given = given or {}
        settings, seed = self.settings(user, given), random.randrange(10**6) if seed is None else seed
        entry = self._prepared(user, starts, style, settings, listening=listening)
        with entry[0]:  # choosing writes the scores into the songs
            p = entry[1]
            out = {tuple(x.split("|", 1)) for x in left_out if "|" in x}
            mine = dataclasses.replace(p, songs={k: s for k, s in p.songs.items() if k not in out})
            if playlist:
                station.without_removed(mine, self.state, user, playlist)
            station.without_hidden(mine, self.state, user)
            songs, notes = mine.play(settings, seed)
            name = station.name_for(p, style)
            recipe = recipe_of(p, style, given, seed)
            src, there = station.source(mine, songs, name, f"the radio of {said(p.origin, style)}, seed {seed}")
            keys = {n: f"{s.by}|{title_key(s.title)}" for n, s in enumerate(songs, len(p.starts) + 1)}
            asked = list(p.notes)
        made = secrets.token_hex(8)
        with self.lock:
            self.lists[made] = (user.name, src, there, recipe, self.now())
            while len(self.lists) > KEEP_LISTS or (
                self.lists and self.now() - next(iter(self.lists.values()))[4] > KEEP_S
            ):
                self.lists.popitem(last=False)
        return {
            "id": made,
            "name": name,
            "seed": seed,
            "songs": [
                {
                    "key": keys.get(e.position),
                    "start": e.position not in keys,
                    "artist": e.artist,
                    "title": e.title,
                    "album": e.album,
                    "length": e.length,
                    "isrc": e.isrc,
                    "reason": e.reason,
                    "server_song_id": there.get(e.position),
                }
                for e in src.entries
            ],
            "helpers": [{"artist": e.artist, "title": e.title} for e in p.helpers],
            "notes": notes,
            "services": asked,
        }

    def take(self, user, made):
        """A preview's list, to save it."""
        with self.lock:
            found = self.lists.get(made)
        if not found or found[0] != user.name or self.now() - found[4] > KEEP_S:
            raise Gone
        return found[1], found[2], found[3]


def maker(cfg, state, trawlerr, server, user, now=time.time, known=None):  # noqa: PLR0917
    """Makes a radio.Radio for someone, each time it's called."""
    return lambda: radio.Radio(cfg, state, trawlerr, server, user=user, now=now, known=known)


def prepare(make, starts, settings, *, style="", listening=False, fresh=False):
    if listening:
        return mix.prepare(make, [tuple(s) for s in starts], settings, style=style, fresh=fresh)
    return make().prepare(starts, settings, style=style, fresh=fresh)


def recipe_of(p, style, given, seed):
    """What's kept of a radio, to change or renew it later."""
    out = {"starts": [[s.artist, s.title] for s in p.origin], "style": style, "settings": given, "seed": seed}
    return out | ({"listening": True} if not p.starts else {})


def said(starts, style):
    return ", ".join(f"{s.artist} - {s.title}" for s in starts) + (f" ({style})" if style else "")


def search(server, found, text, count=8):
    """Songs to start from: the library's own first, then the catalogue's. found: what the
    catalogue said, [(artist, title, album)]."""
    out, seen = [], set()
    for e in server.search(text, 3 * count):
        key = (artist_key(e["artist"]), title_key(e["title"]))
        if key not in seen and len(out) < count // 2:
            seen |= {(who, key[1]) for who in credited(e["artist"])} | {key}
            out.append({k: e[k] for k in ("artist", "title", "album", "server_song_id")})
    for artist, title, album in found:
        key = (artist_key(artist), title_key(title))
        if key not in seen and len(out) < count:
            seen.add(key)
            out.append({"artist": artist, "title": title, "album": album, "server_song_id": None})
    return out
