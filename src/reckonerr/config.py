"""One TOML config file; API keys may also come from the environment."""

import os
import re
import tomllib
from dataclasses import dataclass, field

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
class Import:
    """What `import run` does with a track at each confidence: fetch it, hold it for
    your review in trawlerr, or skip it. (`import apply` fetches everything: you've
    seen the plan.)"""

    exact: str = "fetch"
    good: str = "fetch"
    likely: str = "review"
    doubtful: str = "review"
    name_only: str = "review"

    def policy(self):
        return {
            "exact": self.exact,
            "good": self.good,
            "likely": self.likely,
            "doubtful": self.doubtful,
            "name only": self.name_only,
        }


@dataclass
class State:
    database: str = "/config/reckonerr.db"


@dataclass
class User:
    name: str
    navidrome_api_key: str = ""  # from the user's own account: Players & API keys
    listenbrainz_token: str = ""  # optional: their private ListenBrainz playlists
    listenbrainz_user: str = ""  # their ListenBrainz name: for the playlists made for them


@dataclass
class Subscription:
    """A playlist source re-imported on a schedule."""

    source: str  # a ListenBrainz playlist URL, or lb:weekly-exploration / lb:weekly-jams / lb:daily-jams
    user: str = ""  # whose playlist (default: the only user)
    name: str = ""  # Navidrome playlist name (default: from the source)
    every: str = "daily"  # hourly, daily, weekly, or e.g. 6h, 2d (never more often than hourly)
    unsure: str = ""  # likely/doubtful/name-only tracks: fetch, review or skip (default: as [import])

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
    state: State = field(default_factory=State)
    import_: Import = field(default_factory=Import)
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


def load(path=None):
    path = path or os.environ.get("RECKONERR_CONFIG", DEFAULT_PATH)
    raw = {}
    if os.path.exists(path):
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    cfg = Config()
    for section, values in raw.items():
        if section == "users":
            for u in values:
                unknown = set(u) - {"name", "navidrome_api_key", "listenbrainz_token", "listenbrainz_user"}
                if unknown or "name" not in u:
                    raise ValueError(f"[[users]] entries need a name; unknown keys: {sorted(unknown)}")
                cfg.users.append(User(**u))
            continue
        if section == "subscriptions":
            keys = {"source", "user", "name", "every", "unsure"}
            for s in values:
                if "source" not in s or set(s) - keys:
                    raise ValueError(f"[[subscriptions]] entries need a source; known keys: {sorted(keys)}")
                cfg.subscriptions.append(Subscription(**s))
            continue
        target = getattr(cfg, "import_" if section == "import" else section, None)
        if target is None:
            raise ValueError(f"unknown config section [{section}] in {path}")
        for key, value in values.items():
            if not hasattr(target, key):
                raise ValueError(f"unknown setting {section}.{key} in {path}")
            setattr(target, key, value)
    cfg.trawlerr.api_key = os.environ.get("RECKONERR_TRAWLERR_API_KEY", cfg.trawlerr.api_key)
    return cfg


def problems(cfg):
    out = []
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
    for s in cfg.subscriptions:
        try:
            s.interval_s  # noqa: B018 - validates
        except ValueError as e:
            out.append(str(e))
        if s.unsure and s.unsure not in ("fetch", "review", "skip"):
            out.append(f"subscription {s.label!r}: unsure must be fetch, review or skip")
        if s.user and s.user not in {u.name for u in cfg.users}:
            out.append(f"subscription {s.label!r}: no user {s.user!r}")
        if s.source.startswith("lb:") and not MBID_LIKE.search(s.source):
            u = next((u for u in cfg.users if u.name == s.user), cfg.users[0] if len(cfg.users) == 1 else None)
            if u and not u.listenbrainz_user:
                out.append(f"subscription {s.label!r}: user {u.name!r} needs listenbrainz_user")
    names = [u.name for u in cfg.users]
    if len(set(names)) != len(names):
        out.append("user names must be unique")
    return out
