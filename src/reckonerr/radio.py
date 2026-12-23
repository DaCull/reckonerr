"""The radio: a playlist from one starting song.

Artists are scored by how many services relate them to the starting one, and how closely;
songs by a few things known about each; then songs are drawn, better ones more likely.
Every balance is a knob in Settings. How well a song fits never depends on whether it's
owned: that's a quota, applied when the songs are drawn."""

import contextlib
import dataclasses
import math
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import __version__, tools
from .gather import EXTRA, NotFound, artist_key, credited, first_credited, title_key
from .sources import Entry

CACHE_S = 6 * 3600  # what the services said is kept this long, to turn knobs without asking again
FAR = 60  # from this distance on, related artists' related artists count too
RECENT_S = 30 * 86400
NEW = {"local": 0, "mixed": 50, "new": 100, "ignore": None}
NEAR_PLACES = 5  # a service's 6th closest artist counts half as much as its closest


@dataclass
class Settings:
    """The knobs. Percentages unless it says otherwise; 0 turns a signal off."""

    length: int = 25  # songs, with the starting one
    new: int | None = None  # share of songs not in the library, 0-100; None: don't look at the library
    distance: int = 10  # how far from the starting artist it may go
    per_artist: int = 2  # songs
    per_start_artist: int = 3  # songs, with the starting one
    familiarity: int = 60  # 0: deep cuts, 100: best known songs
    randomness: int = 30  # 0: always the best scores
    agreement: int = 50  # how much more an artist counts that several services relate
    weight_named: int = 100  # a service plays this very song after the starting one
    weight_echoes: int = 100  # a song that keeps coming back in what's played after those
    weight_familiarity: int = 40
    weight_taste: int = 60  # your ratings, stars and plays (not with new = ignore)
    avoid_repeats: int = 50  # songs offered to you in the last 30 days
    weight_deezer: int = 100
    weight_youtube: int = 100
    weight_listenbrainz: int = 100


LIMITS = {"length": (1, 500), "per_artist": (1, 500), "per_start_artist": (1, 500)}
HELP = {"new": "local (0), mixed (50), new (100), ignore, or 0-100"}


def setting(name, value):
    """A knob's value, checked. value: text from the command line, or from the config."""
    if name not in {f.name for f in dataclasses.fields(Settings)}:
        known = ", ".join(f.name for f in dataclasses.fields(Settings))
        raise ValueError(f"no radio setting {name!r} (there are: {known})")
    if name == "new" and isinstance(value, str) and value.strip().lower() in NEW:
        return NEW[value.strip().lower()]
    if isinstance(value, str) and re.fullmatch(r"\s*[0-9]{1,6}\s*", value) and value.isascii():
        value = int(value)
    low, high = LIMITS.get(name, (0, 100))
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"radio {name}: {HELP.get(name, f'a whole number from {low} to {high}')} (not {value!r})")
    return value


# -- candidates --------------------------------------------------------------------------------
@dataclass
class Song:
    artist: str
    by: str  # the key of the artist it's here for
    title: str
    album: str | None = None
    length: float | None = None
    ids: dict = field(default_factory=dict)
    named: dict = field(default_factory=dict)  # service -> place in what it plays after the start
    echoes: dict = field(default_factory=dict)  # service -> how often it keeps coming back, 0-1
    known: float | None = None  # 1: the artist's best known song, 0: the least known one listed
    owned: dict | None = None  # the music server's entry
    recent: bool = False
    score: float = 0.0
    parts: dict = field(default_factory=dict)


@dataclass
class Artist:
    name: str
    places: dict = field(default_factory=dict)  # service -> place in its list
    unordered: set = field(default_factory=set)  # the services that put their artists in no order
    hop: int = 1
    fit: float = 0.0
    far: float = 0.0  # 0: the starting artist, 1: the last on the list


VERSIONS = {"live", "remix", "karaoke", "cover", "instrumental", "demo", "acoustic", "tribute", "slowed", "sped",
            "nightcore", "8d", "acapella", "reprise", "rehearsal", "commentary", "skit", "rework", "recorded",
            "rerecorded", "piano", "orchestral", "mix", "version", "revision", "outtake", "session", "sessions",
            "bootleg", "medley", "interview", "interviewed", "club"}  # fmt: skip


def version_of(title):
    """The words that make a title another version: what's in brackets or after a dash."""
    title = EXTRA.sub("", title or "")  # an album version is the plain one
    aside = re.findall(r"[(\[]([^)\]]*)[)\]]", title) + re.findall(r"\s-\s(.*)$", title)
    return {w for text in aside for w in re.findall(r"\w+", text.casefold())} & VERSIONS


SEASONAL = re.compile(
    r"\b(?:christmas|xmas|x-mas|santa|jingle bells?|winter wonderland|silent night|let it snow|feliz navidad|"
    r"sleigh ride|noel|rudolph|auld lang syne|hanukkah|navidad)\b",
    re.I,
)


def pool(start, gathered):
    """({artist key: Artist}, {(artist key, title key): Song}) from what the services said.
    start: the starting song, an Entry; gathered: {service: its checked answer}."""
    home, artists, songs = artist_key(start.artist), {}, {}
    ours, wanted = credited(start.artist), version_of(start.title)
    festive = bool(SEASONAL.search(f"{start.title} {start.album or ''}"))
    artists[home] = Artist(start.artist)

    def key_of(name):
        key = artist_key(name)
        return home if key in ours else key

    for service, a in gathered.items():
        place = 0
        for x in a["artists"]:
            key = key_of(x["name"])
            if not key or key == home:
                continue
            known = artists.setdefault(key, Artist(x["name"], hop=x["hop"]))
            known.hop = min(known.hop, x["hop"])
            if x.get("place") is not None:
                known.unordered.add(service)
                known.places.setdefault(service, x["place"])
            elif service not in known.places:
                known.places[service] = place
                place += 1
    for service, a in gathered.items():
        for s in a["songs"]:
            by, title, place = key_of(s["by"]), title_key(s["title"]), s["place"]
            if by not in ({home} if credited(s["artist"]) & ours else credited(s["artist"])):
                # among an artist's best known songs, but someone else's: they're a guest on it
                by, place = key_of(first_credited(s["artist"])), None
            if by not in artists or not title or version_of(s["title"]) - wanted:
                continue
            if SEASONAL.search(f"{s['title']} {s['album'] or ''}") and not festive:
                continue
            if title == title_key(start.title) and credited(s["artist"]) & ours:
                continue  # the starting song itself
            found = songs.get((by, title))
            if not found:
                found = songs[by, title] = Song(s["artist"], by, s["title"], s["album"], s["length"], dict(s["ids"]))
            found.ids = {**s["ids"], **found.ids}
            found.length = found.length or s["length"]
            if s["named"] is not None:
                found.named[service] = min(s["named"], found.named.get(service, 10**6))
            if s.get("echoes"):
                found.echoes[service] = max(s["echoes"], found.echoes.get(service, 0))
            if place is not None:
                known = 1 - place / max(1, s["of"])
                found.known = max(known, found.known or 0)
    return artists, songs


def rank(artists, home, services, cfg):
    """Score the artists and put them in order: Artist.fit and Artist.far."""
    weights = {s: getattr(cfg, f"weight_{s}") for s in services}
    total = sum(weights.values()) or 1
    for key, a in artists.items():
        if key == home:
            a.fit = 1.0
            continue
        near = sum(weights[s] * NEAR_PLACES / (NEAR_PLACES + p) for s, p in a.places.items()) / total
        share = sum(weights[s] for s in a.places) / total
        a.fit = near * share ** (cfg.agreement / 50) / a.hop
    order = sorted((a for k, a in artists.items() if k != home and a.fit > 0), key=lambda a: (-a.fit, a.name))
    for i, a in enumerate(order, 1):
        a.far = i / len(order)
    return order


def taste_of(entry):
    """0-1, 0.5 being no opinion, from the listener's own rating, star and plays."""
    if entry.get("rating"):
        return (entry["rating"] - 1) / 4
    if entry.get("starred"):
        return 1.0
    return min(1.0, 0.5 + 0.1 * math.log2(1 + (entry.get("plays") or 0)))


def score(song, artist, services, cfg):
    """How well a song fits, 0-1, as the weighted mean of its signals; then how far its
    artist is, and whether it was offered lately."""
    weights = {s: getattr(cfg, f"weight_{s}") for s in services}
    named = sum(weights[s] / (1 + p / 25) for s, p in song.named.items()) / max(1, *weights.values())
    most = max(1, *weights.values())
    echoes = sum(weights[s] * min(1, 2 * e) for s, e in song.echoes.items()) / most  # in half the lists is plenty
    # two ways to know that the song itself fits, and not only its artist: either will do,
    # and both together are better still
    named, echoes = (0.8 * min(1, x) * w / 100 for x, w in ((named, cfg.weight_named), (echoes, cfg.weight_echoes)))
    signals = {"song": (1 - (1 - named) * (1 - echoes), max(cfg.weight_named, cfg.weight_echoes))}
    # a song on nobody's list of best known ones is most likely a lesser known one
    known = 0.1 if song.known is None else song.known
    signals["familiarity"] = (1 - abs(known - cfg.familiarity / 100), cfg.weight_familiarity)
    if cfg.new is not None:
        signals["taste"] = (taste_of(song.owned) if song.owned else 0.5, cfg.weight_taste)
    total = sum(w for _, w in signals.values())
    fits = sum(x * w for x, w in signals.values()) / total if total else 0.5
    d = cfg.distance / 100
    near = math.exp(-artist.far / (0.05 + 2 * d / (1.001 - d)))  # at 100, how far doesn't matter any more
    song.parts = {k: round(x, 2) for k, (x, _) in signals.items()} | {"near": round(near, 2)}
    song.score = near * (0.05 + 0.95 * fits) * (1 - cfg.avoid_repeats / 100 if song.recent else 1)
    return song.score


def luck(seed, key):
    """0-1, always the same for a seed and a song: whatever else changes, a song's luck
    doesn't, so that comparing two settings compares only those."""
    return random.Random(f"{seed}|{key[0]}|{key[1]}").random()


def draw(songs, home, cfg, seed):
    """The songs, best first with some luck, within the limits per artist and the quota of
    new ones. Returns (songs, note)."""
    spread, scored = cfg.randomness / 100, []
    for key, s in songs.items():
        if s.score > 0:
            chance = -math.log(-math.log(luck(seed, key) or 1e-12))
            scored.append((math.log(s.score) + spread * chance, key, s))
    scored = [(x, s) for x, _, s in sorted(scored, key=lambda x: (-x[0], x[1]))]
    want, count, taken = cfg.length - 1, {home: 1}, []

    def take(some, most):
        got = 0
        for _, s in some:
            if got >= most:
                break
            if s in taken or count.get(s.by, 0) >= (cfg.per_start_artist if s.by == home else cfg.per_artist):
                continue
            count[s.by] = count.get(s.by, 0) + 1
            taken.append(s)
            got += 1
        return got

    note = None
    if cfg.new is None:
        take(scored, want)
    else:
        fresh, ours = [x for x in scored if not x[1].owned], [x for x in scored if x[1].owned]
        new = round(want * cfg.new / 100)
        got_new, got_ours = take(fresh, new), take(ours, want - new)
        if 0 < cfg.new < 100 and got_new + got_ours < want:
            # nothing that doesn't fit is added, but between the ends either kind will do
            more = take(fresh if got_ours < want - new else ours, want - got_new - got_ours)
            if more:
                note = f"only {got_ours if got_ours < want - new else got_new} " + (
                    "owned" if got_ours < want - new else "new"
                )
                note += " songs fit, so there are more of the other kind"
    if len(taken) < want:
        short = f"{len(taken) + 1} of {cfg.length} songs: nothing else fits these settings"
        note = f"{note}; {short}" if note else short
    return taken, note


def arrange(songs, artists, gap=3):
    """Closest first, drifting outward, an artist's songs apart where that's possible."""
    left = sorted(songs, key=lambda s: (artists[s.by].far, -s.score))
    out = []
    while left:
        lately = {s.by for s in out[-gap:]}
        fits = next((i for i, s in enumerate(left) if s.by not in lately), None)
        if fits is None:
            break
        out.append(left.pop(fits))
    for s in left:  # only artists that were on just now: the latest earlier spot that's free of them
        spots = range(len(out), -1, -1)
        free = (i for i in spots if s.by not in {o.by for o in out[max(0, i - gap) : i + gap]})
        out.insert(next(free, len(out)), s)
    return out


# -- why ---------------------------------------------------------------------------------------
SAID = {"deezer": "Deezer", "youtube": "YouTube Music", "listenbrainz": "ListenBrainz"}


def _nth(n):
    end = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{end}"


def why(song, artist, home):
    out = []
    if song.by == home:
        out.append("by the starting artist")
    elif artist.places:
        on = ", ".join(
            SAID[s] if s in artist.unordered or artist.hop > 1 else f"{SAID[s]} ({_nth(p + 1)})"
            for s, p in sorted(artist.places.items())
        )
        out.append(f"related to a related artist on {on}" if artist.hop > 1 else f"artist related on {on}")
    if song.named:
        out.append(f"{' and '.join(SAID[s] for s in sorted(song.named))} would play it next")
    if any(e > 0.2 for e in song.echoes.values()):
        out.append("keeps coming back")
    if song.known is not None:
        out.append(
            "one of their best known" if song.known > 0.8 else "well known" if song.known > 0.4 else "lesser known"
        )
    if "taste" in song.parts and song.parts["taste"] > 0.6:
        out.append("you like it")
    return "; ".join(out)


# -- a run ---------------------------------------------------------------------------------------
def start_song(text, trawlerr, user):
    """The starting song as MusicBrainz knows it, if trawlerr can say; (Entry, note)."""
    artist, dash, title = text.partition(" - ")
    if not dash or not artist.strip() or not title.strip():
        raise ValueError('give the starting song as "Artist - Title"')
    start = Entry(1, artist.strip(), title.strip())
    try:
        found = trawlerr.check(start, user.name)
    except Exception as e:  # noqa: BLE001 - it only helps
        return start, None, f"trawlerr couldn't look up the starting song ({type(e).__name__})"
    rec = found.get("recording") or {}
    if rec.get("mbid"):
        start.mbid, start.length, start.album = rec["mbid"], rec.get("length"), rec.get("album")
    return start, found.get("server_song_id"), None


def known_there(server, start):
    """An owned starting song's own entry, which may know its MusicBrainz ID (trawlerr
    doesn't look that up for songs that are there already)."""
    same = [e for e in server.songs_by(first_credited(start.artist)) if title_key(e["title"]) == title_key(start.title)]
    same = [e for e in same if credited(e["artist"]) & credited(start.artist) and not version_of(e["title"])]
    return max(same, key=lambda e: bool(e["mbid"]), default=None)


def library(server, artists, songs, start, *, add):
    """Mark the songs that are in the library. add: the related artists' other songs there
    become candidates too."""
    home, itself = artist_key(start.artist), title_key(start.title)
    for key, a in artists.items():
        for e in server.songs_by(a.name):
            title = title_key(e["title"])
            if key not in credited(e["artist"]) or version_of(e["title"]) or (key == home and title == itself):
                continue
            found = songs.get((key, title))
            if found is None and add and title:
                found = songs[key, title] = Song(e["artist"], key, e["title"], e.get("album"), e.get("length"))
            if found is not None and not found.owned:
                found.owned = e


@dataclass
class Prepared:
    """Everything a radio needs, before any knob but the distance's reach is used."""

    start: Entry
    start_id: str | None
    artists: dict
    songs: dict
    services: list
    notes: list


class Radio:
    """Gets a starting song's candidates together, for one user."""

    def __init__(self, cfg, state, trawlerr, server, *, user, now=time.time):
        self.cfg, self.state, self.trawlerr, self.server = cfg, state, trawlerr, server
        self.user, self.now = user, now

    def gather(self, start, services, depth, *, fresh=False):
        """({service: answer}, [notes]). Asks the services side by side, or uses what they
        said in the last few hours."""
        seed = f"{__version__}|{artist_key(start.artist)}|{title_key(start.title)}"  # an update asks anew
        since = self.now() - CACHE_S
        kept = {d: {} if fresh else self.state.gathered(seed, d, since) for d in {1, depth}}
        answers, notes = {}, []

        def one(name):
            far = depth if tools.GATHERERS[name].deeper else 1
            if name in kept[far]:
                return kept[far][name]
            got = tools.gather(self.cfg, self.user, name, start, far)
            if not got["notes"]:  # an answer with holes in it is asked for again
                self.state.keep_gathered(seed, name, far, got, self.now())
            return got

        with ThreadPoolExecutor(max(1, len(services))) as workers:
            for name, job in [(n, workers.submit(one, n)) for n in services]:
                try:
                    answers[name] = job.result()
                    notes += [f"{SAID[name]}: {n}" for n in answers[name]["notes"]]
                except NotFound:
                    notes.append(f"{SAID[name]} doesn't have this song or artist")
                except Exception as e:  # noqa: BLE001 - the others carry on
                    notes.append(f"{SAID[name]} didn't answer ({type(e).__name__}: {str(e)[:120]})")
        return answers, notes

    def prepare(self, text, settings, *, fresh=False):
        start, start_id, note = start_song(text, self.trawlerr, self.user)
        if not start.mbid or not start_id:
            with contextlib.suppress(Exception):  # it only helps; the library is read again below
                there = known_there(self.server, start) or {}
                start.mbid, start_id = start.mbid or there.get("mbid"), start_id or there.get("server_song_id")
        services = [s for s in tools.GATHERERS if getattr(settings, f"weight_{s}")]
        if not services:
            raise ValueError("every service is turned off (weight_deezer and the others are 0)")
        answers, notes = self.gather(start, services, 2 if settings.distance >= FAR else 1, fresh=fresh)
        notes = ([note] if note else []) + notes
        if not any(a["artists"] or a["songs"] for a in answers.values()):
            raise ValueError("no service has anything for this song: " + "; ".join(notes))
        artists, songs = pool(start, answers)
        try:
            library(self.server, artists, songs, start, add=settings.new is not None)
        except Exception as e:  # noqa: BLE001
            if settings.new is not None:
                raise
            notes.append(f"the library couldn't be read, so owned songs aren't marked ({type(e).__name__})")
        lately = self.state.memory.offered_since(self.user.name, self.now() - RECENT_S)
        for s in songs.values():
            s.recent = any((who, title_key(s.title)) in lately for who in credited(s.artist) | {s.by})
        return Prepared(start, start_id, artists, songs, sorted(answers), notes)


def play(p, settings, seed):
    """(songs in order, notes) for these settings. The same seed gives the same luck."""
    home = artist_key(p.start.artist)
    rank(p.artists, home, p.services, settings)
    usable = {}
    for key, s in p.songs.items():
        a = p.artists[s.by]
        said = s.named or s.echoes or s.known is not None  # by a service, and not only in the library
        if (a.fit > 0 or s.by == home) and (said or settings.new is not None):
            score(s, a, p.services, settings)
            usable[key] = s
    chosen, note = draw(usable, home, settings, seed)
    return arrange(chosen, p.artists), [note] if note else []
