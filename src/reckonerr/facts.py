"""The year a song came out, and its genres, for a radio with limits on those. MusicBrainz's
own data, which ListenBrainz gives for hundreds of songs at once; for songs in the library
also what the music server says. What was found out is kept, as it hardly ever changes."""

import time

from . import gather
from .gather import first_credited
from .util import norm

LABS = "https://labs.api.listenbrainz.org"
PER_LOOKUP, PER_ANSWER = 50, 250  # songs in one request: names to IDs, and what's known about those
KEEP_S, UNKNOWN_S = 180 * 86400, 14 * 86400  # an unknown song may be added to MusicBrainz meanwhile
OLDEST = 1860
FAINT = 0.2  # a genre with fewer votes than this, next to the most voted one, isn't used


def limited(settings):
    return bool(settings.from_year or settings.to_year or settings.genres)


# -- what's asked for ------------------------------------------------------------------------
def words(text):
    """("punk, -hard rock") -> (the genres wanted, those not), each as a tuple of words."""
    wanted, not_ = [], []
    for part in (text or "").split(","):
        away = part.strip().startswith(("-", "\u2013", "\u2212"))
        if found := tuple(norm(part).split()):
            (not_ if away else wanted).append(found)
    return wanted, not_


def _has(genre, wanted):
    """Is "punk rock" a "punk"? Whole words, side by side."""
    have = tuple(norm(genre).split())
    return any(have[i : i + len(wanted)] == wanted for i in range(len(have) - len(wanted) + 1))


def fits(song, settings):
    """(whether a song is within the limits, whether it's out because too little is known)"""
    if settings.from_year or settings.to_year:
        if not song.year:
            return False, True
        if not (settings.from_year or 0) <= song.year <= (settings.to_year or 9999):
            return False, False
    wanted, not_ = words(settings.genres)
    if wanted and not song.genres:
        return False, True
    if wanted and not any(_has(g, w) for g in song.genres for w in wanted):
        return False, False
    return not any(_has(g, w) for g in song.genres for w in not_), False


# -- finding out -----------------------------------------------------------------------------
def learn(cfg, state, user, songs, *, now=time.time):
    """Fill in year and genres of these radio.Songs ({key: Song}); returns [notes]."""
    known = state.facts({"|".join(k) for k in songs}, now() - KEEP_S, now() - UNKNOWN_S)
    # a song that's only here because it's in the library needs nobody else, if that knows
    ask = {k: s for k, s in songs.items() if "|".join(k) not in known and not _enough(s)}
    notes, failed = [], gather.Several("requests about years and genres")
    if ask:
        found, unanswered = _ask(cfg, user, ask, failed)
        fresh = {"|".join(k): found.get(k, (None, [])) for k in ask if k not in unanswered}
        state.keep_facts(fresh, now())
        known |= fresh
        notes = failed.notes()
    this_year = time.gmtime(now()).tm_year
    for key, s in songs.items():
        year, genres = known.get("|".join(key), (None, []))
        there = s.owned or {}
        # a reissue has a later year than the song: the earliest one is the best guess
        years = [y for y in (year, there.get("year")) if y and OLDEST <= y <= this_year + 1]
        s.year = min(years, default=None)
        s.genres = list(dict.fromkeys([*genres, *(there.get("genres") or [])]))
    return notes


def _enough(s):
    there, spoken_of = s.owned or {}, s.named or s.echoes or s.known is not None
    return not spoken_of and there.get("year") and there.get("genres")


def _ask(cfg, user, songs, failed):
    """({key: (year, [genres])}, the keys nobody answered about)"""
    base, token = cfg.listenbrainz.url.rstrip("/") + "/1", user.listenbrainz_token
    headers = {"Authorization": f"Token {token}"} if token else {}

    def lookup(some):
        """MusicBrainz's IDs for [(key, artist, title)]: {key: ID}."""
        if token:
            body = {"recordings": [{"artist_name": a, "recording_name": t} for _, a, t in some]}
            rows = gather.ask(f"{base}/metadata/lookup/", method="POST", headers=headers, body=body)
        else:  # the same data, without an account
            body = [{"artist_credit_name": a, "recording_name": t} for _, a, t in some]
            rows = gather.ask(f"{LABS}/acr-lookup/json", method="POST", body=body)
        out = {}
        for r in rows if isinstance(rows, list) else []:
            n = r.get("index") if isinstance(r, dict) else None
            if isinstance(n, int) and 0 <= n < len(some) and r.get("recording_mbid"):
                out[some[n][0]] = r["recording_mbid"]
        return out

    def about(some):
        body = {"recording_mbids": some, "inc": "release tag"}
        found = gather.ask(f"{base}/metadata/recording/", method="POST", headers=headers, body=body)
        return found if isinstance(found, dict) else {}

    ids, unanswered, tried = {}, set(), set()
    for artist_of in (lambda s: s.artist, lambda s: first_credited(s.artist)):
        # with all of its artists first, then by the first one alone
        left = [(k, artist_of(s)[:120], plain(s.title)[:120]) for k, s in songs.items() if k not in ids]
        left = [x for x in left if x[1] and x[2] and x not in tried]
        tried |= set(left)
        batches = [left[i : i + PER_LOOKUP] for i in range(0, len(left), PER_LOOKUP)]
        for batch, got in zip(batches, failed.map(lookup, batches), strict=True):
            if got is None:
                unanswered |= {k for k, _, _ in batch}
            else:
                ids |= got
    wanted = list(dict.fromkeys(ids.values()))
    batches = [wanted[i : i + PER_ANSWER] for i in range(0, len(wanted), PER_ANSWER)]
    data, lost = {}, set()
    for batch, got in zip(batches, failed.map(about, batches), strict=True):
        if got is None:
            lost |= set(batch)
        else:
            data |= got
    unanswered = {k for k in unanswered if k not in ids} | {k for k, i in ids.items() if i in lost}
    return {k: _read(data[i]) for k, i in ids.items() if isinstance(data.get(i), dict)}, unanswered


def plain(title):
    """A title without what a shop adds to it: remasters, guests."""
    return gather.EXTRA.sub("", title or "").strip() or title or ""


def _read(d):
    year = (d.get("release") or {}).get("year")
    genres = []
    for kind in ("recording", "release_group", "artist"):
        rows = [t for t in (d.get("tag") or {}).get(kind) or [] if t.get("tag") and (t.get("count") or 0) > 0]
        most = max((t["count"] for t in rows), default=0)
        genres += [t["tag"] for t in sorted(rows, key=lambda t: -t["count"]) if t["count"] >= FAINT * most]
    return year if isinstance(year, int) else None, list(dict.fromkeys(genres))[:20]
