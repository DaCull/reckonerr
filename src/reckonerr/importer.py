"""Playlist import: plan (work out every track, download nothing), then apply
(fetch what's missing through trawlerr, then build or update the Navidrome playlist)."""

import time
from dataclasses import asdict

from .sources import Entry

LENGTH_OK_S = 3.0  # trawlerr's own duration tolerance
LENGTH_FAR_S = 10.0


def mmss(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}" if seconds else "?:??"


def classify(entry, found):
    """A plan row for one entry from trawlerr's library check."""
    rec = (found or {}).get("recording") or {}
    row = {
        "n": entry.position,
        "entry": asdict(entry),
        "recording": rec or None,
        "navidrome_id": (found or {}).get("navidrome_id"),
        "skip": False,
    }
    how = rec.get("identified_by")
    if rec.get("mbid") and how in ("mbid", "isrc"):
        confidence, why = "exact", f"by {how.upper() if how == 'isrc' else 'MusicBrainz ID'}"
    elif rec.get("mbid"):
        diff = abs(entry.length - rec["length"]) if entry.length and rec.get("length") else None
        if diff is None:
            confidence, why = "likely", "by name"
        elif diff <= LENGTH_OK_S:
            confidence, why = "good", "by name, length matches"
        elif diff <= LENGTH_FAR_S:
            confidence, why = "likely", f"by name, length {mmss(rec['length'])} vs {mmss(entry.length)}"
        else:
            confidence, why = "doubtful", f"by name, length {mmss(rec['length'])} vs {mmss(entry.length)}"
        if rec.get("version") and rec["version"].lower() not in entry.title.lower():
            confidence, why = "doubtful", f"MusicBrainz's match is a {rec['version']} version"
    else:
        confidence, why = "name only", "not identified on MusicBrainz; trawlerr will search by name"
    owned = bool((found or {}).get("in_library"))
    row.update(status="owned" if owned else "fetch", confidence=confidence, why=why)
    return row


def plan(source, trawlerr, progress=lambda i, n, row: None):
    rows = []
    for i, entry in enumerate(source.entries, 1):
        try:
            row = classify(entry, trawlerr.check(entry))
        except Exception as e:  # noqa: BLE001 - one bad row shouldn't sink the plan
            row = {
                "n": entry.position,
                "entry": asdict(entry),
                "recording": None,
                "navidrome_id": None,
                "skip": False,
                "status": "fetch",
                "confidence": "name only",
                "why": f"couldn't check ({type(e).__name__}: {e}); trawlerr will search by name",
            }
        rows.append(row)
        progress(i, len(source.entries), row)
    return rows


def track_request(row):
    """What to ask trawlerr for: the exact recording when known, else the names."""
    rec, e = row.get("recording") or {}, row["entry"]
    if rec.get("mbid"):
        return {"mbid": rec["mbid"]}
    req = {"artist": e["artist"], "title": e["title"]}
    for k in ("album", "length", "isrc"):
        if e.get(k):
            req[k] = e[k]
    return req


def apply(p, trawlerr, navidrome, state, user, *, skip=(), progress=lambda st: None, now=time.time):
    """Fetch what the plan needs, then create or update the user's playlist."""
    rows = p["rows"]
    for r in rows:
        r["skip"] = r["n"] in set(skip)
    send = [r for r in rows if not r["skip"] and not (r["status"] == "owned" and r.get("navidrome_id"))]
    job_id, results = None, {}
    if send:
        job_id = trawlerr.request([track_request(r) for r in send])
        st = trawlerr.wait(job_id, progress)
        for r, t in zip(send, st["tracks"], strict=True):
            results[r["n"]] = t
    ids, fetched, missing = [], [], []
    for r in rows:
        if r["skip"]:
            continue
        t = results.get(r["n"])
        song = r.get("navidrome_id") if t is None else t.get("navidrome_id")
        if song:
            ids.append(song)
            if t and t["state"] == "fetched":
                fetched.append(r["n"])
        else:
            why = (t or {}).get("reason") or (t or {}).get("state") or "no Navidrome ID"
            missing.append({"n": r["n"], "label": Entry(**r["entry"]).label, "why": why})
    result = {
        "trawlerr_request": job_id,
        "tracks_in_playlist": len(ids),
        "fetched": fetched,
        "missing": missing,
        "skipped": [r["n"] for r in rows if r["skip"]],
        "playlist_id": None,
    }
    if ids:
        known = state.playlist_for(user.name, p["source_key"])
        if known and navidrome.exists(known["playlist_id"]):
            playlist_id = navidrome.replace(known["playlist_id"], ids)
        else:
            playlist_id = navidrome.create(p["name"], ids)
        stamp = time.strftime("%Y-%m-%d", time.localtime(now()))
        navidrome.describe(
            playlist_id,
            f"Imported by reckonerr from {p['source_ref']} on {stamp}: {len(ids)} of {len(rows)} tracks.",
        )
        state.remember_playlist(user.name, p["source_key"], playlist_id, p["name"])
        result["playlist_id"] = playlist_id
    state.mark_applied(p["id"], result)
    return result


def plan_report(p):
    rows = p["rows"]
    counts = {}
    for r in rows:
        key = "already yours" if r["status"] == "owned" else f"to fetch ({r['confidence']})"
        counts[key] = counts.get(key, 0) + 1
    lines = [
        f'plan {p["id"]}: "{p["name"]}" for {p["user"]}, {len(rows)} tracks from {p["source_ref"]}',
        "  " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())),
        "",
    ]
    for r in rows:
        e, rec = r["entry"], r.get("recording") or {}
        mark = (
            "  have "
            if r["status"] == "owned"
            else {"exact": "  get  ", "good": "  get  "}.get(r["confidence"], "? get  ")
        )
        line = f"{mark}{r['n']:>3}. {e['artist']} - {e['title']} {mmss(e.get('length'))}"
        if rec.get("mbid") and (rec.get("title"), rec.get("artist")) != (e["title"], e["artist"]):
            line += f"  -> {rec.get('artist')} - {rec.get('title')}"
        if rec.get("album"):
            line += f" [{rec['album']}]"
        lines.append(line)
        if r["status"] != "owned" and r["confidence"] not in ("exact", "good"):
            lines.append(f"            {r['why']}")
    lines += [
        "",
        "Lines marked ? are worth a look. To go ahead:",
        f"  reckonerr import apply {p['id']}                (or --skip 3,7 to leave tracks out)",
    ]
    return "\n".join(lines)


def result_report(p, result):
    lines = [
        f'"{p["name"]}": {result["tracks_in_playlist"]} of {len(p["rows"])} tracks in the playlist'
        + (f", {len(result['fetched'])} fetched" if result["fetched"] else "")
        + (f", {len(result['skipped'])} skipped" if result["skipped"] else "")
    ]
    if result["missing"]:
        lines.append("not in the playlist:")
        lines += [f"  {m['n']:>3}. {m['label']}: {m['why']}" for m in result["missing"]]
    if result["trawlerr_request"]:
        lines.append(f"(trawlerr request {result['trawlerr_request']})")
    return "\n".join(lines)
