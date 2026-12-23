"""Playlist sources: files (Exportify CSV, JSPF, M3U, plain text) and ListenBrainz.

Each becomes a Source: a title, a stable key (so re-importing updates the same
playlist) and an ordered list of entries. The tools that use these: tools.py."""

import csv
import io
import json
import os
import re
import urllib.parse
from dataclasses import dataclass, field

from .util import http_json

MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
LB_ID = re.compile(r"lb:([0-9a-f-]{36})", re.IGNORECASE)
LB_PLAYLIST = re.compile(r"listenbrainz\.org/playlist/([0-9a-f-]{36})", re.IGNORECASE)


@dataclass
class Entry:
    position: int  # 1-based, in the source's order
    artist: str = ""
    title: str = ""
    album: str | None = None
    isrc: str | None = None
    mbid: str | None = None
    length: float | None = None  # seconds
    reason: str | None = None  # why it's in the list, for the listener

    @property
    def label(self):
        return f"{self.artist} - {self.title}".strip(" -") or self.mbid or self.isrc or "?"


@dataclass
class Source:
    title: str
    key: str  # e.g. "lb:<mbid>" or "file:<name>"
    ref: str  # what the user gave
    entries: list = field(default_factory=list)
    tool: str = ""  # what made the list (tools.py)
    tool_version: str = ""


CREATED_FOR = {  # lb:<kind> -> how ListenBrainz titles them
    "weekly-exploration": "weekly exploration",
    "weekly-jams": "weekly jams",
    "daily-jams": "daily jams",
}


def is_listenbrainz(ref):
    ref = ref.strip()
    return bool(
        LB_PLAYLIST.search(ref)
        or LB_ID.fullmatch(ref)
        or ref.lower().removeprefix("lb:") in CREATED_FOR
        and ref.lower().startswith("lb:")
    )


def from_listenbrainz(ref, url, token="", user=""):
    """A ListenBrainz playlist: its URL, lb:<playlist mbid>, or lb:weekly-exploration /
    lb:weekly-jams / lb:daily-jams (the newest one ListenBrainz made for the user: a new
    playlist each time, so the key stays the same)."""
    kind = ref.strip().lower().removeprefix("lb:")
    if kind in CREATED_FOR:
        return created_for(kind, url, user, ref)
    m = LB_PLAYLIST.search(ref) or LB_ID.fullmatch(ref.strip())
    return listenbrainz(m.group(1).lower(), url, token, ref)


def from_file(ref):
    """An Exportify CSV, JSPF, M3U or text file."""
    if not os.path.isfile(ref):
        raise ValueError(f"no such file: {ref} (or give a ListenBrainz playlist URL)")
    stem, ext = os.path.splitext(os.path.basename(ref))
    with open(ref, encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    ext = ext.lower()
    if ext == ".csv":
        entries = exportify(text)
    elif ext in (".m3u", ".m3u8"):
        entries = m3u(text)
    elif ext in (".jspf", ".json"):
        title, entries = jspf(json.loads(text))
        stem = title or stem
    else:
        entries = plain(text)
    if not entries:
        raise ValueError(f"no tracks found in {ref}")
    return Source(stem, f"file:{os.path.splitext(os.path.basename(ref))[0].lower()}", ref, entries)


def _col(row_keys, *names):
    """The first header that matches one of the names (case-insensitive)."""
    lower = {k.strip().lower(): k for k in row_keys if k}
    for n in names:
        if n in lower:
            return lower[n]
    return None


def exportify(text):
    """Exportify's CSV (Spotify playlists): names, album, duration and ISRC."""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return []
    f = reader.fieldnames
    c_title = _col(f, "track name", "name", "title")
    c_artist = _col(f, "artist name(s)", "artist name", "artist names", "artist", "artists")
    c_album = _col(f, "album name", "album")
    c_ms = _col(f, "track duration (ms)", "duration (ms)", "duration_ms")
    c_isrc = _col(f, "isrc")
    if not (c_title and c_artist):
        raise ValueError("the CSV has no track name and artist columns (is it an Exportify export?)")
    out = []
    for row in reader:
        title = (row.get(c_title) or "").strip()
        artist = (row.get(c_artist) or "").strip().replace(";", ", ")
        if not title:
            continue
        ms = row.get(c_ms) if c_ms else None
        out.append(
            Entry(
                len(out) + 1,
                artist,
                title,
                (row.get(c_album) or "").strip() or None if c_album else None,
                (row.get(c_isrc) or "").strip() or None if c_isrc else None,
                None,
                int(ms) / 1000.0 if ms and str(ms).strip().isdigit() else None,
            )
        )
    return out


def _split_name(text):
    """'01 - Artist - Title' or 'Artist - Title' -> (artist, title)."""
    text = re.sub(r"^\s*\d{1,3}\s*[-.]\s*", "", text.strip())
    if " - " in text:
        artist, title = text.split(" - ", 1)
        return artist.strip(), title.strip()
    return "", text


def m3u(text):
    """M3U/M3U8: #EXTINF:<seconds>,Artist - Title lines, or file names alone."""
    out, pending = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper().startswith("#EXTINF:"):
            dur, _, name = line[8:].partition(",")
            artist, title = _split_name(name)
            try:
                secs = float(dur)
            except ValueError:
                secs = None
            pending = Entry(0, artist, title, length=secs if secs and secs > 0 else None)
            continue
        if line.startswith("#"):
            continue
        if pending is None:  # a bare path: guess from the file name
            artist, title = _split_name(os.path.splitext(re.split(r"[\\/]", line)[-1])[0])
            pending = Entry(0, artist, title)
        if pending.title:
            pending.position = len(out) + 1
            out.append(pending)
        pending = None
    return out


def plain(text):
    """One 'Artist - Title' per line; # starts a comment."""
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or " - " not in line:
            continue
        artist, title = line.split(" - ", 1)
        out.append(Entry(len(out) + 1, artist.strip(), title.strip()))
    return out


def jspf(data):
    """JSPF (ListenBrainz's playlist format): title, creator, album, duration, recording MBID."""
    pl = (data or {}).get("playlist") or {}
    out = []
    for t in pl.get("track") or []:
        ids = t.get("identifier") or []
        ids = [ids] if isinstance(ids, str) else ids
        mbid = next((m.group(0).lower() for i in ids if (m := MBID.search(str(i)))), None)
        dur = t.get("duration")
        out.append(
            Entry(
                len(out) + 1,
                (t.get("creator") or "").strip(),
                (t.get("title") or "").strip(),
                (t.get("album") or "").strip() or None,
                None,
                mbid,
                dur / 1000.0 if isinstance(dur, (int, float)) and dur > 0 else None,
            )
        )
    return (pl.get("title") or "").strip(), [e for e in out if e.title or e.mbid]


def listenbrainz(playlist_mbid, lb_url, token, ref):
    headers = {"Authorization": f"Token {token}"} if token else {}
    data = http_json("GET", f"{lb_url.rstrip('/')}/1/playlist/{playlist_mbid}", headers=headers)
    title, entries = jspf(data)
    if not entries:
        raise ValueError(f"ListenBrainz playlist {playlist_mbid} has no tracks")
    return Source(title or f"ListenBrainz {playlist_mbid[:8]}", f"lb:{playlist_mbid}", ref, entries)


def created_for(kind, lb_url, lb_user, ref):
    if not lb_user:
        raise ValueError(f"{ref} needs the user's listenbrainz_user in the config")
    who = urllib.parse.quote(lb_user, safe="")
    data = http_json("GET", f"{lb_url.rstrip('/')}/1/user/{who}/playlists/createdfor", params={"count": 100})
    want = CREATED_FOR[kind]
    found = []
    for item in (data or {}).get("playlists") or []:
        pl = item.get("playlist") or item
        title = pl.get("title") or ""
        m = MBID.search(str(pl.get("identifier") or ""))
        if m and title.lower().startswith(want):
            found.append((pl.get("date") or "", m.group(0).lower(), title))
    if not found:
        raise ValueError(f"ListenBrainz hasn't made a {want.title()} playlist for {lb_user} yet")
    _date, mbid, title = max(found)
    src = listenbrainz(mbid, lb_url, "", ref)
    return Source(want.title(), f"lb:{lb_user}:{kind}", ref, src.entries)
