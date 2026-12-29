"""What reckonerr remembers about songs: which are the same, what each playlist run
offered and why, and what the listener did with it since.

A song has a number of its own here; other IDs (MusicBrainz, the music server's) are
attached to it. The *shelf* is what reckonerr last saw in a playlist, song by song, with
its play count, rating and star: the next reading is compared with it."""

import contextlib
import json
import re

from .gather import credited, title_key
from .util import norm

SAME_LENGTH_S = 3.0
LAYOUT_3 = """
ALTER TABLE plans ADD COLUMN tool TEXT;
ALTER TABLE plans ADD COLUMN tool_version TEXT;
ALTER TABLE playlists ADD COLUMN read_at REAL;
CREATE TABLE songs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, artist TEXT NOT NULL, title TEXT NOT NULL, album TEXT, length REAL,
    isrc TEXT, match TEXT
);
CREATE INDEX songs_match ON songs (match);
-- kind: mbid, server, or was (the number of a song merged into this one)
CREATE TABLE song_ids (
    kind TEXT NOT NULL, value TEXT NOT NULL, song_id INTEGER NOT NULL, PRIMARY KEY (kind, value)
);
CREATE INDEX song_ids_song ON song_ids (song_id);
CREATE TABLE runs (
    id INTEGER PRIMARY KEY, user TEXT NOT NULL, source_key TEXT NOT NULL, name TEXT NOT NULL,
    tool TEXT NOT NULL, tool_version TEXT NOT NULL, plan_id TEXT, at REAL NOT NULL, last_seen REAL NOT NULL
);
CREATE INDEX runs_source ON runs (user, source_key, id);
CREATE TABLE run_songs (
    run_id INTEGER NOT NULL, position INTEGER NOT NULL, song_id INTEGER NOT NULL, status TEXT NOT NULL,
    reason TEXT, why TEXT, PRIMARY KEY (run_id, position)
);
CREATE INDEX run_songs_song ON run_songs (song_id);
CREATE TABLE reactions (
    id INTEGER PRIMARY KEY, user TEXT NOT NULL, source_key TEXT NOT NULL, song_id INTEGER NOT NULL,
    run_id INTEGER, kind TEXT NOT NULL, value INTEGER, at REAL NOT NULL
);
CREATE INDEX reactions_source ON reactions (user, source_key, song_id);
CREATE INDEX reactions_song ON reactions (song_id);
CREATE TABLE removed (
    id INTEGER PRIMARY KEY, user TEXT NOT NULL, source_key TEXT NOT NULL, song_id INTEGER NOT NULL,
    at REAL NOT NULL, UNIQUE (user, source_key, song_id)
);
CREATE TABLE shelf (
    user TEXT NOT NULL, source_key TEXT NOT NULL, song_id INTEGER NOT NULL, server_song_id TEXT NOT NULL,
    ours INTEGER NOT NULL, plays INTEGER, rating INTEGER, starred INTEGER,
    PRIMARY KEY (user, source_key, song_id)
);
CREATE INDEX shelf_server ON shelf (user, source_key, server_song_id);
"""
LAYOUT_4 = """
ALTER TABLE playlists ADD COLUMN keep_added INTEGER;
-- songs the listener put in a playlist, until they take them out or a run drops them
CREATE TABLE added (
    user TEXT NOT NULL, source_key TEXT NOT NULL, song_id INTEGER NOT NULL, server_song_id TEXT NOT NULL,
    at REAL NOT NULL, PRIMARY KEY (user, source_key, song_id)
);
CREATE INDEX added_song ON added (song_id);
INSERT INTO added (user, source_key, song_id, server_song_id, at)
    SELECT user, source_key, song_id, server_song_id, 0 FROM shelf WHERE ours = 0;
"""
# reactions: played (value: how many times more), rated (the new rating, 0: taken back),
# starred (1 or 0), removed, restored, added (by the listener, not by reckonerr)

JOINING = {"and", "feat", "ft", "featuring", "with", "x"}


def match_key(artist, title):
    """Artist and title, as different programs would both write them; None without both."""
    who = " ".join(w for w in norm(artist).split() if w not in JOINING)
    what = norm(title)
    return f"{who}|{what}" if who and what else None


def _same_length(a, b):
    return not a or not b or abs(a - b) <= SAME_LENGTH_S


def identify(c, *, artist="", title="", album=None, length=None, isrc=None, mbid=None, server_song_id=None):
    """The song's number here, made if it's new. c: a connection inside a transaction.
    The ID given that says most decides: the server's (it's one file), then MusicBrainz's."""
    ids = [("server", server_song_id), ("mbid", mbid.lower() if mbid else None)]
    ids = [(k, v) for k, v in ids if v]
    known = []
    for k, v in ids:
        r = c.execute("SELECT song_id FROM song_ids WHERE kind = ? AND value = ?", (k, v)).fetchone()
        if r and r[0] not in known:
            known.append(r[0])
    key = match_key(artist, title)
    if not known and key:
        for r in c.execute("SELECT id, length FROM songs WHERE match = ? ORDER BY id", (key,)).fetchall():
            # another MusicBrainz ID is another recording, a live one say
            if _same_length(r[1], length) and not (mbid and _has_mbid(c, r[0])):
                known.append(r[0])
                break
    if known:
        song = known[0]
        for other in known[1:]:
            if not (_has_mbid(c, song) and _has_mbid(c, other)):
                _merge(c, song, other)
    else:
        song = c.execute(
            "INSERT INTO songs (artist, title, album, length, isrc, match) VALUES (?, ?, ?, ?, ?, ?)",
            (artist or "", title or "", album, length, isrc, key),
        ).lastrowid
    for k, v in ids:
        c.execute("INSERT OR IGNORE INTO song_ids (kind, value, song_id) VALUES (?, ?, ?)", (k, v, song))
    return song


def _has_mbid(c, song):
    return bool(c.execute("SELECT 1 FROM song_ids WHERE song_id = ? AND kind = 'mbid'", (song,)).fetchone())


def _merge(c, keep, other):
    """Two entries turn out to be one song: everything about the other goes to `keep`."""
    for table in ("song_ids", "run_songs", "reactions", "removed", "shelf", "added"):
        c.execute(f"UPDATE OR IGNORE {table} SET song_id = ? WHERE song_id = ?", (keep, other))
        c.execute(f"DELETE FROM {table} WHERE song_id = ?", (other,))  # what `keep` had already
    c.execute("DELETE FROM songs WHERE id = ?", (other,))
    c.execute("INSERT INTO song_ids (kind, value, song_id) VALUES ('was', ?, ?)", (str(other), keep))


def _now_called(c, song):
    """The song's number today: it may have been merged into another since it was looked up."""
    r = c.execute("SELECT song_id FROM song_ids WHERE kind = 'was' AND value = ?", (str(song),)).fetchone()
    return r[0] if r else song


def _link(c, song, server_song_id):
    """This file is that song. Returns the song's number."""
    song = _now_called(c, song)
    r = c.execute("SELECT song_id FROM song_ids WHERE kind = 'server' AND value = ?", (server_song_id,)).fetchone()
    if not r:
        c.execute("INSERT INTO song_ids (kind, value, song_id) VALUES ('server', ?, ?)", (server_song_id, song))
    elif r[0] != song and not (_has_mbid(c, r[0]) and _has_mbid(c, song)):
        _merge(c, song, r[0])
    return song


def row_song(c, row):
    """The song a plan's row asks for."""
    e, rec = row["entry"], row.get("recording") or {}
    use = rec if rec.get("mbid") and rec.get("title") else e
    song = identify(
        c,
        artist=use.get("artist"),
        title=use.get("title"),
        album=use.get("album"),
        length=use.get("length"),
        isrc=e.get("isrc"),
        mbid=rec.get("mbid") or e.get("mbid"),
    )
    return _link(c, song, row["server_song_id"]) if row.get("server_song_id") else song


# result list -> what became of a row; anything else was offered
STATUSES = (
    ("missing", "missing"),
    ("waiting", "waiting"),
    ("uploading", "uploading"),
    ("coming", "coming"),
    ("blocked", "blocked"),
    ("skipped", "skipped"),
    ("held_back", "skipped"),
    ("over_limit", "over limit"),
    ("removed", "removed"),
)
MISSING = {"skipped": "missing"}


def _numbers(c, rows):
    """{row number: song number}, also right if looking up one row merged another's."""
    found = {r["n"]: row_song(c, r) for r in rows}
    return {n: _now_called(c, song) for n, song in found.items()}


def record_run(c, p, result, at):
    """What a run offered, row by row. A run that changes nothing only moves the date."""
    status, why = {}, {}
    for name, word in STATUSES:
        for item in result.get(name) or []:
            n = item["n"] if isinstance(item, dict) else item
            status[n] = word
            if isinstance(item, dict):
                why[n] = item.get("why")
    numbers = _numbers(c, p["rows"])
    songs = [
        (r["n"], numbers[r["n"]], status.get(r["n"], "offered"), r["entry"].get("reason"), why.get(r["n"]))
        for r in p["rows"]
    ]
    who = (p["user"], p["source_key"])
    last = c.execute(
        "SELECT id, plan_id FROM runs WHERE user = ? AND source_key = ? ORDER BY id DESC LIMIT 1", who
    ).fetchone()
    if last:
        before = c.execute(
            "SELECT position, song_id, status FROM run_songs WHERE run_id = ? ORDER BY position", (last["id"],)
        ).fetchall()
        # a song that isn't found is looked for once a day, and skipped by the runs between
        if [(n, s, MISSING.get(st, st)) for n, s, st in before] == [
            (s[0], s[1], MISSING.get(s[2], s[2])) for s in sorted(songs, key=lambda s: s[0])
        ]:
            c.execute("UPDATE runs SET last_seen = ?, plan_id = ? WHERE id = ?", (at, p["id"], last["id"]))
            return last["id"]
    if last and last["plan_id"] == p["id"]:  # the same run, further along (a review answered, say)
        run = last["id"]
        c.execute("UPDATE runs SET last_seen = ? WHERE id = ?", (at, run))
        c.execute("DELETE FROM run_songs WHERE run_id = ?", (run,))
    else:
        tool = p.get("tool") or ("listenbrainz" if p["source_key"].startswith("lb:") else "file")
        run = c.execute(
            "INSERT INTO runs (user, source_key, name, tool, tool_version, plan_id, at, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (*who, p["name"], tool, p.get("tool_version") or "", p["id"], at, at),
        ).lastrowid
    c.executemany(
        "INSERT INTO run_songs (run_id, position, song_id, status, reason, why) VALUES (?, ?, ?, ?, ?, ?)",
        [(run, *s) for s in songs],
    )
    return run


def from_plans(c, unpack, log):
    """The first history: runs from before reckonerr kept any (layout 3)."""
    for r in c.execute("SELECT * FROM plans WHERE applied IS NOT NULL ORDER BY applied").fetchall():
        c.execute("SAVEPOINT plan")
        try:
            record_run(c, {**dict(r), "rows": unpack(r["rows"])}, json.loads(r["result"] or "{}"), r["applied"])
        except Exception as e:  # noqa: BLE001 - an odd old plan mustn't stop the upgrade
            log.warning("plan %s left out of the history: %s: %s", r["id"], type(e).__name__, e)
            c.execute("ROLLBACK TO plan")
        c.execute("RELEASE plan")


class Memory:
    """The same, over the state database."""

    def __init__(self, state):
        self.state = state

    def songs_of(self, rows):
        """{row number: song number}"""
        with self.state.write() as c:
            return _numbers(c, rows)

    def record(self, p, result, at):
        with self.state.write() as c:
            return record_run(c, p, result, at)

    # -- the shelf and what the listener did ------------------------------------
    def shelf(self, user, key):
        return self.state.all("SELECT * FROM shelf WHERE user = ? AND source_key = ?", (user, key))

    def clear_shelf(self, user, key):
        with self.state.write() as c:
            c.execute("DELETE FROM shelf WHERE user = ? AND source_key = ?", (user, key))

    def fill_shelf(self, user, key, entries, wanted=None, *, kept=(), at=None):
        """The shelf as the playlist is now. wanted: (server song ID, song number) pairs
        reckonerr put there, kept: the same for the listener's own; None: not known, so
        everything counts as reckonerr's that isn't noted as the listener's."""
        with self.state.write() as c:
            c.execute("DELETE FROM shelf WHERE user = ? AND source_key = ?", (user, key))
            asked, theirs = {}, {sid: _now_called(c, song) for sid, song in kept}
            for sid, song in wanted or ():
                asked.setdefault(sid, []).append(_link(c, song, sid))
            noted = self._added(c, user, key)
            for e in entries:
                sid = e["server_song_id"]
                if sid in asked or sid in theirs:
                    songs = asked.get(sid) or [theirs[sid]]
                elif wanted is None:
                    songs = [_entry_song(c, e)]
                else:
                    continue  # put in this very moment: the next look finds it
                for number in songs:
                    song = _now_called(c, number)
                    _shelve(c, user, key, song, e, ours=sid in asked or (wanted is None and song not in noted))
            for sid in asked.keys() - {e["server_song_id"] for e in entries}:  # its file is missing just now
                for song in asked[sid]:
                    _shelve(c, user, key, _now_called(c, song), {"server_song_id": sid}, ours=True)
            self._read(c, user, key, at)

    @staticmethod
    def _read(c, user, key, at):
        c.execute("UPDATE playlists SET read_at = ? WHERE user = ? AND source_key = ?", (at, user, key))

    def reading(self, user, key, at):
        with self.state.write() as c:
            self._read(c, user, key, at)

    # -- songs the listener put in ----------------------------------------------
    @staticmethod
    def _added(c, user, key):
        rows = c.execute("SELECT song_id FROM added WHERE user = ? AND source_key = ?", (user, key))
        return {r[0] for r in rows.fetchall()}

    def added(self, user, key):
        """[(server song ID, song number)], in the order they were put in."""
        rows = self.state.all("SELECT * FROM added WHERE user = ? AND source_key = ? ORDER BY at, song_id", (user, key))
        return [(r["server_song_id"], r["song_id"]) for r in rows]

    def added_songs(self, user, key):
        return self.state.all(
            "SELECT a.*, s.artist, s.title FROM added a JOIN songs s ON s.id = a.song_id "
            "WHERE a.user = ? AND a.source_key = ? ORDER BY a.at, a.song_id",
            (user, key),
        )

    def drop_added(self, user, key):
        with self.state.write() as c:
            c.execute("DELETE FROM added WHERE user = ? AND source_key = ?", (user, key))

    def compare(self, user, key, entries):
        """The shelf's songs that aren't in the playlist any more, by ID or by what they are."""
        there = {e["server_song_id"] for e in entries}
        with self.state.write() as c:
            songs = {_entry_song(c, e) for e in entries}
        return [s for s in self.shelf(user, key) if s["server_song_id"] not in there and s["song_id"] not in songs]

    def note(self, user, key, entries, *, removed, dropped, at):
        """Write down what changed since the last reading. removed: shelf songs the
        listener took out; dropped: songs of their own they took out again."""
        with self.state.write() as c:
            run = c.execute(
                "SELECT id FROM runs WHERE user = ? AND source_key = ? ORDER BY id DESC LIMIT 1", (user, key)
            ).fetchone()
            run = run[0] if run else None

            def react(song, kind, value=None):
                c.execute(
                    "INSERT INTO reactions (user, source_key, song_id, run_id, kind, value, at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (user, key, song, run, kind, value, at),
                )

            where = "user = ? AND source_key = ? AND song_id = ?"
            for s in [*removed, *dropped]:
                c.execute(f"DELETE FROM shelf WHERE {where}", (user, key, s["song_id"]))
                c.execute(f"DELETE FROM added WHERE {where}", (user, key, s["song_id"]))
            for s in removed:
                c.execute(
                    "INSERT OR IGNORE INTO removed (user, source_key, song_id, at) VALUES (?, ?, ?, ?)",
                    (user, key, s["song_id"], at),
                )
                react(s["song_id"], "removed")
            for e in entries:
                shelf = c.execute(
                    "SELECT * FROM shelf WHERE user = ? AND source_key = ? AND server_song_id = ?",
                    (user, key, e["server_song_id"]),
                ).fetchall()
                if not shelf:  # a new file for a song that was there, or a song that wasn't
                    song = _entry_song(c, e)
                    shelf = c.execute(f"SELECT * FROM shelf WHERE {where}", (user, key, song)).fetchall()
                if not shelf:
                    back = c.execute(f"DELETE FROM removed WHERE {where}", (user, key, song)).rowcount
                    react(song, "restored" if back else "added")
                    c.execute(
                        "INSERT OR REPLACE INTO added (user, source_key, song_id, server_song_id, at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (user, key, song, e["server_song_id"], at),
                    )
                    _shelve(c, user, key, song, e, ours=bool(back))
                for i, s in enumerate(shelf):
                    # one file standing for two songs asked for: what's done with it counts once
                    if i == 0:
                        for kind, value in _changes(s, e):
                            react(s["song_id"], kind, value)
                    _shelve(c, user, key, s["song_id"], e, ours=s["ours"])
                    c.execute(
                        f"UPDATE added SET server_song_id = ? WHERE {where}",
                        (e["server_song_id"], user, key, s["song_id"]),
                    )
            self._read(c, user, key, at)

    # -- removed songs ----------------------------------------------------------
    def removed(self, user, key):
        rows = self.state.all("SELECT song_id FROM removed WHERE user = ? AND source_key = ?", (user, key))
        return {r["song_id"] for r in rows}

    def removals(self, user=None):
        return self.state.all(
            "SELECT m.id, m.user, m.source_key, m.song_id, m.at, s.artist, s.title, p.name FROM removed m "
            "JOIN songs s ON s.id = m.song_id "
            "LEFT JOIN playlists p ON p.user = m.user AND p.source_key = m.source_key "
            "WHERE ? IS NULL OR m.user = ? ORDER BY m.user, p.name, m.id",
            (user, user),
        )

    def restore(self, removal_id, at):
        """Let a removed song come back; False if there's no such removal."""
        with self.state.write() as c:
            r = c.execute("SELECT * FROM removed WHERE id = ?", (removal_id,)).fetchone()
            if not r:
                return False
            c.execute("DELETE FROM removed WHERE id = ?", (removal_id,))
            c.execute(
                "INSERT INTO reactions (user, source_key, song_id, kind, at) VALUES (?, ?, ?, 'restored', ?)",
                (r["user"], r["source_key"], r["song_id"], at),
            )
            return True

    # -- history ----------------------------------------------------------------
    def offered_since(self, user, since):
        """{(artist key, title key)} of the songs offered to them in runs that were current
        since then, and that they still had in a playlist."""
        rows = self.state.all(
            "SELECT DISTINCT s.artist, s.title FROM runs r JOIN run_songs rs ON rs.run_id = r.id "
            "JOIN songs s ON s.id = rs.song_id WHERE r.user = ? AND r.last_seen >= ? AND rs.status = 'offered'",
            (user, since),
        )
        return {(who, title_key(r["title"])) for r in rows for who in credited(r["artist"])}

    def runs(self, user=None, key=None, count=20):
        return self.state.all(
            "SELECT r.*, (SELECT count(*) FROM run_songs s WHERE s.run_id = r.id) AS songs, "
            "(SELECT count(*) FROM run_songs s WHERE s.run_id = r.id AND s.status = 'offered') AS offered "
            "FROM runs r WHERE (? IS NULL OR r.user = ?) AND (? IS NULL OR r.source_key = ?) "
            "ORDER BY r.last_seen DESC, r.id DESC LIMIT ?",
            (user, user, key, key, count),
        )

    def sources(self, users):
        """Whose playlist from what, for every run there was: [(user, source key)]."""
        found = self.state.all(
            "SELECT DISTINCT user, source_key FROM runs WHERE user IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(users)),),
        )
        return [(r["user"], r["source_key"]) for r in found]

    def runs_before(self, users, before=None, *, key=None, count=-1):
        """These people's runs, newest first (before: a run's number; count: -1 for all)."""
        return self.state.all(
            "SELECT r.*, count(s.song_id) AS songs, coalesce(sum(s.status = 'offered'), 0) AS offered "
            "FROM runs r LEFT JOIN run_songs s ON s.run_id = r.id "
            "WHERE r.id IN (SELECT id FROM runs WHERE user IN (SELECT value FROM json_each(?)) "
            "AND (? IS NULL OR source_key = ?) AND (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?) "
            "GROUP BY r.id ORDER BY r.id DESC",
            (json.dumps(sorted(users)), key, key, before, before, count),
        )

    def run(self, run_id):
        """A run with its songs, and what was done with each in this playlist since it was offered."""
        found = self.state.all("SELECT * FROM runs WHERE id = ?", (run_id,))
        if not found:
            return None
        run = found[0]
        run["songs"] = self.state.all(
            "SELECT rs.*, s.artist, s.title, s.album, s.length FROM run_songs rs JOIN songs s ON s.id = rs.song_id "
            "WHERE rs.run_id = ? ORDER BY rs.position",
            (run_id,),
        )
        done = {}
        for r in self.state.all(
            "SELECT * FROM reactions WHERE user = ? AND source_key = ? AND at >= ? ORDER BY id",
            (run["user"], run["source_key"], run["at"]),
        ):
            done.setdefault(r["song_id"], []).append(r)
        for s in run["songs"]:
            s["reactions"] = done.get(s["song_id"], [])
        return run

    def forget(self, user, everything):
        """Delete what's remembered about one listener. everything: also what keeps their
        playlists updated in place (for someone who has left the config)."""
        tables = ["reactions", "removed", "shelf", "added", "downloads", "misses", "plans", "radios",
                  "radio_defaults", "hidden_artists", "unsure_choices", "plays", "skip_rules",
                  "web_sessions"]  # fmt: skip
        with self.state.write() as c:
            c.execute("DELETE FROM run_songs WHERE run_id IN (SELECT id FROM runs WHERE user = ?)", (user,))
            for table in ["runs", *tables, *(["playlists"] if everything else [])]:
                c.execute(f"DELETE FROM {table} WHERE user = ?", (user,))
            if everything:
                c.execute("DELETE FROM api_keys WHERE people IS NULL AND user = ?", (user,))
                for k in c.execute("SELECT id, people FROM api_keys WHERE people IS NOT NULL").fetchall():
                    left = [p for p in json.loads(k["people"]) if p != user]
                    if left:
                        now = (json.dumps(left), left[0], k["id"])
                        c.execute("UPDATE api_keys SET people = ?, user = ? WHERE id = ?", now)
                    else:
                        c.execute("DELETE FROM api_keys WHERE id = ?", (k["id"],))
                c.execute("DELETE FROM syncs WHERE substr(key, 1, ?) = ?", (len(user) + 1, f"{user}|"))
            else:
                c.execute("UPDATE syncs SET plan_id = NULL WHERE substr(key, 1, ?) = ?", (len(user) + 1, f"{user}|"))
            used = " UNION ".join(
                f"SELECT song_id FROM {t}" for t in ("run_songs", "reactions", "removed", "shelf", "added")
            )
            c.execute(f"DELETE FROM songs WHERE id NOT IN ({used})")
            c.execute("DELETE FROM song_ids WHERE song_id NOT IN (SELECT id FROM songs)")
        with self.state.lock, contextlib.suppress(Exception):
            self.state.conn.execute("VACUUM")  # deleted rows linger in the file until then


def _entry_song(c, e):
    return identify(
        c,
        artist=e.get("artist"),
        title=e.get("title"),
        length=e.get("length"),
        mbid=e.get("mbid") if re.fullmatch(r"[0-9a-fA-F-]{36}", e.get("mbid") or "") else None,
        server_song_id=e["server_song_id"],
    )


def _shelve(c, user, key, song, e, *, ours):
    c.execute(
        "INSERT OR REPLACE INTO shelf (user, source_key, song_id, server_song_id, ours, plays, rating, starred) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (user, key, song, e["server_song_id"], int(ours), e.get("plays"), e.get("rating"), e.get("starred")),
    )


def _changes(before, e):
    """What was done with a song between two readings. None: the server doesn't say."""

    def both(name):
        return before[name] is not None and e.get(name) is not None

    # a new file for the same song starts counting from its own number
    if both("plays") and e["plays"] > before["plays"] and before["server_song_id"] == e["server_song_id"]:
        yield "played", e["plays"] - before["plays"]
    for name, kind in (("rating", "rated"), ("starred", "starred")):
        if both(name) and e[name] != before[name] and before["server_song_id"] == e["server_song_id"]:
            yield kind, int(e[name])
