"""The HTTP API (v1): what reckonerr did and why, for a web page, a player or another
program. Every route but /health needs a key in the X-Api-Key header, or someone signed in
to the web page. It's for our own programs so far, and may still change.

A key sees and starts things only for the people it's for; anything else looks as if it
didn't exist. With ?user= the service names one of them."""

import collections
import contextlib
import dataclasses
import hashlib
import json
import logging
import random
import re
import shutil
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import (
    __version__,
    config,
    fetching,
    gather,
    live,
    mix,
    previews,
    radio,
    renew,
    report,
    servers,
    station,
    subscriptions,
    unsure,
    web,
)
from .delivery import ServerPlaylist
from .follow import Follower
from .keys import Keys
from .limits import DAY_S
from .signin import SignIn, TooMany
from .util import HttpError

log = logging.getLogger("reckonerr")
MAX_BODY = 50_000
MAX_TEXT = 200
MOST_STREAMS = 6  # songs one listener plays at once: a player asks for one in pieces
MAX_RUNS = 100
START_EVERY_S = 60  # one subscription is started by request at most this often


class Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def public_id(user, key):
    """A playlist's or subscription's ID in the API: always the same for the same one."""
    return hashlib.sha256(f"{user}|{key}".encode()).hexdigest()[:12]


def reactions(found):
    """What the listener did with a song: plays, and rating and star as last changed (None:
    not changed since it was offered)."""
    last = {r["kind"]: r["value"] for r in found}
    return {
        "plays": sum(r["value"] or 0 for r in found if r["kind"] == "played"),
        "rating": last.get("rated"),
        "starred": bool(last["starred"]) if "starred" in last else None,
        "last": max((r["at"] for r in found), default=None),
    }


class Api:
    """The answers, apart from HTTP. who: whose things to show, a set of names."""

    def __init__(self, cfg, state, trawlerr, server_for, now=time.time):
        self.cfg, self.state, self.trawlerr, self.server_for, self.now = cfg, state, trawlerr, server_for, now
        self.lock, self.started = threading.Lock(), {}
        self.asking, self.renewing = threading.Lock(), set()
        self.recent_log = None  # set by serve
        self.streams = collections.Counter()  # songs being passed on, per listener
        self.previews = previews.Previews(cfg, state, trawlerr, server_for, now)
        self.follower = Follower(cfg, state, trawlerr, server_for, now)
        self.signin = SignIn(cfg, state, server_for, lambda name, pw: servers.sign_in(cfg, name, pw), now)
        self.live = live.Live(cfg, state, self.previews, server_for, person=self.signin.person, now=now)

    @contextlib.contextmanager
    def playing(self, name):
        """One more song being passed on to someone, if they don't have too many already."""
        with self.lock:
            if self.streams[name] >= MOST_STREAMS:
                raise Refused(429, "too many songs are playing at once")
            self.streams[name] += 1
        try:
            yield
        finally:
            with self.lock:
                self.streams[name] -= 1

    # -- playlists ---------------------------------------------------------------
    def _playlists(self, who):
        return [p for p in self.state.playlists() if p["user"] in who]

    def _playlist(self, p):
        user = self.cfg.user(p["user"])
        last = self.state.latest_applied(p["user"], p["source_key"]) or {}
        own, result = p["keep_added"], last.get("result") or {}
        return {
            "id": public_id(p["user"], p["source_key"]),
            "user": p["user"],
            "name": p["name"],
            "server_playlist_id": p["playlist_id"],
            "source": last.get("source_ref"),
            "subscription": next(
                (i for i, sub, _ in self._subscriptions({p["user"]}) if sub.source == last.get("source_ref")), None
            ),
            "updated": p["updated"],
            "read": p["read_at"],
            "radio": self.state.recipe(p["user"], p["source_key"]),
            "renewal": self._renewal(p, len(last.get("rows") or [])),
            "songs_asked": len(last.get("rows") or []),
            "songs_there": result.get("tracks_in_playlist", 0),
            "coming": len(result.get("coming") or []) + len(result.get("uploading") or []),
            "to_review": len(result.get("waiting") or []),
            "missing": len(result.get("missing") or []),
            "over_limit": len(result.get("over_limit") or []),
            "keep_added": bool(self.cfg.keep_added(user, last.get("source_ref")) if own is None else own),
            "unsure": p["unsure"],  # its own say; none: unsure_usual, which the rest of the settings add up to
            "unsure_usual": unsure.word(self._policy(p, last, own=False)),
        }

    def _policy(self, p, plan, *, own=True):
        return unsure.policy(self.cfg, self.state, p["user"], p["source_key"], plan.get("source_ref"), own=own)

    def _renewal(self, p, songs):
        """When a radio renews itself, and how much of it. None: it isn't a radio."""
        which = (p["user"], p["source_key"])
        r = self.state.radio(*which)
        if not r:
            return None
        inside = 0 if r["recipe"].get("listening") else len(r["recipe"]["starts"])
        others = max(0, songs - inside)
        try:
            due = renew.next_run(self.cfg, r)
        except ValueError:  # an older version's word for it, say
            due = None
        return {
            "every": r["every"],
            "change": renew.share(self.cfg, r["change"], others),
            "of": others,
            "next": max(due, self.now()) if due else None,
            "running": which in renew.running or which in self.renewing,
            "failed": r["said"],
        }

    def playlists(self, who):
        return {"playlists": [self._playlist(p) for p in self._playlists(who)]}

    def _find(self, who, pid):
        p = next((p for p in self._playlists(who) if public_id(p["user"], p["source_key"]) == pid), None)
        if not p:
            raise Refused(404, "no such playlist")
        return p

    def playlist(self, who, pid):
        """One playlist: the songs reckonerr offers in it and why, and what's kept out."""
        p = self._find(who, pid)
        memory, which = self.state.memory, (p["user"], p["source_key"])
        shelf = {s["song_id"]: s["server_song_id"] for s in memory.shelf(*which)}
        runs = memory.runs(*which, count=1)
        run = self.run(who, runs[0]["id"]) if runs else {"id": None, "songs": []}
        for s in run["songs"]:
            s["server_song_id"] = shelf.get(s["song"])
        return {
            **self._playlist(p),
            "run": run["id"],
            "songs": [s for s in run["songs"] if s["status"] == "offered"],
            "left_out": [s for s in run["songs"] if s["status"] != "offered"],
            "added": [
                {"song": s["song_id"], "artist": s["artist"], "title": s["title"], "server_song_id": sid, "at": s["at"]}
                for s in memory.added_songs(*which)
                for sid in [s["server_song_id"]]
            ],
            "removed": [
                {"id": r["id"], "song": r["song_id"], "artist": r["artist"], "title": r["title"], "at": r["at"]}
                for r in memory.removals(p["user"])
                if r["source_key"] == p["source_key"]
            ],
        }

    # -- runs ----------------------------------------------------------------------
    @staticmethod
    def _run(r):
        return {
            "id": r["id"],
            "user": r["user"],
            "playlist": public_id(r["user"], r["source_key"]),
            "name": r["name"],
            "tool": r["tool"],
            "at": r["at"],
            "last_seen": r["last_seen"],
        }

    def runs(self, who, playlist=None, before=None, count=20):
        key = None
        if playlist:
            names = self.state.memory.sources(who)
            who, key = next((({u}, k) for u, k in names if public_id(u, k) == playlist), (set(), None))
        found = self.state.memory.runs_before(who, before, key=key, count=count)
        return {"runs": [{**self._run(r), "songs": r["songs"], "offered": r["offered"]} for r in found]}

    def run(self, who, run_id):
        r = self.state.memory.run(run_id)
        if not r or r["user"] not in who:
            raise Refused(404, "no such run")
        songs = [
            {
                "position": s["position"],
                "song": s["song_id"],
                "artist": s["artist"],
                "title": s["title"],
                "album": s["album"],
                "length": s["length"],
                "status": s["status"],
                "reason": s["reason"],
                "why_not": s["why"],
                "reactions": reactions(s["reactions"]),
            }
            for s in r["songs"]
        ]
        return {**self._run(r), "songs": songs}

    # -- subscriptions ---------------------------------------------------------------
    def _subscriptions(self, who):
        for sub in self.cfg.subscriptions:
            try:
                owner, _ = self.cfg.user(sub.user or None), sub.interval_s
            except ValueError:  # check-config says so
                continue
            if owner.name in who:
                yield public_id(owner.name, sub.source), sub, owner

    def subscriptions(self, who):
        out = []
        for sid, sub, owner in self._subscriptions(who):
            key = subscriptions.key_of(sub, owner)
            last = self.state.last_sync(key) or {}
            due = [subscriptions.next_run(sub, last["last_run"]), last["retry_at"]] if last else []
            out.append(
                {
                    "id": sid,
                    "user": owner.name,
                    "name": sub.label,
                    "source": sub.source,
                    "every": sub.every,
                    "at": sub.at or None,
                    "running": key in subscriptions.running,
                    "last_run": last.get("last_run"),
                    "summary": last.get("summary"),
                    "next_run": max(self.now(), min(t for t in due if t)) if due else self.now(),
                }
            )
        return {"subscriptions": out}

    def sync(self, who, sid):
        """Start a subscription's run, held to the download limit, and don't wait for it."""
        found = next(((sub, owner) for i, sub, owner in self._subscriptions(who) if i == sid), None)
        if not found:
            raise Refused(404, "no such subscription")
        sub, owner = found
        key = subscriptions.key_of(sub, owner)
        with self.lock:
            if key in subscriptions.running:
                raise Refused(409, "it's running already")
            if self.now() - self.started.get(key, 0) < START_EVERY_S:
                raise Refused(429, "it was started less than a minute ago")
            self.started[key] = self.now()
        threading.Thread(target=self._sync, args=(sub, owner), name=f"sync {sid}", daemon=True).start()
        return {"started": sid}

    def _sync(self, sub, owner):
        try:
            subscriptions.sync(self.cfg, self.trawlerr, self.state, self.server_for, sub, now=self.now)
            log.info("synced %s for %s, as asked over the API", sub.label, owner.name)
        except subscriptions.Running as e:
            log.info("%s", e)
        except Exception as e:  # noqa: BLE001 - nobody waits for it: /subscriptions says what happened
            log.warning("sync of %s for %s failed: %s", sub.label, owner.name, e)
            subscriptions.note_failure(self.state, sub, owner, e, self.now())

    # -- the radio -----------------------------------------------------------------------
    def _one(self, who):
        """The one person something is for."""
        if len(who) != 1:
            raise Refused(400, "say whom it's for: ?user=")
        return self.cfg.user(next(iter(who)))

    def _delivery(self, user, source_ref=None):
        keep = self.cfg.keep_added(user, source_ref)
        return ServerPlaylist(self.server_for(user), self.state, user, self.now, keep_added=keep)

    def search(self, who, text):
        user, text = self._one(who), (text or "").strip()[:MAX_TEXT]
        if len(text) < 2:
            return {"songs": []}
        try:
            found = gather.catalogue(text)
        except Exception as e:  # noqa: BLE001 - the library's own songs are still something
            log.info("searching Deezer failed: %s", e)
            found = []
        return {"songs": previews.search(self.server_for(user), found, text)}

    def radio_settings(self, who):
        """The radio's knobs: their range, and what they are for this listener."""
        user = self._one(who)
        mine, names = self.previews.settings(user, {}), [f.name for f in dataclasses.fields(radio.Settings)]
        return {
            "settings": {n: getattr(mine, n) for n in names},
            "config": {n: getattr(self.cfg.radio, n) for n in names},
            "range": {n: radio.LIMITS.get(n, (0, 100)) for n in names},
            "style": bool(self.cfg.audiomuse.url),
        }

    def set_radio_defaults(self, who, body):
        user, given = self._one(who), self._settings(body)
        self.state.keep_radio_defaults(user.name, given)
        return self.radio_settings(who)

    @staticmethod
    def _settings(body):
        given = body.get("settings") or {}
        if not isinstance(given, dict):
            raise Refused(400, "settings must be an object")
        # none for `new` means: whether a song is owned doesn't matter
        return {str(k): v if v is None and k == "new" else radio.setting(str(k), v) for k, v in given.items()}

    def preview(self, who, body):
        user = self._one(who)
        starts, style, left = body.get("start"), body.get("style") or "", body.get("left_out") or []
        if not isinstance(starts, list) or not 1 <= len(starts) <= radio.MOST_STARTS:
            raise Refused(400, f"start must be a list of 1 to {radio.MOST_STARTS} songs")
        songs = []
        for s in starts:
            pair = [s.get("artist"), s.get("title")] if isinstance(s, dict) else [None]
            if not all(isinstance(x, str) and 0 < len(x.strip()) <= MAX_TEXT for x in pair):
                raise Refused(400, "each song needs an artist and a title")
            songs.append([x.strip() for x in pair])
        if not isinstance(style, str) or len(style) > MAX_TEXT:
            raise Refused(400, "style must be a few words")
        if not isinstance(left, list) or not all(isinstance(x, str) for x in left):
            raise Refused(400, "left_out must be a list of songs' keys")
        seed = body.get("seed")
        if seed is not None and (not isinstance(seed, int) or isinstance(seed, bool) or not 0 <= seed < 10**9):
            raise Refused(400, "seed must be a whole number")
        key = self._find(who, body["playlist"])["source_key"] if body.get("playlist") else None
        return self.previews.make(
            user,
            songs,
            style=" ".join(style.split()),
            given=self._settings(body),
            seed=seed,
            left_out=left,
            playlist=key,
            listening=body.get("listening") is True,
        )

    def picks(self, who, body):
        """Songs to start from, out of what they've been playing. not: earlier ones."""
        user, before = self._one(who), body.get("not") or []
        if not isinstance(before, list) or not all(
            isinstance(s, dict) and isinstance(s.get("artist"), str) and isinstance(s.get("title"), str) for s in before
        ):
            raise Refused(400, "not must be a list of songs, each with an artist and a title")
        found = mix.picks(
            self.server_for(user),
            self.state,
            user,
            now=self.now,
            seed=random.randrange(10**6),
            before=[(s["artist"], s["title"]) for s in before[:100]],
        )
        return {"songs": [{"artist": a, "title": t} for a, t in found]}

    def hidden(self, who):
        """The artists this listener doesn't want suggested."""
        return {"artists": list(self.state.hidden_artists(self._one(who).name).values())}

    def hide(self, who, body):
        user, artist, hide = self._one(who), body.get("artist"), body.get("hidden", True)
        if not isinstance(artist, str) or not 0 < len(artist.strip()) <= MAX_TEXT or not isinstance(hide, bool):
            raise Refused(400, "it takes an artist, and hidden: true or false")
        name = gather.first_credited(artist.strip())
        key = gather.artist_key(name)
        if hide:
            self.state.hide_artist(user.name, key, name, self.now())
        else:
            self.state.show_artist(user.name, key)
        return self.hidden(who)

    def copy(self, who, pid, name):
        """The playlist as it is now, as an ordinary one in the music app that nothing
        changes any more."""
        p = self._find(who, pid)
        if not isinstance(name, str) or not 0 < len(name.strip()) <= MAX_TEXT:
            raise Refused(400, "the copy needs a name")
        server = self.server_for(self.cfg.user(p["user"]))
        songs = server.playlist_songs(p["playlist_id"])
        if not songs:
            raise Refused(409, "there are no songs in it to copy")
        name = " ".join(name.split())
        server.create(name, songs)
        return {"name": name, "songs": len(songs)}

    def save(self, who, body):
        """Make a preview a playlist: at once with the songs that are there; the others are
        asked for in the background, and join as they arrive."""
        user, name = self._one(who), body.get("name")
        if not isinstance(name, str) or not 0 < len(name.strip()) <= MAX_TEXT:
            raise Refused(400, "the playlist needs a name")
        name = " ".join(name.split())
        try:
            src, there, recipe = self.previews.take(user, body.get("preview"))
        except previews.Gone:
            raise Refused(410, "that list is no longer kept: make it again") from None
        key = station.key_for(name)
        renewal = self._schedule(body, self.state.radio(user.name, key))
        if self.state.playlist_for(user.name, key) and body.get("replace") is not True:
            raise Refused(409, f"you already have a radio called {name!r}")
        src = dataclasses.replace(src, title=name, key=key)
        with self.state.only_one(f"saving {user.name}|{key}") as mine:
            if not mine:
                raise Refused(409, "it's being saved already")
            delivery = self._delivery(user)
            p = station.begin(self.cfg, self.state, self.trawlerr, delivery, src, there=there, user=user)
            self.state.keep_recipe(user.name, key, recipe)
            if "every" in body or "change" in body:
                self.state.set_renewal(user.name, key, now=self.now(), **renewal)
        self.follower.watch(p["id"])
        rest = (self.cfg, self.state, self.trawlerr, delivery, p)
        threading.Thread(target=self._ask, args=rest, name=f"radio {p['id']}", daemon=True).start()
        return {"playlist": public_id(user.name, key), "songs": len(p["rows"]), "there": len(there)}

    def _ask(self, *rest):
        try:
            with self.asking:  # one playlist's songs after another's: each is a lookup or more
                station.ask_for_rest(*rest)
        except Exception as e:  # noqa: BLE001 - the follower tries it again
            log.warning("asking for the songs of %s failed: %s", rest[-1]["name"], e)

    # -- playlists: changes ----------------------------------------------------------------
    def keep_added(self, who, pid, keep):
        p = self._find(who, pid)
        if keep is not None and not isinstance(keep, bool):
            raise Refused(400, "keep must be true, false, or null for the default")
        self.state.keep_added(p["user"], p["source_key"], keep)
        return self._playlist(self._find(who, pid))

    def set_unsure(self, who, pid, action):
        """What happens to this playlist's songs that trawlerr isn't sure of, also those that
        wait for an answer now."""
        p = self._find(who, pid)
        if action is not None and action not in unsure.ACTIONS:
            raise Refused(400, "unsure must be fetch, review or skip, or null for the usual")
        self.state.set_unsure(p["user"], p["source_key"], action)
        return {**self._playlist(self._find(who, pid)), "taken": self.take(who, pid)}

    def unsure(self, who):
        """What this listener wants done with songs trawlerr isn't sure of. usual: what the
        config does, for playlists made by hand and for those that renew themselves."""
        usual = self.cfg.import_.policy()
        return {
            "choice": self.state.unsure_choice(self._one(who).name),
            "usual": unsure.word(usual),
            "usual_scheduled": self.cfg.import_.scheduled or unsure.word(usual),
        }

    def choose_unsure(self, who, choice):
        user = self._one(who)
        if choice is not None and choice not in unsure.CHOICES:
            raise Refused(400, "choice must be fetch, scheduled or review, or null for what the config says")
        self.state.choose_unsure(user.name, choice)
        return {**self.unsure(who), "taken": self.take(who)}

    def take(self, who, pid=None, *, everything=False):
        """Take trawlerr's pick for songs that wait for an answer, where the settings say that
        its picks are taken (everything: wherever they are); how many."""
        taken = 0
        for pl in self._playlists(who):
            if pid and public_id(pl["user"], pl["source_key"]) != pid:
                continue
            p = self.state.latest_applied(pl["user"], pl["source_key"])
            waiting, tracks = (
                ((p or {}).get("result") or {}).get("waiting"),
                ((p or {}).get("result") or {}).get("tracks"),
            )
            if not waiting:
                continue
            policy, sure = self._policy(pl, p), {r["n"]: r["confidence"] for r in p["rows"]}
            for n in waiting:
                if str(n) in (tracks or {}) and (everything or policy.get(sure.get(n)) == "fetch"):
                    try:
                        self.decide(who, p["id"], n, {"action": "accept"})
                        taken += 1
                    except (Refused, HttpError, OSError) as e:  # answered already, or expired
                        log.info("%s, song %s: trawlerr's pick wasn't taken: %s", p["name"], n, e)
        return taken

    # -- for the music server's plugin --------------------------------------------
    def _listener(self, who, body):
        """Whom a report or a request of the plugin is about: it knows only the account."""
        user = self.live.user(_text(body, "account"))
        if not user or user.name not in who:
            raise Refused(404, "nobody here has that account, or this key isn't for them")
        return user

    def live_next(self, who, body):
        """Songs of the library to go on with, for a player that asked for some."""
        user, kind, count = self._listener(who, body), body.get("kind"), body.get("count", 25)
        if kind not in ("song", "album", "artist"):
            raise Refused(400, "kind must be song, album or artist")
        if not isinstance(count, int) or isinstance(count, bool):
            raise Refused(400, "count must be a whole number")
        asked = {"id": _text(body, "id"), "artist": _text(body, "artist"), "mbid": body.get("mbid") or None}
        asked["title"] = "" if kind == "artist" else _text(body, "title")
        if asked["mbid"] and not re.fullmatch(r"[0-9a-fA-F-]{36}", str(asked["mbid"])):
            asked["mbid"] = None
        try:
            return {"songs": self.live.next(user, kind, asked, count)}
        except live.Late:
            raise Refused(503, "it's still asking around: try again in a moment") from None

    def live_heard(self, who, body):
        """What a player is doing."""
        user, song, state = self._listener(who, body), body.get("song"), body.get("state")
        if state not in live.STATES or not isinstance(song, dict):
            raise Refused(400, f"it takes a song, and a state: {', '.join(live.STATES)}")
        song = {k: _text(song, k) for k in ("id", "artist", "title")} | {"length": _seconds(song.get("length"))}
        position, rate = _seconds(body.get("position")), _seconds(body.get("rate", 1.0))
        self.live.heard(user, _text(body, "player"), state, song, position=position, rate=rate)
        return {}

    def live_plays(self, who):
        """What was played lately, and what became of it, the newest first."""
        rows = self.state.plays(self._one(who).name, 0, 50)
        return {"plays": [{k: r[k] for k in ("at", "artist", "title", "position", "length", "how")} for r in rows]}

    def skips(self, who):
        """The rules for skips: what counts, which of them are their own, and the server's."""
        user = self._one(who)
        usual = self.cfg.skips_for(user)
        return {
            "settings": dataclasses.asdict(self.live.rules(user)),
            "own": sorted(k for k in self.state.skip_rules(user.name) if hasattr(usual, k)),
            "usual": dataclasses.asdict(usual),
            "limits": config.SKIP_LIMITS,
        }

    def set_skips(self, who, body):
        """Change some of them; null: as the server has it. {"settings": null}: all of them."""
        user, given = self._one(who), body.get("settings", {})
        own = self.state.skip_rules(user.name) if given is not None else {}
        if given is not None:
            if not isinstance(given, dict):
                raise Refused(400, "settings must be an object")
            own = {k: v for k, v in (own | given).items() if v is not None}
            try:
                config.check_skips(own, "skips")
            except ValueError as e:
                raise Refused(400, str(e)) from None
        self.state.keep_skip_rules(user.name, own)
        return self.skips(who)

    def _schedule(self, body, r):
        """What's asked for; what isn't mentioned stays as it is (r: the radio, if there's one)."""
        now = {"every": None, "change": None} if r is None else r
        every, change = body.get("every", now["every"]) or None, body.get("change", now["change"])
        if every is not None:
            try:
                renew.schedule(self.cfg, every if isinstance(every, str) else "?")
            except ValueError:
                raise Refused(400, "every must be daily, weekly, or a number of days like 14d; or null") from None
        if change is not None and (not isinstance(change, int) or isinstance(change, bool) or not 1 <= change <= 500):
            raise Refused(400, "change must be a number of songs, or null for the usual share")
        return {"every": every, "change": change}

    def set_renewal(self, who, pid, body):
        """How often a radio renews itself, and how many of its songs change then."""
        p = self._find(who, pid)
        r = self.state.radio(p["user"], p["source_key"])
        if not r:
            raise Refused(409, "only radios renew themselves")
        self.state.set_renewal(p["user"], p["source_key"], now=self.now(), **self._schedule(body, r))
        return self._playlist(p)

    def renew(self, who, pid):
        """Renew a radio now, without waiting for it."""
        p = self._find(who, pid)
        which = (p["user"], p["source_key"])
        if not self.state.radio(*which):
            raise Refused(409, "only radios can be renewed")
        with self.lock:
            if which in renew.running or which in self.renewing:
                raise Refused(409, "it's being renewed already")
            if len([w for w in self.renewing if w[0] == which[0]]) >= previews.WAITING:
                raise Refused(429, "enough of your radios are being renewed already")
            self.renewing.add(which)
        threading.Thread(target=self._renew, args=(which,), name=f"radio renewal {pid}", daemon=True).start()
        return {"renewing": pid}

    def _renew(self, which):
        said = None
        try:
            with self.previews.gathering:
                p = renew.renew(self.cfg, self.state, self.trawlerr, self.server_for, which, now=self.now)
            self.follower.watch(p["id"])
        except Exception as e:  # noqa: BLE001 - nobody waits for it: the playlist's page says so
            log.warning("renewing %s for %s failed: %s", *reversed(which), e)
            said = str(e)[:300]
        finally:
            self.state.renewal_said(*which, said)
            with self.lock:
                self.renewing.discard(which)

    def restore(self, who, pid, removal):
        p = self._find(who, pid)
        found = [r for r in self.state.memory.removals(p["user"]) if r["source_key"] == p["source_key"]]
        if removal not in [r["id"] for r in found] or not self.state.memory.restore(removal, self.now()):
            raise Refused(404, "that song isn't one you took out")
        return self.playlist(who, pid)

    def more(self, who, pid):
        """Ask again for a radio's songs that weren't found, or were over the limit."""
        pl = self._find(who, pid)
        if not self.state.recipe(pl["user"], pl["source_key"]):
            raise Refused(409, "only for radios: a schedule tries again by itself")
        user, p = self.cfg.user(pl["user"]), self.state.latest_applied(pl["user"], pl["source_key"])
        delivery = self._delivery(user)
        if not p or (p["result"] or {}).get("asked") is False or not station.again(self.state, delivery, p):
            raise Refused(409, "there's nothing to ask for again")
        self.follower.watch(p["id"])
        rest = (self.cfg, self.state, self.trawlerr, delivery, p)
        threading.Thread(target=self._ask, args=rest, name=f"radio {p['id']}", daemon=True).start()
        return {"asked": pid}

    def delete(self, who, pid):
        p = self._find(who, pid)
        if self._playlist(p)["subscription"]:
            raise Refused(409, "it's made on a schedule, so it would come back: take it out of the config first")
        self.server_for(self.cfg.user(p["user"])).delete(p["playlist_id"])
        self.state.drop_playlist(p["user"], p["source_key"])
        return {"deleted": pid}

    # -- reviews: songs trawlerr isn't sure of ---------------------------------------------------
    def reviews(self, who):
        out = []
        for pl in self._playlists(who):
            p = self.state.latest_applied(pl["user"], pl["source_key"])
            result = (p or {}).get("result") or {}
            waiting = {str(n): (result.get("tracks") or {}).get(str(n)) for n in result.get("waiting") or []}
            waiting = {n: m for n, m in waiting.items() if m}
            if not waiting:
                continue
            rows = {r["n"]: r for r in p["rows"]}
            try:
                current = fetching.tracks(waiting, self.trawlerr)
            except HttpError as e:
                if e.status != 404:
                    raise
                continue
            for n, t in sorted(current.items()):
                if t["state"] != "awaiting_review":
                    continue
                r, rec, e = t.get("review") or {}, t.get("recording") or {}, rows[n]["entry"]
                keep = ("candidate", "file", "format", "length", "length_matches")
                alternatives = [a for a in r.get("alternatives") or [] if isinstance(a, dict) and not a.get("chosen")]
                out.append(
                    {
                        "plan": p["id"],
                        "row": n,
                        "playlist": public_id(pl["user"], pl["source_key"]),
                        "playlist_name": pl["name"],
                        "wanted": {k: e.get(k) for k in ("artist", "title", "album", "length")},
                        "why": rows[n]["why"],
                        "recording": {k: rec.get(k) for k in ("artist", "title", "length", "identified")},
                        "candidates": [{k: c.get(k) for k in keep} for c in r.get("candidates") or []],
                        "alternatives": [
                            {k: a.get(k) for k in ("mbid", "title", "album", "length", "disambiguation")}
                            for a in alternatives
                        ],
                        "expires_at": r.get("expires_at"),
                    }
                )
        return {"reviews": out}

    def decide(self, who, plan_id, row, body):
        p = self.state.plan(plan_id)
        if not p or p["id"] != plan_id or p["user"] not in who:
            raise Refused(404, "no such song to review")
        found = ((p.get("result") or {}).get("tracks") or {}).get(str(row))
        action = body.get("action")
        if not found or action not in ("accept", "pick", "another", "retry", "cancel"):
            raise Refused(404 if not found else 400, "no such song to review" if not found else "no such answer")
        said = {k: body[k] for k in ("action", "candidate", "mbid") if k in body}
        try:
            self.trawlerr.decide(*found, said)
        except HttpError as e:
            if e.status in (400, 404, 409):
                raise Refused(409, "trawlerr didn't take that answer: it may have been answered already") from None
            raise
        self.follower.watch(plan_id)
        return {"answered": action}

    # -- limits --------------------------------------------------------------------------
    def limits(self, who):
        """Automatic downloads used in the last 24 hours. limit: None means none."""
        out = []
        for u in self.cfg.users:
            if u.name in who:
                used, oldest = self.state.downloads_used(u.name, self.now() - DAY_S)
                limit = self.cfg.downloads_per_day(u)
                full = limit and used >= limit
                out.append({"user": u.name, "used": used, "limit": limit, "more_at": oldest + DAY_S if full else None})
        return {"limits": out}


def _number(query, name, default, most=2**53):
    text = query.get(name)
    if text is None:
        return default
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text[:20]) <= most:
        raise Refused(400, f"{name} must be a whole number, from 1" + (f" to {most}" if most < 2**53 else ""))
    return int(text)


def _text(body, name):
    """A text of a request that has to be there; a very long one is cut."""
    value = body.get(name)
    if not isinstance(value, str) or not value.strip():
        raise Refused(400, f"{name} is missing")
    return value.strip()[:MAX_TEXT]


def _seconds(value):
    """A number that isn't below 0, or 0."""
    good = isinstance(value, int | float) and not isinstance(value, bool) and 0 <= value < 10**6
    return float(value) if good else 0.0


def may_see(api, rec):
    """The people a key is for, as far as they're still in the config."""
    names = {u.name for u in api.cfg.users}
    return names if rec["people"] is None else names & set(rec["people"])


def answer(api, rec, method, path, query, *, body=None):
    """(status, answer) for a request with a good key, or from someone signed in."""
    body = body or {}
    who = may_see(api, rec)
    asked = query.get("user")
    if asked is not None:
        if asked not in who:  # and not whether there is one: a key learns no other names
            raise Refused(403, "this key isn't for that user")
        who = {asked}
    if method == "POST":
        if m := re.fullmatch(r"/api/v1/subscriptions/([0-9a-f]{12})/sync", path):
            return 202, api.sync(who, m.group(1))
        if path == "/api/v1/radio/preview":
            try:
                return 200, api.preview(who, body)
            except previews.Busy:
                raise Refused(429, "it's still busy with your other radios: try again in a moment") from None
            except ValueError as e:  # a setting that can't be, or nothing to go on
                raise Refused(400, str(e)) from None
        if path == "/api/v1/radio/picks":
            try:
                return 200, api.picks(who, body)
            except ValueError as e:  # nothing played yet
                raise Refused(409, str(e)) from None
        if path == "/api/v1/hidden-artists":
            return 200, api.hide(who, body)
        if path == "/api/v1/live/next":
            try:
                return 200, api.live_next(who, body)
            except previews.Busy:
                raise Refused(429, "it's still busy with other radios: try again in a moment") from None
            except ValueError as e:  # nothing to go on
                raise Refused(409, str(e)) from None
        if path == "/api/v1/live/heard":
            return 200, api.live_heard(who, body)
        if path == "/api/v1/skips":
            return 200, api.set_skips(who, body)
        if path == "/api/v1/unsure":
            return 200, api.choose_unsure(who, body.get("choice"))
        if path == "/api/v1/reviews/accept":
            return 202, {"taken": api.take(who, body.get("playlist"), everything=True)}
        if path == "/api/v1/radio/save":
            return 202, api.save(who, body)
        if path == "/api/v1/radio/settings":
            try:
                return 200, api.set_radio_defaults(who, body)
            except ValueError as e:
                raise Refused(400, str(e)) from None
        if m := re.fullmatch(
            r"/api/v1/playlists/([0-9a-f]{12})/(keep-added|restore|more|renewal|renew|copy|unsure|delete)", path
        ):
            if m.group(2) == "keep-added":
                return 200, api.keep_added(who, m.group(1), body.get("keep"))
            if m.group(2) == "restore":
                return 200, api.restore(who, m.group(1), body.get("id"))
            if m.group(2) == "renewal":
                return 200, api.set_renewal(who, m.group(1), body)
            if m.group(2) == "unsure":
                return 200, api.set_unsure(who, m.group(1), body.get("unsure"))
            if m.group(2) == "copy":
                return 201, api.copy(who, m.group(1), body.get("name"))
            if m.group(2) == "renew":
                return 202, api.renew(who, m.group(1))
            if m.group(2) == "more":
                return 202, api.more(who, m.group(1))
            if not (rec["manage"] or rec.get("session")):
                raise Refused(403, "deleting needs a key that may manage, or someone signed in")
            return 200, api.delete(who, m.group(1))
        if m := re.fullmatch(r"/api/v1/reviews/([0-9a-f]{1,16})/([0-9]{1,6})", path):
            return 202, api.decide(who, m.group(1), int(m.group(2)), body)
        raise Refused(404, "not found")
    if path == "/api/v1/me":
        return 200, {
            "name": rec["name"],
            "users": sorted(who),
            "everyone": rec["people"] is None,
            "manage": rec["manage"],
            "signed_in": bool(rec.get("session")),
        }
    if path == "/api/v1/runs":
        count = _number(query, "count", 20, MAX_RUNS)
        return 200, api.runs(who, query.get("playlist"), _number(query, "before", None), count)
    if path == "/api/v1/report":
        if not (rec["manage"] or rec.get("session")):
            raise Refused(403, "the report needs a key that may manage, or someone signed in")
        made = report.build(api.cfg, api.state, api.trawlerr, api.server_for, recent=api.recent_log, now=api.now)
        return 200, {"text": made}
    if path == "/api/v1/search":
        return 200, api.search(who, query.get("q"))
    if path == "/api/v1/radio/settings":
        return 200, api.radio_settings(who)
    if path == "/api/v1/hidden-artists":
        return 200, api.hidden(who)
    if path == "/api/v1/live/heard":
        return 200, api.live_plays(who)
    for name in ("playlists", "subscriptions", "limits", "reviews", "unsure", "skips"):
        if path == f"/api/v1/{name}":
            return 200, getattr(api, name)(who)
    if m := re.fullmatch(r"/api/v1/playlists/([0-9a-f]{12})", path):
        return 200, api.playlist(who, m.group(1))
    if m := re.fullmatch(r"/api/v1/runs/([0-9]{1,15})", path):
        return 200, api.run(who, int(m.group(1)))
    raise Refused(404, "not found")


def make_handler(api, keys):
    class Handler(BaseHTTPRequestHandler):
        server_version = "reckonerr"
        sys_version = ""
        timeout = 30  # seconds a connection may sit without sending

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, status, payload, extra=None):
            body = json.dumps(payload).encode()
            self.send_response(status)
            for k, v in (
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
                *(extra or {}).items(),
            ):
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _body(self):
            """What was sent, a JSON object, or {} for nothing."""
            size = (self.headers.get("Content-Length") or "0").strip()
            if self.headers.get("Transfer-Encoding") or not (size.isascii() and size.isdigit()):
                raise Refused(400, "bad Content-Length")
            if len(size) > 9 or int(size) > MAX_BODY:
                raise Refused(413, "request too large")
            text = self.rfile.read(int(size))
            if not text.strip():
                return {}
            try:
                body = json.loads(text)
            except (ValueError, RecursionError):
                raise Refused(400, "the body isn't JSON") from None
            if not isinstance(body, dict):
                raise Refused(400, "the body must be a JSON object")
            return body

        def _who(self):
            """The key's record, or one like it for someone signed in to the page."""
            if given := self.headers.get("X-Api-Key"):
                return keys.check(given)
            user = api.signin.user(web.session_token(self.headers)) if api.cfg.server.web else None
            if not user:
                return None
            if self.command == "POST" and self.headers.get(web.CSRF_HEADER) != "1":
                raise Refused(403, f"changes from the web page need the {web.CSRF_HEADER} header")
            return {"name": user, "people": [user], "manage": False, "session": True}

        def _login(self, body):
            name, password = body.get("username"), body.get("password")
            if not isinstance(name, str) or not isinstance(password, str) or len(name) + len(password) > 2000:
                raise Refused(400, "username and password are needed")
            try:
                found = api.signin.login(name, password, self.client_address[0])
            except TooMany:
                raise Refused(429, "too many wrong passwords: wait a few minutes") from None
            except (HttpError, OSError) as e:
                log.warning("Navidrome couldn't be asked about a sign-in: %s", e)
                raise Refused(502, "Navidrome can't be asked just now: try again in a moment") from None
            if not found:
                raise Refused(401, "that isn't right, or this account isn't set up in reckonerr")
            self._send(200, {"name": found[1]}, {"Set-Cookie": web.cookie(self, found[0])})

        def _listen(self, who, song_id):
            """A song from the library, passed on from the music server."""
            user = api._one(who)
            part = self.headers.get("Range")
            part = part if part and re.fullmatch(r"bytes=[0-9]*-[0-9]*", part) else None
            with api.playing(user.name):
                self._pass_on(user, song_id, part)

        def _pass_on(self, user, song_id, part):
            try:
                found = api.server_for(user).stream(song_id, part)
            except HttpError as e:
                raise Refused(404 if e.status in (400, 404) else 502, "that song can't be played") from None
            with found:
                kind = found.headers.get("Content-Type") or ""
                if not kind.startswith(("audio/", "application/ogg", "video/mp4")):  # an error, said with a 200
                    raise Refused(404, "that song can't be played")
                self.send_response(206 if found.status == 206 else 200)
                self.send_header("Content-Type", kind)
                for name in ("Content-Length", "Content-Range", "Accept-Ranges"):
                    if found.headers.get(name):
                        self.send_header(name, found.headers[name])
                self.send_header("Cache-Control", "private, max-age=600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                shutil.copyfileobj(found, self.wfile, 65536)

        def _clip(self, query):
            """Sends the player on to Deezer's 30 seconds of a song."""
            artist, title = (query.get("artist") or "")[:MAX_TEXT], (query.get("title") or "")[:MAX_TEXT]
            if not artist or not title:
                raise Refused(400, "artist and title are needed")
            where = gather.clip(artist, title, query.get("isrc"))
            if not where or not web.CLIPS.fullmatch(where):
                raise Refused(404, "Deezer has nothing to listen to for this song")
            self._send(302, {}, {"Location": where})

        def _handle(self):
            try:
                body = self._body()
                url = urllib.parse.urlsplit(self.path)
                path = url.path.rstrip("/")
                if self.command == "GET" and not url.path.startswith("/api/") and api.cfg.server.web:
                    return web.serve(self, path)
                if self.command == "GET" and path == "/api/v1/health":
                    return self._send(200, {"status": "ok", "version": __version__})
                if self.command == "POST" and path in ("/api/v1/login", "/api/v1/logout") and api.cfg.server.web:
                    if self.headers.get(web.CSRF_HEADER) != "1":
                        raise Refused(403, f"signing in and out needs the {web.CSRF_HEADER} header")
                    if path == "/api/v1/login":
                        return self._login(body)
                    api.signin.logout(web.session_token(self.headers))
                    return self._send(200, {}, {"Set-Cookie": web.cookie(self, "", 0)})
                rec = self._who()
                if not rec or not may_see(api, rec):
                    raise Refused(401, "missing or wrong API key (X-Api-Key), or not signed in")
                query = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query, keep_blank_values=True).items()}
                if self.command == "GET" and path == "/api/v1/clip":
                    return self._clip(query)
                if self.command == "GET" and (m := re.fullmatch(r"/api/v1/listen/([A-Za-z0-9_-]{1,64})", path)):
                    who = may_see(api, rec)
                    return self._listen(who & {query["user"]} if "user" in query else who, m.group(1))
                return self._send(*answer(api, rec, self.command, path, query, body=body))
            except Refused as e:
                return self._send(e.status, {"error": str(e)})
            except (ConnectionError, TimeoutError):  # the client left, or never finished asking
                return None
            except Exception as e:
                log.exception("API request failed")
                # the details are for the log: they can name paths and addresses inside
                return self._send(500, {"error": f"unexpected {type(e).__name__}: see reckonerr's log"})

        do_GET = do_POST = _handle

    return Handler


def run(api, host, port, stop, look_every=5):
    """Serve until `stop` is set: at once with the web page, else from the moment there's a
    key to serve."""
    keys = Keys(api.state, api.now)
    while not api.cfg.server.web and not keys.list():
        if stop.wait(look_every):
            return
    try:
        httpd = ThreadingHTTPServer((host, port), make_handler(api, keys))
    except OSError as e:
        log.error("the API can't listen on %s:%s: %s", host, port, e)
        return
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, name="api", daemon=True).start()
    log.info("API listening on %s:%s", host, port)
    stop.wait()
    httpd.shutdown()
    httpd.server_close()
