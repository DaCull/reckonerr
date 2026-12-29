"""The radio inside a player: the next songs for someone who's listening right now.

A player asks its music server for songs like this one, and a plugin there (navidrome-plugin/)
passes that on. The answer has to come within seconds and hold only songs that are in the
library. The plugin also says what's being played, so that a song that was skipped, or was
just heard, isn't in the next answer."""

import collections
import dataclasses
import logging
import math
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as TooLate

from . import facts, mix, station
from .gather import artist_key, credited, first_credited, title_key

log = logging.getLogger("reckonerr")

ANSWER_S = 22  # the server's plugins get 30 seconds; what isn't ready goes on being gathered for the next time
MOST = 200  # songs in one answer
SITTING_S = 6 * 3600  # a song played this recently is still what they're at
HOUR_S, DAY_S = 3600, 86400
KEEP_DAYS = 180  # what was played; longer if skipped songs stay out for longer
KNOWN_S = 600
STATES = ("starting", "playing", "paused", "stopped", "expired")


class Late(Exception):
    """It takes too long; the next time it may be there."""


@dataclasses.dataclass
class Now:
    """What a player is at."""

    song: dict
    position: float
    at: float
    rate: float = 1.0
    playing: bool = True
    row: int | None = None  # once it stopped: its line in the table

    def reached(self, now):
        """How far into the song it must be by now."""
        on = max(0.0, now - self.at) * self.rate if self.playing else 0.0
        far = self.position + on
        return min(far, self.song["length"]) if self.song["length"] else far


def was_played(position, length, rules):
    """rules: the listener's config.Skips."""
    enough = [length * rules.played_percent / 100] if length else []
    if rules.played_seconds or not enough:
        enough.append(rules.played_seconds or 240)
    return position >= min(enough)


class Live:
    def __init__(self, cfg, state, shared, server_for, *, person, now=time.time):
        """shared: the web page's Previews, which keeps what was gathered. person: the
        configured user behind an account of the music server, or None."""
        self.cfg, self.state, self.previews, self.server_for, self.now = cfg, state, shared, server_for, now
        self.person, self.known = person, {}
        self.lock, self.players = threading.Lock(), {}
        self.handed = collections.defaultdict(collections.deque)  # user name -> (when, artist's key, title's key)
        self.workers = ThreadPoolExecutor(2, "live radio")  # a mix asks for five at once: they take turns

    def user(self, account):
        """Whose account it is. Asked of the server only now and then: players report often."""
        with self.lock:
            found = self.known.get(account)
        if not found or self.now() - found[1] > KNOWN_S:
            found = (self.person(account), self.now())
            with self.lock:
                if len(self.known) > 1000:
                    self.known.clear()
                self.known[account] = found
        return found[0]

    def rules(self, user):
        """What skips mean for them: their own choices on the page, then the config's."""
        usual, own = self.cfg.skips_for(user), self.state.skip_rules(user.name)
        return dataclasses.replace(usual, **{k: v for k, v in own.items() if hasattr(usual, k)})

    # -- what's being played -----------------------------------------------------------
    def heard(self, user, player, state, song, *, position, rate=1.0):
        """A player's report. song: {id, artist, title, length}. Some come late or not at
        all, so what isn't said is worked out from the ones around it."""
        now, key = self.now(), (user.name, player)
        with self.lock:
            before = self.players.get(key)
            other = before and before.song["id"] != song["id"]
            if state in ("stopped", "expired"):
                if other or (before and before.row):  # about a song that's over already
                    return
                if state == "expired" and before:  # nothing was heard from it since
                    position = before.reached(now)
                over = Now(song, position, now, playing=False)
                over.row = self._note(user, player, over, "left")
                self.players[key] = over
                return
            if other:
                if before.row is None:  # it never said that it stopped
                    before.position, before.playing = before.reached(now), False
                    self._note(user, player, before, "skipped")
                elif now - before.at <= self.rules(user).moved_on_seconds:
                    self.state.replay(before.row, "skipped")
            self.players[key] = Now(song, position, now, rate, playing=state != "paused")
            if len(self.players) > 500:
                for k in sorted(self.players, key=lambda k: self.players[k].at)[:250]:
                    del self.players[k]

    def _note(self, user, player, over, how):
        """Write down a song that's over; returns its line, or 0 if there's nothing to say."""
        song, far, rules = over.song, over.position, self.rules(user)
        if was_played(far, song["length"], rules):
            how = "played"
        elif far < rules.ignore_seconds:
            return 0
        keep = max([KEEP_DAYS, *(self.rules(u).song_days for u in self.cfg.users)])
        return self.state.keep_play(
            user.name, player, song, at=over.at, position=far, how=how, since=self.now() - keep * DAY_S
        )

    # -- the next songs ----------------------------------------------------------------
    def next(self, user, kind, asked, count):
        """[{id, artist, title, reason}], as many as asked for if there are that many."""
        job = self.workers.submit(self._next, user, kind, asked, min(max(1, count), MOST))
        try:
            return job.result(ANSWER_S)
        except TooLate:
            job.cancel()
            raise Late from None

    def _next(self, user, kind, asked, count):
        began, server = time.monotonic(), self.server_for(user)
        start = asked if kind == "song" else self._start(user, server, kind, asked)
        if not start:
            return []
        artist, title = start["artist"], facts.plain(start["title"])
        # its own settings, as for any radio of theirs, but only with what can be played now
        wanted = dataclasses.replace(self.previews.settings(user, {}), new=0)
        entry = self.previews.prepared(user, artist, title, wanted, mbid=start.get("mbid"), song_id=start["id"])
        with entry[0]:  # choosing writes the scores into the songs
            songs = self._choose(user, entry[1], wanted, count)
            out = [
                {"id": s.owned["server_song_id"], "artist": s.artist, "title": s.title, "reason": entry[1].reason(s)}
                for s in songs
            ]
        with self.lock:
            some = self.handed[user.name]
            some.extend((self.now(), s.by, title_key(s.title)) for s in songs)
            while some and self.now() - some[0][0] > self.rules(user).repeat_hours * HOUR_S:
                some.popleft()
        took = time.monotonic() - began
        log.info("live radio for %s: %d of %d songs in %.1f s", user.name, len(out), count, took)
        return out

    def _start(self, user, server, kind, asked):
        """A song that stands for an artist or an album: the one they're at, if it's by them
        (some players ask for more songs by naming only the artist), or else one they like."""
        there = [e for e in server.songs_by(first_credited(asked["artist"])) if e["title"]]
        if kind == "album":
            there = [e for e in there if norm_same(e.get("album"), asked["title"])] or there
        else:
            with self.lock:
                at = [n for (name, _), n in self.players.items() if name == user.name]
            latest = max(at, key=lambda n: n.at, default=None)
            if (
                latest
                and self.now() - latest.at < SITTING_S
                and credited(latest.song["artist"]) & credited(asked["artist"])
            ):
                return latest.song
        if not there:
            return None
        found = random.choices(there, [0.1 + mix.weight(e, self.now()) for e in there])[0]
        return {"id": found["server_song_id"], **{k: found.get(k) for k in ("artist", "title", "mbid")}}

    def _choose(self, user, p, settings, count):
        now, name, rules = self.now(), user.name, self.rules(user)
        recent = now - rules.repeat_hours * HOUR_S
        far = now - max(rules.song_days * DAY_S, rules.artist_hours * HOUR_S)
        plays = self.state.plays(name, min(far, recent))
        no = skipped_songs(plays, rules, now) | keys(r for r in plays if r["at"] > recent)
        tired = tired_artists(plays, rules, now)
        with self.lock:
            handed = {(who, title) for at, who, title in self.handed[name] if at > recent}

        mine = dataclasses.replace(p, songs={k: s for k, s in p.songs.items() if s.owned and s.by not in tired})
        station.without_hidden(mine, self.state, user)
        # a long list needs more songs of each artist
        times = max(1, math.ceil(count / 25))
        each = {"per_artist": settings.per_artist * times, "per_start_artist": settings.per_start_artist * times}
        usual = dataclasses.replace(settings, length=count + len(p.homes), **each)
        # rather a song further off than one the server picks: it doesn't know what was skipped
        wider = dataclasses.replace(
            usual, distance=max(60, usual.distance), least=0, per_artist=2 * usual.per_artist, old_favourites=0
        )
        chosen, seed = [], random.randrange(10**6)
        for how, out in ((usual, no | handed), (wider, no | handed), (wider, no)):
            if len(chosen) >= count:
                break
            have = {(s.by, title_key(s.title)) for s in chosen}
            some = {k: s for k, s in mine.songs.items() if not marks(s) & (out | have)}
            songs, _ = dataclasses.replace(mine, songs=some).play(how, seed, collections.Counter(s.by for s in chosen))
            chosen += songs
        return chosen[:count]


def skipped_songs(plays, rules, now):
    """The keys of songs that were skipped too often. plays: the newest first."""
    times, played = collections.Counter(), set()
    for r in plays:
        if r["at"] <= now - rules.song_days * DAY_S:
            break
        if r["how"] == "skipped":
            times.update(keys([r]) - played)
        elif r["how"] == "played" and rules.forgive:
            played |= keys([r])
    return {k for k, n in times.items() if n >= rules.song_times}


def tired_artists(plays, rules, now):
    """The keys of artists who have a rest."""
    lately = [r for r in plays if r["at"] > now - rules.artist_hours * HOUR_S]
    times = collections.Counter(first(r) for r in lately if r["how"] == "skipped")
    fine = {first(r) for r in lately if r["how"] == "played" and rules.forgive}
    return {who for who, n in times.items() if 0 < rules.artist_times <= n and who not in fine}


def norm_same(a, b):
    return title_key(a or "") == title_key(b or "")


def first(row):
    return artist_key(first_credited(row["artist"]))


def keys(rows):
    return {(who, title_key(r["title"])) for r in rows for who in credited(r["artist"])}


def marks(song):
    return {(who, title_key(song.title)) for who in credited(song.artist) | {song.by}}
