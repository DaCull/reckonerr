"""API keys: one per program that uses reckonerr's API. A key belongs to one listener, or
is an admin key that acts for everyone. Only a fingerprint is stored: the key itself is
shown once, when it's made."""

import hashlib
import re
import secrets
import time

LAYOUT_5 = """
CREATE TABLE api_keys (
    id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, user TEXT,
    hash TEXT UNIQUE NOT NULL, created REAL NOT NULL, last_used REAL
);
"""  # user: whose key it is; none: an admin key
PREFIX = "rck_"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")
USED_EVERY_S = 60.0  # last_used is written at most this often per key


def _hash(key):
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


class Keys:
    def __init__(self, state, now=time.time):
        self.state, self.now = state, now

    def create(self, name, user):
        """A new key for `user` (None: an admin key); returns it, this once."""
        if not NAME.fullmatch(name or ""):
            raise ValueError("a key's name: 1-40 letters, digits, spaces or . _ - (starting with a letter or digit)")
        key = PREFIX + secrets.token_urlsafe(30)
        with self.state.write() as c:
            if c.execute("SELECT 1 FROM api_keys WHERE name = ?", (name,)).fetchone():
                raise ValueError(f"there's already a key called {name!r}")
            c.execute(
                "INSERT INTO api_keys (id, name, user, hash, created) VALUES (?, ?, ?, ?, ?)",
                (secrets.token_hex(4), name, user, _hash(key), self.now()),
            )
        return key

    def list(self):
        return self.state.all("SELECT id, name, user, created, last_used FROM api_keys ORDER BY created")

    def revoke(self, name):
        with self.state.write() as c:
            return c.execute("DELETE FROM api_keys WHERE name = ?", (name,)).rowcount > 0

    def check(self, key):
        """{id, name, user} for a key that's good, or None. Notes when it was used."""
        if not key or not key.startswith(PREFIX):
            return None
        found = self.state.all("SELECT id, name, user, last_used FROM api_keys WHERE hash = ?", (_hash(key),))
        if not found:
            return None
        rec, now = found[0], self.now()
        if not rec["last_used"] or now - rec["last_used"] >= USED_EVERY_S:
            with self.state.write() as c:
                c.execute("UPDATE api_keys SET last_used = ? WHERE id = ?", (now, rec["id"]))
        return rec
