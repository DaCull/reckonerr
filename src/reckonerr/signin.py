"""Signing in to the web page: with the listener's own account on the music server, and only
for people in reckonerr's config. The password is checked there and not kept; what's kept is
a fingerprint of each session's token."""

import hashlib
import secrets
import threading
import time

COOKIE = "reckonerr_session"
SESSION_S = 30 * 86400.0
FAILURES, WINDOW_S = 5, 300.0  # wrong passwords per address (and per name) before a pause

LAYOUT_7 = """
CREATE TABLE web_sessions (token_hash TEXT PRIMARY KEY, user TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL);
-- what a radio's playlist was made from, to change or renew it
CREATE TABLE radios (
    user TEXT NOT NULL, source_key TEXT NOT NULL, recipe TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (user, source_key)
);
-- a listener's own defaults for the radio
CREATE TABLE radio_defaults (user TEXT PRIMARY KEY, settings TEXT NOT NULL);
"""  # noqa: E501


class TooMany(Exception):
    """Too many wrong passwords lately."""


def _hash(token):
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


class SignIn:
    def __init__(self, cfg, state, server_for, check, now=time.time):
        """check(name, password): the music server's name for that account, or None."""
        self.cfg, self.state, self.server_for, self.check, self.now = cfg, state, server_for, check, now
        self.failed, self.lock = {}, threading.Lock()

    def person(self, account):
        """The configured user whose account this is, or None. Whose key a user has decides,
        and not only what they're called in the config."""
        same = [u for u in self.cfg.users if u.name.casefold() == account.casefold()]
        for u in [*same, *(u for u in self.cfg.users if u not in same)]:
            owner = self.server_for(u).username()
            if (owner or u.name).casefold() == account.casefold():
                return u
        return None

    def _recent(self, who):
        self.failed[who] = [t for t in self.failed.get(who, []) if self.now() - t < WINDOW_S]
        return len(self.failed[who])

    def login(self, name, password, address):
        """A new session's token and the user, or None if it isn't right (or not for them)."""
        name, who = name.strip(), (("address", address), ("name", name.strip().casefold()))
        with self.lock:
            if any(self._recent(w) >= FAILURES for w in who):
                raise TooMany
            if len(self.failed) > 1000:
                self.failed = {w: t for w, t in self.failed.items() if t and self.now() - t[-1] < WINDOW_S}
            for w in who:  # it counts as wrong until it's right, so guesses side by side don't slip past the limit
                self.failed.setdefault(w, []).append(self.now())
        try:
            account = self.check(name, password) if name and password else None
            user = self.person(account) if account else None
        except Exception:  # the music server couldn't say: not a wrong guess
            with self.lock:
                for w in who:
                    if self.failed.get(w):
                        self.failed[w].pop()
            raise
        if not user:
            return None
        with self.lock:
            for w in who:
                self.failed.pop(w, None)
        token = secrets.token_urlsafe(32)
        with self.state.write() as c:
            c.execute("DELETE FROM web_sessions WHERE expires < ?", (self.now(),))
            c.execute(
                "INSERT INTO web_sessions VALUES (?, ?, ?, ?)",
                (_hash(token), user.name, self.now(), self.now() + SESSION_S),
            )
        return token, user.name

    def user(self, token):
        """Who a session is, or None. Someone taken out of the config is out at once."""
        if not token:
            return None
        found = self.state.all("SELECT user, expires FROM web_sessions WHERE token_hash = ?", (_hash(token),))
        if not found or found[0]["expires"] <= self.now():
            return None
        return found[0]["user"] if found[0]["user"] in {u.name for u in self.cfg.users} else None

    def logout(self, token):
        if token:
            with self.state.write() as c:
                c.execute("DELETE FROM web_sessions WHERE token_hash = ?", (_hash(token),))
