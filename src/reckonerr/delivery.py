"""Delivery layer: where a bot's tracks end up. Today a playlist on the music server; a live
session queue will be another delivery with the same shape."""

import logging
import time

from .util import HttpError

log = logging.getLogger("reckonerr")
DAY_S, AGAIN_S = 86400, 3600
MANY = 5  # more songs than this gone at once, and over half of them: not taken for removals


class Delivery:
    now = staticmethod(time.time)

    def known(self, key):
        """Does this destination already exist (so an empty result should empty it)?"""
        return False

    def look(self, key):
        """See what the listener did with it since the last time."""

    def removed(self, key):
        """The songs (their numbers in memory.py) the listener took out: they stay out."""
        return set()

    def publish(self, key, name, song_ids, note, songs=()):
        """Make the destination hold exactly these songs, in order; return its ID."""
        raise NotImplementedError


class ServerPlaylist(Delivery):
    """A playlist owned by one user, kept in place across runs (same ID, so the
    user's apps keep following it)."""

    def __init__(self, server, state, user, now=time.time):
        self.server, self.state, self.user, self.now = server, state, user, now

    def known(self, key):
        return bool(self.state.playlist_for(self.user.name, key))

    def removed(self, key):
        return self.state.memory.removed(self.user.name, key)

    def _alone(self, key):  # or two runs each make a playlist
        return self.state.only_one(f"playlist {self.user.name}|{key}", wait=True)

    def look(self, key):
        """Read the playlist and compare it with what was there last: plays, ratings and
        stars, songs taken out and songs put (back) in."""
        memory, user = self.state.memory, self.user.name
        with self._alone(key):
            known = self.state.playlist_for(user, key)
            if not known:
                return
            if not self.server.exists(known["playlist_id"]):  # deleted: that says nothing about its songs
                memory.clear_shelf(user, key)
                memory.reading(user, key, self.now())
                return
            entries = self.server.playlist_entries(known["playlist_id"])
            shelf = memory.shelf(user, key)
            if not shelf:  # the first look, or the last change to it may not have been finished
                memory.fill_shelf(user, key, entries, at=self.now())
                return
            gone = memory.compare(user, key, entries)
            if gone and (not entries or (len(gone) > MANY and len(gone) * 2 > len(shelf))):
                # more likely a fault (or a fresh start) than a verdict on each song
                log.warning(
                    "%s: %d of %d songs are gone at once; not noted as removed", known["name"], len(gone), len(shelf)
                )
                gone = []
            theirs = [s for s in gone if not s["ours"]]
            removed = [s for s in gone if s["ours"] and self.server.song_there(s["server_song_id"])]
            memory.note(user, key, entries, removed=removed, dropped=theirs, at=self.now())

    def publish(self, key, name, song_ids, note, songs=()):
        """songs: (server song ID, song number) pairs for the songs reckonerr asked for."""
        memory, user = self.state.memory, self.user.name
        with self._alone(key):
            # nothing on the shelf while it changes: a change cut short mustn't look like
            # songs the listener took out
            memory.clear_shelf(user, key)
            playlist_id = self._put(key, name, song_ids)
            try:
                memory.fill_shelf(user, key, self.server.playlist_entries(playlist_id), songs, self.now())
            except (HttpError, OSError) as e:  # the songs are in place; the next look starts afresh
                log.info("reading %s back failed: %s", name, e)
        stamp = time.strftime("%Y-%m-%d", time.localtime(self.now()))
        try:
            self.server.describe(playlist_id, f"{note} Updated {stamp}.")
        except (HttpError, OSError) as e:  # only the comment: the songs are in place
            log.info("setting the comment on %s failed: %s", name, e)
        return playlist_id

    def _put(self, key, name, song_ids):
        known = self.state.playlist_for(self.user.name, key)
        if known and self.server.exists(known["playlist_id"]):
            playlist_id = self.server.replace(known["playlist_id"], song_ids)
        else:
            playlist_id = self.server.create(name, song_ids)
        self.state.remember_playlist(self.user.name, key, playlist_id, name)  # at once: or the next run makes another
        return playlist_id


def look_due(cfg, state, server_for, now=time.time, *, stop=None):
    """Look at every playlist that wasn't read for a day. One that fails is tried again
    in an hour."""
    users = {u.name: u for u in cfg.users}
    for p in state.playlists():
        if stop is not None and stop.is_set():
            return
        if p["user"] not in users or (p["read_at"] and now() < p["read_at"] + DAY_S):
            continue
        try:
            ServerPlaylist(server_for(users[p["user"]]), state, users[p["user"]], now).look(p["source_key"])
        except Exception as e:  # noqa: BLE001 - one playlist's trouble shouldn't stop the others
            log.warning("reading %s for %s failed: %s", p["name"], p["user"], e)
            state.memory.reading(p["user"], p["source_key"], now() - DAY_S + AGAIN_S)
