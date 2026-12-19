"""One TOML config file; API keys may also come from the environment."""

import os
import tomllib
from dataclasses import dataclass, field

DEFAULT_PATH = "/config/reckonerr.toml"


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


@dataclass
class Config:
    trawlerr: Trawlerr = field(default_factory=Trawlerr)
    navidrome: Navidrome = field(default_factory=Navidrome)
    listenbrainz: ListenBrainz = field(default_factory=ListenBrainz)
    state: State = field(default_factory=State)
    import_: Import = field(default_factory=Import)
    users: list = field(default_factory=list)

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
                unknown = set(u) - {"name", "navidrome_api_key", "listenbrainz_token"}
                if unknown or "name" not in u:
                    raise ValueError(f"[[users]] entries need a name; unknown keys: {sorted(unknown)}")
                cfg.users.append(User(**u))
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
    names = [u.name for u in cfg.users]
    if len(set(names)) != len(names):
        out.append("user names must be unique")
    return out
