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

    def __init__(self, server, state, user, now=time.time, *, keep_added=False, choice=None):
        """keep_added: whether songs the listener adds stay, unless the playlist has a
        setting of its own; choice: that setting, to be remembered from now on."""
        self.server, self.state, self.user, self.now = server, state, user, now
        self.keep_added, self.choice = keep_added, choice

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
            gone = [s for s in gone if self.server.song_there(s["server_song_id"])]
            removed, theirs = [s for s in gone if s["ours"]], [s for s in gone if not s["ours"]]
            memory.note(user, key, entries, removed=removed, dropped=theirs, at=self.now())

    def publish(self, key, name, song_ids, note, songs=()):
        """songs: (server song ID, song number) pairs for the songs reckonerr asked for."""
        memory, user = self.state.memory, self.user.name
        with self._alone(key):
            kept = self._kept(key, song_ids, songs)
            if kept:
                there = self.server.playlist_songs(self.state.playlist_for(user, key)["playlist_id"])
                song_ids = with_added(song_ids, there, [sid for sid, _ in kept])
                note += f" {len(kept)} more added by you."
            # nothing on the shelf while it changes: a change cut short mustn't look like
            # songs the listener took out
            memory.clear_shelf(user, key)
            playlist_id = self._put(key, name, song_ids)
            if self.choice is not None:
                self.state.keep_added(user, key, self.choice)
            if not self._keeps(key):
                memory.drop_added(user, key)
            try:
                memory.fill_shelf(user, key, self.server.playlist_entries(playlist_id), songs, kept=kept, at=self.now())
            except (HttpError, OSError) as e:  # the songs are in place; the next look starts afresh
                log.info("reading %s back failed: %s", name, e)
        stamp = time.strftime("%Y-%m-%d", time.localtime(self.now()))
        try:
            self.server.describe(playlist_id, f"{note} Updated {stamp}.")
        except (HttpError, OSError) as e:  # only the comment: the songs are in place
            log.info("setting the comment on %s failed: %s", name, e)
        return playlist_id

    def _keeps(self, key):
        """Whether songs the listener adds to this playlist stay."""
        own = (self.state.playlist_for(self.user.name, key) or {}).get("keep_added")
        return next(bool(v) for v in (self.choice, own, self.keep_added) if v is not None)

    def _kept(self, key, song_ids, songs):
        """The listener's own songs to leave in, as (server song ID, song number)."""
        added = self.state.memory.added(self.user.name, key)
        known = self.state.playlist_for(self.user.name, key)
        if not known or not added or not self._keeps(key) or not self.server.exists(known["playlist_id"]):
            return []
        there, asked = self.server.playlist_songs(known["playlist_id"]), {song for _, song in songs}
        return [
            (sid, song)
            for sid, song in added
            if song not in asked
            and sid not in song_ids
            # out of the playlist without having been taken out: its file is, or was, missing
            and (sid in there or self.server.song_there(sid))
        ]

    def _put(self, key, name, song_ids):
        known = self.state.playlist_for(self.user.name, key)
        if known and self.server.exists(known["playlist_id"]):
            playlist_id = self.server.replace(known["playlist_id"], song_ids)
        else:
            playlist_id = self.server.create(name, song_ids)
        self.state.remember_playlist(self.user.name, key, playlist_id, name)  # at once: or the next run makes another
        return playlist_id


def with_added(wanted, there, added):
    """The songs wanted, with the listener's own among them: each after the song it
    follows in the playlist now (or the nearest one before that's still wanted)."""
    out, place = list(wanted), {sid: i for i, sid in reversed(list(enumerate(there)))}
    for sid in sorted(added, key=lambda s: place.get(s, len(there))):
        before = there[: place.get(sid, 0)]
        anchor = next((s for s in reversed(before) if s in out), None)
        if anchor is not None:
            out.insert(len(out) - out[::-1].index(anchor), sid)
        elif place.get(sid) == 0:
            out.insert(0, sid)
        else:
            out.append(sid)
    return out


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
