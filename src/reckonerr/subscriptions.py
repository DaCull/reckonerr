"""Subscriptions: playlist sources re-imported on a schedule, unattended.

Each run is an import (plan, then apply by the [import] policy, with the
subscription's own say over unsure tracks). Tracks that couldn't be found are
retried at most once a day, so a missing track doesn't mean a Soulseek search
every hour."""

import logging
import time

from . import importer, tools
from .availability import ready
from .delivery import ServerPlaylist
from .limits import Allowance

log = logging.getLogger("reckonerr")
MISS_RETRY_S = 86400
RETRY_S, RETRIES = 3600, 5  # a failed run is tried again hourly, this many times
UNSURE = ("likely", "doubtful", "name only")


running = set()  # the keys (key_of) of the syncs this process is at


class Running(RuntimeError):
    """This subscription is being synced by another run right now."""


def key_of(sub, user):
    return f"{user.name}|{sub.source}"


def policy_for(cfg, sub):
    policy = cfg.import_.policy()
    if sub.unsure:
        policy.update(dict.fromkeys(UNSURE, sub.unsure))
    return policy


label = importer.label


def sync(cfg, trawlerr, state, server_for, sub, *, now=time.time, progress=lambda st: None, slot=None, limited=True):
    """One run of one subscription; returns (plan, result). limited=False: without the
    download limit. Raises Running if another run (the schedule's, or one started by
    hand) is at it."""
    user = cfg.user(sub.user or None)
    with state.only_one("sync " + key_of(sub, user)) as mine:
        if not mine:
            raise Running(f"{sub.label} is being synced for {user.name} already")
        running.add(key_of(sub, user))
        try:
            return _sync(
                cfg, trawlerr, state, server_for, sub, user=user, now=now, progress=progress, slot=slot, limited=limited
            )
        finally:
            running.discard(key_of(sub, user))


def _sync(cfg, trawlerr, state, server_for, sub, *, user, now, progress, slot, limited):
    src = tools.make_list(cfg, user, sub.source)
    name = sub.name or src.title
    rows = importer.plan(src, trawlerr, user=user.name)
    plan_id = state.save_plan(user.name, src, name, rows)
    p = state.plan(plan_id)
    t = now()
    skip = {r["n"] for r in rows if not ready(r) and state.recent_miss(user.name, src.key, label(r), t, MISS_RETRY_S)}
    delivery = ServerPlaylist(server_for(user), state, user, now, keep_added=cfg.keep_added(user, sub.source))
    per_run, per_day = cfg.downloads_for(sub)
    allowance = (
        Allowance(state, user.name, src.key, plan_id, per_run=per_run, per_day=per_day, tool=src.tool, now=now)
        if limited
        else None
    )
    result = importer.apply(
        p,
        trawlerr,
        delivery,
        state,
        policy=policy_for(cfg, sub),
        skip=skip,
        progress=progress,
        settings={**cfg.review_for(sub), "user": user.name},
        allowance=allowance,
    )
    missing = {m["n"] for m in result["missing"]}
    for r in rows:
        if r["n"] in missing:
            state.note_miss(user.name, src.key, label(r), t)
        elif r["n"] not in skip and r["n"] not in result["over_limit"]:
            state.clear_miss(user.name, src.key, label(r))
    summary = (
        f"{result['tracks_in_playlist']}/{len(rows)} in playlist, {len(result['fetched'])} fetched, "
        f"{len(result['waiting'])} waiting for review, {len(result.get('uploading') or [])} waiting for uploaders, "
        f"{len(result['missing'])} missing, "
        f"{len(skip)} retried later"
    )
    again = None
    if result["over_limit"]:
        summary += f", {len(result['over_limit'])} over the download limit"
        again = allowance.room_at()  # the rest, without waiting for next week's turn
    state.record_sync(key_of(sub, user), slot if slot is not None else t, plan_id, summary, retry_at=again)
    return p, result


def note_failure(state, sub, user, error, now):
    """A run started by hand failed: say so, and leave the schedule as it was."""
    key = key_of(sub, user)
    last = state.last_sync(key)
    if last:
        kept = {"retry_at": last["retry_at"], "tries": last["tries"]}
        state.record_sync(key, last["last_run"], None, f"failed: {error}", **kept)
    else:
        state.record_sync(key, now, None, f"failed: {error}")


def next_run(sub, last_run):
    """When a subscription is next due, after the run scheduled for last_run: an
    interval later, at the same clock time (or at `at`), so daily stays daily instead
    of drifting later with every run."""
    when = last_run + sub.interval_s
    if sub.at and sub.interval_s >= 86400:
        hour, minute = map(int, sub.at.split(":"))
        day = time.localtime(when)
        when = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, hour, minute, 0, 0, 0, -1))
    return when


def slot(sub, last_run, now):
    """The scheduled time this run stands for, recorded instead of the moment it ran:
    the due time, unless reckonerr was away for a whole interval or more (then now)."""
    if last_run is None:
        return now
    due_at = next_run(sub, last_run)
    return due_at if now - due_at < sub.interval_s else now


def due(cfg, state, now):
    """(subscription, the slot it runs for) for each one that's due."""
    for sub in cfg.subscriptions:
        try:
            user = cfg.user(sub.user or None)
            last = state.last_sync(key_of(sub, user))
            last_run = last["last_run"] if last else None
            is_due = now >= next_run(sub, now if last_run is None else last_run)
            this_slot = slot(sub, last_run, now)
        except (ValueError, TypeError, AttributeError) as e:  # check-config says so too
            log.warning("subscription %s skipped: %s", sub.label, e)
            continue
        if last_run is None or is_due:
            yield sub, this_slot
        elif last["retry_at"] and now >= last["retry_at"]:
            yield sub, last_run  # a failed run again, or songs over the limit: the schedule stays as it was


def run_due(cfg, trawlerr, state, server_for, now=time.time, *, stop=None):
    """Run every subscription that's due; errors are logged, and a failed run is tried
    again hourly a few times before it waits for its next turn. Stops between subscriptions
    once `stop` (an Event) is set."""
    for sub, at in list(due(cfg, state, now())):
        if stop is not None and stop.is_set():
            return
        user = cfg.user(sub.user or None)  # due() only yields subscriptions with a user
        try:
            p, result = sync(cfg, trawlerr, state, server_for, sub, now=now, slot=at)
            log.info("synced %s for %s: %s", sub.label, user.name, state.last_sync(key_of(sub, user))["summary"])
            if result["waiting"]:
                log.info("  %d tracks wait for review: reckonerr import review %s", len(result["waiting"]), p["id"])
        except Running as e:  # not a failure: still due next time, unless that run saw to it
            log.info("%s", e)
        except Exception as e:  # noqa: BLE001 - one bad source shouldn't stop the others
            log.warning("sync of %s for %s failed: %s", sub.label, user.name, e)
            last = state.last_sync(key_of(sub, user))
            tries = last["tries"] if last and last["retry_at"] and last["last_run"] == at else 0
            again = now() + RETRY_S if tries < RETRIES else None
            state.record_sync(key_of(sub, user), at, None, f"failed: {e}", retry_at=again, tries=tries + 1)
