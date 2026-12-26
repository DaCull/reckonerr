"""The import bot: a playlist from elsewhere, as a playlist on the music server.

It's the three shared layers in order: availability (plan), fetching (by policy), and
delivery (the playlist). Unsure tracks can wait in trawlerr's review; `review` answers
them and brings the playlist up to date."""

from . import availability, fetching
from .availability import mmss, ready


def plan(source, trawlerr, progress=lambda i, n, row: None, user=None):
    return availability.resolve(source.entries, trawlerr, progress, user)


def unwanted(p, songs, delivery):
    """The rows whose song the listener took out of this playlist."""
    out = delivery.removed(p["source_key"])
    return {n for n, song in songs.items() if song in out}


UNSCANNED_S = 86400  # a file that's there without a song ID: the music server will come across it


def publish(p, delivery, trawlerr, mapping, *, state, held=(), over_limit=(), coming=(), failed=None, make=False):
    """Read back what each row became and make the playlist match. coming: rows that are
    still to be asked for; failed: {row: why} for ones that couldn't be; make: make the
    playlist even if nothing is in it yet."""
    failed = failed or {}
    rows = p["rows"]
    current = fetching.tracks(mapping, trawlerr) if mapping else {}
    delivery.look(p["source_key"])  # right before it changes: the listener may have been at it
    songs = state.memory.songs_of(rows)
    removed = unwanted(p, songs, delivery)
    offered, fetched, missing, waiting, uploading, blocked, underway = fetching.outcome(
        rows, current, {*held, *over_limit, *removed, *coming, *failed}
    )
    if current and delivery.now() - (p.get("created") or 0) < UNSCANNED_S:
        unscanned = {
            n for n, t in current.items() if t["state"] in ("in_library", "fetched") and not t.get("server_song_id")
        }
        underway += [m["n"] for m in missing if m["n"] in unscanned]
        missing = [m for m in missing if m["n"] not in unscanned]
    missing += [{"n": r["n"], "label": label(r), "why": failed[r["n"]]} for r in rows if r["n"] in failed]
    ids = [song for _, song in offered]
    result = {
        "tracks": mapping,  # row number -> [trawlerr request, track index]
        "tracks_in_playlist": len(ids),
        "fetched": fetched,
        "missing": missing,
        "waiting": waiting,
        "uploading": uploading,  # waiting in an uploader's queue
        "coming": sorted({*coming, *underway} - removed),  # being fetched
        "blocked": blocked,  # left out: blocked for this user
        "skipped": [r["n"] for r in rows if r["skip"]],
        "held_back": list(held),
        "over_limit": list(over_limit),  # not asked for: the download limit was reached
        "removed": sorted(removed),  # the listener took them out of this playlist
        "playlist_id": (p.get("result") or {}).get("playlist_id"),
    }
    # every song is there, but trawlerr couldn't get the music server's IDs for them: that's a
    # hiccup, not an empty playlist
    unfound = any(t["state"] in ("in_library", "fetched") and not t.get("server_song_id") for t in current.values())
    # likewise if songs only wait for the download limit: last week's list stays until then
    if ids or make or (delivery.known(p["source_key"]) and not unfound and not over_limit):  # it follows, even to empty
        note = f"Imported by reckonerr from {p['source_ref']}: {len(ids)} of {len(rows)} tracks."
        if not ids and not result["coming"]:
            note += " None of them are playable right now."
        asked = [(sid, songs[n]) for n, sid in offered]
        result["playlist_id"] = delivery.publish(p["source_key"], p["name"], ids, note, asked)
    return result


def label(row):
    e = row["entry"]
    return f"{e['artist']} - {e['title']}".lower()


def carried(state, trawlerr, p):
    """Tracks of this plan still waiting in the previous run (same user and source),
    for your review or in an uploader's queue: {row: [request, index]}, so they
    aren't asked for twice."""
    prev = state.latest_applied(p["user"], p["source_key"], before=p["id"])
    result = (prev or {}).get("result") or {}
    mapping = result.get("tracks") or {}
    pending = [*(result.get("waiting") or []), *(result.get("uploading") or [])]
    waiting = {str(n): mapping[str(n)] for n in pending if str(n) in mapping}
    if not waiting:
        return {}
    try:
        current = fetching.tracks(waiting, trawlerr)
    except Exception:  # noqa: BLE001 - trawlerr forgot the request: ask again
        return {}
    prev_keys, keys = occurrences(prev["rows"]), occurrences(p["rows"])
    still = {
        prev_keys[n]: waiting[str(n)]
        for n, t in current.items()
        if n in prev_keys and t["state"] in ("awaiting_review", "waiting_for_uploader")
    }
    return {r["n"]: still[keys[r["n"]]] for r in p["rows"] if not ready(r) and keys[r["n"]] in still}


def occurrences(rows):
    """{row: (label, k)}: the k-th time this artist and title appear in the list. The
    same song twice (a live and a studio version, or on purpose) stays two tracks,
    and a re-run of the same list lines them up again."""
    seen, out = {}, {}
    for r in rows:
        key = label(r)
        seen[key] = seen.get(key, 0) + 1
        out[r["n"]] = (key, seen[key])
    return out


def apply(
    p,
    trawlerr,
    delivery,
    state,
    *,
    policy=fetching.FETCH_ALL,
    skip=(),
    progress=lambda st: None,
    settings=None,
    allowance=None,
):
    """Fetch what the plan needs (unsure tracks per policy), then update the playlist.
    Tracks still waiting in the previous run's review are carried over, not asked again.
    allowance: the download limit of an automatic run (None: no limit)."""
    delivery.look(p["source_key"])
    removed = unwanted(p, state.memory.songs_of(p["rows"]), delivery)
    carry = {n: v for n, v in carried(state, trawlerr, p).items() if n not in removed}
    for r in p["rows"]:
        r["skip"] = r["n"] in set(skip) and r["n"] not in carry
    mapping, held, over = fetching.fetch(
        p["rows"], trawlerr, policy, progress, settings=settings, carry=carry, allowance=allowance, leave_out=removed
    )
    result = publish(p, delivery, trawlerr, mapping, state=state, held=held, over_limit=over)
    own = [job for n, (job, _) in mapping.items() if int(n) not in carry]
    result["trawlerr_request"] = own[0] if own else None  # this run's own request, not a carried one
    result["carried"] = sorted(carry)
    keep(p, result, delivery, state)
    return result


def keep(p, result, delivery, state):
    state.mark_applied(p["id"], result, p["rows"])
    state.memory.record(p, result, delivery.now())


def refresh(p, trawlerr, delivery, state):
    """Read back what the plan's tracks became since (a download that arrived, a
    review answered elsewhere) and update the playlist."""
    result = p.get("result") or {}
    held, over = result.get("held_back") or [], result.get("over_limit") or []
    result = {
        **result,
        **publish(p, delivery, trawlerr, result.get("tracks") or {}, state=state, held=held, over_limit=over),
    }
    keep(p, result, delivery, state)
    return result


def review(p, trawlerr, delivery, state, ask, *, progress=lambda st: None):
    """Answer the plan's tracks waiting in trawlerr's review, then update the playlist.
    ask(row, track) returns a trawlerr decision, or None to leave the track waiting."""
    result = p.get("result") or {}
    mapping = result.get("tracks") or {}
    rows = {r["n"]: r for r in p["rows"]}
    current = fetching.tracks(mapping, trawlerr)
    decided = set()
    for n, t in sorted(current.items()):
        if t["state"] != "awaiting_review":
            continue
        decision = ask(rows[n], t)
        if decision:
            job, idx = mapping[str(n)]
            trawlerr.decide(job, idx, decision)
            decided.add(job)
    for job in decided:
        trawlerr.wait(job, progress)
    held, over = result.get("held_back") or [], result.get("over_limit") or []
    result = {**result, **publish(p, delivery, trawlerr, mapping, state=state, held=held, over_limit=over)}
    keep(p, result, delivery, state)
    return result


# -- reports -----------------------------------------------------------------------


def plan_report(p):
    rows = p["rows"]
    counts = {}
    for r in rows:
        key = {"owned": "already yours", "blocked": "blocked for you"}.get(r["status"], f"to fetch ({r['confidence']})")
        counts[key] = counts.get(key, 0) + 1
    lines = [
        f'plan {p["id"]}: "{p["name"]}" for {p["user"]}, {len(rows)} tracks from {p["source_ref"]}',
        "  " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())),
        "",
    ]
    for r in rows:
        e, rec = r["entry"], r.get("recording") or {}
        sure = r["status"] in ("owned", "blocked") or r["confidence"] in ("exact", "good")
        mark = {"owned": "  have ", "blocked": "  no   "}.get(r["status"], "  get  ") if sure else "? get  "
        line = f"{mark}{r['n']:>3}. {e['artist']} - {e['title']} {mmss(e.get('length'))}"
        if rec.get("mbid") and (rec.get("title"), rec.get("artist")) != (e["title"], e["artist"]):
            line += f"  -> {rec.get('artist')} - {rec.get('title')}"
        if rec.get("album"):
            line += f" [{rec['album']}]"
        lines.append(line)
        if r["status"] == "blocked" or (r["status"] != "owned" and r["confidence"] not in ("exact", "good")):
            lines.append(f"            {r['why']}")
    lines += [
        "",
        "Lines marked ? are worth a look. To go ahead:",
        f"  reckonerr import apply {p['id']}                (or --skip 3,7 to leave tracks out)",
    ]
    return "\n".join(lines)


def result_report(p, result):
    parts = [f'"{p["name"]}": {result["tracks_in_playlist"]} of {len(p["rows"])} tracks in the playlist']
    if result["fetched"]:
        parts.append(f"{len(result['fetched'])} fetched")
    if result["skipped"]:
        parts.append(f"{len(result['skipped'])} skipped")
    if result.get("held_back"):
        parts.append(f"{len(result['held_back'])} held back by policy")
    if result.get("over_limit"):
        parts.append(f"{len(result['over_limit'])} over the download limit, for a later run")
    lines = [", ".join(parts)]
    rows = {r["n"]: r for r in p["rows"]}
    if result.get("waiting"):
        lines.append(f"waiting for your review (reckonerr import review {p['id']}):")
        for n in result["waiting"]:
            e = rows[n]["entry"]
            lines.append(f"  {n:>3}. {e['artist']} - {e['title']}: {rows[n]['why']}")
    if result.get("uploading"):
        lines.append(f"waiting in an uploader's queue (reckonerr import refresh {p['id']} adds them once they arrive):")
        for n in result["uploading"]:
            e = rows[n]["entry"]
            lines.append(f"  {n:>3}. {e['artist']} - {e['title']}")
    if result.get("coming"):
        lines.append("on their way (`reckonerr serve` adds them as they arrive):")
        lines += [f"  {n:>3}. {rows[n]['entry']['artist']} - {rows[n]['entry']['title']}" for n in result["coming"]]
    if result.get("blocked"):
        lines.append(f"left out, blocked for {p['user']}:")
        lines += [f"  {m['n']:>3}. {m['label']}" for m in result["blocked"]]
    if result.get("removed"):
        lines.append("left out, you took them out of this playlist (reckonerr removed: to bring one back):")
        lines += [f"  {n:>3}. {rows[n]['entry']['artist']} - {rows[n]['entry']['title']}" for n in result["removed"]]
    if result["missing"]:
        lines.append("not in the playlist:")
        lines += [f"  {m['n']:>3}. {m['label']}: {m['why']}" for m in result["missing"]]
    if result.get("trawlerr_request"):
        lines.append(f"(plan {p['id']}, trawlerr request {result['trawlerr_request']}; either ID works with reckonerr)")
    else:
        lines.append(f"(plan {p['id']})")
    return "\n".join(lines)
