"""What reckonerr remembers: plans, and which playlist each source became."""

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
import uuid

from . import keys, memory, signin

log = logging.getLogger("reckonerr")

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

# The database's layout, numbered (PRAGMA user_version). Steps only ever add, so the
# version before can still open the file. 1 is reckonerr 0.7 and earlier.
STEPS = {
    2: """
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY, user TEXT NOT NULL, tool TEXT NOT NULL, source_key TEXT NOT NULL,
    plan_id TEXT, row INTEGER, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS downloads_user ON downloads (user, at);
""",
    3: memory.LAYOUT_3,
    4: memory.LAYOUT_4,
    5: keys.LAYOUT_5,
    6: keys.LAYOUT_6
    + """
-- what a service said goes with a starting song: kept for hours, to try settings on it
CREATE TABLE gathered (
    seed TEXT NOT NULL, service TEXT NOT NULL, depth INTEGER NOT NULL, at REAL NOT NULL, answer TEXT NOT NULL,
    PRIMARY KEY (seed, service, depth)
);
""",
    7: signin.LAYOUT_7,
    8: """
-- how often a radio renews itself (NULL: it doesn't) and how many songs change (NULL: the
-- config's share of them); the slot it last ran for, and when a failed one is tried again
ALTER TABLE radios ADD COLUMN every TEXT;
ALTER TABLE radios ADD COLUMN change INTEGER;
ALTER TABLE radios ADD COLUMN last_run REAL;
ALTER TABLE radios ADD COLUMN retry_at REAL;
ALTER TABLE radios ADD COLUMN tries INTEGER NOT NULL DEFAULT 0;
ALTER TABLE radios ADD COLUMN said TEXT;
""",
    9: """
-- artists a listener doesn't want radios to suggest
CREATE TABLE hidden_artists (
    user TEXT NOT NULL, artist TEXT NOT NULL, name TEXT NOT NULL, at REAL NOT NULL,
    PRIMARY KEY (user, artist)
);
""",
    10: """
-- what happens to songs trawlerr isn't sure of (unsure.py): a playlist's own say, and a listener's
ALTER TABLE playlists ADD COLUMN unsure TEXT;
CREATE TABLE unsure_choices (user TEXT PRIMARY KEY, choice TEXT NOT NULL);
""",
    11: """
-- when songs came out and their genres (facts.py), by artist and title
CREATE TABLE facts (song TEXT PRIMARY KEY, year INTEGER, genres TEXT NOT NULL, at REAL NOT NULL);
""",
    12: """
-- what was played, as the music server's plugin reported it (live.py). how: played (half of it,
-- or four minutes), skipped (on to another song before that) or left (it just stopped)
CREATE TABLE plays (
    id INTEGER PRIMARY KEY, user TEXT NOT NULL, server_song_id TEXT NOT NULL, artist TEXT NOT NULL,
    title TEXT NOT NULL, player TEXT NOT NULL, at REAL NOT NULL, position REAL NOT NULL, length REAL, how TEXT NOT NULL
);
CREATE INDEX plays_user ON plays (user, at);
""",
    13: """
-- a listener's own rules for skips, made on the web page (config.Skips)
CREATE TABLE skip_rules (user TEXT PRIMARY KEY, settings TEXT NOT NULL);
""",
}
LAYOUT = max(STEPS)
KEEP_DOWNLOADS_S = 30 * 86400


def _pack(rows):
    """A plan's rows as they're stored: with the song ID under the name every version
    before 0.9 reads, so going back to one doesn't lose songs from a playlist."""
    return json.dumps([_renamed(r, "server_song_id", "navidrome_id") for r in rows])


def _unpack(text):
    return [_renamed(r, "navidrome_id", "server_song_id") for r in json.loads(text)]


def _renamed(row, old, new):
    return {new if k == old else k: v for k, v in row.items()}


class State:
    def __init__(self, path, keep_plans=10):
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.conn.execute("PRAGMA busy_timeout = 30000")
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.keep_plans, self.path = keep_plans, path
        self.memory = memory.Memory(self)
        if path != ":memory:" and self._journal() != "wal":  # the service and `docker exec` runs share this file
            with self.only_one("upgrade", wait=True):  # SQLite doesn't wait its turn for this change
                self.conn.execute("PRAGMA journal_mode = WAL")
        if self._layout() < LAYOUT:
            with self.only_one("upgrade", wait=True):  # the service and a command may start together
                if self._layout() < LAYOUT:
                    self._keep_a_copy()
                    self._upgrade()

    def _journal(self):
        return self.conn.execute("PRAGMA journal_mode").fetchone()[0]

    def _layout(self):
        return self.conn.execute("PRAGMA user_version").fetchone()[0]

    def _keep_a_copy(self):
        """The database as it was, next to it, before its layout changes."""
        if self.path == ":memory:" or not self.conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            return
        copy = f"{self.path}.before-layout-{LAYOUT}"
        if os.path.exists(copy):
            return
        partial = copy + ".partial"  # a copy cut short never passes for a whole one
        with contextlib.suppress(FileNotFoundError):
            os.remove(partial)
        with contextlib.closing(sqlite3.connect(partial)) as out:
            self.conn.backup(out)
        os.replace(partial, copy)

    def _upgrade(self):
        with self.lock:
            self.conn.executescript(SCHEMA)
            if "tries" not in {r[1] for r in self.conn.execute("PRAGMA table_info(syncs)")}:  # < 0.7
                self.conn.execute("ALTER TABLE syncs ADD COLUMN retry_at REAL")
                self.conn.execute("ALTER TABLE syncs ADD COLUMN tries INTEGER NOT NULL DEFAULT 0")
            if "trawlerr_request" not in {r[1] for r in self.conn.execute("PRAGMA table_info(plans)")}:  # < 0.6
                self.conn.execute("ALTER TABLE plans ADD COLUMN trawlerr_request TEXT")
                self.conn.execute(
                    "UPDATE plans SET trawlerr_request = json_extract(result, '$.trawlerr_request') "
                    "WHERE result IS NOT NULL"
                )
            self.conn.execute("CREATE INDEX IF NOT EXISTS plans_request ON plans (trawlerr_request)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS plans_source ON plans (user, source_key, created)")
            self.conn.commit()
            for number in sorted(STEPS):
                if number > self._layout():
                    self._step(number)

    def _step(self, number):
        """One layout step, whole or not at all."""
        try:
            self.conn.executescript(f"BEGIN IMMEDIATE;{STEPS[number]}")
            if number == 3:
                memory.from_plans(self.conn, _unpack, log)
            self.conn.execute(f"PRAGMA user_version = {number}")
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    @contextlib.contextmanager
    def only_one(self, what, wait=False):
        """Hold `what` for this run alone, also against other processes (the service and a
        `docker exec`). Yields False, or waits its turn with wait=True, if another has
        it. The system frees it when a run ends, however it ends."""
        if self.path == ":memory:":  # nobody else can see it
            yield True
            return
        name = hashlib.sha256(what.encode()).hexdigest()[:12]
        # opened for reading: a run as another user can hold a file it couldn't write
        fd = os.open(f"{self.path}.{name}.lock", os.O_RDONLY | os.O_CREAT, 0o644)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            yield True
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def write(self):
        """The connection, inside one transaction, for this thread and process alone."""
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise

    def all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args)]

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
            "INSERT INTO plans (id, user, source_key, source_ref, name, created, rows, tool, tool_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (plan_id, user, source.key, source.ref, name, time.time(), _pack(rows), source.tool, source.tool_version),
        )
        return plan_id

    def plan(self, plan_id):
        """A plan by its own ID, or by the trawlerr request its run made."""
        p = self._one("SELECT * FROM plans WHERE id = ?", (plan_id,)) or self._one(
            "SELECT * FROM plans WHERE trawlerr_request = ? ORDER BY applied DESC",
            (plan_id,),
        )
        if p:
            p["rows"] = _unpack(p["rows"])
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
            p["rows"] = _unpack(p["rows"])
            p["result"] = json.loads(p["result"]) if p["result"] else None
        return p

    def newer_plan(self, p, within_s=7200):
        """Whether there's a newer run of the same playlist: one that's done, or that may
        still be at it."""
        return bool(
            self._one(
                "SELECT 1 AS yes FROM plans WHERE user = ? AND source_key = ? AND created > ? "
                "AND (applied IS NOT NULL OR created > ?) LIMIT 1",
                (p["user"], p["source_key"], p["created"], time.time() - within_s),
            )
        )

    def mark_applied(self, plan_id, result, rows=None):
        request = (result or {}).get("trawlerr_request")
        if rows is None:
            self._exec(
                "UPDATE plans SET applied = ?, result = ?, trawlerr_request = ? WHERE id = ?",
                (time.time(), json.dumps(result), request, plan_id),
            )
        else:
            self._exec(
                "UPDATE plans SET applied = ?, result = ?, rows = ?, trawlerr_request = ? WHERE id = ?",
                (time.time(), json.dumps(result), _pack(rows), request, plan_id),
            )
        p = self._one("SELECT user, source_key FROM plans WHERE id = ?", (plan_id,))
        if p:
            self.prune(p["user"], p["source_key"])

    def prune(self, user, source_key):
        """Keep the newest keep_plans plans for this user and source; the newest applied
        one always stays (carry-over and the newer-run guard read it). Returns how many went."""
        with self.lock:
            rows = self.conn.execute(
                "SELECT id, applied FROM plans WHERE user = ? AND source_key = ? ORDER BY created DESC",
                (user, source_key),
            ).fetchall()
            keep = {r["id"] for r in rows[: self.keep_plans]}
            newest_applied = next((r["id"] for r in rows if r["applied"]), None)
            if newest_applied:
                keep.add(newest_applied)
            gone = [r["id"] for r in rows if r["id"] not in keep]
            if gone:
                self.conn.executemany("DELETE FROM plans WHERE id = ?", [(g,) for g in gone])
                self.conn.commit()
        return len(gone)

    def playlist_for(self, user, source_key):
        return self._one("SELECT * FROM playlists WHERE user = ? AND source_key = ?", (user, source_key))

    def remember_playlist(self, user, source_key, playlist_id, name):
        self._exec(
            "INSERT INTO playlists (user, source_key, playlist_id, name, updated) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (user, source_key) DO UPDATE SET playlist_id = excluded.playlist_id, "
            "name = excluded.name, updated = excluded.updated",
            (user, source_key, playlist_id, name, time.time()),
        )

    def keep_added(self, user, source_key, keep):
        """A playlist's own choice: do songs the listener adds stay? None: the config's."""
        keep = None if keep is None else int(keep)
        self._exec("UPDATE playlists SET keep_added = ? WHERE user = ? AND source_key = ?", (keep, user, source_key))

    def set_unsure(self, user, source_key, action):
        """A playlist's own say over songs trawlerr isn't sure of. None: as usual."""
        self._exec("UPDATE playlists SET unsure = ? WHERE user = ? AND source_key = ?", (action, user, source_key))

    def unsure_choice(self, user):
        return (self._one("SELECT choice FROM unsure_choices WHERE user = ?", (user,)) or {}).get("choice")

    def choose_unsure(self, user, choice):
        if choice:
            self._exec("INSERT OR REPLACE INTO unsure_choices VALUES (?, ?)", (user, choice))
        else:
            self._exec("DELETE FROM unsure_choices WHERE user = ?", (user,))

    def drop_playlist(self, user, source_key):
        """Forget a playlist that was deleted, but not what was played in it."""
        with self.write() as c:
            for table in ("playlists", "shelf", "added", "removed", "radios"):
                c.execute(f"DELETE FROM {table} WHERE user = ? AND source_key = ?", (user, source_key))

    # -- radios ------------------------------------------------------------------
    def keep_recipe(self, user, source_key, recipe):
        self._exec(
            "INSERT INTO radios (user, source_key, recipe, at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (user, source_key) DO UPDATE SET recipe = excluded.recipe, at = excluded.at",
            (user, source_key, json.dumps(recipe), time.time()),
        )

    def radio(self, user, source_key):
        """What a radio's playlist is made from, and when it renews itself."""
        r = self._one("SELECT * FROM radios WHERE user = ? AND source_key = ?", (user, source_key))
        return {**r, "recipe": json.loads(r["recipe"])} if r else None

    def recipe(self, user, source_key):
        return (self.radio(user, source_key) or {}).get("recipe")

    def radios(self):
        return self.all("SELECT * FROM radios ORDER BY user, source_key")

    def set_renewal(self, user, source_key, *, every, change=None, now=None):
        """every: None stops it. Counted from now if it's new or changed."""
        self._exec(
            "UPDATE radios SET change = ?, last_run = CASE WHEN every IS ? THEN last_run ELSE ? END, every = ?, "
            "retry_at = NULL, tries = 0, said = NULL WHERE user = ? AND source_key = ?",
            (change, every, now if now is not None else time.time(), every, user, source_key),
        )

    def renewed(self, user, source_key, slot, *, said=None, retry_at=None, tries=0):
        """How a scheduled renewal went. said: what went wrong."""
        self._exec(
            "UPDATE radios SET last_run = ?, said = ?, retry_at = ?, tries = ? WHERE user = ? AND source_key = ?",
            (slot, said, retry_at, tries, user, source_key),
        )

    def renewal_said(self, user, source_key, said):
        self._exec("UPDATE radios SET said = ? WHERE user = ? AND source_key = ?", (said, user, source_key))

    def hidden_artists(self, user):
        """{artist's key: name} of those a listener doesn't want suggested, by name."""
        rows = self.all("SELECT artist, name FROM hidden_artists WHERE user = ? ORDER BY name COLLATE NOCASE", (user,))
        return {r["artist"]: r["name"] for r in rows}

    def hide_artist(self, user, artist, name, now):
        self._exec("INSERT OR REPLACE INTO hidden_artists VALUES (?, ?, ?, ?)", (user, artist, name, now))

    def show_artist(self, user, artist):
        self._exec("DELETE FROM hidden_artists WHERE user = ? AND artist = ?", (user, artist))

    def radio_defaults(self, user):
        r = self._one("SELECT settings FROM radio_defaults WHERE user = ?", (user,))
        return json.loads(r["settings"]) if r else {}

    def keep_radio_defaults(self, user, settings):
        self._exec("INSERT OR REPLACE INTO radio_defaults (user, settings) VALUES (?, ?)", (user, json.dumps(settings)))

    def skip_rules(self, user):
        r = self._one("SELECT settings FROM skip_rules WHERE user = ?", (user,))
        return json.loads(r["settings"]) if r else {}

    def keep_skip_rules(self, user, settings):
        self._exec("INSERT OR REPLACE INTO skip_rules (user, settings) VALUES (?, ?)", (user, json.dumps(settings)))

    def playlists(self, user=None):
        with self.lock:
            sql = (
                "SELECT rowid AS number, * FROM playlists"
                + (" WHERE user = ?" if user else "")
                + " ORDER BY updated DESC"
            )
            return [dict(r) for r in self.conn.execute(sql, (user,) if user else ())]

    # -- subscriptions ---------------------------------------------------------
    def last_sync(self, key):
        return self._one("SELECT * FROM syncs WHERE key = ?", (key,))

    def record_sync(self, key, when, plan_id, summary, *, retry_at=None, tries=0):
        """retry_at: a failed run's next try, before its next turn; tries: how many it had."""
        self._exec(
            "INSERT OR REPLACE INTO syncs (key, last_run, plan_id, summary, retry_at, tries) VALUES (?, ?, ?, ?, ?, ?)",
            (key, when, plan_id, summary, retry_at, tries),
        )

    # -- the radio's short memory ------------------------------------------------
    def gathered(self, seed, depth, since):
        """{service: answer} for a starting song; what's older is deleted."""
        with self.write() as c:
            c.execute("DELETE FROM gathered WHERE at < ?", (since,))
            query = "SELECT service, answer FROM gathered WHERE seed = ? AND depth = ?"
            rows = c.execute(query, (seed, depth)).fetchall()
        return {r["service"]: json.loads(r["answer"]) for r in rows}

    def keep_gathered(self, seed, service, depth, answer, now):
        self._exec(
            "INSERT OR REPLACE INTO gathered (seed, service, depth, at, answer) VALUES (?, ?, ?, ?, ?)",
            (seed, service, depth, now, json.dumps(answer)),
        )

    # -- years and genres --------------------------------------------------------
    def facts(self, songs, since, unknown_since):
        """{song: (year, [genres])} of these, if that was found out since then; what's older is
        deleted. unknown_since: the same for songs nobody knew."""
        with self.write() as c:
            c.execute("DELETE FROM facts WHERE at < ? OR (at < ? AND year IS NULL AND genres = '[]')",
                      (since, unknown_since))  # fmt: skip
            query = "SELECT song, year, genres FROM facts WHERE song IN (SELECT value FROM json_each(?))"
            rows = c.execute(query, (json.dumps(list(songs)),)).fetchall()
        return {r["song"]: (r["year"], json.loads(r["genres"])) for r in rows}

    def keep_facts(self, found, now):
        with self.write() as c:
            rows = [(song, year, json.dumps(genres), now) for song, (year, genres) in found.items()]
            c.executemany("INSERT OR REPLACE INTO facts VALUES (?, ?, ?, ?)", rows)

    # -- what was played ---------------------------------------------------------
    def keep_play(self, user, player, song, *, at, position, how, since):
        """Write down a song that's over, and forget those before `since`; its number."""
        with self.write() as c:
            c.execute("DELETE FROM plays WHERE at < ?", (since,))
            return c.execute(
                "INSERT INTO plays (user, server_song_id, artist, title, player, at, position, length, how) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user, song["id"], song["artist"], song["title"], player, at, position, song["length"], how),
            ).lastrowid

    def replay(self, row, how):
        """What became of a song is clear only now, unless it had been played enough."""
        self._exec("UPDATE plays SET how = ? WHERE id = ? AND how = 'left'", (how, row))

    def plays(self, user, since, count=-1):
        """What someone played since then, the newest first."""
        return self.all("SELECT * FROM plays WHERE user = ? AND at > ? ORDER BY at DESC, id DESC LIMIT ?",
                        (user, since, count))  # fmt: skip

    # -- the download limit ----------------------------------------------------
    def take_downloads(self, user, source_key, tool, plan_id, rows, *, per_run, per_day, now, window_s):
        """Count these rows as asked for, in order, as far as the limits (None: no limit)
        allow; {row: its id}. One step, also for other processes: two runs can't both
        have the last places."""
        with self.write() as c:
            used = c.execute(
                "SELECT count(*) FROM downloads WHERE user = ? AND at > ?", (user, now - window_s)
            ).fetchone()[0]
            room = [len(rows)]
            if per_run is not None:
                room.append(per_run)
            if per_day is not None:
                room.append(per_day - used)
            taken = {}
            for n in rows[: max(0, min(room))]:
                cur = c.execute(
                    "INSERT INTO downloads (user, tool, source_key, plan_id, row, at) VALUES (?, ?, ?, ?, ?, ?)",
                    (user, tool, source_key, plan_id, n, now),
                )
                taken[n] = cur.lastrowid
            c.execute("DELETE FROM downloads WHERE at < ?", (now - KEEP_DOWNLOADS_S,))
        return taken

    def give_back_downloads(self, ids):
        with self.lock:
            self.conn.executemany("DELETE FROM downloads WHERE id = ?", [(i,) for i in ids])
            self.conn.commit()

    def give_back_rows(self, plan_id, rows):
        """These songs of a plan needed no download after all."""
        with self.lock:
            self.conn.executemany("DELETE FROM downloads WHERE plan_id = ? AND row = ?", [(plan_id, n) for n in rows])
            self.conn.commit()

    def move_downloads(self, plan_id, to, rows):
        """These songs (row numbers, and their new ones) are now another plan's."""
        with self.write() as c:
            for old, new in rows.items():
                c.execute(
                    "UPDATE downloads SET plan_id = ?, row = ? WHERE plan_id = ? AND row = ?", (to, new, plan_id, old)
                )

    def downloads_used(self, user, since):
        """(how many songs were asked for since then, when the oldest of them was)."""
        r = self._one("SELECT count(*) AS n, min(at) AS oldest FROM downloads WHERE user = ? AND at > ?", (user, since))
        return r["n"], r["oldest"]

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
        self._exec("DELETE FROM misses WHERE last_try < ?", (when - 30 * 86400,))  # only the last day's matter

    def clear_miss(self, user, source_key, label):
        self._exec("DELETE FROM misses WHERE user = ? AND source_key = ? AND label = ?", (user, source_key, label))
