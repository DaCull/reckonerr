"""Clients for the two services reckonerr talks to: trawlerr and Navidrome."""

import time

from . import __version__
from .util import HttpError, http_json

MIN_TRAWLERR = (0, 5, 0)  # blocks per user (the `user` on checks and requests)
STALL_S = 3600  # longer than trawlerr's own track timeout (30 minutes)


def version_tuple(text):
    parts = []
    for p in str(text or "").split(".")[:3]:
        digits = "".join(c for c in p if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts + [0] * (3 - len(parts)))


class Trawlerr:
    def __init__(self, url, api_key):
        self.url, self.headers = url.rstrip("/"), {"X-Api-Key": api_key}
        self._version_ok = False

    def require_version(self):
        """Refuse an older trawlerr: one that ignores `user` would put songs a user
        blocked into their playlists without saying so."""
        if self._version_ok:
            return
        found = (self.health() or {}).get("version")
        if version_tuple(found) < MIN_TRAWLERR:
            need = ".".join(map(str, MIN_TRAWLERR))
            raise RuntimeError(f"trawlerr {found or '(unknown version)'} is too old: reckonerr needs {need} or later")
        self._version_ok = True

    def _get(self, path, params=None):
        return http_json("GET", self.url + path, params=params, headers=self.headers)

    def key_kind(self):
        """ "fetch" (the bots' key), "key" (trawlerr's admin key), or None if unknown."""
        try:
            return (self._get("/api/v1/me") or {}).get("how") or None
        except Exception:  # noqa: BLE001 - an older trawlerr, or the web UI turned off
            return None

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
        self.require_version()
        return self._get("/api/v1/library/check", params)

    def request(self, tracks, client="reckonerr", review=False, settings=None):
        """settings: review_window (seconds) and on_timeout for the tracks held for review."""
        self.require_version()
        body = {"client": client, "review": review, "tracks": tracks, **(settings or {})}
        return http_json("POST", self.url + "/api/v1/requests", headers=self.headers, body=body)["id"]

    def decide(self, job_id, track, body):
        """Answer a track waiting in review (accept, pick, another, retry, cancel) or reject a fetched one."""
        url = f"{self.url}/api/v1/requests/{job_id}/tracks/{track}"
        return http_json("POST", url, headers=self.headers, body=body)

    def status(self, job_id):
        """A request's status, checked once here so the rest of reckonerr can rely on
        its shape: tracks is a list of dicts that each have a state."""
        st = self._get(f"/api/v1/requests/{job_id}")
        if not isinstance(st, dict):
            raise ValueError(f"trawlerr sent no status for request {job_id}")
        tracks = st.get("tracks") if isinstance(st.get("tracks"), list) else []
        st["tracks"] = [
            {**t, "state": t.get("state") or "unknown"} if isinstance(t, dict) else {"state": "unknown"} for t in tracks
        ]
        st["progress"] = str(st.get("progress") or "")
        return st

    def wait(
        self, job_id, progress=lambda st: None, poll=5, *, sleep=time.sleep, stall_s=STALL_S, clock=time.monotonic
    ):
        """Until trawlerr has nothing left to do for the request (done, or waiting for
        review). Gives up (TimeoutError) when nothing about it has changed for stall_s."""
        clock = clock or time.monotonic
        last, since = None, clock()
        while True:
            st = self.status(job_id)
            progress(st)
            tracks = st.get("tracks") or []
            if st.get("done") or (
                st.get("settled") and all(t.get("state") not in ("queued", "working") for t in tracks)
            ):
                return st
            now_seen = [(t.get("state"), t.get("progress")) for t in tracks]
            if now_seen != last:
                last, since = now_seen, clock()
            elif clock() - since > stall_s:
                raise TimeoutError(
                    f"trawlerr request {job_id} hasn't moved in {stall_s // 60} minutes; try again later"
                )
            sleep(poll)


class Navidrome:
    """The Subsonic API, as one user (their own API key: Navidrome's Players & API keys)."""

    def __init__(self, url, api_key):
        self.url, self.api_key = url.rstrip("/"), api_key

    def _call(self, endpoint, **params):
        """Reads are repeated when the server is briefly unwell; changes never are
        (Subsonic makes changes with GET too, and one may have been carried out
        although its answer was an error)."""
        retries = 2 if endpoint.startswith("get") or endpoint in ("ping", "tokenInfo") else 0
        base = {"apiKey": self.api_key, "v": "1.16.1", "c": f"reckonerr-{__version__}", "f": "json"}
        data = http_json("GET", f"{self.url}/rest/{endpoint}", params={**base, **params}, retries=retries)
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
        if not pl.get("id"):  # going on without it would make another one at every run
            raise HttpError(400, "createPlaylist", "Navidrome didn't say which playlist it made")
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
