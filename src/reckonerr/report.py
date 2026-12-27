"""A report to paste into a bug report. It's for posting in public, and isn't cleaned up
afterwards: only things that can't be private are put in, such as counts, numbers,
reckonerr's own words and the names of errors. Songs, people, playlists, addresses and keys
never get near it. (trawlerr has one that works the same way.)"""

import collections
import dataclasses
import logging
import os
import platform
import re
import time

from . import __version__

DAY_S = 86400
SHOWN_TEXTS = {"import", "review.on_timeout", "review.subscription_on_timeout", "renew.at"}  # one of a few words
KNOWN = re.compile(  # what an error can say that's worth knowing, and no more of it than this
    r"HTTP \d{3}|Connection refused|Name or service not known|Temporary failure in name resolution|timed out"
    r"|No route to host|Permission denied|Read-only file system|No space left on device|database is locked|redirect"
    r"|nothing new goes with it|the playlist is empty just now",
    re.IGNORECASE,
)


def gist(e):
    """An error's kind, and the parts of its text that are the same for everybody."""
    kind = [type(e).__name__] if isinstance(e, BaseException) else []
    return ", ".join(dict.fromkeys(kind + KNOWN.findall(str(e or "")))) or "other"


class RecentLog(logging.Handler):
    """The last warnings and errors, as the message in the code (without what it was about)."""

    def __init__(self, keep=30):
        super().__init__(logging.WARNING)
        self.kept = collections.deque(maxlen=keep)

    def emit(self, record):
        ours = record.name.split(".")[0] == "reckonerr"  # another library may put anything in its message
        said = record.msg if ours and isinstance(record.msg, str) else f"(from {record.name})"
        args = record.args if isinstance(record.args, tuple) else ()
        about = [gist(a) for a in args if isinstance(a, BaseException)]
        if record.exc_info and record.exc_info[1] is not None:
            e, trace, places = record.exc_info[1], record.exc_info[2], []
            while trace is not None:
                places.append(f"{os.path.basename(trace.tb_frame.f_code.co_filename)}:{trace.tb_lineno}")
                trace = trace.tb_next
            about += [gist(e), "at " + " > ".join(places[-6:])]
        text = f"{record.levelname} {record.module}:{record.lineno} {said}"
        self.kept.append((record.created, text + (f" [{'; '.join(about)}]" if about else "")))


def _settings(cfg):
    """What's set differently from the defaults; of a text, only that it is."""
    out = [f"users: {len(cfg.users)}", f"subscriptions: {len(cfg.subscriptions)}"]
    for f in dataclasses.fields(cfg):
        section, name = getattr(cfg, f.name), f.name.rstrip("_")
        if not dataclasses.is_dataclass(section):
            continue
        for g in dataclasses.fields(section):
            value, both = getattr(section, g.name), f"{name}.{g.name}"
            if value != getattr(type(section)(), g.name):
                plain = not isinstance(value, str) or name in SHOWN_TEXTS or both in SHOWN_TEXTS
                out.append(f"{both}: {value if plain else 'set' if value else 'empty'}")
    return out


def _playlists(state, since):
    lists, radios = state.playlists(), state.radios()
    own = sum(bool(r["every"]) for r in radios)
    out = [f"playlists: {len(lists)}, radios: {len(radios)}, of which renew themselves: {own}"]
    out += [f"a renewal failed: {gist(r['said'])}" for r in radios if r["said"]][:5]
    tools = state.all(
        "SELECT tool, count(*) AS n FROM runs WHERE last_seen > ? GROUP BY tool ORDER BY n DESC", (since,)
    )
    out.append("runs in the last 7 days: " + (", ".join(f"{r['tool']} {r['n']}" for r in tools) or "none"))
    songs = state.all(
        "SELECT s.status, count(*) AS n FROM run_songs s JOIN runs r ON r.id = s.run_id WHERE r.last_seen > ? "
        "GROUP BY s.status ORDER BY n DESC",
        (since,),
    )
    out.append("their songs: " + (", ".join(f"{r['status']} {r['n']}" for r in songs) or "none"))
    return out


def _services(cfg, trawlerr, server_for):
    def tried(name, check):
        try:
            return f"{name}: {check()}"
        except Exception as e:  # noqa: BLE001 - that's what's being asked
            return f"{name}: failed ({gist(e)})"

    def version(said, key):
        number = re.match(r"[0-9.]+", str((said or {}).get(key)))
        return "ok" + (f", {number.group()}" if number else "")

    out = [tried("trawlerr", lambda: version(trawlerr.health(), "version"))]
    for i, u in enumerate(cfg.users, 1):
        out.append(tried(f"Navidrome, user {i}", lambda u=u: version(server_for(u).ping(), "serverVersion")))
    out.append(f"AudioMuse-AI: {'set up' if cfg.audiomuse.url else 'not set up'}")
    return out


def build(cfg, state, trawlerr, server_for, *, recent=None, now=time.time):
    """The report, as Markdown. recent: a RecentLog (only the running service has one)."""
    lines = [
        f"reckonerr {__version__}, Python {platform.python_version()}, {platform.system()} {platform.machine()}"
        + (", in a container" if os.path.exists("/.dockerenv") else "")
    ]

    def latest():
        if recent is None:
            return ["see the web page's report, or the container's log"]
        return [f"{round((now() - at) / 60)} min ago: {text}" for at, text in recent.kept]

    for title, some in (
        ("Services", lambda: _services(cfg, trawlerr, server_for)),
        ("Settings that aren't the default", lambda: _settings(cfg)),
        ("Playlists", lambda: _playlists(state, now() - 7 * DAY_S)),
        ("Latest warnings and errors", latest),
    ):
        lines += ["", f"## {title}"]
        try:
            lines += [f"- {x}" for x in some() or ["none"]]
        except Exception as e:  # noqa: BLE001 - the rest is worth having
            lines.append(f"- couldn't be read ({type(e).__name__})")
    return "\n".join(lines) + "\n"
