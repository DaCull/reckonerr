"""Clients for the two services reckonerr talks to: trawlerr and Navidrome."""

import time

from . import __version__
from .util import HttpError, http_json


class Trawlerr:
    def __init__(self, url, api_key):
        self.url, self.headers = url.rstrip("/"), {"X-Api-Key": api_key}

    def _get(self, path, params=None):
        return http_json("GET", self.url + path, params=params, headers=self.headers)

    def health(self):
        return http_json("GET", self.url + "/api/v1/health")

    def check(self, entry, user=None):
        """Which recording an entry is, whether it's already playable, and (with a
        user) whether they've blocked it. Downloads nothing."""
        params = {
            k: v
            for k, v in {
                "artist": entry.artist,
                "title": entry.title,
                "album": entry.album,
                "isrc": entry.isrc,
                "mbid": entry.mbid,
                "length": f"{entry.length:.1f}" if entry.length else None,
                "user": user,
            }.items()
            if v
        }
        return self._get("/api/v1/library/check", params)

    def request(self, tracks, client="reckonerr", review=False, settings=None):
        """settings: review_window (seconds) and on_timeout for the tracks held for review."""
        body = {"client": client, "review": review, "tracks": tracks, **(settings or {})}
        return http_json("POST", self.url + "/api/v1/requests", headers=self.headers, body=body)["id"]

    def decide(self, job_id, track, body):
        """Answer a track waiting in review (accept, pick, another, retry, cancel) or reject a fetched one."""
        url = f"{self.url}/api/v1/requests/{job_id}/tracks/{track}"
        return http_json("POST", url, headers=self.headers, body=body)

    def status(self, job_id):
        return self._get(f"/api/v1/requests/{job_id}")

    def wait(self, job_id, progress=lambda st: None, poll=5, sleep=time.sleep):
        """Until trawlerr has nothing left to do for the request (done, or waiting for review)."""
        while True:
            st = self.status(job_id)
            progress(st)
            if st["done"] or (st.get("settled") and all(t["state"] not in ("queued", "working") for t in st["tracks"])):
                return st
            sleep(poll)


class Navidrome:
    """The Subsonic API, as one user (their own API key: Navidrome's Players & API keys)."""

    def __init__(self, url, api_key):
        self.url, self.api_key = url.rstrip("/"), api_key

    def _call(self, endpoint, **params):
        base = {"apiKey": self.api_key, "v": "1.16.1", "c": f"reckonerr-{__version__}", "f": "json"}
        data = http_json("GET", f"{self.url}/rest/{endpoint}", params={**base, **params})
        resp = (data or {}).get("subsonic-response") or {}
        if resp.get("status") != "ok":
            err = resp.get("error") or {}
            raise HttpError(400, endpoint, f"Navidrome: {err.get('message', 'failed')} ({err.get('code')})")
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

    def exists(self, playlist_id):
        return any(p.get("id") == playlist_id for p in self.playlists())

    def create(self, name, song_ids):
        pl = self._call("createPlaylist", name=name, songId=list(song_ids)).get("playlist") or {}
        return pl.get("id")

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
