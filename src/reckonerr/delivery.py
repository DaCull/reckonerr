"""Delivery layer: where a bot's tracks end up. Today a playlist on the music server; a live
session queue will be another delivery with the same shape."""

import logging
import time

from .util import HttpError

log = logging.getLogger("reckonerr")


class Delivery:
    def known(self, key):
        """Does this destination already exist (so an empty result should empty it)?"""
        return False

    def publish(self, key, name, song_ids, note):
        """Make the destination hold exactly these songs, in order; return its ID."""
        raise NotImplementedError


class ServerPlaylist(Delivery):
    """A playlist owned by one user, kept in place across runs (same ID, so the
    user's apps keep following it)."""

    def __init__(self, server, state, user, now=time.time):
        self.server, self.state, self.user, self.now = server, state, user, now

    def known(self, key):
        return bool(self.state.playlist_for(self.user.name, key))

    def publish(self, key, name, song_ids, note):
        with self.state.only_one(f"playlist {self.user.name}|{key}", wait=True):  # or two runs each make one
            playlist_id = self._put(key, name, song_ids)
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
