"""API keys: one per service that uses reckonerr's API. A key says which people the service
may act for (some, or everyone) and what it may do: use, or also manage. Only a fingerprint is stored: the key itself is
shown once, when it's made."""

import hashlib
import json
import re
import secrets
import time

LAYOUT_5 = """
CREATE TABLE api_keys (
    id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, user TEXT,
    hash TEXT UNIQUE NOT NULL, created REAL NOT NULL, last_used REAL
);
"""
LAYOUT_6 = """
ALTER TABLE api_keys ADD COLUMN people TEXT;
ALTER TABLE api_keys ADD COLUMN manage INTEGER NOT NULL DEFAULT 0;
UPDATE api_keys SET people = json_array(user) WHERE user IS NOT NULL;
UPDATE api_keys SET manage = 1 WHERE user IS NULL;
"""
# people: a JSON list, or none for everyone. user is what 0.11 reads: the first of them, so
# that going back to it never widens a key
PREFIX = "rck_"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")
USED_EVERY_S = 60.0  # last_used is written at most this often per key


def _hash(key):
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


class Keys:
    def __init__(self, state, now=time.time):
        self.state, self.now = state, now

    def create(self, name, people=None, manage=False):
        """A new key for these people (None: everyone); returns it, this once."""
        if not NAME.fullmatch(name or ""):
            raise ValueError("a key's name: 1-40 letters, digits, spaces or . _ - (starting with a letter or digit)")
        if people is not None and not people:
            raise ValueError("a key needs people to act for, or everyone")
        key = PREFIX + secrets.token_urlsafe(30)
        with self.state.write() as c:
            if c.execute("SELECT 1 FROM api_keys WHERE name = ?", (name,)).fetchone():
                raise ValueError(f"there's already a key called {name!r}")
            c.execute(
                "INSERT INTO api_keys (id, name, user, people, manage, hash, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    secrets.token_hex(4),
                    name,
                    people[0] if people else None,
                    json.dumps(sorted(set(people))) if people else None,
                    int(manage),
                    _hash(key),
                    self.now(),
                ),
            )
        return key

    def list(self):
        return [self._read(r) for r in self.state.all("SELECT * FROM api_keys ORDER BY created")]

    @staticmethod
    def _read(r):
        # a key made by 0.11, after going back to it: only its user says whose it is
        people = json.loads(r["people"]) if r["people"] else [r["user"]] if r["user"] else None
        out = {k: r[k] for k in ("id", "name", "created", "last_used")}
        return {**out, "people": people, "manage": bool(r["manage"])}

    def revoke(self, name):
        with self.state.write() as c:
            return c.execute("DELETE FROM api_keys WHERE name = ?", (name,)).rowcount > 0

    def check(self, key):
        """{id, name, people, manage} for a key that's good, or None. Notes when it was used."""
        if not key or not key.startswith(PREFIX):
            return None
        found = [self._read(r) for r in self.state.all("SELECT * FROM api_keys WHERE hash = ?", (_hash(key),))]
        if not found:
            return None
        rec, now = found[0], self.now()
        if not rec["last_used"] or now - rec["last_used"] >= USED_EVERY_S:
            with self.state.write() as c:
                c.execute("UPDATE api_keys SET last_used = ? WHERE id = ?", (now, rec["id"]))
        return rec
