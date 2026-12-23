"""The download limit: how many songs automatic runs may ask trawlerr for.

Songs count from the moment they're asked for, before anything downloads, so a crash
can't lose the count. Ones that turn out not to need a download (not found, already
there, blocked) are given back. Each counted song names its tool and playlist, so
another kind of run (a live session, say) can have an allowance of its own."""

import socket
import time
import urllib.error

from .util import HttpError

DAY_S = 86400
AGAIN_S = 3600
# trawlerr has, or may still get, a file for these; "unknown" stays counted to be safe
COUNTED = ("fetched", "awaiting_review", "waiting_for_uploader", "queued", "working", "unknown")


class Allowance:
    """What one run may still ask for. per_run and per_day: a number, or None (no limit)."""

    def __init__(self, state, user, source_key, plan_id, *, per_run, per_day, tool="subscription", now=time.time):
        self.state, self.user, self.source_key, self.plan_id = state, user, source_key, plan_id
        self.per_run, self.per_day, self.tool, self.now = per_run, per_day, tool, now
        self.taken = {}  # row number -> its line in the count
        self.run_full = False

    def take(self, rows):
        """Count as many of these rows as fit, in order; returns the numbers that do."""
        self.taken = self.state.take_downloads(
            self.user, self.source_key, self.tool, self.plan_id, [r["n"] for r in rows],
            per_run=self.per_run, per_day=self.per_day, now=self.now(), window_s=DAY_S,
        )  # fmt: skip
        self.run_full = len(self.taken) == self.per_run
        return set(self.taken)

    def give_back(self, numbers=None):
        numbers = list(self.taken) if numbers is None else numbers
        self.state.give_back_downloads([self.taken.pop(n) for n in numbers if n in self.taken])

    def settle(self, states):
        """states: row number -> what trawlerr made of it. Songs that needed no download
        don't use up the allowance."""
        self.give_back([n for n, s in states.items() if s not in COUNTED])

    def not_sent(self, error):
        """The request failed: give the songs back if trawlerr surely never took it."""
        refused = isinstance(error, HttpError) and error.status < 500
        unreached = isinstance(error, urllib.error.URLError) and isinstance(
            error.reason, (ConnectionRefusedError, socket.gaierror)
        )
        if refused or unreached:
            self.give_back()

    def room_at(self):
        """When songs left out of this run could be asked for, or None if never."""
        if self.per_run == 0 or self.per_day == 0:
            return None
        now = self.now()
        if self.run_full:  # it had its share: the rest a day later
            return now + DAY_S
        used, oldest = self.state.downloads_used(self.user, now - DAY_S)
        if self.per_day is not None and used >= self.per_day:
            return max(now, oldest + DAY_S)
        return now + AGAIN_S  # some were given back since: there's room already
