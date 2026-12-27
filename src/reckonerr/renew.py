"""Radios that renew themselves: on a schedule, some of a playlist's songs make way for
others that go with the same starting songs, and the rest stay where they are."""

import collections
import dataclasses
import logging
import random
import time

from . import mix, previews, radio, station, subscriptions
from .config import Subscription
from .delivery import ServerPlaylist
from .gather import artist_key, credited, first_credited, title_key
from .sources import Entry

log = logging.getLogger("reckonerr")
RETRY_S, RETRIES = 3600, 5


running = set()  # (user, source key) of the ones this process is at


class Running(RuntimeError):
    """This playlist is being renewed right now."""


class Stopped(RuntimeError):
    """There's nothing to renew any more."""


def schedule(cfg, every):
    """An `every` (daily, weekly, 14d ...) as a schedule; ValueError if it isn't one."""
    plan = Subscription("", every=every, at=cfg.renew.at)
    plan.interval_s  # noqa: B018 - validates
    if not 86400 <= plan.interval_s <= 366 * 86400:
        raise ValueError("a radio renews itself once a day at most, and once a year at least")
    return plan


def next_run(cfg, r):
    """When a radio is next renewed, or None."""
    if not r or not r["every"]:
        return None
    due = subscriptions.next_run(schedule(cfg, r["every"]), r["last_run"])
    return min(due, r["retry_at"]) if r["retry_at"] else due


def share(cfg, change, songs):
    """How many of so many songs change."""
    wanted = round(songs * cfg.renew.change / 100) if change is None else change
    return max(1, min(songs, wanted)) if songs else 0


# -- which songs go ---------------------------------------------------------------------
@dataclasses.dataclass
class Old:
    """A song of the playlist as it is, that isn't a starting song."""

    entry: Entry
    row: int  # its number in the plan
    server_id: str | None  # None: it isn't in the playlist (it never came, or its file is missing)
    coming: bool = False  # but it may still
    since: float = 0  # first offered in this playlist
    heard: bool = False
    rating: int = 0
    starred: bool = False
    hidden: bool = False  # its artist isn't to be suggested any more

    @property
    def lost(self):
        return self.hidden or (not self.server_id and not self.coming)

    @property
    def by(self):
        return artist_key(first_credited(self.entry.artist))

    def goes(self, luck):
        """The order they make way in: what never came, what they didn't like, then the
        longest there (heard ones before unheard ones); what they like goes last."""
        liked = self.starred or self.rating >= 4
        group = 0 if self.lost else 1 if 0 < self.rating <= 2 else 3 if liked else 2
        return group, self.since, not self.heard, luck


def may_come(plan):
    """The numbers of a plan's songs that aren't there, but weren't given up on either."""
    result = plan["result"] or {}
    return {n for k in ("coming", "uploading", "waiting", "over_limit") for n in result.get(k) or []}


def songs_now(state, which, plan, starts, there):
    """The playlist's songs, without the starting ones: [Old], in order. there: the music
    server's IDs of what's in it now."""
    memory, (user, key) = state.memory, which
    shelf = {s["song_id"]: s for s in memory.shelf(user, key)}
    since = {
        r["song_id"]: r["at"]
        for r in state.all(
            "SELECT rs.song_id, MIN(r.at) AS at FROM runs r JOIN run_songs rs ON rs.run_id = r.id "
            "WHERE r.user = ? AND r.source_key = ? GROUP BY rs.song_id",
            (user, key),
        )
    }
    heard = {
        r["song_id"]
        for r in state.all(
            "SELECT DISTINCT song_id FROM reactions WHERE user = ? AND source_key = ? AND kind = 'played'", (user, key)
        )
    }
    coming, hidden = may_come(plan), state.hidden_artists(user).keys()
    out, numbers = [], memory.songs_of(plan["rows"])
    taken = memory.removed(user, key)
    for r in plan["rows"]:
        e, song = Entry(**r["entry"]), numbers.get(r["n"])
        if title_key(e.title) in {title_key(s.title) for s in starts if credited(s.artist) & credited(e.artist)}:
            continue
        if song in taken:
            continue
        on = shelf.get(song) or {}
        sid = on.get("server_song_id")
        out.append(
            Old(
                e,
                r["n"],
                sid if sid in there else None,
                r["n"] in coming,
                since.get(song, 0),
                song in heard,
                on.get("rating") or 0,
                bool(on.get("starred")),
                bool(credited(e.artist) & hidden),
            )
        )
    return out


def split(olds, keep, seed):
    """(those that stay, those that go), both in the playlist's order."""
    order = sorted(range(len(olds)), key=lambda i: olds[i].goes(radio.luck(seed, ("stay", str(i)))))
    out = [i for i in order if olds[i].lost]
    stay = [i for i in order if not olds[i].lost]
    going = set(out) | set(stay[: max(0, len(stay) - keep)])
    return [o for i, o in enumerate(olds) if i not in going], [o for i, o in enumerate(olds) if i in going]


def merge(olds, stay, new, by):
    """The new songs in the places of those that went, and after them; the others stay
    where they are. by(new song): its artist, to keep one artist's songs apart."""
    staying, left, out = {id(o) for o in stay}, list(new), []

    def fitting(after):
        around = {out[-1][1]} if out else set()
        around |= {after} if after else set()
        i = next((i for i, s in enumerate(left) if by(s) not in around), 0)
        return left.pop(i)

    for i, o in enumerate(olds):
        if id(o) in staying:
            out.append((o, o.by))
        elif left:
            following = next((x.by for x in olds[i + 1 : i + 2] if id(x) in staying), None)
            s = fitting(following)
            out.append((s, by(s)))
    while left:
        s = fitting(None)
        out.append((s, by(s)))
    return [x for x, _ in out]


# -- renewing one -------------------------------------------------------------------------
def renew(cfg, state, trawlerr, server_for, which, *, now=time.time, seed=None):
    """Renew one radio's playlist now; returns its new plan. which: (user name, source key).
    The songs that have to be fetched join as they arrive (follow.py). Raises Running or
    Stopped."""
    with state.only_one("saving {}|{}".format(*which)) as mine:
        if not mine or which in running:
            raise Running("it's being renewed or saved already")
        running.add(which)
        try:
            return _renew(cfg, state, trawlerr, server_for, which, now=now, seed=seed)
        finally:
            running.discard(which)


def _starts_under_way(plan, starts, ids):
    """{number now: number in the plan before} of starting songs that are being fetched."""
    before = {(r["entry"]["artist"], r["entry"]["title"]): r["n"] for r in plan["rows"]} if plan else {}
    coming = may_come(plan) if plan else ()
    numbers = {e.position: before.get((e.artist, e.title)) for e in starts if e.position not in ids}
    return {n: old for n, old in numbers.items() if old in coming}


def _renew(cfg, state, trawlerr, server_for, which, *, now, seed):
    user, key = cfg.user(which[0]), which[1]
    known, r = state.playlist_for(user.name, key), state.radio(user.name, key)
    if not known or not r:
        raise Stopped("it's gone")
    server, recipe = server_for(user), r["recipe"]
    if not server.exists(known["playlist_id"]):
        raise Stopped("the playlist was deleted in the music app")
    seed = random.randrange(10**6) if seed is None else seed
    settings = previews.settings_for(cfg, state, user, recipe.get("settings") or {})
    starts, style = [tuple(s) for s in recipe["starts"]], recipe.get("style") or ""
    listening = bool(recipe.get("listening"))
    if listening:  # from what they've been playing by now
        starts = mix.picks(server, state, user, now=now, seed=seed, before=starts)
    make = previews.maker(cfg, state, trawlerr, server, user, now)
    p = previews.prepare(make, starts, settings, style=style, listening=listening)
    # that may have taken a while: only now, what they did with it and what arrived
    plan = state.latest_applied(user.name, key)
    delivery = ServerPlaylist(server, state, user, now, keep_added=cfg.keep_added(user, plan and plan["source_ref"]))
    delivery.look(key)
    there_now = {e["server_song_id"] for e in server.playlist_entries(known["playlist_id"])}
    if plan and plan["result"].get("tracks_in_playlist") and not there_now:
        raise RuntimeError("the playlist is empty just now, so it's left as it is")
    olds = songs_now(state, which, plan, p.starts, there_now) if plan else []
    station.without_removed(p, state, user, key)
    station.without_hidden(p, state, user)
    # what goes doesn't come straight back, and the listener's own songs are there already
    here = [(o.entry.artist, o.entry.title) for o in olds]
    here += [(a["artist"], a["title"]) for a in state.memory.added_songs(user.name, key)]
    for artist, title in here:
        for who in credited(artist) | {artist_key(first_credited(artist))}:
            p.songs.pop((who, title_key(title)), None)

    room = max(0, settings.length - len(p.homes))  # as draw counts: one song per starting artist
    stay, _ = split(olds, room - share(cfg, r["change"], room), seed)
    kept = collections.Counter(o.by for o in stay)
    new, _ = p.play(settings, seed, kept=kept)
    if len(stay) + len(new) < room:  # not enough others go with it: more of the old ones stay
        stay, _ = split(olds, room - len(new), seed)
    if not new:
        raise RuntimeError("nothing new goes with it, so it's left as it is")
    ref = f"the radio of {previews.said(p.origin, style)}, seed {seed}"
    fresh, there = station.source(p, new, known["name"], ref)
    first = len(p.starts)
    made = {id(s): fresh.entries[first + i] for i, s in enumerate(new)}
    entries, ids = fresh.entries[:first], {n: i for n, i in there.items() if n <= first}
    under_way = _starts_under_way(plan, entries, ids)
    for x in merge(olds, stay, new, lambda s: s.by):
        n, old = len(entries) + 1, isinstance(x, Old)
        e = x.entry if old else made[id(x)]
        song = x.server_id if old else there.get(e.position)
        entries.append(dataclasses.replace(e, position=n))
        if song:
            ids[n] = song
        elif old and x.coming:
            under_way[n] = x.row
    src = dataclasses.replace(fresh, title=known["name"], key=key, entries=entries)
    if not state.playlist_for(user.name, key) or not server.exists(known["playlist_id"]):
        raise Stopped("the playlist was deleted meanwhile")  # it mustn't come back
    done = station.begin(cfg, state, trawlerr, delivery, src, there=ids, user=user)
    if under_way:
        station.carry_on(state, delivery, done, plan, under_way)
    state.keep_recipe(user.name, key, {**recipe, "starts": [[s.artist, s.title] for s in p.origin], "seed": seed})
    station.ask_for_rest(cfg, state, trawlerr, delivery, done)
    log.info("renewed %s for %s: %d songs stay, %d are new to it", known["name"], user.name, len(stay), len(new))
    return state.plan(done["id"])


# -- the schedule ---------------------------------------------------------------------------
def run_due(cfg, trawlerr, state, server_for, *, now=time.time, stop=None):
    """Renew every radio that's due, one after another. A failed one is tried again hourly
    a few times, then waits for its next turn; one whose playlist is gone stops."""
    users = {u.name for u in cfg.users}
    for r in state.radios():
        if stop is not None and stop.is_set():
            return
        if r["user"] not in users or not r["every"]:
            continue
        where = (r["user"], r["source_key"])
        try:
            due = next_run(cfg, r)
            if now() < due:
                continue
            regular = subscriptions.next_run(schedule(cfg, r["every"]), r["last_run"])
            slot = subscriptions.slot(schedule(cfg, r["every"]), r["last_run"], now()) if now() >= regular else None
        except ValueError as e:
            log.warning("the radio %s of %s isn't renewed: %s", *reversed(where), e)
            continue
        at, tries = (r["last_run"], r["tries"]) if slot is None else (slot, 0)
        try:
            renew(cfg, state, trawlerr, server_for, where, now=now)
            state.renewed(*where, at)
        except Running as e:
            log.info("%s: %s", r["source_key"], e)
        except Stopped as e:
            log.info("%s of %s isn't renewed any more: %s", r["source_key"], r["user"], e)
            state.set_renewal(*where, every=None)
        except Exception as e:  # noqa: BLE001 - one radio's trouble shouldn't stop the others
            log.warning("renewing %s for %s failed: %s", r["source_key"], r["user"], e)
            again = now() + RETRY_S if tries < RETRIES else None
            state.renewed(*where, at, said=str(e)[:300], retry_at=again, tries=tries + 1)
