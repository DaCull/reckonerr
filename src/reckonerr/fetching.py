"""Fetching layer: ask trawlerr for what isn't playable yet, by policy, and read back
what each wanted track became."""

from types import MappingProxyType

from .availability import CONFIDENCES, ready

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


def fetch(rows, trawlerr, policy, progress=lambda st: None, *, settings=None, carry=None):
    """One trawlerr request for every row that needs fetching or review. Returns the
    mapping row number -> [request id, track index], and rows the policy skipped.
    carry: rows still waiting in an earlier run's review ({row: [request, index]}),
    which aren't asked for again."""
    carry = carry or {}
    send, skipped = [], []
    for r in rows:
        if r["n"] in carry:
            continue
        act = action_for(r, policy)
        if act == "skip":
            skipped.append(r["n"])
        elif act in ("fetch", "review"):
            send.append((r, act == "review"))
    mapping = {str(n): list(v) for n, v in carry.items()}
    if not send:
        return mapping, skipped
    job_id = trawlerr.request([track_request(r, review) for r, review in send], settings=settings)
    trawlerr.wait(job_id, progress)
    mapping.update({str(r["n"]): [job_id, i] for i, (r, _) in enumerate(send)})
    return mapping, skipped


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


def outcome(rows, current, skipped_by_policy=()):
    """Song IDs in source order, plus what was fetched, is missing, waits for your
    review, waits in an uploader's queue, or is blocked for the user."""
    ids, fetched, missing, waiting, uploading, blocked = [], [], [], [], [], []
    for r in rows:
        if r["skip"] or r["n"] in skipped_by_policy:
            continue
        t = current.get(r["n"])
        if r["status"] == "blocked" or (t and t["state"] == "blocked"):
            why = (t or {}).get("reason") or r["why"]
            blocked.append({"n": r["n"], "label": f"{r['entry']['artist']} - {r['entry']['title']}", "why": why})
            continue
        song = r.get("navidrome_id") if t is None else t.get("navidrome_id")
        if song:
            ids.append(song)
            if t and t["state"] == "fetched":
                fetched.append(r["n"])
        elif t and t["state"] == "awaiting_review":
            waiting.append(r["n"])
        elif t and t["state"] == "waiting_for_uploader":
            uploading.append(r["n"])
        else:
            why = (t or {}).get("reason") or (t or {}).get("state") or "no Navidrome ID"
            missing.append({"n": r["n"], "label": f"{r['entry']['artist']} - {r['entry']['title']}", "why": why})
    return ids, fetched, missing, waiting, uploading, blocked
