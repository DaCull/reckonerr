"""Fetching layer: ask trawlerr for what isn't playable yet, by policy, and read back
what each wanted track became."""

from types import MappingProxyType

from .availability import CONFIDENCES, ready

PER_REQUEST = 500  # songs: trawlerr takes no more at once
ACTIONS = ("fetch", "review", "skip")
# an approved plan: fetch everything not skipped (read-only: it's every caller's default)
FETCH_ALL = MappingProxyType(dict.fromkeys(CONFIDENCES, "fetch"))


def track_request(row, review=False):
    """What to ask trawlerr for: the exact recording when known, else the names."""
    rec, e = row.get("recording") or {}, row["entry"]
    if rec.get("mbid"):
        req = {"mbid": rec["mbid"]}
    else:
        req = {"artist": e["artist"], "title": e["title"]}
        for k in ("album", "length", "isrc"):
            if e.get(k):
                req[k] = e[k]
    if review:
        req["review"] = True
    return req


def action_for(row, policy):
    if row["skip"] or ready(row) or row["status"] == "blocked":
        return None
    return policy.get(row["confidence"], "review")


def fetch(rows, trawlerr, policy, progress=lambda st: None, *, settings=None, carry=None, allowance=None, leave_out=(),
          wait=True):  # fmt: skip
    """Ask trawlerr for every row that needs fetching or review. Returns the
    mapping row number -> [request id, track index], rows the policy skipped, and rows
    over the download limit (allowance; None: no limit).
    carry: rows still waiting in an earlier run's review ({row: [request, index]}),
    which aren't asked for again.
    leave_out: rows the listener doesn't want, which aren't asked for at all.
    wait=False: come back as soon as they're asked for (follow.py sees to the rest)."""
    carry = carry or {}
    send, skipped = [], []
    for r in rows:
        if r["n"] in carry or r["n"] in leave_out:
            continue
        act = action_for(r, policy)
        if act == "skip":
            skipped.append(r["n"])
        elif act in ("fetch", "review"):
            send.append((r, act == "review"))
    mapping = {str(n): list(v) for n, v in carry.items()}
    over = []
    if allowance:
        # songs that are there but have no song ID yet cost no download
        fits = allowance.take([r for r, _ in send if r["status"] == "fetch"])
        over = [r for r, _ in send if r["status"] == "fetch" and r["n"] not in fits]
        if any(r.get("unchecked") for r in over):
            # they may be in the library: leaving them out would take them off the playlist
            allowance.give_back()
            raise RuntimeError("some songs couldn't be checked with trawlerr, and the download limit is reached")
        over = [r["n"] for r in over]
        send = [(r, review) for r, review in send if r["n"] not in over]
    if not send:
        return mapping, skipped, over
    asked = []  # (request ID, its rows)
    for i in range(0, len(send), PER_REQUEST):
        some = send[i : i + PER_REQUEST]
        try:
            job_id = trawlerr.request([track_request(r, review) for r, review in some], settings=settings)
        except Exception as e:
            if allowance and not asked:  # else some are on their way, and stay counted
                allowance.not_sent(e)
            raise
        asked.append((job_id, [r["n"] for r, _ in some]))
    states = {}
    for job_id, rows_ in asked:
        mapping.update({str(n): [job_id, i] for i, n in enumerate(rows_)})
        if wait:
            final = trawlerr.wait(job_id, progress)
            states |= {n: t["state"] for n, t in zip(rows_, final["tracks"], strict=False)}
    if allowance and wait:
        allowance.settle(states)
    return mapping, skipped, over


def tracks(mapping, trawlerr):
    """trawlerr's current status for each mapped row: {row number: track}."""
    statuses, out = {}, {}
    for n, (job, idx) in mapping.items():
        if job not in statuses:
            statuses[job] = trawlerr.status(job)
        found = statuses[job]["tracks"]
        out[int(n)] = (
            found[idx]
            if isinstance(idx, int) and 0 <= idx < len(found)
            else {"state": "unknown", "reason": "trawlerr no longer has this track"}
        )
    return out


def outcome(rows, current, left_out=()):
    """Songs in source order (row number, server song ID), plus what was fetched, is missing, waits for your
    review, waits in an uploader's queue, is blocked for the user, or is still being fetched."""
    ids, fetched, missing, waiting, uploading, blocked, coming = [], [], [], [], [], [], []
    for r in rows:
        if r["skip"] or r["n"] in left_out:
            continue
        t = current.get(r["n"])
        if r["status"] == "blocked" or (t and t["state"] == "blocked"):
            why = (t or {}).get("reason") or r["why"]
            blocked.append({"n": r["n"], "label": f"{r['entry']['artist']} - {r['entry']['title']}", "why": why})
            continue
        song = r.get("server_song_id") if t is None else t.get("server_song_id")
        if song:
            ids.append((r["n"], song))
            if t and t["state"] == "fetched":
                fetched.append(r["n"])
        elif t and t["state"] == "awaiting_review":
            waiting.append(r["n"])
        elif t and t["state"] == "waiting_for_uploader":
            uploading.append(r["n"])
        elif t and t["state"] in ("queued", "working"):
            coming.append(r["n"])
        else:
            why = (t or {}).get("reason") or (t or {}).get("state") or "no song ID from the music server"
            missing.append({"n": r["n"], "label": f"{r['entry']['artist']} - {r['entry']['title']}", "why": why})
    return ids, fetched, missing, waiting, uploading, blocked, coming
