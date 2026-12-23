"""Availability layer, shared by every bot: which recording a wanted track is, whether
it's already playable, and how sure the match is. Downloads nothing."""

from dataclasses import asdict

LENGTH_OK_S = 3.0  # trawlerr's own duration tolerance
LENGTH_FAR_S = 10.0
CONFIDENCES = ("exact", "good", "likely", "doubtful", "name only")


def mmss(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}" if seconds else "?:??"


def classify(entry, found):
    """A row for one wanted track from trawlerr's library check."""
    rec = (found or {}).get("recording") or {}
    row = {
        "n": entry.position,
        "entry": asdict(entry),
        "recording": rec or None,
        "server_song_id": (found or {}).get("server_song_id"),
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
    if (found or {}).get("blocked"):  # left out of this user's playlists, even if someone keeps it
        row.update(status="blocked", server_song_id=None, why=found.get("blocked_reason") or "blocked")
    return row


def resolve(entries, trawlerr, progress=lambda i, n, row: None, user=None):
    """Rows for a list of wanted tracks, in order (for `user`: their blocks apply)."""
    rows = []
    for i, entry in enumerate(entries, 1):
        try:
            row = classify(entry, trawlerr.check(entry, user) if user else trawlerr.check(entry))
        except Exception as e:  # noqa: BLE001 - one bad row shouldn't sink the rest
            row = {
                "n": entry.position,
                "entry": asdict(entry),
                "recording": None,
                "server_song_id": None,
                "skip": False,
                "unchecked": True,  # it may well be there already
                "status": "fetch",
                "confidence": "name only",
                "why": f"couldn't check ({type(e).__name__}: {e}); trawlerr will search by name",
            }
        rows.append(row)
        progress(i, len(entries), row)
    return rows


def ready(row):
    """Already playable: owned, with the music server's ID for it."""
    return row["status"] == "owned" and bool(row.get("server_song_id"))
