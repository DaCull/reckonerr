"""A radio without a starting song: from what the listener has been playing.

It starts from a few songs they played or starred lately, by different artists. Those may
have nothing in common, so each gets a radio of its own and an equal share of the playlist,
and they aren't in it themselves: the listener knows them already."""

import dataclasses
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import radio
from .gather import artist_key, credited, first_credited, title_key

DAY_S = 86400
LATELY_S = 30 * DAY_S
PICKS = 4
SIDE_BY_SIDE = 2  # radios gathered at a time: each asks several services at once
NAME = "What I've been playing"


# -- what to start from --------------------------------------------------------------------
def weight(e, now):
    """How much a played song says about what they like just now; 0: leave it out."""
    if 0 < (e.get("rating") or 0) <= 2:
        return 0.0
    liked = 2.5 if e.get("starred") or (e.get("rating") or 0) >= 4 else 1.0
    age = max(0, now - e["played"]) if e.get("played") else LATELY_S
    return liked * math.log2(1 + max(1, e.get("plays") or 0)) * math.exp(-age / (14 * DAY_S))


def picks(server, state, user, *, now=time.time, seed=0, count=PICKS, before=()):
    """Songs to start from, [(artist, title)], by different artists. before: what it started
    from the last time, which isn't used again if there's enough else."""
    at, hidden = now(), state.hidden_artists(user.name)
    played = [e for e in server.played_lately() if e.get("played") and at - e["played"] <= LATELY_S]
    used = {(artist_key(first_credited(a)), title_key(t)) for a, t in before}
    out, taken = [], {who for who, _ in used}

    def add(entries):
        found = {}
        for e in entries:
            who, title = artist_key(first_credited(e["artist"])), title_key(e["title"])
            festive = radio.SEASONAL.search(f"{e['title']} {e.get('album') or ''}")
            how = weight(e, at)
            if who and title and how and not festive and not credited(e["artist"]) & hidden.keys():
                found[who, title] = max((how, e["artist"], e["title"]), found.get((who, title), (0, "", "")))
        # the likelier the better they fit, but not always the same ones
        chance = {k: math.log(v[0]) - math.log(-math.log(radio.luck(seed, k) or 1e-12)) for k, v in found.items()}
        for key in sorted(found, key=lambda k: (-chance[k], k)):
            if len(out) < count and key[0] not in taken and key not in used:
                taken.add(key[0])
                out.append(found[key][1:])

    add(played)
    if len(out) < count:
        add(server.starred())
    if len(out) < count and used:  # they play little else: the same again, then
        taken, used = {artist_key(first_credited(a)) for a, _ in out}, set()
        add(played)
    if not out:
        raise ValueError("there's nothing to go by yet: play or star a few songs in your music app first")
    return out


# -- the radios put together -------------------------------------------------------------------
@dataclass
class Mix:
    """Several songs' radios as one: what radio.Prepared is for a single one."""

    parts: list  # of radio.Prepared
    songs: dict  # (artist, title) -> Song, of all of them; what's taken out of here isn't used
    notes: list = field(default_factory=list)
    whose: dict = field(default_factory=dict)  # id of a chosen song -> the part it's from

    starts = start_ids = helpers = ()  # none of its songs is one that has to be in it

    @property
    def origin(self):
        return [s for p in self.parts for s in p.starts]

    @property
    def homes(self):
        return set()

    @property
    def titles(self):
        return [s.title for s in self.origin]

    @property
    def services(self):
        return sorted({s for p in self.parts for s in p.services})

    @property
    def took(self):
        return {k: round(sum(p.took.get(k, 0) for p in self.parts), 1) for k in self.parts[0].took}

    @property
    def services_took(self):
        names = {n for p in self.parts for n in p.services_took}
        return {n: max(p.services_took.get(n, 0) for p in self.parts) for n in sorted(names)}

    def reason(self, song):
        part = self.whose[id(song)]
        return f"because you play {part.starts[0].title}: {part.reason(song)}"

    def play(self, settings, seed, kept=None):
        """As radio.play, with a fair share for each of the songs it started from."""
        kept, left = dict(kept or {}), dict(self.songs)
        want = max(0, settings.length - sum(kept.values()))
        chosen, notes = [[] for _ in self.parts], []

        def more(i, count):
            part = self.parts[i]
            some = dataclasses.replace(part, songs={k: s for k, s in part.songs.items() if k in left})
            length = count + len(part.homes) + sum(kept.values())  # as radio.draw counts
            songs, _ = radio.play(some, dataclasses.replace(settings, length=length), seed, kept=kept)
            for s in songs:
                kept[s.by] = kept.get(s.by, 0) + 1
                self.whose[id(s)] = part
                for who in credited(s.artist) | {s.by}:
                    left.pop((who, title_key(s.title)), None)
            chosen[i] += songs

        for i in range(len(self.parts)):
            more(i, want * (i + 1) // len(self.parts) - want * i // len(self.parts))
        for i in range(len(self.parts)):  # what one couldn't fill goes to the others
            if missing := want - sum(map(len, chosen)):
                more(i, missing)
        out = [songs[n] for n in range(max(map(len, chosen), default=0)) for songs in chosen if n < len(songs)]
        if len(out) < want:
            notes.append(f"{len(out)} of {want} songs: nothing else fits these settings")
        return out, notes


def prepare(make, starts, settings, *, style="", fresh=False):
    """make(): a new radio.Radio for the listener. A song that nothing goes with is left out."""
    parts, notes = [], []
    with ThreadPoolExecutor(SIDE_BY_SIDE) as workers:
        jobs = [workers.submit(make().prepare, [s], settings, style=style, fresh=fresh) for s in starts]
        for (_, title), job in zip(starts, jobs, strict=True):
            try:
                part = job.result()
            except ValueError as e:
                notes.append(f"{title}: {e}")
                continue
            parts.append(part)
            notes += [n if n.startswith(title) else f"{title}: {n}" for n in part.notes]
    if not parts:
        raise ValueError("; ".join(notes))
    songs = {}
    known = {(artist_key(s.artist), title_key(s.title)) for p in parts for s in p.starts}
    for p in parts:
        for key, s in p.songs.items():
            if key not in known:
                songs.setdefault(key, s)
    return Mix(parts, songs, notes)
