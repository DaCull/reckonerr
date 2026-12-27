<img src="assets/logo.svg" alt="reckonerr's logo: a record with a compass needle" width="120">

# reckonerr

Playlist bots for a self-hosted music server: they decide *what* to play, and
[trawlerr](https://github.com/DaCull/trawlerr) fetches anything that isn't in the
library yet. Playlists land in Navidrome, under each person's own account.

Status: v0.25, personal use. Needs trawlerr 0.5 or later (it checks). Two bots so far: **import**, run by hand or on
a schedule, and **radio**, playlists grown from a song that can renew themselves.

## Written mostly by AI: human review wanted

This code is written primarily by AI models (Claude and Qwen). I steer the project,
decide how it should behave, and run it on my own server, and I'm doing my best to
make it a quality product. But I'm an idiot who barely knows enough Python to follow
along on a good day. I've read most of the code, and even understood a lot of it, but
I'm far from having the skills to write it.

It has automated tests, and AI models have reviewed it, but as far as I know no
experienced developer has. reckonerr creates and overwrites
playlists in your Navidrome account, and asks trawlerr to download music. Decide for
yourself whether to trust it with yours.

If you do know what you're doing, a review would be very much appreciated, whether
it's one function or the whole design. The places where a mistake would hurt most are
the API clients (`clients.py`, `servers.py`, `util.py`), the scheduler (`subscriptions.py`)
and how playlists get replaced (`delivery.py`). Please open an issue or a pull request; blunt is
fine. For security problems, see [SECURITY.md](SECURITY.md).

## Install

reckonerr needs trawlerr and Navidrome. trawlerr's
[install steps](https://github.com/DaCull/trawlerr#install) start all of them together, from one
compose file. To add it to what you have:

```yaml
  reckonerr:
    image: ghcr.io/dacull/reckonerr:latest    # or a version, such as 0.21
    restart: unless-stopped
    user: "1000:1000"                         # must own the folder below
    environment:
      TZ: America/Phoenix
      RECKONERR_TRAWLERR_API_KEY: ...         # trawlerr's fetch key
      RECKONERR_USER: ...                     # your Navidrome user name
      RECKONERR_USER_NAVIDROME_API_KEY: ...   # Navidrome: your name, top right > Players & API keys
    ports: ["7980:7980"]
    volumes: ["./data/reckonerr:/config"]
```

It expects them at `http://trawlerr:7979` and `http://navidrome:4533`; `RECKONERR__TRAWLERR__URL`
and `RECKONERR__NAVIDROME__URL` say otherwise. Then `reckonerr check-config` (in the container)
tries each connection. What changed between versions is in [CHANGELOG.md](CHANGELOG.md).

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

### Songs trawlerr isn't sure of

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

### Download limit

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

## Radio

A playlist grown from one starting song. It shows its picks first: nothing is downloaded and
no playlist is made until you add `--save`.

```sh
reckonerr radio "Scott Joplin - Maple Leaf Rag"
reckonerr radio "Scott Joplin - Maple Leaf Rag" --new mixed --distance 30 --length 40
reckonerr radio "Scott Joplin - Maple Leaf Rag" --compare distance=0,25,50,75,100
reckonerr radio "Scott Joplin - Maple Leaf Rag" --artists 20 --explain
reckonerr radio "Scott Joplin - Maple Leaf Rag" --with "Example Band - Night Drive"
reckonerr radio "Scott Joplin - Maple Leaf Rag" --seed 123 --save            # the one you just saw
reckonerr radio "Scott Joplin - Maple Leaf Rag" --save "Sunday Ragtime"      # with a name of its own
```

**It can also start from what you've been playing**: `reckonerr radio --from-listening`, or "Use
what I've been playing" on the web page. It picks up to four songs you played in the last month
(starred, often played and recent ones are likelier), by different artists, and gives each an
equal share of the playlist. They aren't in it themselves. If it renews itself, it starts from
what you're playing by then, so it follows you around. Songs you don't own are downloaded as in
any radio; `--new local` keeps it to your library.

**An artist you'd rather not hear** is one click on the web page, or `reckonerr hide "Example Band"`
(`--undo` lets them back in, no name lists them). None of your radios suggests them any more, also
not as a guest, and their songs leave a radio's playlist when it next renews. It's only for you,
and it deletes nothing.

**Limits on the year and the genre**: `--years 1975-1985` (also `1975-` or `-1985`) and
`--genres "punk, new wave"`; with a minus a genre is left out (`--genres=-metal`). On the web page
they're under More settings. The starting songs don't have to fit. The years and genres are
MusicBrainz's, by way of ListenBrainz, and your library's own tags for songs you have. "punk" also
covers "post-punk" and "punk rock". A reissue counts as from the earliest year that's known. A song
nobody knows the year of is left out if you ask for years, and likewise for genres, so expect fewer
songs by little known artists. The first time takes a few seconds longer; the answers are kept for
half a year. If a list comes out short, let it wander further (`distance`).

**Saving** makes the playlist from the songs that are there and asks trawlerr for the others,
as an import does: unsure ones wait for your review, and `reckonerr import refresh <plan>` adds
what arrives later. It's held to the [download limit](#download-limit), unless you add
`--no-limit`. Saving under the same name again replaces that playlist; songs you took out of
it stay out, and others get their places.

**A saved radio can renew itself**, daily, weekly or every so many days: some of its songs make
way for others that go with the same starting songs, with the same settings, and the rest stay
where they are.

```sh
reckonerr renew                                          # the radios, and when each is next
reckonerr renew "Sunday Ragtime" --every weekly          # daily, weekly, 14d ..., or never
reckonerr renew "Sunday Ragtime" --change 5              # how many songs change (default: half)
reckonerr renew "Sunday Ragtime"                         # now
```

Songs that never arrived go first, then ones you rated 1 or 2, then those that have been in it
longest, played ones before unplayed ones. Songs you starred or rated 4 or 5 go last, and the
starting songs always stay. What went doesn't come back at that renewal, and what you took out
never does. New songs count towards the [download limit](#download-limit). A renewal that fails
leaves the playlist as it was, and is tried again every hour, up to five times. Delete the
playlist, here or in your music app, and it stops. `[renew]` in the config has the time of day
(04:30) and the usual share.

**When a song isn't typical of its artist**, one starting song isn't enough: the services
mostly know which *artists* go together, so you get the artist's radio and not the song's.
Add up to four songs that share what you mean (`--with`, once for each). Artists and songs
that go with more than one of them then come first.

**A word can steer it too**: `--style disco` looks for owned songs that sound both like the
starting one and like the word, and starts from four of those as well, each for as much as
the starting song. It needs `[audiomuse]` (below) and a starting song you own. It's only as
good as AudioMuse-AI's idea of the word: "punk" works well, "disco" much less so. If a word
doesn't do it, name a song that has what you mean instead, with `--with`.

**If Navidrome can tell which songs sound alike**, the radio uses that too, for starting
songs you own. It needs [AudioMuse-AI](https://github.com/NeptuneHub/AudioMuse-AI) and its
Navidrome plugin; there's nothing to set here. It's better to let reckonerr ask AudioMuse-AI
itself (`[audiomuse]` in the config): it has two models, the plugin passes on only one of
them, and songs that both find close are better matches than either model's own. Its API
token can do everything an AudioMuse-AI admin can, so keep the config file to yourself. If
it doesn't answer, the plugin is asked instead. The owned songs that sound most like the
starting one can be played themselves (with `--new` set to anything but `ignore`), but count for
much less unless a service links their artist to the starting song (`unrelated`): what
sounds alike is often another kind of music. If no service knows the starting song, the
best four, by different artists, become starting songs too, so that it still gets a radio
with songs you don't have yet.

It asks Deezer, YouTube Music and ListenBrainz which artists go with the starting one and
which songs they'd play next, and carries on with whichever answer. Artists that several
of them relate, and closely, score higher. Each song then gets a score from a few signals
(most of all, whether YouTube Music would play that very song next or keeps returning to
it further on, and whether it sounds alike), and songs are drawn at random with the
better ones more likely. `--seed` repeats a run's luck, so that only what you change is different; `--compare` does that for you. The
services' answers are kept for six hours (half an hour if part of one was missing), so
trying settings is quick (`--fresh` asks again), and then deleted.

Live and other versions, and Christmas songs, are left out unless the starting song is one.

How well a song fits never depends on whether you own it. `--new` is a quota on top:
`ignore` (the default) doesn't look at the library at all, `local` is only songs you own,
`new` only songs you don't, `mixed` half and half, and a number is the share of new ones.
It's a goal, not a promise: a song much worse than the best ones (`least`) isn't used to
reach it. If you own little that fits, `mixed` has more new songs, and `local` is shorter.

Every balance is a knob, from 0 to 100 unless it says otherwise. Set them for one run with
`--set name=value`, or for all in `[radio]`. A weight of 0 turns a signal off.

| Knob | Default | What it does |
| --- | --- | --- |
| `length` | 25 | songs, with the starting one |
| `new` | `ignore` | the share of songs you don't own |
| `distance` | 10 | how far from the starting artist it may go; from 60 on also to related artists' own related artists |
| `per_artist`, `per_start_artist` | 2, 3 | songs per artist at most; the same for the starting artist |
| `familiarity` | 60 | 0: an artist's lesser known songs, 100: their best known |
| `randomness` | 30 | 0: always the best scores |
| `agreement` | 50 | how much more an artist counts that several services relate |
| `weight_named` | 100 | a service would play this very song next |
| `weight_echoes` | 100 | the song keeps coming back in what's played after those |
| `weight_sound` | 100 | an owned song sounds like the starting one; 0: nobody is asked |
| `weight_style` | 60 | with `--style`: 0: only the starting song's sound counts, 100: only the style |
| `sound_mix` | 60 | with `[audiomuse]`: 0: only its MusiCNN model decides (the broad kind of music), 100: only DCLAP (the finer style) |
| `unrelated` | 25 | how much a song counts that no service links to a starting song they know, when only its sound speaks for it |
| `sound_starts` | 0 | how many owned songs that sound alike are always starting songs too, for half as much (0 to 4). With a style, or if no service knows the starting song, there are four anyway |
| `artist_only` | 35 | how much a song still counts that no service named, only its artist; raise it for more deep cuts, 0 leaves such songs out |
| `least` | 50 | how good a song has to be, next to the last one that a list of the very best would need; 0: anything goes to fill the list |
| `weight_familiarity` | 40 | how much `familiarity` matters |
| `weight_taste` | 60 | your own ratings, stars and plays (not with `new = "ignore"`) |
| `avoid_repeats` | 50 | holds back songs offered to you in the last 30 days |
| `avoid_artists` | 0 | also holds back other songs by the artists of those, so that artists take turns; 100: none of them. The starting artist doesn't count |
| `old_favourites` | 0 | the share of songs that you own and like (starred, rated 4 or 5, or played three times) but haven't played for a month, as far as they fit |
| `from_year`, `to_year` | 0 | only songs that came out in these years; 0: any |
| `genres` | none | only these genres, or with a minus: not these |
| `listenbrainz_songs` | 0 | 1: also ask ListenBrainz for each artist's songs, not only which artists go together: a request per artist, so it takes much longer and changes little. Always done if Deezer is off |
| `weight_deezer`, `weight_youtube`, `weight_listenbrainz` | 100 | how much each service counts; 0: it isn't asked |

The defaults are first guesses, and what a number means may still be adjusted. YouTube
Music has no official way to be asked; the radio uses
[ytmusicapi](https://github.com/sigma67/ytmusicapi), reckonerr's only (and optional)
dependency: `pip install 'reckonerr[youtube]'`. The container has it.

## Web page

`http://<your server>:7980`, for each person in the config: they sign in with their own
Navidrome account and see only what's theirs. reckonerr asks Navidrome whether the password
is right and doesn't keep it. An account that isn't in `[[users]]` can't get in.

- **Radio**: pick songs to start from and see what it would play, and why. Turning a knob,
  leaving a song out or rolling again takes no time once it has asked around. Every song has
  a play button: yours play in full, others as Deezer's 30-second clip (your browser gets that
  from Deezer).
- **Saving** makes the playlist at once with the songs you have. The others are fetched in the
  background, within the download limit, and join as they arrive, also after a restart.
- **Playlists**: what's in each one and why, what's on its way, what you took out, and for a
  radio, when it renews itself and how many of its songs change. "Keep a copy" makes an
  ordinary playlist of the songs that are there now, which reckonerr leaves alone.
- **Activity**: downloads used, what was made, and songs trawlerr isn't sure of, which you can
  answer there.

Publish the port in compose (`ports: ["7980:7980"]`). It speaks plain HTTP, so keep it on a
private network, or behind a proxy that adds TLS. `[server] web = false` turns the page off
and leaves the API.

## API

For a player or another program; the web page uses it too. It's on port 7980. It's meant for
our own programs so far, and may still change.

```sh
reckonerr keys --add "web page" --everyone    # one service for all users
reckonerr keys --add script --user me         # only for these people (--user more than once)
reckonerr keys                           # the keys, and when each was last used
reckonerr keys --revoke player
```

A key is for a service. The service says whom it's asking for with `?user=`, and is
trusted to know who is signed in; without it, it sees everything it may see. `--manage`
is for services that may also delete playlists, and change settings once the API can.

Send the key as `X-Api-Key`. Paths are under `/api/v1`, answers are JSON, times are
seconds since 1970, and an error is `{"error": "..."}`.

| Request | Answer |
| --- | --- |
| `GET /health` | whether it's running, and its version (needs no key) |
| `GET /me` | whom this key may act for |
| `GET /playlists`, `GET /playlists/<id>` | the playlists; one with its songs, why each is there, what's left out, added and removed |
| `GET /runs`, `GET /runs/<id>` | past runs, newest first (`?playlist=`, `?count=` up to 100, `?before=<id>`); one song by song |
| `GET /subscriptions` | schedules, the last result, the next run |
| `POST /subscriptions/<id>/sync` | starts a run, within the download limit, and doesn't wait for it |
| `GET /report` | the bug report (someone signed in, or a key that may manage) |
| `GET /limits` | automatic downloads used, and the limit |
| `GET /search?q=` | songs to start from: the library's own, then Deezer's |
| `GET /radio/settings`, `POST /radio/settings` | the radio's knobs for this listener; their own defaults |
| `POST /radio/preview` | `{"start": [{"artist", "title"}], "style", "settings", "seed", "left_out", "listening"}`: what it would play; `"listening": true` gives each song a share of its own |
| `POST /radio/picks` | `{"not": [songs]}`: songs to start from, out of what they've been playing |
| `GET /hidden-artists`, `POST /hidden-artists` | the artists they don't want suggested; `{"artist", "hidden": true or false}` |
| `POST /playlists/<id>/copy` | `{"name"}`: an ordinary playlist of the songs that are there now |
| `POST /radio/save` | `{"preview": <its id>, "name", "replace", "every", "change"}`: make it a playlist, without waiting for the downloads |
| `POST /playlists/<id>/renewal`, `/renew` | `{"every": "daily", "weekly", "14d" ... or null, "change": songs, or null for the usual share}`: when a radio renews itself; renew it now, without waiting for it |
| `POST /playlists/<id>/keep-added`, `/restore`, `/more`, `/delete` | keep songs they add; let one back in; ask again for what wasn't found; delete it |
| `GET /unsure`, `POST /unsure` | what happens to songs trawlerr isn't sure of: `{"choice": "fetch", "scheduled", "review" or null}` |
| `POST /playlists/<id>/unsure` | the same for one playlist: `{"unsure": "fetch", "review", "skip" or null}` |
| `POST /reviews/accept` | `{"playlist"}`, optional: take trawlerr's pick for all that wait |
| `GET /reviews`, `POST /reviews/<plan>/<row>` | songs trawlerr isn't sure of; the answer to one |
| `GET /listen/<song>`, `GET /clip?artist=&title=` | a song from the library; Deezer's clip of one |

What's for one person needs `?user=` if the key is for several. `[server] port = 0` turns the
API and the web page off.

## How it's built

Three layers, shared by every bot to come: **availability** (which recording a
wanted track is, whether it's already playable, how sure the match is),
**fetching** (asking trawlerr, by policy) and **delivery** (where the tracks end up:
a playlist on the music server today, a live session queue later).

Lists of songs come from **tools** (`tools.py`): the ListenBrainz one and the file one,
so far. What's remembered about songs and listeners is in `memory.py`. A tool gets plain
data, only what it said it needs, and never a key to Navidrome or trawlerr; it returns
plain data, which is checked before it's used. It only suggests: asking for songs and
writing playlists is the core's job. This interface is internal and will change while
more tools are added.

Everything about the **music server** is behind one class (`servers.py`). Navidrome is the
only server supported and tested. Others that speak OpenSubsonic could be added there.

## Users

Each person in the config has their own Navidrome API key (Navidrome: user menu →
Players & API keys), and their playlists are made with it, so they show up only
in their apps. With more than one user, pick with `--user`. trawlerr and the
library are shared.

## Running it

A container on the same Docker network as trawlerr and Navidrome; it idles, and
you run commands with `docker exec`:

```sh
docker exec reckonerr reckonerr import plan /config/imports/Road\ Trip.csv
```

Configuration: [config.example.toml](config.example.toml), at
`/config/reckonerr.toml` (keep it `chmod 600`). For one person the file is optional: any setting
can come from the environment as `RECKONERR__SECTION__KEY` (two underscores, as in the *arr
apps), and then wins over the file, and `RECKONERR_USER` and `RECKONERR_USER_NAVIDROME_API_KEY`
name the listener. Several people, and subscriptions, need the file. Apart from the radio's optional
YouTube Music source, it needs only Python's standard library. Set the container's time zone (`TZ=America/Phoenix`, say, under
`environment:` in compose) so times in reckonerr's output, like "answer by 14:03",
are local. reckonerr keeps the newest `[state] keep_plans` (10) plans for each user
and source; the newest applied one always stays.

When an update changes the layout of reckonerr's database, it first keeps a copy next to
it (`reckonerr.db.before-layout-2`, say). Changes only add to the database, so the
version before still opens it; a setting that version doesn't know has to come out of
the config first.

## Something's wrong?

Open an issue with what you did, what happened, and the text from **Activity > Bug report**. It's
made for posting in public: it has versions, counts and kinds of errors, and no songs, people,
playlists, addresses or keys. (`reckonerr report` prints it too, without the latest warnings.)

## Development

```sh
pip install -e . pytest ruff
pytest
ruff check src tests && ruff format src tests
```

Examples and tests use placeholder names or public-domain music only.

## License

Copyright (C) 2026 DaCull

reckonerr is free software: you can redistribute it and/or modify it under the
terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version. It is distributed in the hope that it will be useful, but
WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
FITNESS FOR A PARTICULAR PURPOSE. See [LICENSE](LICENSE) for the full text.

If you run a modified reckonerr that other people use over a network, the AGPL
asks you to offer them its source (section 13).
