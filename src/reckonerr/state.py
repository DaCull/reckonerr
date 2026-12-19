"""What reckonerr remembers: plans, and which Navidrome playlist each source became."""

import json
import sqlite3
import threading
import time
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY, user TEXT NOT NULL, source_key TEXT NOT NULL, source_ref TEXT NOT NULL,
    name TEXT NOT NULL, created REAL NOT NULL, rows TEXT NOT NULL,
    applied REAL, result TEXT
);
CREATE TABLE IF NOT EXISTS playlists (
    user TEXT NOT NULL, source_key TEXT NOT NULL, playlist_id TEXT NOT NULL,
    name TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY (user, source_key)
);
"""


class State:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)

    def _exec(self, sql, args=()):
        with self.lock:
            self.conn.execute(sql, args)
            self.conn.commit()

    def _one(self, sql, args=()):
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
        return dict(r) if r else None

    def save_plan(self, user, source, name, rows):
        plan_id = uuid.uuid4().hex[:8]
        self._exec(
            "INSERT INTO plans (id, user, source_key, source_ref, name, created, rows) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (plan_id, user, source.key, source.ref, name, time.time(), json.dumps(rows)),
        )
        return plan_id

    def plan(self, plan_id):
        p = self._one("SELECT * FROM plans WHERE id = ?", (plan_id,))
        if p:
            p["rows"] = json.loads(p["rows"])
            p["result"] = json.loads(p["result"]) if p["result"] else None
        return p

    def mark_applied(self, plan_id, result, rows=None):
        if rows is None:
            self._exec(
                "UPDATE plans SET applied = ?, result = ? WHERE id = ?", (time.time(), json.dumps(result), plan_id)
            )
        else:
            self._exec(
                "UPDATE plans SET applied = ?, result = ?, rows = ? WHERE id = ?",
                (time.time(), json.dumps(result), json.dumps(rows), plan_id),
            )

    def playlist_for(self, user, source_key):
        return self._one("SELECT * FROM playlists WHERE user = ? AND source_key = ?", (user, source_key))

    def remember_playlist(self, user, source_key, playlist_id, name):
        self._exec(
            "INSERT INTO playlists (user, source_key, playlist_id, name, updated) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (user, source_key) DO UPDATE SET playlist_id = excluded.playlist_id, "
            "name = excluded.name, updated = excluded.updated",
            (user, source_key, playlist_id, name, time.time()),
        )

    def playlists(self, user=None):
        with self.lock:
            sql = "SELECT * FROM playlists" + (" WHERE user = ?" if user else "") + " ORDER BY updated DESC"
            return [dict(r) for r in self.conn.execute(sql, (user,) if user else ())]
