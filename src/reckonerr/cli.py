"""Command line: reckonerr import plan|apply|run|show, playlists, check-config, idle."""

import argparse
import contextlib
import json
import signal
import sqlite3
import sys
import threading

from . import __version__, config, importer, sources
from .clients import Navidrome, Trawlerr
from .state import State


class Ctx:
    def __init__(self, cfg):
        self.cfg = cfg
        self.trawlerr = Trawlerr(cfg.trawlerr.url, cfg.trawlerr.api_key)
        self._state = None

    @property
    def state(self):
        if self._state is None:
            try:
                self._state = State(self.cfg.state.database)
            except sqlite3.Error as e:
                raise ValueError(f"can't open {self.cfg.state.database}: {e}") from None
        return self._state

    def navidrome(self, user):
        return Navidrome(self.cfg.navidrome.url, user.navidrome_api_key)


def _progress_plan(i, n, row):
    if sys.stderr.isatty():
        print(f"\r  checking {i}/{n}", end="" if i < n else "\n", file=sys.stderr, flush=True)
    elif i == n or i % 25 == 0:
        print(f"  checked {i}/{n}", file=sys.stderr, flush=True)


def _progress_fetch():
    shown = {"last": None}

    def show(st):
        line = f"  trawlerr: {st['progress']} done" + (
            f", {len(st['needs_review'])} waiting" if st.get("needs_review") else ""
        )
        if line != shown["last"]:
            print(line, file=sys.stderr, flush=True)
            shown["last"] = line

    return show


def cmd_plan(ctx, args):
    user = ctx.cfg.user(args.user)
    src = sources.load(args.source, ctx.cfg.listenbrainz.url, user.listenbrainz_token)
    name = args.name or src.title
    print(f'planning "{name}" ({len(src.entries)} tracks); nothing is downloaded yet', file=sys.stderr)
    rows = importer.plan(src, ctx.trawlerr, _progress_plan)
    plan_id = ctx.state.save_plan(user.name, src, name, rows)
    p = ctx.state.plan(plan_id)
    print(json.dumps(p, indent=2) if args.json else importer.plan_report(p))
    return p


def cmd_show(ctx, args):
    p = ctx.state.plan(args.plan)
    if not p:
        sys.exit(f"no plan {args.plan}")
    print(json.dumps(p, indent=2) if args.json else importer.plan_report(p))
    if p["result"] and not args.json:
        print("\napplied:\n" + importer.result_report(p, p["result"]))


def _apply(ctx, p, skip, as_json):
    user = ctx.cfg.user(p["user"])
    nav = ctx.navidrome(user)
    result = importer.apply(p, ctx.trawlerr, nav, ctx.state, user, skip=skip, progress=_progress_fetch())
    print(json.dumps(result, indent=2) if as_json else importer.result_report(p, result))


def cmd_apply(ctx, args):
    p = ctx.state.plan(args.plan)
    if not p:
        sys.exit(f"no plan {args.plan}")
    if p["applied"] and not args.again:
        sys.exit(f"plan {args.plan} was already applied; make a new plan, or use --again")
    skip = {int(x) for x in args.skip.split(",") if x.strip()} if args.skip else set()
    _apply(ctx, p, skip, args.json)


def cmd_run(ctx, args):
    """Plan and apply in one go: for when the plans have stopped surprising you."""
    args_json, args.json = args.json, False
    p = cmd_plan(ctx, args)
    print()
    _apply(ctx, p, set(), args_json)


def cmd_playlists(ctx, args):
    rows = ctx.state.playlists(args.user)
    for r in rows:
        print(f'{r["user"]}: "{r["name"]}" (Navidrome {r["playlist_id"]}) from {r["source_key"]}')
    if not rows:
        print("no imported playlists yet")


def cmd_check_config(ctx, _args):
    bad = config.problems(ctx.cfg)
    for b in bad:
        print("missing:", b)
    try:
        print(f"trawlerr: {ctx.trawlerr.health().get('version')} at {ctx.cfg.trawlerr.url}")
    except Exception as e:  # noqa: BLE001
        print(f"trawlerr: not reachable ({e})")
        bad.append("trawlerr")
    for u in ctx.cfg.users:
        try:
            nav = ctx.navidrome(u)
            nav.ping()
            who = nav.username()
            print(f"navidrome: key for {u.name} works" + (f" (Navidrome user {who})" if who else ""))
        except Exception as e:  # noqa: BLE001
            print(f"navidrome: key for {u.name} failed ({e})")
            bad.append(u.name)
    print("config OK" if not bad else "config has problems")
    return 1 if bad else 0


def cmd_idle(_ctx, _args):
    """Keep the container up for `docker exec` (scheduled syncs will run here later)."""
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    with contextlib.suppress(KeyboardInterrupt):
        stop.wait()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="reckonerr", description="Playlist bots for trawlerr and Navidrome.")
    ap.add_argument("--config", help=f"config file (default {config.DEFAULT_PATH} or $RECKONERR_CONFIG)")
    ap.add_argument("--version", action="version", version=f"reckonerr {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    imp = sub.add_parser("import", help="import a playlist into Navidrome").add_subparsers(dest="action", required=True)
    for name, fn, helptext in (
        ("plan", cmd_plan, "work out every track; downloads nothing"),
        ("run", cmd_run, "plan and apply in one go"),
    ):
        p = imp.add_parser(name, help=helptext)
        p.add_argument("source", help="Exportify CSV, JSPF, M3U, text file, or a ListenBrainz playlist URL")
        p.add_argument("--user", help="whose playlist (default: the only configured user)")
        p.add_argument("--name", help="playlist name (default: from the source)")
        p.add_argument("--json", action="store_true")
        p.set_defaults(fn=fn)
    p = imp.add_parser("apply", help="fetch what a plan needs and build the playlist")
    p.add_argument("plan")
    p.add_argument("--skip", help="track numbers to leave out, e.g. 3,7")
    p.add_argument("--again", action="store_true", help="apply a plan that was already applied")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_apply)
    p = imp.add_parser("show", help="show a plan (and its result, if applied)")
    p.add_argument("plan")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("playlists", help="list imported playlists")
    p.add_argument("--user")
    p.set_defaults(fn=cmd_playlists)
    sub.add_parser("check-config", help="check settings, trawlerr and each user's Navidrome key").set_defaults(
        fn=cmd_check_config
    )
    sub.add_parser("idle", help="keep the container running").set_defaults(fn=cmd_idle)

    args = ap.parse_args(argv)
    cfg = config.load(args.config)
    try:
        rc = args.fn(Ctx(cfg), args)
        return rc if isinstance(rc, int) else 0
    except ValueError as e:
        sys.exit(f"reckonerr: {e}")


if __name__ == "__main__":
    sys.exit(main())
