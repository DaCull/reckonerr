"""Following a run's songs once it has asked for them: a playlist gets each one as it
arrives, and learns which ones won't. What to follow is read from the plans, so it goes on
where it was after a restart."""

import logging
import time

from . import fetching, importer, station
from .delivery import ServerPlaylist
from .util import HttpError

log = logging.getLogger("reckonerr")
LOOK_S, SCAN_S = 5.0, 60.0  # how often the followed ones are looked at, and which those are
CHANGE_S = 10.0  # a playlist changes at most this often
GIVE_UP_S = 10 * 86400  # longer than any review or queue
OPEN = ("coming", "waiting", "uploading")


def is_open(p):
    return any((p.get("result") or {}).get(k) for k in OPEN)


class Follower:
    def __init__(self, cfg, state, trawlerr, server_for, now=time.time):
        self.cfg, self.state, self.trawlerr, self.server_for, self.now = cfg, state, trawlerr, server_for, now
        self.seen, self.changed, self.scanned = {}, {}, None

    def _delivery(self, p):
        user = self.cfg.user(p["user"])
        keep = self.cfg.keep_added(user, p["source_ref"])
        return ServerPlaylist(self.server_for(user), self.state, user, self.now, keep_added=keep)

    def watch(self, plan_id):
        self.seen.setdefault(plan_id, None)

    def scan(self):
        """The newest run of each playlist, if some of its songs may still come."""
        users = {u.name for u in self.cfg.users}
        for pl in self.state.playlists():
            if pl["user"] not in users or pl["updated"] < self.now() - 2 * GIVE_UP_S:
                continue
            p = self.state.latest_applied(pl["user"], pl["source_key"])
            if p and is_open(p) and self.now() - p["created"] < GIVE_UP_S:
                self.watch(p["id"])

    def tick(self):
        if self.scanned is None or self.now() - self.scanned >= SCAN_S:
            self.scanned = self.now()
            self.scan()
        for plan_id in list(self.seen):
            try:
                if not self.look(plan_id):
                    self.seen.pop(plan_id, None)
                    self.changed.pop(plan_id, None)
            except Exception as e:  # noqa: BLE001 - one playlist's trouble shouldn't stop the others
                log.info("following plan %s: %s", plan_id, e)

    def look(self, plan_id):
        """Bring one playlist up to date if something changed. False once there's nothing
        more to wait for."""
        p = self.state.plan(plan_id)
        if not p or not p["applied"] or not is_open(p):
            return False
        if self.state.newer_plan(p):  # that one takes over, or is just being made
            return False
        playlist = self.state.playlist_for(p["user"], p["source_key"])
        if not playlist:  # deleted: it mustn't come back
            return False
        result = p["result"]
        if result.get("asked") is False:  # a restart came between making the playlist and asking
            station.ask_for_rest(self.cfg, self.state, self.trawlerr, self._delivery(p), p)
            return True
        mapping = result.get("tracks") or {}
        pending = {str(n) for k in OPEN for n in result.get(k) or []} & mapping.keys()
        if not pending:
            return False
        try:
            current = fetching.tracks({n: mapping[n] for n in pending}, self.trawlerr)
        except HttpError as e:
            if e.status != 404:
                raise
            # refreshing would lose the songs that are there
            log.info("plan %s: trawlerr no longer knows its request", plan_id)
            return False
        now = {n: (t["state"], t.get("server_song_id")) for n, t in current.items()}
        if now == self.seen.get(plan_id) or self.now() - self.changed.get(plan_id, 0) < CHANGE_S:
            return True
        first = self.seen.get(plan_id) is None
        self.seen[plan_id] = now
        if first and not self._moved(result, now):
            return True
        self.changed[plan_id] = self.now()
        delivery = self._delivery(p)
        if not delivery.server.exists(playlist["playlist_id"]):  # deleted in the music app
            return False
        after = importer.refresh(p, self.trawlerr, delivery, self.state)
        station.settle(self.state, plan_id, after)
        if result.get("over_limit") != after.get("over_limit") or not is_open(self.state.plan(plan_id)):
            log.info("%s for %s: %d songs in the playlist", p["name"], p["user"], after["tracks_in_playlist"])
        return is_open(self.state.plan(plan_id))

    @staticmethod
    def _moved(result, now):
        """Whether a song isn't where the run last had it."""
        was = {"coming": ("queued", "working"), "waiting": ("awaiting_review",), "uploading": ("waiting_for_uploader",)}
        return any(now[n][0] not in was[k] for k in OPEN for n in result.get(k) or [] if n in now)

    def run(self, stop):
        while not stop.wait(LOOK_S):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - keep going; the next one tries again
                log.exception("following playlists failed")
