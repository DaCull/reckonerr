"""A radio as a playlist: the songs it picked, handed to the same steps as an import (what's
there already, fetching by policy and within the download limit, the playlist)."""

import logging

from . import __version__, availability, fetching, importer, mix, unsure
from .config import Subscription
from .gather import credited, title_key
from .limits import Allowance
from .sources import MBID, Entry, Source
from .util import norm

log = logging.getLogger("reckonerr")


def name_for(p, style=""):
    if not p.starts:
        return mix.NAME + (f", {style}" if style else "")
    start = p.starts[0]
    return f"{start.artist} - {start.title} radio" + (f", {style}" if style else "")


def key_for(name):
    """A radio's playlist is known by its name: saving under the same one again replaces it."""
    return "radio:" + (norm(name) or name.strip())


def without_removed(p, state, user, key):
    """Leave out what the listener took out of this playlist, so that others get its places."""
    out = {
        (who, title_key(r["title"]))
        for r in state.memory.removals(user.name)
        if r["source_key"] == key
        for who in credited(r["artist"])
    }
    for k, s in list(p.songs.items()):
        if any((who, title_key(s.title)) in out for who in credited(s.artist) | {s.by}):
            del p.songs[k]


def without_hidden(p, state, user):
    """Leave out the artists the listener doesn't want suggested, also as guests."""
    hidden = state.hidden_artists(user.name).keys()
    for k, s in list(p.songs.items()) if hidden else ():
        if (credited(s.artist) | {s.by}) & hidden:
            del p.songs[k]


def source(p, songs, name, ref):
    """(the list as a Source, {position: the music server's ID of a song that's there})"""
    entries, there = [], {}
    for start, song_id in zip(p.starts, p.start_ids, strict=True):
        n = len(entries) + 1
        entries.append(
            Entry(n, start.artist, start.title, start.album, None, start.mbid, start.length, "A starting song")
        )
        there[n] = song_id
    for s in songs:
        n, mbid = len(entries) + 1, s.ids.get("mbid")
        mbid = mbid if mbid and MBID.fullmatch(mbid) else None
        reason = p.reason(s)
        entries.append(Entry(n, s.artist, s.title, s.album, s.ids.get("isrc"), mbid, s.length, reason))
        there[n] = (s.owned or {}).get("server_song_id")
    return Source(name, key_for(name), ref, entries, "radio", __version__), {n: i for n, i in there.items() if i}


def _is_there(row, song_id):
    row.pop("unchecked", None)
    row.update(status="owned", server_song_id=song_id, confidence="exact", why="in the library")


def save(cfg, state, trawlerr, delivery, src, *, there, user, limited=True, checking=lambda i, n, row: None,
         progress=lambda st: None):  # fmt: skip
    """Make the playlist; returns (plan, result). there: the songs the radio found in the
    library, which are used as they are, whatever name trawlerr knows them by."""
    rows = importer.plan(src, trawlerr, checking, user=user.name)
    for r in rows:
        if r["n"] in there and r["status"] != "blocked":
            _is_there(r, there[r["n"]])
    p = state.plan(state.save_plan(user.name, src, src.title, rows))
    allowance = None
    if limited:
        per_run, per_day = cfg.downloads_for_user(user)
        allowance = Allowance(state, user.name, src.key, p["id"], per_run=per_run, per_day=per_day, tool=src.tool)
    result = importer.apply(
        p,
        trawlerr,
        delivery,
        state,
        policy=unsure.policy(cfg, state, user.name, src.key),
        progress=progress,
        settings={**cfg.review_for(), "user": user.name},
        allowance=allowance,
    )
    return p, result


# -- without waiting: the web page's way -----------------------------------------------------------
def _unattended(cfg, user):
    """The settings of a run nobody sits and waits for: a subscription's."""
    sub = Subscription("", user=user.name)
    return cfg.downloads_for(sub), {**cfg.review_for(sub), "user": user.name}


def begin(cfg, state, trawlerr, delivery, src, *, there, user):
    """Make the playlist from the songs that are there, at once; returns its plan. The
    others are asked for by ask_for_rest."""
    known = [e for e in src.entries if e.position in there]
    rows = {r["n"]: r for r in availability.resolve(known, trawlerr, user=user.name)}  # they may be blocked
    for n, r in rows.items():
        if r["status"] != "blocked":
            _is_there(r, there[n])
    later = {
        e.position: availability.classify(e, None) | {"later": True} for e in src.entries if e.position not in there
    }
    everything = [(rows | later)[e.position] for e in src.entries]
    p = state.plan(state.save_plan(user.name, src, src.title, everything))
    result = importer.publish(p, delivery, trawlerr, {}, state=state, coming=list(later), make=True)
    result["asked"] = not later
    importer.keep(p, result, delivery, state)
    return state.plan(p["id"])


def ask_for_rest(cfg, state, trawlerr, delivery, p):
    """Ask trawlerr for the songs of a plan that `begin` left for later, without waiting for
    them: follow.py adds them as they arrive. Asked once, whoever comes first."""
    with state.only_one(f"asking {p['id']}") as mine:
        p = state.plan(p["id"])
        if mine and p and (p["result"] or {}).get("asked") is False:
            _ask_for_rest(cfg, state, trawlerr, delivery, p)


def _ask_for_rest(cfg, state, trawlerr, delivery, p):
    user = cfg.user(p["user"])
    (per_run, per_day), settings = _unattended(cfg, user)
    rows, later = p["rows"], [r for r in p["rows"] if r.get("later")]
    entries, before = [Entry(**r["entry"]) for r in later], p["result"].get("tracks") or {}
    found = {r["n"]: r for r in availability.resolve(entries, trawlerr, user=user.name)}
    p["rows"] = rows = [found.get(r["n"], r) for r in rows]
    removed = importer.unwanted(p, state.memory.songs_of(rows), delivery)
    allowance = Allowance(state, user.name, p["source_key"], p["id"], per_run=per_run, per_day=per_day, tool="radio",
                          now=delivery.now)  # fmt: skip
    mapping, held, over, failed = {}, [], [], {}
    others = {r["n"] for r in rows} - found.keys()
    try:
        mapping, held, over = fetching.fetch(
            rows,
            trawlerr,
            unsure.policy(cfg, state, user.name, p["source_key"]),
            settings=settings,
            allowance=allowance,
            leave_out=removed | others,
            wait=False,
        )
    except Exception as e:  # noqa: BLE001 - said in the playlist's page, song by song
        log.warning("asking trawlerr for the songs of %s failed: %s", p["name"], e)
        why = f"trawlerr couldn't be asked ({type(e).__name__})"
        failed = {r["n"]: why for r in rows if r["n"] in found and not availability.ready(r)}
    if not state.playlist_for(p["user"], p["source_key"]):  # deleted meanwhile: it mustn't come back
        return
    mapping = {n: v for n, v in before.items() if int(n) not in found} | mapping
    result = importer.publish(
        p, delivery, trawlerr, mapping, state=state, held=held, over_limit=over, failed=failed, make=True
    )
    result["trawlerr_request"] = next((job for job, _ in mapping.values()), None)
    result["asked"] = True
    importer.keep(p, result, delivery, state)
    if mapping:
        settle(state, p["id"], result)


def carry_on(state, delivery, p, before, rows):
    """Songs that were under way for the playlist's last plan stay so, without asking for
    them again. rows: {number in p: number in before}."""
    tracks = (before["result"] or {}).get("tracks") or {}
    rows = {n: old for n, old in rows.items() if str(old) in tracks}
    for r in p["rows"]:
        if r["n"] in rows:
            r.pop("later", None)
    state.move_downloads(before["id"], p["id"], {old: n for n, old in rows.items()})
    result = {**p["result"], "tracks": {str(n): tracks[str(old)] for n, old in rows.items()}}
    importer.keep(p, result, delivery, state)


def settle(state, plan_id, result):
    """Songs that turned out to need no download don't count towards the limit."""
    kept = {n for k in ("fetched", "coming", "waiting", "uploading") for n in result.get(k) or []}
    state.give_back_rows(plan_id, [int(n) for n in result.get("tracks") or {} if int(n) not in kept])


def again(state, delivery, p):
    """Put the songs of a plan that weren't found, or were over the limit, back in line for
    ask_for_rest; how many."""
    result = p["result"]
    rows = {m["n"] for m in result.get("missing") or []} | set(result.get("over_limit") or [])
    for r in p["rows"]:
        if r["n"] in rows:
            r["later"] = True
    if rows:
        gone = {
            "missing": [],
            "over_limit": [],
            "asked": False,
            "coming": sorted({*(result.get("coming") or []), *rows}),
        }
        importer.keep(p, {**result, **gone}, delivery, state)
    return len(rows)
