"""Gatherers: tools that ask one service what goes with a starting song. Each gets plain
data and returns plain data (tools.py has the rules):

    {"interface": 1, "matched": "what it took the song to be", or None,
     "artists": [{"name": ..., "hop": 1}],     closest first; hop 2: related to a related one
     "songs": [{"artist": the credit, "by": its first artist, "title", "album", "length",
                "ids": {...},
                "named": its place in what the service plays after the starting song, or None,
                "place": its place among that artist's best known songs, or None, "of": how many}],
     "notes": ["what went wrong or was left out"]}"""

import re
import threading
import time
import unicodedata
import urllib.parse

from .util import http_json, norm

DEEZER = "https://api.deezer.com"
MUSICBRAINZ = "https://musicbrainz.org/ws/2"
PAUSE_S = {"musicbrainz.org": 1.2, "api.listenbrainz.org": 0.4, "api.deezer.com": 0.12}
RELATED, KNOWN, SECOND = 20, 25, 5  # related artists; best known songs of each; how many are followed on
BROKEN = 3  # this many failures of a service in a row, and it's left alone
_turn, _last = threading.Lock(), {}


class NotFound(Exception):
    """The service doesn't have the song or its artist."""


def ask(url, params=None, **kw):
    """A polite request: spaced out per service."""
    host = urllib.parse.urlsplit(url).hostname
    with _turn:
        at = max(time.monotonic(), _last.get(host, 0) + PAUSE_S.get(host, 0.25))
        _last[host] = at
    time.sleep(max(0, at - time.monotonic()))
    return http_json(kw.pop("method", "GET"), url, params=params, timeout=30, **kw)


# -- names, as different services write them ---------------------------------------------
def artist_key(name):
    text = norm(name)
    return text.removeprefix("the ") or text


def credited(credit):
    """The artists in a credit, as keys: "A & B" is also A, and B."""
    parts = re.split(r"\s*(?:&|,|;|/|•|\band\b|\bfeat\b\.?|\bft\b\.?|\bwith\b|\bx\b)\s*", credit or "", flags=re.I)
    return {artist_key(credit), *(artist_key(p) for p in parts)} - {""}


EXTRA = re.compile(
    r"\s*[(\[][^)\]]*\b(?:feat|ft|featuring|with|remaster(?:ed)?|mono|stereo|album version|single version|"
    r"original mix|explicit|bonus track|deluxe)\b[^)\]]*[)\]]"
    r"|\s+-\s+[^-]*\b(?:remaster(?:ed)?|mono|stereo|album version|single version|bonus track)\b.*$"
    r"|\s+\b(?:feat|ft)\b\.?\s.*$",
    re.I,
)


def title_key(title):
    """A title without what doesn't make it another recording: guests, remasters."""
    text = unicodedata.normalize("NFKC", title or "")
    return norm(EXTRA.sub("", text)) or norm(text)


def is_it(artist, title, credit, found):
    want, got = title_key(title), title_key(found)
    return bool(want) and got == want and bool(credited(artist) & credited(credit))


def song(credit, title, *, by=None, album=None, length=None, named=None, place=None, of=None, **ids):
    ids = {k: v for k, v in ids.items() if v}
    return {"artist": credit, "by": by or credit, "title": title, "album": album, "length": length, "ids": ids,
            "named": named, "place": place, "of": of}  # fmt: skip


def answer(matched, artists, songs, notes=()):
    return {"interface": 1, "matched": matched, "artists": artists, "songs": songs, "notes": list(notes)}


class Several:
    """Many small requests, a few of which may fail; a service that keeps failing isn't
    pestered on."""

    def __init__(self, what):
        self.what, self.failed, self.in_a_row, self.last = what, 0, 0, None

    def get(self, call, *args, **kw):
        if self.in_a_row >= BROKEN:
            self.failed += 1
            return None
        try:
            out = call(*args, **kw)
            self.in_a_row = 0
            return out
        except Exception as e:  # noqa: BLE001 - one of many
            self.failed, self.in_a_row, self.last = self.failed + 1, self.in_a_row + 1, e
            return None

    def notes(self):
        return [f"{self.failed} {self.what} couldn't be read ({type(self.last).__name__})"] if self.failed else []


# -- Deezer ------------------------------------------------------------------------------------
def _deezer(path, **q):
    for tries in range(3):
        data = ask(f"{DEEZER}/{path}", q) or {}
        error = data.get("error") if isinstance(data, dict) else {"message": "no answer"}
        if not error:
            return data.get("data") or []
        if error.get("code") != 4 or tries == 2:  # 4: too many requests, said with a 200
            raise ValueError(f"Deezer: {error.get('message') or error.get('type')}")
        time.sleep(5)
    return []


def deezer(request):
    """Its related artists, and each one's best known songs."""
    artist, title = request["artist"], request["title"]
    quoted = f'artist:"{artist}" track:"{title}"'.replace("\\", "")
    start = None
    for q in (quoted, f"{artist} {title}"):
        start = next(
            (t for t in _deezer("search", q=q, limit=25) if is_it(artist, title, t["artist"]["name"], t["title"])), None
        )
        if start:
            break
    who = start["artist"] if start else None
    if not who:
        found = _deezer("search/artist", q=artist, limit=10)
        who = next((a for a in found if artist_key(a["name"]) == artist_key(artist)), None)
        if not who:
            raise NotFound
    matched = f"{who['name']} - {start['title']}" if start else f"{who['name']} (the artist only)"
    related = _deezer(f"artist/{who['id']}/related", limit=RELATED)
    artists = [{"name": a["name"], "hop": 1} for a in related]
    everyone, second = [who, *related], Several("lists of related artists")
    if request["depth"] > 1:
        seen = {a["id"] for a in everyone}
        for near in related[:SECOND]:
            for a in second.get(_deezer, f"artist/{near['id']}/related", limit=RELATED) or []:
                if a["id"] not in seen:
                    seen.add(a["id"])
                    everyone.append(a)
                    artists.append({"name": a["name"], "hop": 2})
    songs, tops = [], Several("artists' songs")
    for a in everyone:
        rows = tops.get(_deezer, f"artist/{a['id']}/top", limit=KNOWN) or []
        songs += [
            song(t["artist"]["name"], t["title"], by=a["name"], album=(t.get("album") or {}).get("title"),
                 length=t.get("duration"), place=i, of=len(rows))
            for i, t in enumerate(rows)
        ]  # fmt: skip
    return answer(matched, artists, songs, second.notes() + tops.notes())


# -- YouTube Music -----------------------------------------------------------------------------
def youtube(request):
    """What it plays after the starting song, and its related artists."""
    try:
        from ytmusicapi import YTMusic
    except ImportError:
        raise RuntimeError("ytmusicapi isn't installed") from None

    artist, title = request["artist"], request["title"]
    yt = YTMusic()

    def credit(t):
        return ", ".join(a.get("name") or "" for a in t.get("artists") or [])

    def fits(t):
        whole = norm(f"{credit(t)} {t.get('title')}")  # a video's title often has the artist in it
        by_words = norm(artist) in whole and title_key(title) in whole
        return t.get("videoId") and (is_it(artist, title, credit(t), t.get("title")) or by_words)

    hit = None
    for kind in ("songs", "videos"):
        hit = hit or next((t for t in yt.search(f"{artist} {title}", filter=kind, limit=20) if fits(t)), None)
    if not hit:
        raise NotFound
    tracks = yt.get_watch_playlist(videoId=hit["videoId"], radio=True, limit=50).get("tracks") or []
    songs, order = [], []
    for i, t in enumerate(tracks):
        lead = ((t.get("artists") or [{}])[0].get("name") or "").strip()
        if not lead or not t.get("title") or t.get("videoId") == hit["videoId"]:
            continue
        order.append(lead)
        songs.append(song(credit(t), t["title"], by=lead, album=(t.get("album") or {}).get("name"),
                          length=_seconds(t.get("length")), named=i))  # fmt: skip
    extra = Several("lists of related artists")
    page = next((a["id"] for a in hit.get("artists") or [] if a.get("id")), None)
    found = (extra.get(yt.get_artist, page) if page else None) or {}
    related = [r["title"] for r in (found.get("related") or {}).get("results") or [] if r.get("title")]
    known = (found.get("songs") or {}).get("results") or []
    songs += [
        song(
            credit(t) or artist, t["title"], by=artist, album=(t.get("album") or {}).get("name"), place=i, of=len(known)
        )
        for i, t in enumerate(known)
        if t.get("title")
    ]
    # an artist's place is the better of the two: in the list, or first heard after the song
    best = {}
    for names in (related, list(dict.fromkeys(order))):
        for i, name in enumerate(names):
            key = artist_key(name)
            if key not in best or i < best[key][0]:
                best[key] = (i, name)
    ranked = sorted(best.values(), key=lambda b: b[0])
    return answer(f"{credit(hit)} - {hit['title']}", [{"name": n, "hop": 1} for _, n in ranked], songs, extra.notes())


def _seconds(text):
    parts = str(text or "").split(":")
    if not all(p.isdigit() for p in parts) or len(parts) > 3:
        return None
    out = 0
    for p in parts:
        out = out * 60 + int(p)
    return out or None


# -- ListenBrainz ------------------------------------------------------------------------------
def listenbrainz(request):
    """Artists its listeners play alongside, and their most played songs."""
    base = request["listenbrainz_url"].rstrip("/") + "/1"
    headers = {"Authorization": f"Token {request['listenbrainz_token']}"} if request["listenbrainz_token"] else {}

    def about(mbids):
        body = {"recording_mbids": mbids, "inc": "artist"}
        return ask(f"{base}/metadata/recording/", method="POST", headers=headers, body=body) or {}

    who, name = None, request["artist"]
    if request.get("mbid"):
        by = ((about([request["mbid"]]).get(request["mbid"]) or {}).get("artist") or {}).get("artists") or []
        if by:
            who, name = by[0].get("artist_mbid"), by[0].get("name") or name
    if not who:
        quoted = request["artist"].replace('"', " ").replace("\\", " ")
        found = ask(f"{MUSICBRAINZ}/artist", {"query": f'artist:"{quoted}"', "fmt": "json", "limit": 10}) or {}
        same = [a for a in found.get("artists") or [] if artist_key(a.get("name")) == artist_key(request["artist"])]
        if not same:
            raise NotFound
        who = same[0]["id"]
    artists, rows, seen = [], [], {who}
    modes = ("easy", "medium") if request["depth"] == 1 else ("easy", "medium", "hard")
    for mode in modes:  # from its closest artists to further ones; within one, no order is promised
        q = {"mode": mode, "max_similar_artists": 12, "max_recordings_per_artist": 8, "pop_begin": 0, "pop_end": 100}
        data = ask(f"{base}/lb-radio/artist/{who}", q, headers=headers) or {}
        for mbid, listed in data.items():
            items = [r for r in listed if r.get("recording_mbid")] if isinstance(listed, list) else []
            if not items or (mbid in seen and mbid != who) or (mbid == who and mode != "easy"):
                continue
            seen.add(mbid)
            lead = name if mbid == who else items[0].get("similar_artist_name")
            items.sort(key=lambda r: -(r.get("total_listen_count") or 0))
            rows += [(lead, r["recording_mbid"], i, len(items)) for i, r in enumerate(items)]
            if lead and mbid != who:
                artists.append({"name": lead, "hop": 2 if mode == "hard" else 1})
    if not artists:
        return answer(f"{name} (the artist)", [], [], ["it lists no similar artists"])
    known, several = {}, Several("groups of song titles")
    for i in range(0, len(rows), 50):
        known.update(several.get(about, [r[1] for r in rows[i : i + 50]]) or {})
    songs = []
    for lead, mbid, place, of in rows:
        m = known.get(mbid) or {}
        rec, credit = m.get("recording") or {}, (m.get("artist") or {}).get("name")
        if rec.get("name") and (credit or lead):
            length = rec["length"] / 1000 if isinstance(rec.get("length"), (int, float)) else None
            songs.append(
                song(credit or lead, rec["name"], by=lead or credit, length=length, place=place, of=of, mbid=mbid)
            )
    return answer(f"{name} (the artist)", artists, songs, several.notes())
