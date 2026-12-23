"""The client for trawlerr. (Music servers: servers.py.)"""

import time

from .util import http_json

MIN_TRAWLERR = (0, 5, 0)  # blocks per user (the `user` on checks and requests)

# trawlerr says which song a track became by Navidrome's name; reckonerr says server_song_id
THEIR_SONG_ID, SONG_ID = "navidrome_id", "server_song_id"


def _neutral(answer):
    """trawlerr's word for the music server's song ID, in reckonerr's."""
    return {SONG_ID if k == THEIR_SONG_ID else k: v for k, v in answer.items()}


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
        return _neutral(self._get("/api/v1/library/check", params) or {})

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
            {**_neutral(t), "state": t.get("state") or "unknown"} if isinstance(t, dict) else {"state": "unknown"}
            for t in tracks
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
