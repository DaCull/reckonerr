"""The radio: a playlist from one starting song, or a few that have something in common.

If the music server can say which songs sound alike, the best of those that you own help
it on the way: they count as starting songs too, for less.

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

from . import __version__, facts, sound, tools
from .gather import EXTRA, NotFound, artist_key, credited, first_credited, title_key
from .servers import SOUND
from .sources import Entry

CACHE_S = 6 * 3600  # what the services said is kept this long, to turn knobs without asking again
HOLES_S = 1800  # and this long if part of it was missing
FAR = 60  # from this distance on, related artists' related artists count too
RECENT_S = 30 * 86400
MANY_PLAYS = 3  # a song played this often is a favourite, even if nobody said so
MOST_STARTS = 5
NEW = {"local": 0, "mixed": 50, "new": 100, "ignore": None}
HEARD = 60  # songs that sound alike to ask for
HELPER = 0.5  # what a song that only sounds like a starting song counts as one
MORE_HELPERS = 4  # how many there are if they're all there is to go on, or have a style to bring in
THIN = 10  # services that relate no more artists than this to a starting song don't really know it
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
    weight_sound: int = 100  # owned songs that sound like the starting one
    sound_mix: int = 60  # with [audiomuse]: 0: its MusiCNN model alone decides, 100: its DCLAP model
    weight_style: int = 60  # with a style: 0: only the sound of the starting song counts, 100: only the style
    sound_starts: int = 0  # how many of those are starting songs too, for less. If no service knows the
    # starting song, or there's a style, there are always some
    artist_only: int = 35  # how much a song counts that nothing but its artist speaks for
    unrelated: int = 25  # how much one counts that no service links to a starting song they know: only its
    # sound speaks for it, or only a helper (see sound_starts)
    least: int = 50  # how good a song has to be, next to the last one that a list of the best would need
    weight_familiarity: int = 40
    weight_taste: int = 60  # your ratings, stars and plays (not with new = ignore)
    avoid_repeats: int = 50  # songs offered to you in the last 30 days
    avoid_artists: int = 0  # and other songs by the artists of those
    old_favourites: int = 0  # the share of songs that you own and like, but haven't played for a month
    from_year: int = 0  # only songs that came out from this year on; 0: any
    to_year: int = 0  # and until this one
    genres: str = ""  # only these, "punk, new wave"; with a minus: not these, "-metal"
    weight_deezer: int = 100
    weight_youtube: int = 100
    weight_listenbrainz: int = 100
    listenbrainz_songs: int = 0  # 1: ask it for each artist's songs too, which takes long and adds little


LIMITS = {"length": (1, 500), "per_artist": (1, 500), "per_start_artist": (1, 500), "sound_starts": (0, 4),
          "listenbrainz_songs": (0, 1), "from_year": (0, 2100), "to_year": (0, 2100)}  # fmt: skip
HELP = {"new": "local (0), mixed (50), new (100), ignore, or 0-100"}


def setting(name, value):
    """A knob's value, checked. value: text from the command line, or from the config."""
    if name not in {f.name for f in dataclasses.fields(Settings)}:
        known = ", ".join(f.name for f in dataclasses.fields(Settings))
        raise ValueError(f"no radio setting {name!r} (there are: {known})")
    if name == "new" and isinstance(value, str) and value.strip().lower() in NEW:
        return NEW[value.strip().lower()]
    if name == "genres":
        if not isinstance(value, str) or len(value) > 200:
            raise ValueError(f'radio genres: words like "punk, new wave, -metal" (not {value!r})')
        return " ".join(value.split())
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
    after: list = field(default_factory=list)  # with several starting songs: which of them it was named for
    heard: dict = field(default_factory=dict)  # starting song -> how much it sounds like that, 0-1
    known: float | None = None  # 1: the artist's best known song, 0: the least known one listed
    owned: dict | None = None  # the music server's entry
    recent: bool = False
    old: bool = False  # an old favourite
    year: int | None = None  # only known if the radio has limits (facts.py)
    genres: list = field(default_factory=list)
    score: float = 0.0
    parts: dict = field(default_factory=dict)


@dataclass
class Artist:
    name: str
    places: dict = field(default_factory=dict)  # service -> place in its list
    unordered: set = field(default_factory=set)  # the services that put their artists in no order
    hop: int = 1
    starts: list = field(default_factory=list)  # with several starting songs: which of them it goes with
    fit: float = 0.0
    far: float = 0.0  # 0: the starting artist, 1: the last on the list
    recent: bool = False


VERSIONS = {"live", "remix", "karaoke", "cover", "instrumental", "demo", "acoustic", "tribute", "slowed", "sped",
            "nightcore", "8d", "vivo", "acapella", "reprise", "rehearsal", "commentary", "skit", "rework", "recorded",
            "rerecorded", "piano", "orchestral", "mix", "version", "revision", "outtake", "session", "sessions",
            "bootleg", "medley", "interview", "interviewed", "club"}  # fmt: skip


def version_of(title):
    """The words that make a title another version: what's in brackets or after a dash."""
    title = EXTRA.sub("", title or "")  # an album version is the plain one
    aside = re.findall(r"[(\[]([^)\]]*)[)\]]", title) + re.findall(r"\s-\s(.*)$", title)
    words = {w for text in aside for w in re.findall(r"\w+", text.casefold())} & VERSIONS
    return words | ({"take"} if any(re.search(r"\btake \d", text, re.I) for text in aside) else set())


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


def join(pools, asked=None):
    """One pool out of several starting songs' own: ({artist key: Artist}, {key: Song}).
    pools: [(start, artists, songs)]; the first `asked` are what the listener started from
    (default: all), and won't be offered."""
    if len(pools) == 1:
        return pools[0][1:]
    homes, artists, songs = {artist_key(start.artist) for start, _, _ in pools}, {}, {}
    itself = {(artist_key(start.artist), title_key(start.title)) for start, _, _ in pools[:asked]}
    for i, (_, some, _) in enumerate(pools):
        for key, a in some.items():
            all_ = artists.setdefault(key, Artist(a.name, hop=a.hop))
            all_.hop = 1 if key in homes else min(all_.hop, a.hop)
            all_.starts.append(i)
            all_.unordered |= a.unordered
            for service, place in a.places.items():
                all_.places[service] = min(place, all_.places.get(service, place))
    for i, (_, _, some) in enumerate(pools):
        for key, s in some.items():
            if key in itself:
                continue
            if key not in songs:
                songs[key] = dataclasses.replace(s, named={}, echoes={}, after=[])
            both = songs[key]
            both.ids, both.length = {**s.ids, **both.ids}, both.length or s.length
            if s.named or s.echoes:
                both.after.append(i)
            for service, place in s.named.items():
                both.named[service] = min(place, both.named.get(service, place))
            for service, share in s.echoes.items():
                both.echoes[service] = max(share, both.echoes.get(service, 0))
            if s.known is not None:
                both.known = max(s.known, both.known or 0)
    return artists, songs


def rank_all(p, cfg):
    """Score the artists of one starting song, or of several: then what they have in
    common comes first."""
    homes = p.homes
    if len(p.each) == 1:
        return rank(p.artists, homes, p.services, cfg)
    for a in p.artists.values():
        a.fit = 0.0
    total = sum(p.weights)
    for start, some, weight in zip(p.starts + p.helpers, p.each, p.weights, strict=True):
        order = rank(some, {artist_key(start.artist)}, p.services, cfg)
        best = order[0].fit if order else 1
        for a in order:  # each starting song has an equal say, however many services know it
            a.fit /= best
        for key, a in some.items():
            p.artists[key].fit += a.fit * weight / total
    for a in p.artists.values():
        a.fit *= (sum(p.weights[i] for i in a.starts) / total) ** (cfg.agreement / 50)
    return in_order(p.artists, homes)


def in_order(artists, homes):
    for a in artists.values():
        a.far = 1.0  # unless something says how close they are
    for key in homes:
        artists[key].fit, artists[key].far = 1.0, 0.0
    order = sorted((a for k, a in artists.items() if k not in homes and a.fit > 0), key=lambda a: (-a.fit, a.name))
    for i, a in enumerate(order, 1):
        a.far = i / len(order)
    return order


def rank(artists, homes, services, cfg):
    """Score the artists and put them in order: Artist.fit and Artist.far."""
    weights = {s: getattr(cfg, f"weight_{s}") for s in services}
    total = sum(weights.values()) or 1
    for key, a in artists.items():
        if key in homes:
            continue
        near = sum(weights[s] * NEAR_PLACES / (NEAR_PLACES + p) for s, p in a.places.items()) / total
        share = sum(weights[s] for s in a.places) / total
        a.fit = near * share ** (cfg.agreement / 50) / a.hop
    return in_order(artists, homes)


def taste_of(entry):
    """0-1, 0.5 being no opinion, from the listener's own rating, star and plays."""
    if entry.get("rating"):
        return (entry["rating"] - 1) / 4
    if entry.get("starred"):
        return 1.0
    return min(1.0, 0.5 + 0.1 * math.log2(1 + (entry.get("plays") or 0)))


def old_favourite(entry, now):
    """Is this a song of theirs that they like, and haven't heard for a while?"""
    if not entry or 0 < (entry.get("rating") or 0) <= 2:
        return False
    liked = entry.get("starred") or (entry.get("rating") or 0) >= 4 or (entry.get("plays") or 0) >= MANY_PLAYS
    return bool(liked) and now - (entry.get("played") or 0) > RECENT_S


def common(which, weights):
    """0-1: how many of the starting songs these are, going by their weights. One of them
    is 0, all of them 1."""
    total, least = sum(weights), min(weights)
    return (sum(weights[i] for i in which) - least) / (total - least) if total > least else 1.0


def score(song, artist, services, cfg, *, counts=(1.0,), listened=(), vouching=frozenset(), styled=False):
    """counts: how much each starting song and helper counts; listened: those that were compared by sound;
    styled: whether that word has to come from the helpers, who bring in the style;
    vouching: those that can vouch for a song (Prepared.vouching).

    How well a song fits, 0-1, as the weighted mean of its signals; then how far its
    artist is, and whether it was offered lately."""
    weights = {s: getattr(cfg, f"weight_{s}") for s in services}
    named = sum(weights[s] / (1 + p / 25) for s, p in song.named.items()) / max([1, *weights.values()])
    most = max([1, *weights.values()])
    echoes = sum(weights[s] * min(1, 2 * e) for s, e in song.echoes.items()) / most  # in half the lists is plenty
    # two ways to know that the song itself fits, and not only its artist: either will do,
    # and both together are better still
    named, echoes = (0.8 * min(1, x) * w / 100 for x, w in ((named, cfg.weight_named), (echoes, cfg.weight_echoes)))
    fits = 1 - (1 - named) * (1 - echoes)
    fits_said = fits
    if song.after:  # half for one of the starting songs, all of it for all
        fits *= 0.5 + 0.5 * common(song.after, counts)
    heard = 0.0
    if song.heard and cfg.weight_sound:
        alike = common([listened.index(i) for i in song.heard], [1.0] * len(listened))
        heard = max(song.heard.values()) * (0.5 + 0.5 * alike)
    fits = 1 - (1 - fits) * (1 - 0.8 * heard * cfg.weight_sound / 100)
    signals = {"song": (fits, max(cfg.weight_named, cfg.weight_echoes, cfg.weight_sound if heard else 0))}
    # a song on nobody's list of best known ones is most likely a lesser known one; if it's
    # here for its sound, nobody was asked
    known = (0.5 if heard else 0.1) if song.known is None else song.known
    signals["familiarity"] = (1 - abs(known - cfg.familiarity / 100), cfg.weight_familiarity)
    if cfg.new is not None:
        signals["taste"] = (taste_of(song.owned) if song.owned else 0.5, cfg.weight_taste)
    total = sum(w for _, w in signals.values())
    fits = sum(x * w for x, w in signals.values()) / total if total else 0.5
    d = cfg.distance / 100
    near = math.exp(-artist.far / (0.05 + 2 * d / (1.001 - d)))  # at 100, how far doesn't matter any more
    near = max(near, heard)  # sounding alike doesn't need a related artist
    song.parts = {k: round(x, 2) for k, (x, _) in signals.items()} | {"near": round(near, 2)}
    song.score = near * (0.05 + 0.95 * fits) * (1 - cfg.avoid_repeats / 100 if song.recent else 1)
    if artist.recent and not song.recent and artist.far > 0:  # not the starting artist
        song.score *= 1 - cfg.avoid_artists / 100
    # with one starting song and no helper, all that the services said is about that one
    linked = vouching & {*song.after, *artist.starts} or (not artist.starts and (artist.places or fits_said))
    if styled:  # what's only near the starting song may be its other side; its artist's songs too
        linked = heard or linked
    if vouching and (artist.far > 0 or styled) and not linked:
        song.parts["unrelated"] = 1
        song.score *= cfg.unrelated / 100
    if heard:
        song.parts["sound"] = round(heard, 2)
        return song.score
    asked = cfg.weight_named or cfg.weight_echoes
    if asked and not (song.named and cfg.weight_named) and not (song.echoes and cfg.weight_echoes):
        song.score *= cfg.artist_only / 100  # the artist fits, but this song may be nothing like the start
    return song.score


def luck(seed, key):
    """0-1, always the same for a seed and a song: whatever else changes, a song's luck
    doesn't, so that comparing two settings compares only those."""
    return random.Random(f"{seed}|{key[0]}|{key[1]}").random()


def said(song):
    """Did a service speak of this song? Else it's only here because it's in the library."""
    return bool(song.named or song.echoes) or song.known is not None


def draw(songs, homes, cfg, seed, kept=None):
    """The songs, best first with some luck, within the limits per artist and the quota of
    new ones. kept: {artist: how many of their songs the playlist has already}, which count.
    Songs that nobody named are only for the old favourites. Returns (songs, note)."""
    kept = kept or {}
    spread, scored = cfg.randomness / 100, []
    for key, s in songs.items():
        if s.score > 0:
            chance = -math.log(-math.log(luck(seed, key) or 1e-12))
            scored.append((math.log(s.score) + spread * chance, key, s))
    want, count, taken = max(0, cfg.length - len(homes) - sum(kept.values())), dict.fromkeys(homes, 1), []
    for who, songs_kept in kept.items():
        count[who] = count.get(who, 0) + songs_kept
    # several starting artists share what one may have; the starting songs count
    own = math.ceil(cfg.per_start_artist / len(homes))
    # songs far worse than what a list of the best would end with don't fit, whoever has them
    had, bar, before = dict(count), 0.0, sum(count.values())
    for s in sorted(songs.values(), key=lambda s: -s.score):
        if sum(had.values()) - before < want and had.get(s.by, 0) < (own if s.by in homes else cfg.per_artist):
            had[s.by], bar = had.get(s.by, 0) + 1, s.score
    bar *= cfg.least / 100
    scored = [(x, s) for x, _, s in sorted(scored, key=lambda x: (-x[0], x[1])) if s.score >= bar]

    def take(some, most):
        got = 0
        for _, s in some:
            if got >= most:
                break
            if s in taken or count.get(s.by, 0) >= (own if s.by in homes else cfg.per_artist):
                continue
            count[s.by] = count.get(s.by, 0) + 1
            taken.append(s)
            got += 1
        return got

    note = None
    if cfg.old_favourites:
        wanted_old = round(want * cfg.old_favourites / 100)
        got_old = take([x for x in scored if x[1].old], wanted_old)
        if got_old < wanted_old:
            note = f"only {got_old} old favourites fit".replace("only 0", "no")
        want -= got_old
    looked = cfg.new is not None
    scored = [x for x in scored if looked or said(x[1])]
    before_these = len(taken)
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
                first = f"{note}; " if note else ""
                note = (
                    first
                    + f"only {got_ours if got_ours < want - new else got_new} "
                    + ("owned" if got_ours < want - new else "new")
                )
                note += " songs fit, so there are more of the other kind"
                note = note.replace("only 0 ", "no ", 1)
    if len(taken) - before_these < want:
        short = (
            f"{len(taken) + len(homes) + sum(kept.values())} of {cfg.length} songs: nothing else fits these settings"
        )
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


def _both(names):
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]])) if names else ""


def why(song, artist, homes, titles=()):
    """titles: the starting songs', if there are several; then those that helped."""
    out, several = [], len(titles) > 1
    if song.by in homes:
        out.append("by a starting artist" if len(homes) > 1 else "by the starting artist")
    elif artist.places and several:
        further = "a related artist's related artist, for" if artist.hop > 1 else "artist goes with"
        out.append(f"{further} {_both([titles[i] for i in artist.starts])}")
    elif artist.places:
        on = ", ".join(
            SAID[s] if s in artist.unordered or artist.hop > 1 else f"{SAID[s]} ({_nth(p + 1)})"
            for s, p in sorted(artist.places.items())
        )
        out.append(f"related to a related artist on {on}" if artist.hop > 1 else f"artist related on {on}")
    if song.named:
        after = f" after {_both([titles[i] for i in song.after])}" if several else " next"
        out.append(f"{_both([SAID[s] for s in sorted(song.named)])} would play it{after}")
    if song.parts.get("sound"):
        out.append(f"sounds like {_both([titles[i] for i in song.heard]) if titles else 'it'}")
    if any(e > 0.2 for e in song.echoes.values()):
        out.append("keeps coming back")
    if song.known is not None:
        out.append(
            "one of their best known" if song.known > 0.8 else "well known" if song.known > 0.4 else "lesser known"
        )
    if song.old and song.parts.get("old"):
        out.append("an old favourite of yours")
    elif "taste" in song.parts and song.parts["taste"] > 0.6:
        out.append("you like it")
    return "; ".join(out)


# -- a run ---------------------------------------------------------------------------------------
def named(text):
    """A starting song as it was given, or None if that isn't "Artist - Title"."""
    artist, dash, title = text.partition(" - ") if isinstance(text, str) else (text[0], "-", text[1])
    return Entry(1, artist.strip(), title.strip()) if dash and artist.strip() and title.strip() else None


def start_song(text, trawlerr, user):
    """The starting song as MusicBrainz knows it, if trawlerr can say; (Entry, its ID there, note)."""
    start = named(text)
    if not start:
        raise ValueError('give the starting song as "Artist - Title"')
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


def library(server, artists, songs, starts, *, add):
    """Mark the songs that are in the library. add: the related artists' other songs there
    become candidates too."""
    itself = {(artist_key(start.artist), title_key(start.title)) for start in starts}
    for key, a in artists.items():
        for e in server.songs_by(a.name):
            title = title_key(e["title"])
            if key not in credited(e["artist"]) or version_of(e["title"]) or (key, title) in itself:
                continue
            found = songs.get((key, title))
            if found is None and add and title:
                found = songs[key, title] = Song(e["artist"], key, e["title"], e.get("album"), e.get("length"))
            if found is not None and not found.owned:
                found.owned = e


def hear(server, starts, start_ids, listener=None, **how):
    """({starting song: the owned songs that sound like it, closest first}, [notes]).
    listener: AudioMuse-AI itself, asked first; else, or if it fails, what the server says.
    how: what the listener should go by (sound.AudioMuse.alike)."""
    heard, notes = {}, []
    if not listener and SOUND not in server.can:
        return heard, notes
    for i, (start, there) in enumerate(zip(starts, start_ids, strict=True)):
        if not there:
            notes.append(f"{start.title} isn't in your library, so nothing could be compared with its sound")
            continue
        if listener:
            try:
                ids, said = listener.alike(there, HEARD, **how)
                found = server.songs(ids)
                notes += [f"{start.title}: {n}" for n in said]
                if found:
                    heard[i] = found
                else:
                    notes.append(f"{start.title}: {listener.name} has nothing that sounds like it, or hasn't heard it")
                continue
            except Exception as e:  # noqa: BLE001 - the server may have a plugin
                why = f"HTTP {e.status}" if getattr(e, "status", None) else type(e).__name__
                lost = ", so the style isn't used" if how.get("style") else ""
                notes.append(f"{listener.name} didn't answer ({why}){lost}")
                listener = None
                if SOUND not in server.can:
                    break
        try:
            found = server.sounds_like(there, HEARD)
        except Exception as e:  # noqa: BLE001 - the services carry on
            notes.append(f"{start.title}: {server.name} couldn't say what sounds like it ({type(e).__name__})")
            continue
        if found is None:
            notes.append(f"{server.name} can't say what sounds alike: it has no plugin for that, or it's off")
            break
        if not found:
            notes.append(f"{start.title}: nothing sounds like it, or it hasn't been analysed yet")
            continue
        heard[i] = found
    return heard, notes


def closeness(place):
    return 1 / (1 + place / 25)


def helpers(heard, starts, count):
    """The owned songs that sound most like the starting ones, each by another artist, to
    start from as well."""
    homes = set().union(*(credited(s.artist) for s in starts))
    points, entries = {}, {}
    for songs in heard.values():
        once = set()  # a song owned on several albums has one say, that of its closest copy
        for place, e in enumerate(songs):
            who, title = artist_key(first_credited(e["artist"])), title_key(e["title"])
            plain = title and not version_of(e["title"]) and not SEASONAL.search(f"{e['title']} {e.get('album') or ''}")
            if who and plain and (who, title) not in once and not credited(e["artist"]) & homes:
                once.add((who, title))
                entries.setdefault((who, title), e)
                points[who, title] = points.get((who, title), 0) + closeness(place)
    out, taken = [], set()
    for who, title in sorted(points, key=lambda k: (-points[k], k)):
        if len(out) < count and who not in taken:
            taken.add(who)
            e = entries[who, title]
            out.append(Entry(1, e["artist"], e["title"], e.get("album"), mbid=e.get("mbid"), length=e.get("length")))
    return out


def add_heard(artists, songs, heard, starts, *, add):
    """Mark the songs that sound like a starting song. add: those no service spoke of
    become candidates too."""
    itself = {(artist_key(start.artist), title_key(start.title)) for start in starts}
    festive = any(SEASONAL.search(f"{s.title} {s.album or ''}") for s in starts)
    wanted = set().union(*(version_of(s.title) for s in starts))
    for i, found in heard.items():
        for place, e in enumerate(found):
            title, first = title_key(e["title"]), artist_key(first_credited(e["artist"]))
            who = [first, *sorted(credited(e["artist"]) - {first})]
            if not first or not title or any((w, title) in itself for w in who) or version_of(e["title"]) - wanted:
                continue
            if SEASONAL.search(f"{e['title']} {e.get('album') or ''}") and not festive:
                continue
            song = next((songs[w, title] for w in who if (w, title) in songs), None)
            if song is None:
                if not add:
                    continue
                by = next((w for w in who if w in artists), first)
                artists.setdefault(by, Artist(first_credited(e["artist"])))
                song = songs[by, title] = Song(e["artist"], by, e["title"], e.get("album"), e.get("length"))
            song.owned = song.owned or e
            song.heard[i] = max(closeness(place), song.heard.get(i, 0))


class Clock:
    """How long each part took: {part: seconds}."""

    def __init__(self):
        self.laps, self.last = {}, time.monotonic()

    def lap(self, part):
        now = time.monotonic()
        self.laps[part], self.last = round(now - self.last, 1), now


def slowest(took):
    return {name: round(max(s for n, s in took if n == name), 1) for name in sorted({n for n, _ in took})}


@dataclass
class Prepared:
    """Everything a radio needs, before any knob but the distance's reach is used."""

    starts: list  # of Entry
    start_ids: list  # the music server's, or None
    artists: dict
    songs: dict
    services: list
    notes: list
    each: list  # the artists for each starting song and helper alone (one: the same as artists)
    helpers: list = field(default_factory=list)  # of Entry: owned songs that sound like the starting ones
    helping: float = HELPER  # what each of those counts, next to a starting song
    listened: list = field(default_factory=list)  # which starting songs were compared by sound
    took: dict = field(default_factory=dict)  # seconds for each part of this
    services_took: dict = field(default_factory=dict)  # and each service's slowest answer (empty: all kept)

    @property
    def homes(self):
        return {artist_key(start.artist) for start in self.starts}

    @property
    def origin(self):
        """The songs it was made from."""
        return self.starts

    def reason(self, song):
        return why(song, self.artists[song.by], self.homes, self.titles)

    def play(self, settings, seed, kept=None):
        return play(self, settings, seed, kept)

    @property
    def titles(self):
        return [start.title for start in self.starts + self.helpers]

    @property
    def vouching(self):
        """Which of the starting songs and helpers can say that a song is related: those that
        count in full and that a service knows. None if there are no such: then nobody can be asked."""
        first = len(self.starts) if self.styled else 0
        return {i for i, w in enumerate(self.weights) if i >= first and w >= 1 and len(self.each[i]) > THIN}

    @property
    def styled(self):
        return self.helping >= 1 and bool(self.helpers)

    @property
    def weights(self):
        return [1.0] * len(self.starts) + [self.helping] * len(self.helpers)


def looks_at_library(settings):
    """Does it matter for these settings what's owned?"""
    return settings.new is not None or settings.old_favourites > 0


class Radio:
    """Gets a starting song's candidates together, for one user."""

    def __init__(self, cfg, state, trawlerr, server, *, user, now=time.time, known=None):
        """known: {(artist, title): (MusicBrainz ID, ID on the server)} of starting songs that
        needn't be looked up."""
        self.known = known or {}
        self.cfg, self.state, self.trawlerr, self.server = cfg, state, trawlerr, server
        self.user, self.now = user, now
        self.took = []  # (service, seconds) for each time one was asked
        self.asked = set()  # what of that is kept: (seed, depth, service)

    def gather(self, start, services, depth, *, fresh=False, slow=()):
        """({service: answer}, [notes]). Asks the services side by side, or uses what they
        said in the last few hours. slow: the services to leave their slow part out of."""
        seed = f"{__version__}|{artist_key(start.artist)}|{title_key(start.title)}"  # an update asks anew
        since = self.now() - CACHE_S
        kept = {d: self.state.gathered(seed, d, since) for d in {1, depth}}
        if fresh:  # only what was asked for this very radio
            kept = {d: {k: v for k, v in got.items() if (seed, d, k) in self.asked} for d, got in kept.items()}
        answers, notes = {}, []

        def one(name):
            far = depth if tools.GATHERERS[name].deeper else 1
            as_kept = f"{name}, artists only" if name in slow else name
            if as_kept in kept[far]:
                return kept[far][as_kept]
            began = time.monotonic()
            try:
                got = tools.gather(self.cfg, self.user, name, start, far, songs=name not in slow)
            finally:
                self.took.append((name, time.monotonic() - began))
            # an answer with holes in it is asked for again soon, but not every time: that
            # would keep a service busy that's busy already
            kept_for = HOLES_S if got["notes"] else CACHE_S
            self.state.keep_gathered(seed, as_kept, far, got, self.now() - CACHE_S + kept_for)
            self.asked.add((seed, far, as_kept))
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

    def find(self, text):
        """(the starting song, its ID on the music server or None, [notes])"""
        if isinstance(text, tuple) and text in self.known:
            start, (mbid, start_id) = named(text), self.known[text]
            start.mbid = mbid or None
            return start, start_id, []
        start, start_id, note = start_song(text, self.trawlerr, self.user)
        if not start.mbid or not start_id:
            with contextlib.suppress(Exception):  # it only helps; the library is read again later
                there = known_there(self.server, start) or {}
                start.mbid, start_id = start.mbid or there.get("mbid"), start_id or there.get("server_song_id")
        return start, start_id, [note] if note else []

    def prepare(self, texts, settings, *, style="", fresh=False):
        """texts: the starting songs, "Artist - Title" or (artist, title); the first gives the radio its name.
        style: a word or a few that say which side of them is meant, such as "disco"."""
        listener, style = sound.connect(self.cfg), " ".join(style.split())
        clock, self.took = Clock(), []
        if style and not (listener and settings.weight_sound):
            raise ValueError("a style needs AudioMuse-AI ([audiomuse]), and weight_sound above 0")
        services = [s for s in tools.GATHERERS if getattr(settings, f"weight_{s}")]
        if not services:
            raise ValueError("every service is turned off (weight_deezer and the others are 0)")
        depth = 2 if settings.distance >= FAR else 1
        # trawlerr's lookup can take long, when MusicBrainz is busy. Only ListenBrainz needs
        # what it says; the others are asked meanwhile, and their answers are kept for later
        early = [s for s in services if s != "listenbrainz"]
        with ThreadPoolExecutor(MOST_STARTS) as workers:
            names = [n for n in map(named, texts) if n] if len(texts) <= MOST_STARTS else []
            for n in names if early else []:
                workers.submit(self.gather, n, early, depth, fresh=fresh)
            looked_up = [self.find(text) for text in texts]
        found, seen = [], set()
        for start, start_id, notes in looked_up:
            key = (artist_key(start.artist), title_key(start.title))
            if key not in seen:
                seen.add(key)
                found.append((start, start_id, notes))
        if len(found) > MOST_STARTS:
            raise ValueError(f"{len(found)} starting songs are too many: {MOST_STARTS} at most")
        clock.lap("starting songs")
        pools, notes, used, heard, also = [], [], set(), {}, []
        starts = [f[0] for f in found]
        if settings.weight_sound:
            how = {"mix": settings.sound_mix, "style": style, "style_share": settings.weight_style}
            heard, notes = hear(self.server, starts, [f[1] for f in found], listener, **how)
        clock.lap("sound")
        # Deezer says which songs are an artist's best known ones, and much sooner
        slow = {"listenbrainz"} if not settings.listenbrainz_songs and "deezer" in services else set()

        def ask_about(entries):
            """What the services say about each of these, all looked up at once."""
            with ThreadPoolExecutor(max(1, len(entries))) as workers:
                jobs = [workers.submit(self.gather, e, services, depth, fresh=fresh, slow=slow) for e in entries]
                return [job.result() for job in jobs]

        # some of them no service knows: then the next one is tried
        could, tried = helpers(heard, starts, 2 * MORE_HELPERS), []
        wanted = max(settings.sound_starts, MORE_HELPERS if style else 0)
        several = len(found) + len(could) > 1
        for (start, _, said), (answers, more) in zip(found, ask_about(starts), strict=True):
            which = f"{start.title}: " if several else ""
            if not any(a["artists"] or a["songs"] for a in answers.values()):
                notes.append(f"{which}no service has anything for this song")
            notes += [which + n for n in said + more]
            used |= set(answers)
            pools.append((start, *pool(start, answers)))
        if all(len(some) <= THIN for _, some, _ in pools):
            # the helpers are all there is: a few of them can agree on something
            wanted = max(wanted, MORE_HELPERS)
        while len(also) < wanted and could:
            batch, could = could[: wanted - len(also)], could[wanted - len(also) :]
            for e, (answers, more) in zip(batch, ask_about(batch), strict=True):
                if not any(a["artists"] or a["songs"] for a in answers.values()):
                    tried.append(e.title)
                    continue
                notes += [f"{e.title}: {n}" for n in more]
                used |= set(answers)
                also.append(e)
                pools.append((e, *pool(e, answers)))
        if tried:
            notes.append(f"no service knows {', '.join(tried)}, so it didn't help")
        clock.lap("services")
        owned_too = settings.new is not None
        if not any(songs or len(artists) > 1 for _, artists, songs in pools) and not (heard and owned_too):
            raise ValueError("no service has anything to go on: " + "; ".join(notes))
        artists, songs = join(pools, len(starts))
        try:
            library(self.server, artists, songs, starts, add=looks_at_library(settings))
        except Exception as e:  # noqa: BLE001
            if looks_at_library(settings):
                raise
            notes.append(f"the library couldn't be read, so owned songs aren't marked ({type(e).__name__})")
        add_heard(artists, songs, heard, starts, add=owned_too)
        lately = self.state.memory.offered_since(self.user.name, self.now() - RECENT_S)
        for s in songs.values():
            s.recent = any((who, title_key(s.title)) in lately for who in credited(s.artist) | {s.by})
            s.old = old_favourite(s.owned, self.now())
        met = {who for who, _ in lately}
        for key, a in artists.items():
            a.recent = key in met
        clock.lap("library")
        if facts.limited(settings):
            notes += facts.learn(self.cfg, self.state, self.user, songs, now=self.now)
            clock.lap("years and genres")
        each = [some for _, some, _ in pools]
        ids = [f[1] for f in found]
        counts = 1.0 if style and heard else HELPER
        return Prepared(
            starts,
            ids,
            artists,
            songs,
            sorted(used),
            notes,
            each,
            also,
            counts,
            sorted(heard),
            clock.laps,
            slowest(self.took),
        )


def play(p, settings, seed, kept=None):
    """(songs in order, notes) for these settings. The same seed gives the same luck. kept:
    as draw has it."""
    homes = p.homes
    rank_all(p, settings)
    usable, limits, unknown = {}, facts.limited(settings), 0
    for key, s in p.songs.items():
        a = p.artists[s.by]
        wanted = said(s) or settings.new is not None or (s.old and settings.old_favourites)
        fits = a.fit > 0 or s.by in homes or (s.heard and settings.weight_sound)
        if fits and wanted and limits:
            fits, too_little = facts.fits(s, settings)
            unknown += too_little
        if fits and wanted:
            score(
                s, a, p.services, settings, counts=p.weights, listened=p.listened, vouching=p.vouching, styled=p.styled
            )
            s.parts["old"] = int(s.old and settings.old_favourites > 0)
            usable[key] = s
    chosen, note = draw(usable, homes, settings, seed, kept)
    notes = [note] if note else []
    if unknown and len(chosen) + len(homes) + sum((kept or {}).values()) < settings.length:
        what = " or ".join(
            [*(["year"] if settings.from_year or settings.to_year else []), *(["genre"] if settings.genres else [])]
        )
        notes.append(f"{unknown} songs were left out because nobody knows their {what}")
    return arrange(chosen, p.artists), notes
