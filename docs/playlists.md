# Playlists

- [Import](#import)
- [Songs trawlerr isn't sure of](#songs-trawlerr-isnt-sure-of)
- [Subscriptions](#subscriptions)
- [Download limit](#download-limit)
- [History, and songs you take out](#history-and-songs-you-take-out)

## Import

Turns a playlist from elsewhere into a Navidrome playlist with the same tracks in
the same order. Missing tracks are fetched through trawlerr. Importing the same
source again updates that playlist in place.

Sources:

| Source | How tracks are identified |
| --- | --- |
| Exportify CSV (Spotify playlists) | ISRC: the exact recording, via MusicBrainz |
| ListenBrainz playlist (URL, `lb:<playlist mbid>`, or a saved `.jspf`) | MusicBrainz recording ID: exact |
| M3U / M3U8 | `#EXTINF` "Artist - Title" (or the file name) and length |
| Text file | one "Artist - Title" per line (a leading track number such as `01 - ` or `3.` is dropped, so give a title that starts with a number and a dash its artist: `Artist - 9 - Title`) |

Two steps, so nothing downloads until you've looked:

```sh
reckonerr import plan "Road Trip.csv"     # works out every track; downloads nothing
reckonerr import apply 3f9c2a1b           # fetch what's missing, build the playlist
reckonerr import apply 3f9c2a1b --skip 4,9   # ...leaving out tracks you don't want
reckonerr import run "Road Trip.csv"      # both at once: sure tracks fetched, unsure ones held for review
reckonerr import review 3f9c2a1b          # answer the held tracks; the playlist catches up
```

`apply` fetches everything you didn't skip (you've seen the plan). `run` follows the
`[import]` policy: by default **exact** and **good** matches are fetched, and
**likely**, **doubtful** and **name only** ones wait in trawlerr's review, which
`import review` walks you through (pick another file, another recording, cancel, or
leave it). Unanswered reviews expire after an hour. Each confidence can be set to
`fetch`, `review` or `skip`.

The plan lists each track as already yours or to fetch, with how sure the match
is: **exact** (ISRC or MusicBrainz ID), **good** (by name, length matches),
**likely**, **doubtful** (length differs, or MusicBrainz's match is a live or
other version), or **name only** (not on MusicBrainz). Example line, with
placeholder names:

```
? get    7. Example Band - Night Drive 3:58  [First Album]
            by name, length 5:12 vs 3:58
```

Other commands: `reckonerr import refresh <plan>` (adds tracks that arrived since),
`reckonerr import show <plan>`, `reckonerr playlists`,
`reckonerr check-config` (checks trawlerr and each user's Navidrome key).

## Songs trawlerr isn't sure of

By default they wait for your answer. If you'd rather have trawlerr's pick, and skip the odd
wrong one while listening, say so. The first of these that says something counts:

1. the playlist: on its page, or `reckonerr unsure fetch --playlist 3` (`fetch`, `review`, `skip`)
2. its subscription: `unsure` in the config
3. you: on the Activity page, or `reckonerr unsure fetch`; `scheduled` takes the picks only in
   playlists that renew themselves (radios and subscriptions), and asks you in the others
4. the server: `[import]` in the config, where `scheduled` is for playlists that renew themselves

Choosing on the web page also takes the picks that are waiting already, where the choice applies.
"Take all of its picks" on the Review page does that once, without changing anything else.

## Subscriptions

A subscription re-imports a source on a schedule, unattended, into the same
playlist each time. Good sources are ListenBrainz playlists that change: someone's
public playlist, or the ones ListenBrainz makes for you each week.

```toml
[[subscriptions]]
source = "https://listenbrainz.org/playlist/<playlist mbid>"
every = "daily"            # hourly, daily, weekly, or e.g. 6h (never more often than hourly)

[[subscriptions]]
source = "lb:weekly-exploration"   # also lb:weekly-jams, lb:daily-jams: always the newest one
every = "daily"
at = "06:30"               # daily or longer: the time of day (local); default: when it first ran
unsure = "skip"            # unsure tracks: fetch, review or skip (default: as [import])
```

A subscription keeps to its schedule: "daily" runs at the same time each day
instead of drifting later with every run (after reckonerr was down for longer than
the interval, it runs at once and keeps that time).
A run that fails (Navidrome restarting, say) is tried again every hour, up to five
times, before it waits for its next turn. A subscription is never synced by two runs
at once: `reckonerr sync` skips one the service is busy with, and the other way round.

Unsure tracks a subscription holds for review wait 48 hours by default, then are
skipped (searched again at the next day's retry); `[review]` sets the defaults, and a
user or subscription can set its own `review_hours` and `on_timeout` (`expire`,
`accept` trawlerr's pick, or `skip`). Runs you start yourself wait an hour. A track
still waiting from the previous run isn't asked about again; it carries over, and
`reckonerr import review` on the newest run answers it.

When the only file left is held in its uploader's queue, trawlerr keeps it queued
for up to 48 hours (`queue_hours` / `subscription_queue_hours` in `[review]`, or a
user's or subscription's own `queue_hours`) without holding anything up. The run
lists it as waiting in an uploader's queue; `reckonerr import refresh <plan>` adds
it to the playlist once it arrives, and a subscription's next run does so anyway.

Every check and request names the user it's for, so trawlerr (0.5 or later) can
apply their blocks: a track a user has blocked (by rating it, per trawlerr's
lifecycle policy) is left out of that user's playlists, even when the file is kept
because another user wants it, and is never fetched for them. Runs list such
tracks as "left out, blocked for <user>".

The `lb:` kinds need the user's `listenbrainz_user`. Each run follows the
`[import]` policy; tracks that couldn't be found are searched again at most once a
day. `reckonerr subscriptions` shows each one's last run; `reckonerr sync [name]`
runs them now. The container's default command, `reckonerr serve`, runs them on
schedule.

## Download limit

Runs nobody is watching may only ask trawlerr for so many songs: by default 50 per run,
and 100 per user in any 24 hours over all their subscriptions.

```toml
[limits]
downloads_per_run = 50       # a whole number, 0 for none, or "unlimited"
downloads_per_day = 100
```

A user can have their own `downloads_per_run` and `downloads_per_day`, and a
subscription its own `downloads_per_run`. The user's daily total still holds over all
their subscriptions.

Songs over the limit are left for a later run, which comes as soon as there's room (a day
later if the run itself was full), without waiting for the subscription's next turn. The
playlist is made from the rest meanwhile; if none of its songs can be played yet, it
keeps what it had. Songs that turn out not to need a download, or can't be found, don't
count.

Imports you start yourself (`import apply`, `import run`) aren't limited or counted.
`reckonerr sync` and `reckonerr radio --save` are, unless you add `--no-limit`. `reckonerr limits` shows what's used.

## History, and songs you take out

reckonerr remembers each run: the songs, why each was in it, and what became of it. Once a
day, and right before it changes a playlist, it reads the playlist back and notes what you
did with the songs: played, rated, starred, taken out or put in.

```sh
reckonerr history            # the latest runs
reckonerr history 12         # one run: each song, why it was there, what you did with it
reckonerr removed            # songs you took out
reckonerr restore 3          # let one come back
reckonerr forget me --yes    # delete all of this for one listener
```

**A song you take out of a playlist stays out of that playlist**, and isn't downloaded for
it again. Other playlists can still have it. To bring it back, add it to the playlist
again in your music app, or use `restore`; at the next run it's back in its place, if the
source still lists it.

**Other songs you add yourself** are dropped at the playlist's next run, or kept where you
put them: that's a setting of each playlist. Keeping suits a playlist imported once; in
one that changes every week they pile up.

```sh
reckonerr playlists                # each playlist, its number and this setting
reckonerr keep-added 2 on          # on, off, or default (the config's)
reckonerr import run "Road Trip.csv" --keep-added
```

```toml
[playlists]                        # for playlists without a setting of their own
keep_added_imports = false         # imported by hand
keep_added_subscriptions = false   # re-imported on a schedule; a subscription can also
                                   # have its own `keep_added = true`
```

Not taken for a removal: a song whose file is missing at the moment (a mount that's down,
say) or deleted, a file swapped for another copy of the same song, a deleted playlist, and
more than half of a playlist gone at once (over five songs).

"Played" means the play count went up while the song was in the playlist; it may have been
played from somewhere else. Skips can't be seen this way.
