"""Which songs sound alike, asked of AudioMuse-AI itself.

It has two models, and each hears something else: MusiCNN the broad kind of music, DCLAP
the finer style. Navidrome's plugin passes on one of them at a time. Songs that rank well
with both are better matches than either's own favourites, so here both are asked, and
their distances are put on one scale and added up."""

import math

from .util import HttpError, http_json

LISTED = 2000  # songs to ask each model for: a song far down one list can still be high on the other


def blend(lists, shares):
    """Song IDs, closest first, from one {song ID: distance} per model. shares: how much
    each model counts. Distances of different models can't be compared, so each is counted
    in standard deviations from its own list's average; a song that isn't on a list counts
    as the last one there."""
    points = {}
    for i, (found, share) in enumerate(zip(lists, shares, strict=True)):
        if not found or not share:
            continue
        mean = sum(found.values()) / len(found)
        spread = math.sqrt(sum((d - mean) ** 2 for d in found.values()) / len(found)) or 1.0
        worst = (mean - max(found.values())) / spread
        for song in {s for other in lists for s in other}:
            near = (mean - found[song]) / spread if song in found else worst
            points.setdefault(song, [0.0] * len(lists))[i] = near * share
    return sorted(points, key=lambda s: (-sum(points[s]), s))


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class AudioMuse:
    """AudioMuse-AI's own API. Its song IDs are the music server's."""

    name = "AudioMuse-AI"

    def __init__(self, url, api_token=""):
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_token}"} if api_token else {}

    def _call(self, method, path, **kw):
        return http_json(method, f"{self.url}/api/{path}", headers=self.headers, **kw)

    def ping(self):
        """How many songs it can compare. Raises if it can't be reached or refuses the token."""
        said = self._call("GET", "clap/stats")
        return said.get("num_embeddings", said.get("song_count")) if isinstance(said, dict) else None

    def _musicnn(self, song_id):
        plain = {"eliminate_duplicates": "false", "mood_similarity": "false", "radius_similarity": "false"}
        rows = self._call("GET", "similar_tracks", params={"item_id": song_id, "n": LISTED, **plain})
        return self._distances(rows, song_id, lambda r: r.get("distance"))

    def _dclap(self, song_id):
        body = {"item_id": song_id, "limit": LISTED, "eliminate_duplicates": False, "radius_similarity": False}
        said = self._call("POST", "clap/search_by_song", body=body)
        rows = said.get("results") if isinstance(said, dict) else None
        return self._distances(rows, song_id, lambda r: -r["similarity"] if _number(r.get("similarity")) else None)

    @staticmethod
    def _distances(rows, song_id, far):
        out = {}
        for r in rows if isinstance(rows, list) else []:
            there = r.get("item_id") if isinstance(r, dict) else None
            if isinstance(there, str) and there and there != song_id and _number(far(r)):
                out[there] = min(far(r), out.get(there, math.inf))
        return out

    def _style(self, song_id, style):
        """The songs that sound like a word or a few: "disco"."""
        said = self._call("POST", "clap/search", body={"query": style, "limit": LISTED})
        rows = said.get("results") if isinstance(said, dict) else None
        return self._distances(rows, song_id, lambda r: -r["similarity"] if _number(r.get("similarity")) else None)

    def alike(self, song_id, count, mix, style="", style_share=50):
        """([IDs of the songs that sound most like this one, closest first], [notes]).
        mix: DCLAP's share, 0-100. One model is enough if the other has no answer.
        style: words the songs should sound like as well, which count for style_share, 0-100."""
        lists, shares, notes, failed = [], [], [], None
        rest = 1 - style_share / 100 if style else 1
        for model, ask, share in (
            ("MusiCNN", self._musicnn, (100 - mix) * rest),
            ("DCLAP", self._dclap, mix * rest),
            ("text search", lambda s: self._style(s, style), style_share if style else 0),
        ):
            if not share:
                continue
            try:
                found = ask(song_id)
            except HttpError as e:
                if e.status == 404:  # it doesn't know the song (yet)
                    continue
                if e.status in (401, 403):
                    raise
                failed = e
                notes.append(f"{self.name}'s {model} didn't answer (HTTP {e.status})")
                continue
            if ask not in (self._musicnn, self._dclap) and not found:
                notes.append(f"{self.name} found nothing for the style {style!r}")
            lists.append(found)
            shares.append(share)
        if failed and not any(lists):
            raise failed
        return blend(lists, shares)[:count], notes


def connect(cfg):
    """AudioMuse-AI, or None if it isn't set up here."""
    return AudioMuse(cfg.audiomuse.url, cfg.audiomuse.api_token) if cfg.audiomuse.url else None
