"""Command line: reckonerr import plan|apply|run|review|show, sync,
subscriptions, limits, playlists, keep-added, radio, keys,
history, removed, restore, forget, check-config, serve."""

import argparse
import builtins
import contextlib
import dataclasses
import glob
import itertools
import json
import logging
import random
import re
import signal
import sqlite3
import sys
import threading
import time

from . import (
    __version__,
    api,
    config,
    fetching,
    follow,
    importer,
    mix,
    previews,
    radio,
    renew,
    report,
    servers,
    sound,
    station,
    subscriptions,
    tools,
    unsure,
)
from .availability import mmss
from .clients import Trawlerr
from .delivery import ServerPlaylist, look_due
from .gather import artist_key, first_credited
from .keys import Keys
from .limits import DAY_S
from .state import State
from .util import HttpError

# control characters (but tab, new line and the progress line's return): file names come
# from strangers on Soulseek, and escape codes in one could rewrite the terminal
CONTROL = {c: None for c in (*range(32), *range(127, 160)) if c not in (9, 10, 13)}


def _shown(text):
    """Without control characters; a return only at the start, where the progress line has it:
    further on, a file name could write over the line it's in."""
    text = text.translate(CONTROL)
    return text[:1] + text[1:].replace("\r", "")


def print(*args, **kw):  # noqa: A001 - every line this program shows goes through here
    builtins.print(*(_shown(a) if isinstance(a, str) else a for a in args), **kw)


class Ctx:
    def __init__(self, cfg):
        self.cfg = cfg
        self.trawlerr = Trawlerr(cfg.trawlerr.url, cfg.trawlerr.api_key)
        self._state = None

    @property
    def state(self):
        if self._state is None:
            try:
                self._state = State(self.cfg.state.database, self.cfg.state.keep_plans)
            except sqlite3.Error as e:
                raise ValueError(f"can't open {self.cfg.state.database}: {e}") from None
        return self._state

    def server(self, user):
        return servers.connect(self.cfg, user)


def _progress_plan(i, n, row):
    if sys.stderr.isatty():
        print(f"\r  checking {i}/{n}", end="" if i < n else "\n", file=sys.stderr, flush=True)
    elif i == n or i % 25 == 0:
        print(f"  checked {i}/{n}", file=sys.stderr, flush=True)


def _progress_fetch(step=10):
    """A line every `step` tracks, when the number waiting changes, and at the end."""
    shown = {"bucket": None, "waiting": 0}

    def show(st):
        waiting = len(st.get("needs_review") or [])
        done, _, total = str(st.get("progress", "")).partition("/")
        try:
            done, total = int(done), int(total)
        except ValueError:
            done, total = 0, 0
        bucket = done if done >= total else done // step
        if bucket == shown["bucket"] and waiting == shown["waiting"]:
            return
        shown.update(bucket=bucket, waiting=waiting)
        print(
            f"  trawlerr: {st.get('progress') or '?'} done" + (f", {waiting} waiting" if waiting else ""),
            file=sys.stderr,
            flush=True,
        )

    return show


def cmd_plan(ctx, args, report=True):
    user = ctx.cfg.user(args.user)
    src = tools.make_list(ctx.cfg, user, args.source)
    name = args.name or src.title
    print(f'planning "{name}" ({len(src.entries)} tracks); nothing is downloaded yet', file=sys.stderr)
    rows = importer.plan(src, ctx.trawlerr, _progress_plan, user=user.name)
    plan_id = ctx.state.save_plan(user.name, src, name, rows)
    p = ctx.state.plan(plan_id)
    if report:
        print(json.dumps(p, indent=2) if args.json else importer.plan_report(p))
    return p


def cmd_show(ctx, args):
    p = ctx.state.plan(args.plan)
    if not p:
        sys.exit(f"no plan {args.plan}")
    print(json.dumps(p, indent=2) if args.json else importer.plan_report(p))
    if p["result"] and not args.json:
        print("\napplied:\n" + importer.result_report(p, p["result"]))


def _delivery(ctx, user, p, choice=None):
    keep = ctx.cfg.keep_added(user, p["source_ref"])
    return ServerPlaylist(ctx.server(user), ctx.state, user, keep_added=keep, choice=choice)


def _apply(ctx, p, skip, args, policy):
    user = ctx.cfg.user(p["user"])
    result = importer.apply(
        p,
        ctx.trawlerr,
        _delivery(ctx, user, p, args.keep_added),
        ctx.state,
        policy=policy,
        skip=skip,
        progress=_progress_fetch(),
        settings={**ctx.cfg.review_for(), "user": user.name},
    )
    print(json.dumps(result, indent=2) if args.json else importer.result_report(p, result))


def cmd_apply(ctx, args):
    p = ctx.state.plan(args.plan)
    if not p:
        sys.exit(f"no plan {args.plan}")
    if p["applied"] and not args.again:
        sys.exit(f"plan {args.plan} was already applied; make a new plan, or use --again")
    skip = {int(x) for x in args.skip.split(",") if x.strip()} if args.skip else set()
    policy = fetching.FETCH_ALL
    if args.when_sure:
        policy = unsure.policy(ctx.cfg, ctx.state, p["user"], p["source_key"], p["source_ref"])
    _apply(ctx, p, skip, args, policy)


def cmd_run(ctx, args):
    """Plan and apply in one go, by the [import] policy: sure tracks are fetched,
    unsure ones wait for `import review` (or are skipped), as configured."""
    args_json, args.json = args.json, False
    p = cmd_plan(ctx, args, report=False)
    args.json = args_json
    policy = unsure.policy(ctx.cfg, ctx.state, p["user"], p["source_key"], p["source_ref"])
    _apply(ctx, p, set(), args, policy)


def ask_review(row, track):
    """One answer from the keyboard for a track waiting in trawlerr's review."""
    e, r = row["entry"], track.get("review") or {}
    rec = track.get("recording") or {}
    until = time.strftime("%H:%M", time.localtime(r["expires_at"])) if r.get("expires_at") else "soon"
    print(f"\n{row['n']:>3}. {e['artist']} - {e['title']} {mmss(e.get('length'))}  (answer by {until})")
    print(f"     why it's waiting: {row['why']}")
    ident = "identified" if rec.get("identified") else "not on MusicBrainz"
    print(f"     trawlerr's pick ({ident}): {rec.get('artist')} - {rec.get('title')} {mmss(rec.get('length'))}")
    alts = [a for a in r.get("alternatives") or [] if not a.get("chosen")]
    for i, a in enumerate(alts):
        note = f" ({a['disambiguation']})" if a.get("disambiguation") else ""
        print(f"       m{i}) {a['title']}{note} [{a.get('album') or '?'}] {mmss(a.get('length'))}")
    for c in r["candidates"]:
        ok = {True: "length ok", False: "LENGTH DIFFERS", None: "length ?"}[c["length_matches"]]
        print(f"       {c['candidate']}) {c['format']:<7} {mmss(c['length'])} {ok:<14} {c['file']}")
    n = len(r["candidates"])
    while True:
        a = input("     [Enter] accept, 0-9 file, n next, m0.. recording, c cancel, s leave it: ").strip().lower()
        if a == "":
            return {"action": "accept"}
        if a.isdigit() and int(a) < n:
            return {"action": "pick", "candidate": int(a)}
        if a == "n":
            return {"action": "another"}
        if a.startswith("m") and a[1:].isdigit() and int(a[1:]) < len(alts):
            return {"action": "retry", "mbid": alts[int(a[1:])]["mbid"]}
        if a == "c":
            return {"action": "cancel"}
        if a == "s":
            return None


def cmd_review(ctx, args):
    p = ctx.state.plan(args.plan)
    if not p or not p.get("result"):
        sys.exit(f"no applied plan {args.plan}")
    newer = ctx.state.latest_applied(p["user"], p["source_key"])
    if newer and newer["id"] != p["id"] and newer["created"] > p["created"]:
        # its playlist snapshot is older: answering here would roll the playlist back
        sys.exit(f"plan {p['id']} has a newer run: reckonerr import review {newer['id']}")
    if not sys.stdin.isatty():
        sys.exit("review asks you questions: run it in a terminal (docker exec -it reckonerr reckonerr ...)")
    user = ctx.cfg.user(p["user"])
    result = importer.review(
        p, ctx.trawlerr, _delivery(ctx, user, p), ctx.state, ask_review, progress=_progress_fetch()
    )
    print()
    print(importer.result_report(p, result))


def cmd_refresh(ctx, args):
    p = ctx.state.plan(args.plan)
    if not p or not p.get("result"):
        sys.exit(f"no applied plan {args.plan}")
    newer = ctx.state.latest_applied(p["user"], p["source_key"])
    if newer and newer["id"] != p["id"] and newer["created"] > p["created"]:
        sys.exit(f"plan {p['id']} has a newer run: reckonerr import refresh {newer['id']}")
    result = importer.refresh(p, ctx.trawlerr, _delivery(ctx, ctx.cfg.user(p["user"]), p), ctx.state)
    print(json.dumps(result, indent=2) if args.json else importer.result_report(p, result))


def cmd_playlists(ctx, args):
    rows = ctx.state.playlists(args.user)
    users = {u.name: u for u in ctx.cfg.users}
    for r in rows:
        print(f'{r["number"]:>3}. {r["user"]}: "{r["name"]}" (Navidrome {r["playlist_id"]}) from {r["source_key"]}')
        if r["user"] not in users:
            continue
        last = ctx.state.latest_applied(r["user"], r["source_key"]) or {}
        keep = r["keep_added"]
        if keep is None:
            keep = ctx.cfg.keep_added(users[r["user"]], last.get("source_ref"))
        print(
            f"     songs you add: {'kept' if keep else 'dropped at the next run'}"
            f" ({'by default' if r['keep_added'] is None else 'set for this playlist'})"
        )
    print("change that: reckonerr keep-added <number> on|off|default" if rows else "no imported playlists yet")


def cmd_unsure(ctx, args):
    """What happens to songs trawlerr isn't sure of: for everything of a listener's, or one
    playlist."""
    if args.playlist:
        p = next((r for r in ctx.state.playlists() if r["number"] == args.playlist), None)
        if not p:
            raise ValueError(f"no playlist {args.playlist} (see reckonerr playlists)")
        if args.what:
            if args.what == "scheduled":
                raise ValueError("scheduled is for all of someone's playlists, not for one")
            ctx.state.set_unsure(p["user"], p["source_key"], None if args.what == "default" else args.what)
        last = ctx.state.latest_applied(p["user"], p["source_key"]) or {}
        found = unsure.policy(ctx.cfg, ctx.state, p["user"], p["source_key"], last.get("source_ref"))
        return print(f"{p['name']}: {unsure.word(found)}")
    user = ctx.cfg.user(args.user)
    if args.what == "skip":
        raise ValueError("skip is for one playlist (--playlist), or in the config")
    if args.what:
        ctx.state.choose_unsure(user.name, None if args.what == "default" else args.what)
    choice = ctx.state.unsure_choice(user.name)
    return print(f"{user.name}: {choice or 'as the config says'}")


def cmd_keep_added(ctx, args):
    p = next((p for p in ctx.state.playlists() if p["number"] == args.number), None)
    if not p:
        sys.exit(f"no playlist {args.number} (see reckonerr playlists)")
    ctx.state.keep_added(p["user"], p["source_key"], {"on": True, "off": False, "default": None}[args.what])
    said = {"on": "are kept", "off": "are dropped at its next run", "default": "follow the config again"}
    print(f'songs {p["user"]} adds to "{p["name"]}" {said[args.what]}')


def cmd_check_config(ctx, _args):
    bad = config.problems(ctx.cfg)
    for b in bad:
        print("missing:", b)
    try:
        print(f"trawlerr: {ctx.trawlerr.health().get('version')} at {ctx.cfg.trawlerr.url}")
        ctx.trawlerr.require_version()
        if ctx.trawlerr.key_kind() == "key":
            print("trawlerr: warning: this is trawlerr's admin key; give reckonerr its fetch key")
            print("          ([server] fetch_api_key in trawlerr.toml), so a bot can't approve or remove anything")
    except RuntimeError as e:
        print(f"trawlerr: {e}")
        bad.append("trawlerr")
    except Exception as e:  # noqa: BLE001
        print(f"trawlerr: not reachable ({e})")
        bad.append("trawlerr")
    for u in ctx.cfg.users:
        try:
            server = ctx.server(u)
            server.ping()
            who = server.username()
            print(f"navidrome: key for {u.name} works" + (f" (Navidrome user {who})" if who else ""))
        except Exception as e:  # noqa: BLE001
            print(f"navidrome: key for {u.name} failed ({e})")
            bad.append(u.name)
    if listener := sound.connect(ctx.cfg):
        try:
            print(f"audiomuse: {listener.ping()} songs to compare at {ctx.cfg.audiomuse.url}")
        except Exception as e:  # noqa: BLE001
            print(f"audiomuse: failed ({e})")
            bad.append("audiomuse")
    print("config OK" if not bad else "config has problems")
    return 1 if bad else 0


def cmd_serve(ctx, args):
    """Keep running: subscriptions sync on their schedules (checked every minute), and
    the container stays up for `docker exec`."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    recent = report.RecentLog()
    logging.getLogger().addHandler(recent)
    log = logging.getLogger("reckonerr")
    log.info("reckonerr %s: %d subscription(s)", __version__, len(ctx.cfg.subscriptions))
    if ctx.cfg.server.port:
        answers = api.Api(ctx.cfg, ctx.state, ctx.trawlerr, ctx.server)
        answers.recent_log = recent
        where = (ctx.cfg.server.host, ctx.cfg.server.port)
        threading.Thread(target=api.run, args=(answers, *where, stop), name="api starter", daemon=True).start()
        follower = answers.follower
    else:
        follower = follow.Follower(ctx.cfg, ctx.state, ctx.trawlerr, ctx.server)
    threading.Thread(target=follower.run, args=(stop,), name="follower", daemon=True).start()
    with contextlib.suppress(KeyboardInterrupt):
        while not stop.is_set():
            if ctx.cfg.subscriptions:
                try:
                    subscriptions.run_due(ctx.cfg, ctx.trawlerr, ctx.state, ctx.server, stop=stop)
                except Exception:  # noqa: BLE001 - keep serving; the next tick tries again
                    log.exception("running subscriptions failed")
            try:
                renew.run_due(ctx.cfg, ctx.trawlerr, ctx.state, ctx.server, stop=stop)
            except Exception:  # noqa: BLE001 - likewise
                log.exception("renewing radios failed")
            try:
                look_due(ctx.cfg, ctx.state, ctx.server, stop=stop)
            except Exception:  # noqa: BLE001 - likewise
                log.exception("reading playlists failed")
            stop.wait(args.tick)


def _pick_subs(ctx, which):
    subs = ctx.cfg.subscriptions
    if which:
        subs = [s for s in subs if which in (s.name, s.source)]
        if not subs:
            sys.exit(f"no subscription named {which!r} (see reckonerr subscriptions)")
    return subs


def cmd_sync(ctx, args):
    """Run subscriptions now, whether or not they're due."""
    for sub in _pick_subs(ctx, args.which):
        user = ctx.cfg.user(sub.user or None)
        print(f"syncing {sub.label} for {user.name}", file=sys.stderr)
        try:
            p, result = subscriptions.sync(
                ctx.cfg,
                ctx.trawlerr,
                ctx.state,
                ctx.server,
                sub,
                progress=_progress_fetch(),
                limited=not args.no_limit,
            )
        except subscriptions.Running as e:
            print(f"skipped: {e}", file=sys.stderr)
            continue
        print(importer.result_report(p, result))


def cmd_subscriptions(ctx, _args):
    if not ctx.cfg.subscriptions:
        print("no subscriptions: add [[subscriptions]] to the config")
    now = time.time()
    for sub in ctx.cfg.subscriptions:
        user = ctx.cfg.user(sub.user or None)
        last = ctx.state.last_sync(subscriptions.key_of(sub, user))
        if last:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last["last_run"]))
            nxt = subscriptions.next_run(sub, last["last_run"])
            nxt = min(nxt, last["retry_at"] or nxt)
            at = f" at {sub.at}" if sub.at else ""
            print(
                f"{sub.label} ({user.name}, {sub.every}{at}): last run {when}, "
                f"next {time.strftime('%Y-%m-%d %H:%M', time.localtime(max(nxt, now)))}"
            )
            print(f"    {last['summary']}" + (f"  (plan {last['plan_id']})" if last["plan_id"] else ""))
        else:
            print(f"{sub.label} ({user.name}, {sub.every}): not run yet")


def cmd_limits(ctx, _args):
    """What each user's automatic runs asked for in the last 24 hours, and what's left."""
    now = time.time()
    for u in ctx.cfg.users:
        used, oldest = ctx.state.downloads_used(u.name, now - DAY_S)
        limit = ctx.cfg.downloads_per_day(u)
        line = f"{u.name}: {used} of {'unlimited' if limit is None else limit} automatic downloads in the last 24 hours"
        if limit and used >= limit:
            line += f"; more from {time.strftime('%Y-%m-%d %H:%M', time.localtime(oldest + DAY_S))}"
        print(line)


def _when(at):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


def _did(reactions):
    """What the listener did with a song, in words."""
    plays = sum(r["value"] or 0 for r in reactions if r["kind"] == "played")
    last = {r["kind"]: r["value"] for r in reactions if r["kind"] != "played"}
    out = [f"played {plays} time{'s' if plays != 1 else ''}"] if plays else []
    if "rated" in last:
        out.append(f"rated {last['rated']}" if last["rated"] else "rating taken back")
    if "starred" in last:
        out.append("starred" if last["starred"] else "star taken back")
    moves = [r["kind"] for r in reactions if r["kind"] in ("removed", "restored")]
    return ", ".join(out + ([f"{moves[-1]} by you"] if moves else []))


def cmd_history(ctx, args):
    """The latest runs, or one run song by song."""
    memory = ctx.state.memory
    if args.run is None:
        runs = memory.runs(args.user, count=args.count)
        if args.json:
            return print(json.dumps(runs, indent=2))
        for r in runs:
            still = f", unchanged until {_when(r['last_seen'])}" if r["last_seen"] - r["at"] > 60 else ""
            print(
                f'{r["id"]:>5}. "{r["name"]}" ({r["user"]}): {_when(r["at"])}{still}, '
                f"{r['offered']} of {r['songs']} songs"
            )
        return print("one run, song by song: reckonerr history <number>" if runs else "no runs yet")
    run = memory.run(args.run)
    if not run:
        sys.exit(f"no run {args.run}")
    if args.json:
        return print(json.dumps(run, indent=2))
    print(f'"{run["name"]}" for {run["user"]}, {_when(run["at"])}, from the {run["tool"]} tool')
    reasons = {s["reason"] for s in run["songs"]}
    if len(reasons) == 1 and None not in reasons:
        print(f"every song: {reasons.pop()}")
    for s in run["songs"]:
        did = _did(s["reactions"])
        state = "" if s["status"] == "offered" else f"  [{s['status']}{': ' + s['why'] if s['why'] else ''}]"
        print(f"{s['position']:>4}. {s['artist']} - {s['title']}{state}" + (f"  ({did})" if did else ""))
        if len(reasons) > 1 and s["reason"]:
            print(f"        {s['reason']}")
    return None


def cmd_removed(ctx, args):
    found = ctx.state.memory.removals(args.user)
    for r in found:
        print(
            f"{r['id']:>5}. {r['artist']} - {r['title']}  "
            f'(from {r["user"]}\'s "{r["name"] or r["source_key"]}", {_when(r["at"])})'
        )
    print(
        "bring one back: reckonerr restore <number>, or add it to the playlist again" if found else "no removed songs"
    )


def cmd_restore(ctx, args):
    if not ctx.state.memory.restore(args.number, time.time()):
        sys.exit(f"no removed song {args.number} (see reckonerr removed)")
    print("it may come back: at the playlist's next run, if its source still lists it")


def cmd_keys(ctx, args):
    """The API's keys: one per service that uses it."""
    keys = Keys(ctx.state)
    if args.add:
        if bool(args.user) == args.everyone:
            sys.exit("say who the service may act for: --user NAME (more than once for several), or --everyone")
        for name in args.user or []:
            ctx.cfg.user(name)  # or a ValueError: no such user
        key = keys.create(args.add, args.user, args.manage)
        whom = " and ".join(args.user) if args.user else "everyone"
        print(f"key {args.add!r}, for {whom}. It's shown only this once:\n\n{key}\n")
        if not ctx.cfg.server.port:
            print("the API is turned off ([server] port = 0)")
        return
    if args.revoke:
        if not keys.revoke(args.revoke):
            sys.exit(f"no key called {args.revoke!r}")
        print(f"revoked: {args.revoke}")
        return
    rows = keys.list()
    for k in rows:
        used = f"last used {_when(k['last_used'])}" if k["last_used"] else "never used"
        may = "use and manage" if k["manage"] else "use"
        print(
            f"{k['name']}: for {', '.join(k['people'] or ['everyone'])}, may {may}, made {_when(k['created'])}, {used}"
        )
    if not rows:
        print("no keys, so the API doesn't listen. Make one: reckonerr keys --add NAME --everyone (or --user USER)")


def _radio_settings(ctx, args):
    settings = dataclasses.replace(ctx.cfg.radio)
    given = [(k, getattr(args, k)) for k in ("new", "distance", "length") if getattr(args, k) is not None]
    if args.years:
        years = re.fullmatch(r"\s*(\d{4})?\s*(-?)\s*(\d{4})?\s*", args.years)
        if not years or not (years[1] or years[3]) or (years[1] and years[3] and not years[2]):
            raise ValueError("--years takes 1975-1985, 1975-, -1985 or one year")
        given += [("from_year", years[1] or 0), ("to_year", years[3] or (0 if years[2] else years[1]))]
    if args.genres is not None:
        given.append(("genres", args.genres))
    for text in args.set or []:
        name, eq, value = text.partition("=")
        if not eq:
            raise ValueError(f"--set takes name=value (not {text!r})")
        given.append((name.strip().replace("-", "_"), value))
    for name, value in given:
        setattr(settings, name, radio.setting(name, value))
    return settings


def _radio_line(n, s, p, explain):
    owned = "*" if s.owned else " "
    print(f"{owned}{n:>3}. {s.artist} - {s.title}")
    print(f"        {p.reason(s)}")
    if explain:
        parts = ", ".join(f"{k} {v}" for k, v in s.parts.items())
        print(f"        score {s.score:.3f} ({parts}{', offered lately' if s.recent else ''})")


def cmd_radio(ctx, args):
    """What the radio would play from a starting song. Nothing is downloaded or changed,
    unless it's saved as a playlist."""
    user = ctx.cfg.user(args.user)
    saving = args.save is not None
    if saving and (args.compare or args.gathered or args.json):
        raise ValueError("--save goes with one radio: leave out --compare, --gathered and --json")
    if not saving and (args.no_limit or args.keep_added is not None):
        raise ValueError("--no-limit and --keep-added go with --save")
    settings = _radio_settings(ctx, args)
    tries = [("", settings)]
    if args.compare:
        name, eq, values = args.compare.partition("=")
        name = name.strip().replace("-", "_")
        if not eq:
            raise ValueError("--compare takes name=value,value,...")
        tries = [(f"{name} = {v.strip()}", dataclasses.replace(settings, **{name: radio.setting(name, v.strip())}))
                 for v in values.split(",")]  # fmt: skip
    seed = random.randrange(10**6) if args.seed is None else args.seed
    make = previews.maker(ctx.cfg, ctx.state, ctx.trawlerr, ctx.server(user), user)
    listening = args.from_listening
    if listening:
        if args.start or args.also or args.artists or args.gathered:
            raise ValueError("--from-listening goes without a starting song, --with, --artists and --gathered")
        starts = mix.picks(ctx.server(user), ctx.state, user, seed=seed)
    elif not args.start:
        raise ValueError('it needs a song to start from, "Artist - Title", or --from-listening')
    else:
        starts = [args.start, *(args.also or [])]
    runs, said = [], set()
    for label, one in tries:
        print(f"asking around{' (' + label + ')' if label else ''}...", file=sys.stderr)
        fresh = args.fresh and not runs
        p = previews.prepare(make, starts, one, style=args.style, listening=listening, fresh=fresh)
        for note in p.notes:
            if note not in said:
                said.add(note)
                print(f"note: {note}", file=sys.stderr if args.json or args.gathered else sys.stdout)
        name = (args.save or "").strip() or station.name_for(p, " ".join(args.style.split()))
        if saving:
            delivery = ServerPlaylist(
                ctx.server(user), ctx.state, user, keep_added=ctx.cfg.keep_added(user, None), choice=args.keep_added
            )
            delivery.look(station.key_for(name))  # what was taken out until now
            station.without_removed(p, ctx.state, user, station.key_for(name))
        station.without_hidden(p, ctx.state, user)
        songs, notes = p.play(one, seed)
        runs.append((label, one, p, songs, notes))
    if args.gathered:
        return print(json.dumps(_radio_gathered(runs[0][2])))
    if args.json:
        return print(json.dumps([_radio_json(r, seed) for r in runs], indent=2))
    for label, _, p, songs, notes in runs:
        if args.artists:
            print(f"\nartists{', ' + label if label else ''}, closest first:")
            for a in sorted(p.artists.values(), key=lambda a: a.far)[: args.artists]:
                places = ", ".join(
                    radio.SAID[s] + ("" if s in a.unordered else f" {n + 1}") for s, n in sorted(a.places.items())
                )
                more = "; further on" if a.hop > 1 else ""
                if len(p.titles) > 1:
                    more += f"; goes with {len(a.starts)} of {len(p.titles)}"
                start = radio.artist_key(a.name) in p.homes
                print(f"  {a.fit:.2f}  {a.name}  ({'a start' if start else places + more})")
        style = f", {args.style.strip()}" if args.style.strip() else ""
        what = (_songs(p.origin) if listening else f"{p.starts[0].artist} - {p.starts[0].title}") + style
        print(f"\n{label + ': ' if label else ''}radio for {what}  (* you own it)")
        for n, (start, there) in enumerate(zip(p.starts, p.start_ids, strict=True), 1):
            print(f"{'*' if there else ' '}{n:>3}. {start.artist} - {start.title}\n        a starting song")
        if p.helpers:
            print(f"        helped by songs of yours that sound alike: {_songs(p.helpers)}")
        for n, s in enumerate(songs, len(p.starts) + 1):
            _radio_line(n, s, p, args.explain)
        new = sum(not s.owned for s in songs) + p.start_ids.count(None)
        print(
            f"{len(songs) + len(p.starts)} songs, {new} new to you, by {len({s.by for s in songs} | p.homes)} artists"
        )
        for note in notes:
            print(f"note: {note}")
    for label, _, p, _, _ in runs:
        parts = ", ".join(f"{name} {s:.0f}" for name, s in p.took.items() if s >= 0.5)
        each = ", ".join(f"{radio.SAID[name]} {s:.0f}" for name, s in p.services_took.items())
        print(f"\n{label + ': ' if label else ''}took {sum(p.took.values()):.0f} s" + (f": {parts}" if parts else ""))
        if each:
            print(f"slowest answer of each service, in seconds: {each}")
    if len(runs) > 1:
        print("\nin common with the one before:")
        for (_, _, _, before, _), (label, _, _, songs, _) in itertools.pairwise(runs):
            old = {(s.by, s.title) for s in before}
            print(f"  {label}: {sum((s.by, s.title) in old for s in songs)} of {len(songs)} songs")
    if saving:
        return _save_radio(ctx, args, p, songs, name=name, seed=seed, delivery=delivery, settings=settings)
    print(f"\nthis is a preview. The same again: --seed {seed}; as a playlist: --seed {seed} --save")
    return None


def _save_radio(ctx, args, p, songs, *, name, seed, delivery, settings):
    user = ctx.cfg.user(args.user)
    if not songs:
        raise ValueError("it found no songs to go with it, so there's no playlist")
    style = f" ({args.style.strip()})" if args.style.strip() else ""
    ref = f"the radio of {_songs(p.origin)}{style}, seed {seed}"
    src, there = station.source(p, songs, name, ref)
    missing = len(src.entries) - len(there)
    print(f'\nmaking "{name}": {len(there)} songs are there, {missing} to get', file=sys.stderr)
    plan, result = station.save(
        ctx.cfg, ctx.state, ctx.trawlerr, delivery, src, there=there, user=user,
        checking=_progress_plan, progress=_progress_fetch(), limited=not args.no_limit,
    )  # fmt: skip
    own = {f.name: getattr(ctx.cfg.radio, f.name) for f in dataclasses.fields(settings)}
    given = {k: v for k, v in dataclasses.asdict(settings).items() if v != own[k]}
    recipe = previews.recipe_of(p, " ".join(args.style.split()), given, seed)
    ctx.state.keep_recipe(user.name, src.key, recipe)  # the web page can change it then
    print(importer.result_report(plan, result))
    if result["over_limit"]:
        print(f"to get the rest once there's room: reckonerr import apply {plan['id']} --again --when-sure")


def _songs(entries):
    return ", ".join(f"{e.artist} - {e.title}" for e in entries)


def _radio_starts(p):
    return [
        {"artist": s.artist, "title": s.title, "mbid": s.mbid, "server_song_id": there}
        for s, there in zip(p.starts, p.start_ids, strict=True)
    ]


def _radio_gathered(p):
    """Everything the radio has to choose from, to try settings on somewhere else."""
    return {
        "starts": _radio_starts(p),
        "helpers": [{"artist": e.artist, "title": e.title, "mbid": e.mbid} for e in p.helpers],
        "listened": p.listened,
        "services": p.services,
        "notes": p.notes,
        "artists": [
            {k: dataclasses.asdict(a) | {"unordered": sorted(a.unordered)} for k, a in some.items()}
            for some in [p.artists, *p.each]
        ],  # all together, then for each starting song
        "took": p.took | {"slowest": p.services_took},
        "songs": [dataclasses.asdict(s) for s in p.songs.values()],
    }


def _radio_json(run, seed):
    label, settings, p, songs, notes = run
    return {
        "label": label or None,
        "seed": seed,
        "settings": dataclasses.asdict(settings),
        "starts": _radio_starts(p),
        "helpers": [{"artist": e.artist, "title": e.title} for e in p.helpers],
        "songs": [
            {"artist": s.artist, "title": s.title, "album": s.album, "length": s.length, "ids": s.ids,
             "server_song_id": (s.owned or {}).get("server_song_id"), "score": round(s.score, 4), "parts": s.parts,
             "reason": p.reason(s)} for s in songs
        ],
        "took": p.took | {"slowest": p.services_took},
        "notes": p.notes + notes,
    }  # fmt: skip


def cmd_heard(ctx, args):
    """What someone played lately, as the Navidrome plugin reported it."""
    user = ctx.cfg.user(args.user)
    rows = ctx.state.plays(user.name, 0, args.count)
    for r in rows:
        of = f" of {_clock(r['length'])}" if r["length"] else ""
        print(f"{_when(r['at'])}  {r['how']:7}  {r['artist']} - {r['title']}, {_clock(r['position'])}{of}")
    if not rows:
        print("nothing yet: it takes the plugin (see docs/navidrome.md)")


def _clock(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02}"


def cmd_hide(ctx, args):
    """Artists that radios don't suggest to someone."""
    user = ctx.cfg.user(args.user)
    if args.artist:
        name = first_credited(args.artist.strip())
        key = artist_key(name)
        if not key:
            raise ValueError("that isn't an artist's name")
        if args.undo:
            if key not in ctx.state.hidden_artists(user.name):
                raise ValueError(f"{name} isn't one of them")
            ctx.state.show_artist(user.name, key)
        else:
            ctx.state.hide_artist(user.name, key, name, time.time())
    for name in ctx.state.hidden_artists(user.name).values() or ["none: any artist can be suggested"]:
        print(name)


def cmd_renew(ctx, args):
    """Radios that renew themselves: list them, change when they do, or renew one now."""
    user = ctx.cfg.user(args.user)
    radios = {r["source_key"]: r for r in ctx.state.radios() if r["user"] == user.name}
    lists = [p for p in ctx.state.playlists(user.name) if p["source_key"] in radios]
    if not args.name:
        for p in lists:
            r = radios[p["source_key"]]
            due = renew.next_run(ctx.cfg, r)
            when = f"{r['every']}, next {time.strftime('%Y-%m-%d %H:%M', time.localtime(due))}" if due else "never"
            print(f"{p['name']}: {when}" + (f" (last time: {r['said']})" if r["said"] else ""))
        return print("no radios yet") if not lists else None
    key = station.key_for(args.name)
    if key not in {p["source_key"] for p in lists}:
        raise ValueError(f"no radio called {args.name!r} (see reckonerr renew)")
    if args.every or args.change:
        every = args.every or radios[key]["every"]
        if every == "never":
            every = None
        if every:
            renew.schedule(ctx.cfg, every)
        ctx.state.set_renewal(user.name, key, every=every, change=args.change or radios[key]["change"])
        return print(f"{args.name}: " + (f"renews itself {every}" if every else "doesn't renew itself"))
    print("finding songs for it", file=sys.stderr)
    try:
        p = renew.renew(ctx.cfg, ctx.state, ctx.trawlerr, ctx.server, (user.name, key))
    except RuntimeError as e:
        sys.exit(f"{args.name}: {e}")
    print(importer.result_report(p, p["result"]))
    return None


def cmd_report(ctx, _args):
    """A summary to paste into a bug report."""
    print(report.build(ctx.cfg, ctx.state, ctx.trawlerr, ctx.server), end="")
    print("Nothing in this names a song, a person or an address. Have a look before you post it.", file=sys.stderr)


def cmd_forget(ctx, args):
    """Delete what reckonerr remembers about one listener."""
    configured = args.user in {u.name for u in ctx.cfg.users}
    if not args.yes:
        sys.exit(
            f"this deletes {args.user}'s history, reactions, removed songs and plans. The playlists themselves stay."
            f"\nTo go ahead: reckonerr forget {args.user} --yes"
        )
    ctx.state.memory.forget(args.user, everything=not configured)
    print(f"forgotten: {args.user}")
    if configured:
        print("they're still in the config, so which playlists are theirs is kept, and new history starts now")
    for copy in sorted(glob.glob(glob.escape(ctx.cfg.state.database) + ".before-layout-*")):
        print(f"an old copy of the database may still have it: {copy} (delete it if you don't need it)")


def _keep_added_option(p):
    p.add_argument(
        "--keep-added",
        action=argparse.BooleanOptionalAction,
        help="songs you add to this playlist yourself stay in it (default: as it was, then [playlists])",
    )


def main(argv=None):
    ap = argparse.ArgumentParser(prog="reckonerr", description="Playlist bots for trawlerr and Navidrome.")
    ap.add_argument("--config", help=f"config file (default {config.DEFAULT_PATH} or $RECKONERR_CONFIG)")
    ap.add_argument("--version", action="version", version=f"reckonerr {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    imp = sub.add_parser("import", help="import a playlist into Navidrome").add_subparsers(dest="action", required=True)
    for name, fn, helptext in (
        ("plan", cmd_plan, "work out every track; downloads nothing"),
        ("run", cmd_run, "plan and apply in one go: sure tracks fetched, unsure ones per [import]"),
    ):
        p = imp.add_parser(name, help=helptext)
        p.add_argument("source", help="Exportify CSV, JSPF, M3U, text file, or a ListenBrainz playlist URL")
        p.add_argument("--user", help="whose playlist (default: the only configured user)")
        p.add_argument("--name", help="playlist name (default: from the source)")
        p.add_argument("--json", action="store_true")
        if name == "run":
            _keep_added_option(p)
        p.set_defaults(fn=fn)
    p = imp.add_parser("apply", help="fetch what a plan needs and build the playlist")
    p.add_argument("plan")
    p.add_argument("--skip", help="track numbers to leave out, e.g. 3,7")
    p.add_argument("--again", action="store_true", help="apply a plan that was already applied")
    p.add_argument("--when-sure", action="store_true", help="unsure tracks follow the [import] policy, as in run")
    p.add_argument("--json", action="store_true")
    _keep_added_option(p)
    p.set_defaults(fn=cmd_apply)
    p = imp.add_parser("review", help="answer tracks waiting for your review, then update the playlist")
    p.add_argument("plan")
    p.set_defaults(fn=cmd_review)
    p = imp.add_parser("refresh", help="add tracks that arrived since (from uploaders' queues) to the playlist")
    p.add_argument("plan", help="plan ID, or the trawlerr request ID its run made")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_refresh)
    p = imp.add_parser("show", help="show a plan (and its result, if applied)")
    p.add_argument("plan")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("playlists", help="list imported playlists")
    p.add_argument("--user")
    p.set_defaults(fn=cmd_playlists)
    p = sub.add_parser("keep-added", help="whether songs you add to a playlist yourself stay in it")
    p.add_argument("number", type=int, help="its number in `reckonerr playlists`")
    p.add_argument("what", choices=("on", "off", "default"))
    p.set_defaults(fn=cmd_keep_added)
    p = sub.add_parser("unsure", help="what happens to songs trawlerr isn't sure of")
    p.add_argument("what", nargs="?", choices=("fetch", "review", "skip", "scheduled", "default"),
                   help="take trawlerr's pick, wait for your answer, leave the song out, or fetch only for "
                        "playlists that renew themselves")  # fmt: skip
    p.add_argument(
        "--playlist", type=int, metavar="N", help="only for this one, by its number in `reckonerr playlists`"
    )
    p.add_argument("--user")
    p.set_defaults(fn=cmd_unsure)
    p = sub.add_parser("history", help="past runs of each playlist, why each song was in it, what you did with it")
    p.add_argument("run", nargs="?", type=int, help="a run's number, to see its songs")
    p.add_argument("--user")
    p.add_argument("--count", type=int, default=20, help="how many runs to list (default 20)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_history)
    p = sub.add_parser("removed", help="songs you took out of a playlist, which stay out of it")
    p.add_argument("--user")
    p.set_defaults(fn=cmd_removed)
    p = sub.add_parser("restore", help="let a removed song come back")
    p.add_argument("number", type=int, help="its number in `reckonerr removed`")
    p.set_defaults(fn=cmd_restore)
    p = sub.add_parser("radio", help="a playlist from a starting song or a few; only a preview, unless you --save it")
    p.add_argument("start", nargs="?", help='the starting song: "Artist - Title"')
    p.add_argument("--from-listening", action="store_true", help="start from a few songs you played or starred lately")
    p.add_argument("--with", action="append", dest="also", metavar="SONG",
                   help="another starting song, up to four: what they have in common counts most")  # fmt: skip
    p.add_argument("--style", default="", metavar="WORDS",
                   help='which side of the song you mean, such as "disco" (needs AudioMuse-AI)')  # fmt: skip
    p.add_argument("--user", help="whose library and taste (default: the only user)")
    p.add_argument("--new", help="local, mixed, new, ignore (default), or the share of new songs, 0-100")
    p.add_argument("--distance", help="how far from the starting artist, 0-100 (default 10)")
    p.add_argument("--length", help="how many songs (default 25)")
    p.add_argument("--years", help="only songs that came out then: 1975-1985, 1975-, -1985")
    p.add_argument("--genres", help='only these genres: "punk, new wave"; not these: "-metal" (--genres=-metal)')
    p.add_argument("--set", action="append", metavar="NAME=VALUE", help="any other knob; see docs/radio.md")
    p.add_argument("--compare", metavar="NAME=A,B,C", help="one preview for each value of a knob, with the same luck")
    p.add_argument("--artists", type=int, metavar="N", help="also show the N closest artists and their scores")
    p.add_argument("--explain", action="store_true", help="show each song's scores")
    p.add_argument("--seed", type=int, help="repeat a run's luck")
    p.add_argument("--save", nargs="?", const="", metavar="NAME",
                   help="make it a playlist and get the songs you don't have, within the download limit; "
                   "the same name again replaces it")  # fmt: skip
    p.add_argument("--no-limit", action="store_true", help="with --save: don't hold it to the download limit")
    _keep_added_option(p)
    p.add_argument("--gathered", action="store_true", help="print all it can choose from instead, as JSON")
    p.add_argument("--fresh", action="store_true", help="ask the services again (else their answers last 6 hours)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_radio)
    p = sub.add_parser("keys", help="list, add or revoke keys for reckonerr's API")
    p.add_argument("--add", metavar="NAME", help="make a key; it's shown once")
    p.add_argument("--user", action="append", help="with --add: someone the service may act for")
    p.add_argument("--everyone", action="store_true", help="with --add: it may act for everyone")
    p.add_argument("--manage", action="store_true", help="with --add: it may change settings too, once the API can")
    p.add_argument("--revoke", metavar="NAME")
    p.set_defaults(fn=cmd_keys)
    p = sub.add_parser("renew", help="radios that renew themselves: list them, or renew one now")
    p.add_argument("name", nargs="?", help="the playlist to renew now (or to change, with the options)")
    p.add_argument("--every", help="daily, weekly, 14d ..., or never")
    p.add_argument("--change", type=int, metavar="N", help="how many of its songs change each time")
    p.add_argument("--user")
    p.set_defaults(fn=cmd_renew)
    p = sub.add_parser("heard", help="what you played lately, if Navidrome has the plugin")
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--user")
    p.set_defaults(fn=cmd_heard)
    p = sub.add_parser("hide", help="an artist that radios shouldn't suggest to you; without a name, list them")
    p.add_argument("artist", nargs="?")
    p.add_argument("--undo", action="store_true", help="let the artist back in")
    p.add_argument("--user")
    p.set_defaults(fn=cmd_hide)
    p = sub.add_parser("report", help="a summary to paste into a bug report, with nothing private in it")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("forget", help="delete what's remembered about one listener")
    p.add_argument("user")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_forget)
    sub.add_parser("check-config", help="check settings, trawlerr and each user's Navidrome key").set_defaults(
        fn=cmd_check_config
    )
    for name in ("serve", "idle"):
        p = sub.add_parser(name, help="keep running and sync subscriptions on schedule")
        p.add_argument("--tick", type=float, default=60.0, help=argparse.SUPPRESS)
        p.set_defaults(fn=cmd_serve)
    p = sub.add_parser("sync", help="run subscriptions now")
    p.add_argument("which", nargs="?", help="a subscription's name or source (default: all)")
    p.add_argument("--no-limit", action="store_true", help="don't hold this run to the download limit")
    p.set_defaults(fn=cmd_sync)
    sub.add_parser("limits", help="automatic downloads used and left").set_defaults(fn=cmd_limits)
    sub.add_parser("subscriptions", help="list subscriptions and their last runs").set_defaults(fn=cmd_subscriptions)

    args = ap.parse_args(argv)
    try:
        rc = args.fn(Ctx(config.load(args.config)), args)
        return rc if isinstance(rc, int) else 0
    except (ValueError, RuntimeError, HttpError, OSError, sqlite3.Error) as e:
        sys.exit(f"reckonerr: {e}")


if __name__ == "__main__":
    sys.exit(main())
