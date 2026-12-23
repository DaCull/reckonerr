"""The HTTP API (v1): what reckonerr did and why, for a web page, a player or another
program. Every route but /health needs a key in the X-Api-Key header. It's for our own
programs so far, and may still change.

A listener's key sees and starts only that listener's things; anything else looks as if it
didn't exist. An admin key sees everyone's, or one listener's with ?user=."""

import hashlib
import json
import logging
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, subscriptions
from .keys import Keys
from .limits import DAY_S

log = logging.getLogger("reckonerr")
MAX_BODY = 10_000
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
    """The answers, apart from HTTP. user: whose things to show (None: everyone's)."""

    def __init__(self, cfg, state, trawlerr, server_for, now=time.time):
        self.cfg, self.state, self.trawlerr, self.server_for, self.now = cfg, state, trawlerr, server_for, now
        self.lock, self.started = threading.Lock(), {}

    # -- playlists ---------------------------------------------------------------
    def _playlists(self, user):
        users = {u.name for u in self.cfg.users}
        return [p for p in self.state.playlists(user) if p["user"] in users]

    def _playlist(self, p):
        user = self.cfg.user(p["user"])
        last = self.state.latest_applied(p["user"], p["source_key"]) or {}
        own = p["keep_added"]
        return {
            "id": public_id(p["user"], p["source_key"]),
            "user": p["user"],
            "name": p["name"],
            "server_playlist_id": p["playlist_id"],
            "source": last.get("source_ref"),
            "subscription": next(
                (i for i, sub, _ in self._subscriptions(p["user"]) if sub.source == last.get("source_ref")), None
            ),
            "updated": p["updated"],
            "read": p["read_at"],
            "keep_added": bool(self.cfg.keep_added(user, last.get("source_ref")) if own is None else own),
        }

    def playlists(self, user):
        return {"playlists": [self._playlist(p) for p in self._playlists(user)]}

    def playlist(self, user, pid):
        """One playlist: the songs reckonerr offers in it and why, and what's kept out."""
        p = next((p for p in self._playlists(user) if public_id(p["user"], p["source_key"]) == pid), None)
        if not p:
            raise Refused(404, "no such playlist")
        memory, who = self.state.memory, (p["user"], p["source_key"])
        shelf = {s["song_id"]: s["server_song_id"] for s in memory.shelf(*who)}
        runs = memory.runs(*who, count=1)
        run = self.run(user, runs[0]["id"]) if runs else {"id": None, "songs": []}
        for s in run["songs"]:
            s["server_song_id"] = shelf.get(s["song"])
        return {
            **self._playlist(p),
            "run": run["id"],
            "songs": [s for s in run["songs"] if s["status"] == "offered"],
            "left_out": [s for s in run["songs"] if s["status"] != "offered"],
            "added": [
                {"song": s["song_id"], "artist": s["artist"], "title": s["title"], "server_song_id": sid, "at": s["at"]}
                for s in memory.added_songs(*who)
                for sid in [s["server_song_id"]]
            ],
            "removed": [
                {"song": r["song_id"], "artist": r["artist"], "title": r["title"], "at": r["at"]}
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

    def runs(self, user, playlist=None, before=None, count=20):
        found = self.state.memory.runs_before(user, before)
        if playlist:
            found = [r for r in found if public_id(r["user"], r["source_key"]) == playlist]
        return {"runs": [{**self._run(r), "songs": r["songs"], "offered": r["offered"]} for r in found[:count]]}

    def run(self, user, run_id):
        r = self.state.memory.run(run_id)
        if not r or (user and r["user"] != user):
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
    def _subscriptions(self, user):
        for sub in self.cfg.subscriptions:
            try:
                owner, _ = self.cfg.user(sub.user or None), sub.interval_s
            except ValueError:  # check-config says so
                continue
            if user in (None, owner.name):
                yield public_id(owner.name, sub.source), sub, owner

    def subscriptions(self, user):
        out = []
        for sid, sub, owner in self._subscriptions(user):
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

    def sync(self, user, sid):
        """Start a subscription's run, held to the download limit, and don't wait for it."""
        found = next(((sub, owner) for i, sub, owner in self._subscriptions(user) if i == sid), None)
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

    # -- limits --------------------------------------------------------------------------
    def limits(self, user):
        """Automatic downloads used in the last 24 hours. limit: None means none."""
        out = []
        for u in self.cfg.users:
            if user in (None, u.name):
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


def answer(api, rec, method, path, query):
    """(status, answer) for a request with a good key."""
    names = {u.name for u in api.cfg.users}
    user, asked = rec["user"], query.get("user")
    if asked is not None:
        if user and asked != user:
            raise Refused(403, f"this key is {user}'s")
        if asked not in names:
            raise Refused(404, "no such user")
        user = asked
    if method == "POST":
        if m := re.fullmatch(r"/api/v1/subscriptions/([0-9a-f]{12})/sync", path):
            return 202, api.sync(user, m.group(1))
        raise Refused(404, "not found")
    if path == "/api/v1/me":
        return 200, {"name": rec["name"], "user": rec["user"], "admin": rec["user"] is None}
    if path == "/api/v1/runs":
        count = _number(query, "count", 20, MAX_RUNS)
        return 200, api.runs(user, query.get("playlist"), _number(query, "before", None), count)
    for name in ("playlists", "subscriptions", "limits"):
        if path == f"/api/v1/{name}":
            return 200, getattr(api, name)(user)
    if m := re.fullmatch(r"/api/v1/playlists/([0-9a-f]{12})", path):
        return 200, api.playlist(user, m.group(1))
    if m := re.fullmatch(r"/api/v1/runs/([0-9]{1,15})", path):
        return 200, api.run(user, int(m.group(1)))
    raise Refused(404, "not found")


def make_handler(api, keys):
    class Handler(BaseHTTPRequestHandler):
        server_version = "reckonerr"
        sys_version = ""
        timeout = 30  # seconds a connection may sit without sending

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            for k, v in (
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
            ):
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _skip_body(self):
            """No route takes a body: one that's sent is read and left."""
            size = (self.headers.get("Content-Length") or "0").strip()
            if self.headers.get("Transfer-Encoding") or not (size.isascii() and size.isdigit()):
                raise Refused(400, "bad Content-Length")
            if len(size) > 9 or int(size) > MAX_BODY:
                raise Refused(413, "request too large")
            self.rfile.read(int(size))

        def _handle(self):
            try:
                self._skip_body()
                url = urllib.parse.urlsplit(self.path)
                path = url.path.rstrip("/")
                if self.command == "GET" and path == "/api/v1/health":
                    return self._send(200, {"status": "ok", "version": __version__})
                rec = keys.check(self.headers.get("X-Api-Key"))
                if not rec or (rec["user"] and rec["user"] not in {u.name for u in api.cfg.users}):
                    raise Refused(401, "missing or wrong API key (X-Api-Key)")
                query = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query, keep_blank_values=True).items()}
                return self._send(*answer(api, rec, self.command, path, query))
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
    """Serve until `stop` is set, from the moment there's a key to serve."""
    keys = Keys(api.state, api.now)
    while not keys.list():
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
