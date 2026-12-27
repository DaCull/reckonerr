"""Gatherers: tools that ask one service what goes with a starting song. Each gets plain
data and returns plain data (tools.py has the rules):

    {"interface": 1, "matched": "what it took the song to be", or None,
     "artists": [{"name": ..., "hop": 1, "place": None}],
                closest first; hop 2: related to a related one; place: where to count it, for
                a service that doesn't put them in order (all its artists of one kind share it)
     "songs": [{"artist": the credit, "by": its first artist, "title", "album", "length",
                "ids": {...},
                "named": its place in what the service plays after the starting song, or None,
                "echoes": in how many of the lists that follow its first suggestions the song is
                too, 0-1, or None,
                "place": its place among that artist's best known songs, or None, "of": how many}],
     "notes": ["what went wrong or was left out"]}"""

import itertools
import json
import re
import threading
import time
import unicodedata
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from .util import http_json, norm

DEEZER = "https://api.deezer.com"
MUSICBRAINZ = "https://musicbrainz.org/ws/2"
PAUSE_S = {
    "labs.api.listenbrainz.org": 0.4,
    "musicbrainz.org": 1.2,
    "api.listenbrainz.org": 0.4,
    "api.deezer.com": 0.12,
}
RELATED, KNOWN, SECOND = 20, 25, 5  # related artists; best known songs of each; how many are followed on
FOLLOWED = 8  # how many of the songs played after the starting one are followed on
BROKEN = 3  # this many failures of a service in a row, and it's left alone
AT_ONCE = 3  # requests to one service side by side (still spaced out by PAUSE_S)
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
    method = kw.pop("method", "GET")
    # MusicBrainz turns askers away by address, and other programs here may share ours
    kw["retries"] = 5 if host == "musicbrainz.org" else 2
    for left in (2, 1, 0):
        try:
            return http_json(method, url, params=params, timeout=30, **kw)
        except json.JSONDecodeError:  # ListenBrainz now and then sends an empty page
            if not left:
                raise ValueError(f"{host} sent something that isn't JSON") from None
            time.sleep(3)
    return None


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


def first_credited(credit):
    """The first artist of a credit, as written."""
    return re.split(r"\s*(?:&|,|;|/|•|\bfeat\b\.?|\bft\b\.?)\s*", credit or "", flags=re.I)[0] or credit


def interleave(lists):
    """One from each list in turn: [a, b], [x, y] -> a, x, b, y."""
    return [x for turn in itertools.zip_longest(*lists) for x in turn if x is not None]


def title_key(title):
    """A title without what doesn't make it another recording: guests, remasters."""
    text = unicodedata.normalize("NFKC", title or "")
    return norm(EXTRA.sub("", text)) or norm(text)


def is_it(artist, title, credit, found):
    want, got = title_key(title), title_key(found)
    return bool(want) and got == want and bool(credited(artist) & credited(credit))


def song(credit, title, *, by=None, album=None, length=None, named=None, echoes=None, place=None, of=None, **ids):
    ids = {k: v for k, v in ids.items() if v}
    return {"artist": credit, "by": by or credit, "title": title, "album": album, "length": length, "ids": ids,
            "named": named, "echoes": echoes, "place": place, "of": of}  # fmt: skip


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

    def map(self, call, items):
        """call for each of these, a few at once: [what it gave, or None], in order."""
        out = []
        with ThreadPoolExecutor(AT_ONCE) as workers:
            for i in range(0, len(items), AT_ONCE):
                out += workers.map(lambda x: self.get(call, x), items[i : i + AT_ONCE])
        return out

    def notes(self):
        if not self.failed:
            return []
        code = getattr(self.last, "status", None)
        why = f"HTTP {code}" if code else type(self.last).__name__
        return [f"{self.failed} {self.what} couldn't be read ({why})"]


# -- for the web page --------------------------------------------------------------------------
def catalogue(text, count=8):
    """Songs that fit a search, owned or not: [(artist, title, album)]."""
    return [
        (t["artist"]["name"], t["title"], (t.get("album") or {}).get("title"))
        for t in _deezer("search", q=text, limit=count)
    ]


def clip(artist, title, isrc=None):
    """Where Deezer has 30 seconds of a song to listen to, or None. Such an address only
    works for a while."""
    found = ask(f"{DEEZER}/track/isrc:{isrc}") or {} if isrc and isrc.isalnum() else {}
    if found.get("preview"):
        return found["preview"]
    quoted = f'artist:"{artist}" track:"{title}"'.replace("\\", "")
    for q in (quoted, f"{artist} {title}"):
        for t in _deezer("search", q=q, limit=10):
            if t.get("preview") and is_it(artist, title, t["artist"]["name"], t["title"]):
                return t["preview"]
    return None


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
    who, others = start["artist"] if start else None, []
    if start:  # a song by two artists is related to both's
        full = Several("details").get(ask, f"{DEEZER}/track/{start['id']}") or {}
        others = [a for a in full.get("contributors") or [] if a.get("id") and a["id"] != who["id"]]
        others = [a for a in others if artist_key(a.get("name")) in credited(artist)][:2]
    if not who:
        found = _deezer("search/artist", q=artist, limit=10)
        who = next((a for a in found if artist_key(a["name"]) == artist_key(artist)), None)
        if not who:
            raise NotFound
    matched = f"{who['name']} - {start['title']}" if start else f"{who['name']} (the artist only)"
    second = Several("lists of related artists")
    lists = [_deezer(f"artist/{who['id']}/related", limit=RELATED)]
    lists += [second.get(_deezer, f"artist/{a['id']}/related", limit=RELATED) or [] for a in others]
    starters = {a["id"] for a in (who, *others)}
    related = list({a["id"]: a for a in interleave(lists) if a["id"] not in starters}.values())
    artists = [{"name": a["name"], "hop": 1} for a in related]
    everyone = [who, *others, *related]
    if request["depth"] > 1:
        seen = {a["id"] for a in everyone}
        for near in related[:SECOND]:
            for a in second.get(_deezer, f"artist/{near['id']}/related", limit=RELATED) or []:
                if a["id"] not in seen:
                    seen.add(a["id"])
                    everyone.append(a)
                    artists.append({"name": a["name"], "hop": 2})
    songs, tops = [], Several("artists' songs")
    lists = tops.map(lambda a: _deezer(f"artist/{a['id']}/top", limit=KNOWN), everyone)
    for a, rows in zip(everyone, (rows or [] for rows in lists), strict=True):
        songs += [
            song(t["artist"]["name"], t["title"], by=a["name"], album=(t.get("album") or {}).get("title"),
                 length=t.get("duration"), place=i, of=len(rows))
            for i, t in enumerate(rows)
        ]  # fmt: skip
    return answer(matched, artists, songs, second.notes() + tops.notes())


# -- YouTube Music -----------------------------------------------------------------------------
UPLOADED = "MUSIC_VIDEO_TYPE_UGC"  # put there by a listener: its "artist" is whoever that was
SHOUTS = re.compile(
    r"\s*[(\[][^)\]]*(?:\b(?:19|20)\d\d\b|\bclassic\b|\bofficial\b|\bvinyl\b|\bh[dq]\b)[^)\]]*[)\]]", re.I
)


def uploaded(t, artists):
    """A listener's upload with the artist its title names, or None if it can't be told.
    artists: the keys of those known to be artists. Any other track as it is."""
    if not t.get("title"):
        return t
    if t.get("videoType") != UPLOADED:
        lead = (t.get("artists") or [{}])[0].get("name") or ""
        # some artists' own videos: Example Band "Night Drive"
        quoted = re.fullmatch(r"\s*(.+?)\s*[\"\u201c](.+)[\"\u201d]\s*", t["title"])
        return {**t, "title": quoted[2]} if quoted and norm(quoted[1]) == norm(lead) else t
    title = SHOUTS.sub("", t["title"]).strip() or t["title"]
    parts = re.split(r"\s+[-\u2013\u2014]\s+", title, maxsplit=1)
    if len(parts) == 2 and all(norm(p) for p in parts):
        return {**t, "title": parts[1].strip(), "artists": [{"name": parts[0].strip()}]}
    who = ((t.get("artists") or [{}])[0].get("name") or "").strip()
    if len(norm(title)) > len(norm(who)) and norm(title).startswith(norm(who) + " "):  # Example Band "Night Drive"
        rest = (
            title[len(who) :].strip(" \"'\u201c\u201d\u2018\u2019:|-")
            if title.casefold().startswith(who.casefold())
            else ""
        )
        return {**t, "title": rest or title}
    return t if artist_key(who) in artists else None


def _sorted_out(tracks):
    real = {artist_key(a.get("name")) for t in tracks if t.get("videoType") != UPLOADED for a in t.get("artists") or []}
    return [x for x in (uploaded(t, real) for t in tracks) if x]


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
    tracks = _sorted_out(tracks)

    def lead(t):
        return ((t.get("artists") or [{}])[0].get("name") or "").strip()

    def as_song(t, **kw):
        return song(credit(t), t["title"], by=lead(t), album=(t.get("album") or {}).get("name"),
                    length=_seconds(t.get("length")), **kw)  # fmt: skip

    tracks = [t for t in tracks if lead(t) and t.get("title") and t.get("videoId") != hit["videoId"]]
    order = [lead(t) for t in tracks]
    extra, follow = Several("lists of related artists"), Several("lists that follow a song")
    # what's played after the first of them, each by another artist: a song that keeps
    # coming back belongs to the same corner of music, and not only its artist does
    first = list({artist_key(lead(t)): t for t in reversed(tracks) if t.get("videoId")}.values())[::-1][:FOLLOWED]
    came, lists_read = {}, 0
    pages = follow.map(lambda t: yt.get_watch_playlist(videoId=t["videoId"], radio=True, limit=50), first)
    for t, page in zip(first, pages, strict=True):
        if not page:
            continue
        lists_read += 1
        named = [x for x in _sorted_out(page.get("tracks") or []) if lead(x) and x.get("title") and not fits(x)]
        here = {(artist_key(lead(x)), title_key(x["title"])): x for x in named}
        here.pop((artist_key(lead(t)), title_key(t["title"])), None)
        for key, x in here.items():
            came[key] = (came.get(key, (0, x))[0] + 1, x)
    echo = {key: n / lists_read for key, (n, _) in came.items()}
    keys = [(artist_key(lead(t)), title_key(t["title"])) for t in tracks]
    songs = [as_song(t, named=i, echoes=echo.get(k, 0.0) if lists_read else None)
             for i, (k, t) in enumerate(zip(keys, tracks, strict=True), 1)]  # fmt: skip
    again = [(n, key, x) for key, (n, x) in came.items() if n > 1 and key not in keys]
    again.sort(key=lambda a: (-a[0], a[1]))
    songs += [as_song(x, echoes=echo[key]) for _, key, x in again]
    lists, known = [], []
    for a in [a for a in hit.get("artists") or [] if a.get("id") and a.get("name")][:3]:
        page = extra.get(yt.get_artist, a["id"]) or {}
        lists.append([r["title"] for r in (page.get("related") or {}).get("results") or [] if r.get("title")])
        known += (page.get("songs") or {}).get("results") or []
    related = list(dict.fromkeys(interleave(lists)))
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
    for _, key, x in again:  # those only heard further on come last
        best.setdefault(key[0], (len(tracks), lead(x)))
    ranked = [{"name": n, "hop": 1} for _, n in sorted(best.values(), key=lambda b: b[0])]
    return answer(f"{credit(hit)} - {hit['title']}", ranked, songs, extra.notes() + follow.notes())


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

    who, name = [], request["artist"]
    if request.get("mbid"):
        by = ((about([request["mbid"]]).get(request["mbid"]) or {}).get("artist") or {}).get("artists") or []
        who = [a["artist_mbid"] for a in by if a.get("artist_mbid")][:3]
    for one in dict.fromkeys((name, first_credited(name))):
        if who:
            break
        quoted = one.replace('"', " ").replace("\\", " ")
        found = ask(f"{MUSICBRAINZ}/artist", {"query": f'artist:"{quoted}"', "fmt": "json", "limit": 10}) or {}
        who = [a["id"] for a in found.get("artists") or [] if artist_key(a.get("name")) == artist_key(one)][:1]
    if not who:
        raise NotFound
    artists, wanted, seen = [], [(mbid, None) for mbid in who], set(who)
    # its closest artists, then further ones. Within one kind it puts them in no order, so
    # they share a place in the middle
    for mode, place in (("easy", 4), ("medium", 12), ("hard", 20))[: 2 if request["depth"] == 1 else 3]:
        for start in who:
            # the songs it adds are any songs at all, so one is enough to learn the artist
            q = {"mode": mode, "max_similar_artists": 12, "max_recordings_per_artist": 1}
            q |= {"pop_begin": 0, "pop_end": 100}
            data = ask(f"{base}/lb-radio/artist/{start}", q, headers=headers) or {}
            for mbid, listed in data.items():
                lead = listed[0].get("similar_artist_name") if isinstance(listed, list) and listed else None
                if lead and mbid not in seen:
                    seen.add(mbid)
                    wanted.append((mbid, lead))
                    artists.append({"name": lead, "hop": 2 if mode == "hard" else 1, "place": place})
    if not artists:
        return answer(f"{name} (the artist)", [], [], ["it lists no similar artists"])
    songs, several = [], Several("artists' most played songs")
    if not request.get("songs", True):  # a request for each artist: most of the time this takes
        return answer(f"{name} (the artist)", artists, [])
    tops = several.map(lambda w: ask(f"{base}/popularity/top-recordings-for-artist/{w[0]}", headers=headers), wanted)
    for (_, lead), rows in zip(wanted, tops, strict=True):
        best = {}  # most played first; the same song can be there as several recordings
        for r in rows if isinstance(rows, list) else []:
            if r.get("recording_name") and r.get("artist_name") and r.get("recording_mbid"):
                best.setdefault(title_key(r["recording_name"]), r)
        top = list(best.values())[:KNOWN]
        for i, r in enumerate(top):
            length = r["length"] / 1000 if isinstance(r.get("length"), (int, float)) else None
            songs.append(song(r["artist_name"], r["recording_name"], by=lead or first_credited(r["artist_name"]),
                              length=length, place=i, of=len(top), mbid=r["recording_mbid"]))  # fmt: skip
    return answer(f"{name} (the artist)", artists, songs, several.notes())
