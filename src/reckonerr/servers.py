"""Music servers: where playlists live, and where people listen.

The rest of reckonerr only knows MusicServer. Navidrome is the only one supported and
tested; another needs a class here and a line in SERVERS. A song is known by the
server's own ID for it (server_song_id elsewhere), which means nothing on another server."""

import datetime
import re
import urllib.parse
import urllib.request

from . import __version__
from .gather import credited
from .util import HttpError, http_json, norm, open_url

# extras a server may have; what needs a missing one is switched off
PLAYS = "plays"  # how often a user played each song
RATINGS = "ratings"  # their ratings and stars
LIBRARIES = "libraries"  # separate libraries on one server
SOUND = "sound"  # which songs sound alike, if a listener such as AudioMuse-AI is connected to it


class MusicServer:
    """One server, as one user. Playlists are required of every server; `can` names the
    extras it has."""

    name = "music server"
    can = frozenset()

    def ping(self):
        """Raises if the server can't be reached or the key isn't accepted."""
        raise NotImplementedError

    def username(self):
        """Whose key this is, or None if the server can't say."""
        return

    def playlists(self):
        """[{id, name}] of the playlists this user can see."""
        raise NotImplementedError

    def playlist_songs(self, playlist_id):
        """The song IDs in a playlist, in order."""
        raise NotImplementedError

    def exists(self, playlist_id):
        return any(p.get("id") == playlist_id for p in self.playlists())

    def playlist_entries(self, playlist_id):
        """The songs in a playlist, in order: server_song_id, artist, title, length, mbid,
        and for this user plays, rating (0: none), starred (None: the server can't say) and
        played (when they last played it, or None); year and genres, as far as it knows them."""
        raise NotImplementedError

    def songs_by(self, artist):
        """The library's songs with this artist in the credit, as playlist_entries has them."""
        raise NotImplementedError

    def sounds_like(self, song_id, count):
        """The library's songs that sound most like this one, closest first, as
        playlist_entries has them; None if nothing listens for this server just now."""
        return

    def songs(self, song_ids):
        """These songs as playlist_entries has them, in order, without those that this user
        can't see."""
        raise NotImplementedError

    def song_there(self, song_id):
        """Whether this song could be in a playlist: the server has it, and its file isn't
        missing just now. An error is raised, never a False."""
        raise NotImplementedError

    def create(self, name, song_ids):
        """Make a playlist; returns its ID."""
        raise NotImplementedError

    def replace(self, playlist_id, song_ids):
        """Make a playlist hold exactly these songs, in order, keeping its ID."""
        raise NotImplementedError

    def describe(self, playlist_id, comment):
        """Set a playlist's comment."""
        raise NotImplementedError

    def delete(self, playlist_id):
        """Delete a playlist."""
        raise NotImplementedError

    def played_lately(self):
        """Songs this user played in the last weeks, as playlist_entries has them, with
        `played` (when they last did)."""
        raise NotImplementedError

    def starred(self):
        """The songs this user starred, as playlist_entries has them."""
        raise NotImplementedError

    def search(self, text, count):
        """The library's songs that fit a search, best first, as playlist_entries has them."""
        raise NotImplementedError

    def stream(self, song_id, part=None):
        """A song's file, as an open HTTP answer to read from. part: a Range header's value."""
        raise NotImplementedError

    @classmethod
    def sign_in(cls, url, name, password):
        """The account's name if the password is right, else None."""
        raise NotImplementedError


class SubsonicError(HttpError):
    """The server answered, and said no. code: Subsonic's own number (70: not found)."""

    def __init__(self, endpoint, message, code=None):
        super().__init__(400, endpoint, message)
        self.code = code


NOT_FOUND = 70
SEARCH = 200  # songs per search
MANY_SONGS = 500
RECENT_ALBUMS = 40  # albums played last to look at for what was played


def timestamp(text):
    """2026-01-31T12:00:00.123456789Z as seconds; None if it isn't a time."""
    try:
        return datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


class Navidrome(MusicServer):
    """The Subsonic API, as one user (their own API key: Navidrome's Players & API keys)."""

    name = "Navidrome"
    can = frozenset({PLAYS, RATINGS, LIBRARIES, SOUND})

    def __init__(self, url, api_key):
        self.url, self.api_key = url.rstrip("/"), api_key

    def _call(self, endpoint, **params):
        """Reads are repeated when the server is briefly unwell; changes never are
        (Subsonic makes changes with GET too, and one may have been carried out
        although its answer was an error)."""
        retries = 2 if endpoint.startswith("get") or endpoint in ("ping", "tokenInfo", "search3") else 0
        base = {"apiKey": self.api_key, "v": "1.16.1", "c": f"reckonerr-{__version__}", "f": "json"}
        data = http_json("GET", f"{self.url}/rest/{endpoint}", params={**base, **params}, retries=retries)
        resp = (data or {}).get("subsonic-response") or {}
        if resp.get("status") != "ok":
            err = resp.get("error") or {}
            raise SubsonicError(
                endpoint, f"{self.name}: {err.get('message', 'failed')} ({err.get('code')})", err.get("code")
            )
        return resp

    def ping(self):
        return self._call("ping")

    def username(self):
        """Whose key this is (OpenSubsonic tokenInfo), or None if the server can't say."""
        try:
            return (self._call("tokenInfo").get("tokenInfo") or {}).get("username")
        except HttpError:
            return None

    def playlists(self):
        return (self._call("getPlaylists").get("playlists") or {}).get("playlist") or []

    def playlist_songs(self, playlist_id):
        pl = self._call("getPlaylist", id=playlist_id).get("playlist") or {}
        return [s["id"] for s in pl.get("entry") or []]

    def playlist_entries(self, playlist_id):
        pl = self._call("getPlaylist", id=playlist_id).get("playlist") or {}
        return [self._entry(s) for s in pl.get("entry") or []]

    @staticmethod
    def _entry(s):
        return {
            "server_song_id": s["id"],
            "artist": s.get("displayArtist") or s.get("artist") or "",
            "title": s.get("title") or "",
            "album": s.get("album"),
            "length": s.get("duration"),
            "mbid": s.get("musicBrainzId") or None,
            "plays": s.get("playCount") or 0,
            "rating": s.get("userRating") or 0,
            "starred": int(bool(s.get("starred"))),
            "played": timestamp(s.get("played")),
            "year": s.get("year") or None,
            "genres": [g["name"] for g in s.get("genres") or [] if g.get("name")]
            or ([s["genre"]] if s.get("genre") else []),
        }

    def played_lately(self):
        found = self._call("getAlbumList2", type="recent", size=RECENT_ALBUMS).get("albumList2") or {}
        out = {}
        for album in found.get("album") or []:
            for s in (self._call("getAlbum", id=album["id"]).get("album") or {}).get("song") or []:
                if s.get("played"):
                    out[s["id"]] = self._entry(s)
        return list(out.values())

    def starred(self):
        return [self._entry(s) for s in (self._call("getStarred2").get("starred2") or {}).get("song") or []]

    def songs_by(self, artist):
        query = norm(artist) or artist  # quotes and the like have a meaning in a search
        found = self._call("search3", query=query, songCount=MANY_SONGS, artistCount=0, albumCount=0)
        entries = [self._entry(s) for s in (found.get("searchResult3") or {}).get("song") or []]
        return [e for e in entries if credited(artist) & credited(e["artist"])]

    def sounds_like(self, song_id, count):
        """OpenSubsonic's sonicSimilarity, which a Navidrome plugin answers."""
        try:
            found = self._call("getSonicSimilarTracks", id=song_id, count=count).get("sonicMatch") or []
        except HttpError as e:
            if e.status == 404:  # no plugin for it, or it's off
                return None
            raise
        return [self._entry(m["entry"]) for m in found if (m.get("entry") or {}).get("id") not in (None, song_id)]

    def songs(self, song_ids):
        out = []
        for song_id in song_ids:
            try:
                song = self._call("getSong", id=song_id).get("song") or {}
            except SubsonicError as e:
                if e.code == NOT_FOUND:
                    continue
                raise
            if song.get("id"):
                out.append(self._entry(song))
        return out

    def song_there(self, song_id):
        """A song whose file is missing (a mount is down, say) disappears from playlists,
        but getSong still knows it. Only searches leave it out, so it's searched for."""
        try:
            song = self._call("getSong", id=song_id).get("song") or {}
        except SubsonicError as e:
            if e.code == NOT_FOUND:
                return False
            raise
        title = song.get("title") or ""
        for query in dict.fromkeys(
            (song.get("musicBrainzId"), title, f"{title} {song.get('artist') or ''}", norm(title))
        ):
            if query and query.strip():
                found = self._call("search3", query=query, songCount=SEARCH, artistCount=0, albumCount=0)
                if any(s.get("id") == song_id for s in (found.get("searchResult3") or {}).get("song") or []):
                    return True
        return False

    def create(self, name, song_ids):
        pl = self._call("createPlaylist", name=name, songId=list(song_ids)).get("playlist") or {}
        if not pl.get("id"):  # going on without it would make another one at every run
            raise SubsonicError("createPlaylist", f"{self.name} didn't say which playlist it made")
        return pl["id"]

    def replace(self, playlist_id, song_ids):
        """Make the playlist hold exactly these songs, in order, keeping its ID (so
        players that follow it keep it)."""
        self._call("createPlaylist", playlistId=playlist_id, songId=list(song_ids))
        if self.playlist_songs(playlist_id) != list(song_ids):
            # createPlaylist didn't replace the list: clear it, then add in order
            current = self.playlist_songs(playlist_id)
            if current:
                self._call("updatePlaylist", playlistId=playlist_id, songIndexToRemove=list(range(len(current))))
            if song_ids:
                self._call("updatePlaylist", playlistId=playlist_id, songIdToAdd=list(song_ids))
        return playlist_id

    def describe(self, playlist_id, comment):
        self._call("updatePlaylist", playlistId=playlist_id, comment=comment)

    def delete(self, playlist_id):
        try:
            self._call("deletePlaylist", id=playlist_id)
        except SubsonicError as e:
            if e.code != NOT_FOUND:
                raise

    def search(self, text, count):
        query = norm(text) or text
        found = self._call("search3", query=query, songCount=count, artistCount=0, albumCount=0)
        return [self._entry(s) for s in (found.get("searchResult3") or {}).get("song") or []]

    def stream(self, song_id, part=None):
        params = {
            "apiKey": self.api_key,
            "v": "1.16.1",
            "c": f"reckonerr-{__version__}",
            "id": song_id,
            "format": "raw",
        }
        url = f"{self.url}/rest/stream?{urllib.parse.urlencode(params)}"
        return open_url(urllib.request.Request(url, headers={"Range": part} if part else {}), timeout=30)

    @classmethod
    def sign_in(cls, url, name, password):
        try:  # its web page's own way: the password never ends up in an address
            body = {"username": name, "password": password}
            said = http_json("POST", url.rstrip("/") + "/auth/login", body=body, timeout=15, retries=0)
        except HttpError as e:
            if e.status in (400, 401, 403):
                return None
            raise
        return (said or {}).get("username") or None


SERVERS = {"navidrome": Navidrome}


def sign_in(cfg, name, password):
    return SERVERS["navidrome"].sign_in(cfg.navidrome.url, name, password)


def connect(cfg, user):
    """The music server, as this user."""
    return SERVERS["navidrome"](cfg.navidrome.url, user.navidrome_api_key)
