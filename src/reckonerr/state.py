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
CREATE TABLE IF NOT EXISTS syncs (
    key TEXT PRIMARY KEY, last_run REAL NOT NULL, plan_id TEXT, summary TEXT
);
CREATE TABLE IF NOT EXISTS misses (
    user TEXT NOT NULL, source_key TEXT NOT NULL, label TEXT NOT NULL, last_try REAL NOT NULL,
    PRIMARY KEY (user, source_key, label)
);
CREATE TABLE IF NOT EXISTS playlists (
    user TEXT NOT NULL, source_key TEXT NOT NULL, playlist_id TEXT NOT NULL,
    name TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY (user, source_key)
);
"""


class State:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        if path != ":memory:":  # the serve container and `docker exec` runs share this file
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA busy_timeout = 30000")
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
        """A plan by its own ID, or by the trawlerr request its run made."""
        p = self._one("SELECT * FROM plans WHERE id = ?", (plan_id,)) or self._one(
            "SELECT * FROM plans WHERE json_extract(result, '$.trawlerr_request') = ? ORDER BY applied DESC",
            (plan_id,),
        )
        if p:
            p["rows"] = json.loads(p["rows"])
            p["result"] = json.loads(p["result"]) if p["result"] else None
        return p

    def latest_applied(self, user, source_key, before=None):
        """The newest applied plan for this user and source (other than `before`)."""
        p = self._one(
            "SELECT * FROM plans WHERE user = ? AND source_key = ? AND applied IS NOT NULL AND id != ? "
            "ORDER BY created DESC LIMIT 1",
            (user, source_key, before or ""),
        )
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

    # -- subscriptions ---------------------------------------------------------
    def last_sync(self, key):
        return self._one("SELECT * FROM syncs WHERE key = ?", (key,))

    def record_sync(self, key, when, plan_id, summary):
        self._exec(
            "INSERT OR REPLACE INTO syncs (key, last_run, plan_id, summary) VALUES (?, ?, ?, ?)",
            (key, when, plan_id, summary),
        )

    def recent_miss(self, user, source_key, label, now, within_s):
        r = self._one(
            "SELECT last_try FROM misses WHERE user = ? AND source_key = ? AND label = ?", (user, source_key, label)
        )
        return bool(r) and now - r["last_try"] < within_s

    def note_miss(self, user, source_key, label, when):
        self._exec(
            "INSERT OR REPLACE INTO misses (user, source_key, label, last_try) VALUES (?, ?, ?, ?)",
            (user, source_key, label, when),
        )

    def clear_miss(self, user, source_key, label):
        self._exec("DELETE FROM misses WHERE user = ? AND source_key = ? AND label = ?", (user, source_key, label))
