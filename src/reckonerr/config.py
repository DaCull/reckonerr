"""One TOML config file, and the environment over it: any setting as RECKONERR__SECTION__KEY
(two underscores, as the *arr apps have it), shorter names for the keys, and one listener
as RECKONERR_USER, so that a small setup needs no file."""

import dataclasses
import math
import os
import re
import tomllib
from dataclasses import dataclass, field

from .radio import Settings as RadioSettings
from .radio import setting as radio_setting

DEFAULT_PATH = "/config/reckonerr.toml"
MBID_LIKE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-", re.IGNORECASE)


@dataclass
class Trawlerr:
    url: str = "http://trawlerr:7979"
    api_key: str = ""


@dataclass
class Navidrome:
    url: str = "http://navidrome:4533"


@dataclass
class ListenBrainz:
    url: str = "https://api.listenbrainz.org"


@dataclass
class AudioMuse:
    """AudioMuse-AI, asked directly which songs sound alike. Without it the radio uses what
    the music server's own plugin says, if it has one."""

    url: str = ""
    api_token: str = ""


@dataclass
class Import:
    """What `import run` does with a track at each confidence: fetch it, hold it for
    your review in trawlerr, or skip it. (`import apply` fetches everything: you've
    seen the plan.)"""

    exact: str = "fetch"
    good: str = "fetch"
    likely: str = "review"
    doubtful: str = "review"
    name_only: str = "review"
    # for the unsure ones (the last three) of playlists that renew themselves; empty: as above
    scheduled: str = ""

    def policy(self):
        return {
            "exact": self.exact,
            "good": self.good,
            "likely": self.likely,
            "doubtful": self.doubtful,
            "name only": self.name_only,
        }


ON_TIMEOUT = ("expire", "accept", "skip")
MAX_REVIEW_HOURS = 168  # trawlerr's default ceiling (acquire.review_window_max_s)


@dataclass
class Review:
    """How long trawlerr holds an unsure track for your answer, and what happens
    then: expire (start over), accept (trawlerr's pick) or skip."""

    hours: float = 1  # import run: you're at the terminal
    on_timeout: str = "expire"
    subscription_hours: float = 48  # scheduled runs: nobody is watching
    subscription_on_timeout: str = "skip"
    # how long the last file left may wait in its uploader's queue
    queue_hours: float = 48
    subscription_queue_hours: float = 48


UNLIMITED = "unlimited"


@dataclass
class Limits:
    """How many songs automatic runs (subscriptions) may ask trawlerr for: a whole number,
    0 for none, or "unlimited". Imports you start yourself aren't limited."""

    downloads_per_run: int | str = 50
    downloads_per_day: int | str = 100  # per user, over all their subscriptions, in any 24 hours


@dataclass
class Playlists:
    """What happens to songs a listener adds to a playlist by hand, for playlists without
    a setting of their own: kept, or dropped at the next run."""

    keep_added_imports: bool = False  # playlists imported by hand
    keep_added_subscriptions: bool = False  # playlists re-imported on a schedule


@dataclass
class Server:
    """reckonerr's own web page and API."""

    host: str = "0.0.0.0"
    port: int = 7980  # 0: never listen
    web: bool = True  # the web page; without it, only the API, once there's a key for it (`reckonerr keys`)


@dataclass
class Renew:
    """Radios that renew themselves; each is turned on in its playlist's page."""

    at: str = "04:30"  # the time of day they do, "HH:MM" local
    change: int = 50  # the share of a playlist's songs that changes each time, in percent, unless it says otherwise


@dataclass
class Skips:
    """What the radio in a music app (live.py) makes of what's skipped there. A person can
    have their own, as `skips` in their [[users]] entry."""

    # when it's a skip: another song came on before both of these were reached
    played_percent: int = 50  # of a song: from here on it counts as played
    played_seconds: int = 240  # or from here on, if that's sooner; 0: only the percentage counts
    ignore_seconds: int = 2  # stopped sooner than this: it says nothing, they were going through the queue
    moved_on_seconds: int = 10  # a song that was stopped is skipped if the next one starts this soon
    # and what follows
    song_times: int = 1  # skipped this often, a song stays out
    song_days: int = 30  # for this long; 0: skipped songs may come back at once
    artist_times: int = 2  # songs by one artist skipped within artist_hours: they have a rest; 0: never
    artist_hours: float = 6
    forgive: bool = True  # playing a song makes up for the skips of it before, and for its artist's
    repeat_hours: float = 6  # songs just heard or offered don't come again for this long


SKIP_LIMITS = {"played_percent": (1, 95), "played_seconds": (0, 3600), "ignore_seconds": (0, 60),
               "moved_on_seconds": (0, 600), "song_times": (1, 100), "song_days": (0, 3650), "artist_times": (0, 100),
               "artist_hours": (0, 8760), "repeat_hours": (0, 720)}  # fmt: skip


def check_skips(values, where):
    if not isinstance(values, dict) or set(values) - {f.name for f in dataclasses.fields(Skips)}:
        known = ", ".join(f.name for f in dataclasses.fields(Skips))
        raise ValueError(f"{where}: its settings are {known} (not {values!r})")
    check_types(Skips, values, where)
    for name, value in values.items():
        low, high = SKIP_LIMITS.get(name, (False, True))
        if not low <= value <= high:
            raise ValueError(f"{where} {name} must be from {low} to {high} (not {value!r})")


@dataclass
class State:
    database: str = "/config/reckonerr.db"
    keep_plans: int = 10  # plans kept per user and source (the newest applied one always stays)


@dataclass
class User:
    name: str
    navidrome_api_key: str = ""  # from the user's own account: Players & API keys
    listenbrainz_token: str = ""  # optional: their private ListenBrainz playlists
    listenbrainz_user: str = ""  # their ListenBrainz name: for the playlists made for them
    review_hours: float = 0  # their subscriptions' reviews (default: [review])
    on_timeout: str = ""
    queue_hours: float = 0  # their subscriptions' wait in an uploader's queue (default: [review])
    downloads_per_run: int | str | None = None  # default: [limits]
    downloads_per_day: int | str | None = None
    skips: dict = field(default_factory=dict)  # their own; the rest as in [skips]


@dataclass
class Subscription:
    """A playlist source re-imported on a schedule."""

    source: str  # a ListenBrainz playlist URL, or lb:weekly-exploration / lb:weekly-jams / lb:daily-jams
    user: str = ""  # whose playlist (default: the only user)
    name: str = ""  # Navidrome playlist name (default: from the source)
    every: str = "daily"  # hourly, daily, weekly, or e.g. 6h, 2d (never more often than hourly)
    at: str = ""  # for daily or longer: the time of day to run, "HH:MM" local (default: when it first ran)
    unsure: str = ""  # likely/doubtful/name-only tracks: fetch, review or skip (default: as [import])
    review_hours: float = 0  # how long a review waits (default: the user's, then [review])
    on_timeout: str = ""  # expire, accept or skip (likewise)
    queue_hours: float = 0  # how long the last file may wait in its uploader's queue (likewise)
    downloads_per_run: int | str | None = None  # default: the user's, then [limits]
    keep_added: bool | None = None  # songs the listener adds stay (default: [playlists])

    @property
    def interval_s(self):
        named = {"hourly": 3600, "daily": 86400, "weekly": 7 * 86400}
        if self.every in named:
            return named[self.every]
        m = re.fullmatch(r"(\d+)\s*([hd])", self.every.strip().lower())
        if not m:
            raise ValueError(f"subscription every={self.every!r}: use hourly, daily, weekly, or e.g. 6h, 2d")
        return max(3600, int(m.group(1)) * (3600 if m.group(2) == "h" else 86400))

    @property
    def label(self):
        return self.name or self.source


@dataclass
class Config:
    trawlerr: Trawlerr = field(default_factory=Trawlerr)
    navidrome: Navidrome = field(default_factory=Navidrome)
    listenbrainz: ListenBrainz = field(default_factory=ListenBrainz)
    audiomuse: AudioMuse = field(default_factory=AudioMuse)
    state: State = field(default_factory=State)
    import_: Import = field(default_factory=Import)
    review: Review = field(default_factory=Review)
    limits: Limits = field(default_factory=Limits)
    playlists: Playlists = field(default_factory=Playlists)
    server: Server = field(default_factory=Server)
    radio: RadioSettings = field(default_factory=RadioSettings)
    renew: Renew = field(default_factory=Renew)
    skips: Skips = field(default_factory=Skips)
    users: list = field(default_factory=list)
    subscriptions: list = field(default_factory=list)

    def user(self, name=None):
        """The named user, or the only one when there's just one."""
        if name:
            for u in self.users:
                if u.name == name:
                    return u
            raise ValueError(f"no user {name!r} in the config")
        if len(self.users) == 1:
            return self.users[0]
        raise ValueError("several users configured: say which with --user")

    def review_for(self, sub=None):
        """trawlerr's review_window, on_timeout and queue_wait: for a run you start
        yourself, or for a subscription (its own, then its user's, then [review])."""
        if sub is None:
            hours, how, queue = self.review.hours, self.review.on_timeout, self.review.queue_hours
        else:
            user = self.user(sub.user or None)
            hours = sub.review_hours or user.review_hours or self.review.subscription_hours
            how = sub.on_timeout or user.on_timeout or self.review.subscription_on_timeout
            queue = sub.queue_hours or user.queue_hours or self.review.subscription_queue_hours
        return {
            "review_window": max(60, round(hours * 3600)),
            "on_timeout": how,
            "queue_wait": max(0, round(queue * 3600)),
        }

    def downloads_for(self, sub):
        """(per run, per day) for a subscription: its own, then its user's, then [limits].
        None: no limit."""
        user = self.user(sub.user or None)
        run = next(
            v for v in (sub.downloads_per_run, user.downloads_per_run, self.limits.downloads_per_run) if v is not None
        )
        return _limit(run), self.downloads_per_day(user)

    def downloads_for_user(self, user):
        """(per run, per day) for a run that no subscription made: the user's, then [limits]."""
        run = self.limits.downloads_per_run if user.downloads_per_run is None else user.downloads_per_run
        return _limit(run), self.downloads_per_day(user)

    def keep_added(self, user, source):
        """Whether songs added to a source's playlist stay: its subscription's setting if
        it has one, else the default for how it's made."""
        for s in self.subscriptions:
            if s.source == source and (s.user or user.name) == user.name:
                return self.playlists.keep_added_subscriptions if s.keep_added is None else s.keep_added
        return self.playlists.keep_added_imports

    def skips_for(self, user):
        """A listener's own settings for skips, on top of [skips]."""
        return dataclasses.replace(self.skips, **user.skips)

    def downloads_per_day(self, user):
        return _limit(self.limits.downloads_per_day if user.downloads_per_day is None else user.downloads_per_day)


def _limit(value):
    return None if value == UNLIMITED else max(0, value)


def check_types(cls, values, where):
    """Each setting must be the kind of value its field is (ValueError naming it)."""
    kinds = {str: "a text", int: "a whole number", float: "a number", bool: "true or false"}
    for f in dataclasses.fields(cls):
        if f.name not in values:
            continue
        v = values[f.name]
        if f.name.startswith("downloads_per_"):
            if v != UNLIMITED and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
                raise ValueError(f'{where} {f.name} must be a whole number, 0 for none, or "{UNLIMITED}" (not {v!r})')
            continue
        if f.name.startswith("keep_added"):
            if not isinstance(v, bool):
                raise ValueError(f"{where} {f.name} must be true or false (not {v!r})")
            continue
        if f.type not in kinds:
            continue
        fits = isinstance(v, (int, float) if f.type is float else f.type) and (
            f.type is bool or not isinstance(v, bool)
        )
        if not fits or (f.type in (int, float) and not math.isfinite(v)):
            raise ValueError(f"{where} {f.name} must be {kinds[f.type]} (not {v!r})")


def from_environment(raw, env=None):
    """Put what the environment says into a config file's contents. An empty one isn't set."""
    env = {k: v.strip() for k, v in (os.environ if env is None else env).items() if v.strip()}
    known = {f.name.rstrip("_"): f.type for f in dataclasses.fields(Config) if dataclasses.is_dataclass(f.type)}
    for name, text in sorted(env.items()):
        parts = name.split("__")
        if parts[0].upper() != "RECKONERR" or len(parts) == 1:
            continue
        section, key = [p.lower() for p in parts[1:]] if len(parts) == 3 else ("", "")
        kind = (
            next((f.type for f in dataclasses.fields(known[section]) if f.name == key), None)
            if section in known
            else None
        )
        if kind is None:
            raise ValueError(
                f"{name}: there's no such setting (RECKONERR__SECTION__KEY, such as RECKONERR__TRAWLERR__URL)"
            )
        raw.setdefault(section, {})[key] = text if section == "radio" else parse(text, kind)
    if env.get("RECKONERR_USER") and not raw.get("users"):
        one = {"name": env["RECKONERR_USER"]}
        for key in ("navidrome_api_key", "listenbrainz_user", "listenbrainz_token"):
            one[key] = env.get(f"RECKONERR_USER_{key.upper()}", "")
        raw["users"] = [one]


def parse(text, kind):
    """A setting's text as the kind of value it is, or as it is if it can't be."""
    if kind is bool:
        return {"true": True, "false": False}.get(text.lower(), text)
    if kind is str:
        return text
    for number in (int, float):
        try:
            return number(text)
        except ValueError:
            pass
    return text


def load(path=None):
    path = path or os.environ.get("RECKONERR_CONFIG", DEFAULT_PATH)
    raw = {}
    if os.path.exists(path):
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    from_environment(raw)
    cfg = Config()
    for section, values in raw.items():
        if section == "users":
            for u in values:
                check_types(User, u, "[[users]]")
                unknown = set(u) - {
                    "name",
                    "navidrome_api_key",
                    "listenbrainz_token",
                    "listenbrainz_user",
                    "review_hours",
                    "on_timeout",
                    "queue_hours",
                    "downloads_per_run",
                    "downloads_per_day",
                    "skips",
                }
                if unknown or "name" not in u:
                    raise ValueError(f"[[users]] entries need a name; unknown keys: {sorted(unknown)}")
                check_skips(u.get("skips", {}), f"[[users]] {u['name']!r} skips")
                cfg.users.append(User(**u))
            continue
        if section == "subscriptions":
            keys = {f.name for f in dataclasses.fields(Subscription)}
            for s in values:
                check_types(Subscription, s, "[[subscriptions]]")
                if "source" not in s or set(s) - keys:
                    raise ValueError(f"[[subscriptions]] entries need a source; known keys: {sorted(keys)}")
                cfg.subscriptions.append(Subscription(**s))
            continue
        if section == "radio":
            for key, value in values.items():
                setattr(cfg.radio, key, radio_setting(key, value))
            continue
        target = getattr(cfg, "import_" if section == "import" else section, None)
        if target is None:
            raise ValueError(f"unknown config section [{section}] in {path}")
        for key in values:
            if not hasattr(target, key):
                raise ValueError(f"unknown setting {section}.{key} in {path}")
        check_types(type(target), values, f"[{section}]")
        if section == "skips":
            check_skips(values, "[skips]")
        for key, value in values.items():
            setattr(target, key, value)
    cfg.trawlerr.api_key = os.environ.get("RECKONERR_TRAWLERR_API_KEY", cfg.trawlerr.api_key)
    cfg.audiomuse.api_token = os.environ.get("RECKONERR_AUDIOMUSE_API_TOKEN", cfg.audiomuse.api_token)
    return cfg


def problems(cfg):
    out = []
    if not isinstance(cfg.state.keep_plans, int) or isinstance(cfg.state.keep_plans, bool) or cfg.state.keep_plans < 1:
        out.append("state.keep_plans: a whole number, 1 or more")
    if not 0 <= cfg.server.port <= 65535:
        out.append("server.port: 0 (never listen) to 65535")
    if not cfg.trawlerr.api_key:
        out.append("trawlerr.api_key (trawlerr's own API key)")
    if not cfg.users:
        out.append("at least one [[users]] entry")
    for u in cfg.users:
        if not u.navidrome_api_key:
            out.append(f"users {u.name!r}: navidrome_api_key (from their Navidrome account)")
    for conf, action in cfg.import_.policy().items():
        if action not in ("fetch", "review", "skip"):
            out.append(f"import: {conf!r} must be fetch, review or skip (not {action!r})")
    if cfg.import_.scheduled not in ("", "fetch", "review", "skip"):
        out.append("import.scheduled must be fetch, review or skip, or empty")
    for s in cfg.subscriptions:
        try:
            s.interval_s  # noqa: B018 - validates
        except ValueError as e:
            out.append(str(e))
        if s.at:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", s.at):
                out.append(f'subscription {s.label!r}: at = "HH:MM" (24-hour, local time)')
            else:
                try:
                    if s.interval_s < 86400:
                        out.append(f"subscription {s.label!r}: at only fits every = daily or longer")
                except ValueError:
                    pass
        if s.unsure and s.unsure not in ("fetch", "review", "skip"):
            out.append(f"subscription {s.label!r}: unsure must be fetch, review or skip")
        if s.user and s.user not in {u.name for u in cfg.users}:
            out.append(f"subscription {s.label!r}: no user {s.user!r}")
        if not s.user and len(cfg.users) > 1:
            out.append(f'subscription {s.label!r}: several users are configured, so it needs user = "..."')
        if s.source.startswith("lb:") and not MBID_LIKE.search(s.source):
            u = next((u for u in cfg.users if u.name == s.user), cfg.users[0] if len(cfg.users) == 1 else None)
            if u and not u.listenbrainz_user:
                out.append(f"subscription {s.label!r}: user {u.name!r} needs listenbrainz_user")
    checks = [("review", cfg.review.hours, cfg.review.on_timeout)]
    checks.append(("review (subscriptions)", cfg.review.subscription_hours, cfg.review.subscription_on_timeout))
    checks += [(f"users {u.name!r}", u.review_hours, u.on_timeout) for u in cfg.users]
    checks += [(f"subscription {s.label!r}", s.review_hours, s.on_timeout) for s in cfg.subscriptions]
    for where, hours, how in checks:
        if hours and not 0 < hours <= MAX_REVIEW_HOURS:
            out.append(f"{where}: review hours must be more than 0 and at most {MAX_REVIEW_HOURS}")
        if how and how not in ON_TIMEOUT:
            out.append(f"{where}: on_timeout must be expire, accept or skip")
    queues = [("review.queue_hours", cfg.review.queue_hours)]
    queues.append(("review.subscription_queue_hours", cfg.review.subscription_queue_hours))
    queues += [(f"users {u.name!r}", u.queue_hours) for u in cfg.users]
    queues += [(f"subscription {s.label!r}", s.queue_hours) for s in cfg.subscriptions]
    for where, hours in queues:
        if not 0 <= hours <= MAX_REVIEW_HOURS:
            out.append(f"{where}: queue hours must be from 0 to {MAX_REVIEW_HOURS}")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", cfg.renew.at):
        out.append('renew.at: "HH:MM" (24-hour, local time)')
    if not 1 <= cfg.renew.change <= 100:
        out.append("renew.change: a percentage, 1 to 100")
    names = [u.name for u in cfg.users]
    if len(set(names)) != len(names):
        out.append("user names must be unique")
    return out
