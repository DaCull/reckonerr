# How reckonerr is built

For anyone who wants to read, review or change the code. What it does for its users is in the
[README](README.md) and [docs](docs).

reckonerr is one Python process with one SQLite database. It uses the standard library only, apart
from an optional package for YouTube Music.

```mermaid
flowchart LR
  tools[Tools: files, ListenBrainz, Deezer, YouTube Music] -->|suggest songs| core
  subgraph core[The core]
    a[availability.py: is it there?] --> f[fetching.py: ask for the rest]
    f --> d[delivery.py: the playlist]
  end
  a <--> trawlerr
  f --> trawlerr
  d <--> nd[Navidrome]
  nd -->|what became of the songs| m[memory.py]
```

## Three layers

Every playlist is made by the same three steps, wherever its songs come from:

1. **Availability** asks trawlerr which recording each wanted song is, whether it can be played
   already, and how sure that is. It downloads nothing.
2. **Fetching** asks trawlerr for the others, within the download limit. For unsure ones, `unsure.py`
   says whether to take trawlerr's pick, wait for an answer, or leave them out.
3. **Delivery** writes the playlist, in the listener's own Navidrome account.

`importer.py` runs them in order, and saves the result as a **plan**: every song, what was found, and
what trawlerr was asked. Whatever comes later starts from the plan.

Most playlists don't wait for downloads. They're made at once from the songs that are there, the rest
are asked for in the background, and `follow.py` adds each one as it arrives. It learns what to follow
from the plans, so a restart in between does no harm.

## Tools only suggest

A tool gets plain data (what it said it needs, and nothing else) and returns plain data, which
`tools.py` checks before anything uses it. It never sees a key to trawlerr or Navidrome, and can't
start a download or change a playlist. There are two kinds: those that hand over a finished list
(`sources.py`) and those that say what goes with a song (`gather.py`).

## The radio

1. **Gather** (`gather.py`): each service is asked which artists and songs go with the starting song.
   Answers are kept for six hours.
2. **Pool** (`radio.pool`, `radio.join`): all of it becomes one set of artists and one of songs. The
   library's songs are marked, and with AudioMuse-AI also which ones sound alike.
3. **Score** (`radio.rank_all`, `radio.score`): an artist by how many services relate them and how
   closely, a song by a handful of signals. Whether you own it never counts here.
4. **Draw** (`radio.draw`): songs are drawn by luck, better ones more likely, within the limits per
   artist and the share of new songs.
5. **Arrange**: closest first, one artist's songs apart.

Steps 1 and 2 take seconds; the rest takes no time. So `previews.py` keeps what was gathered, and
turning a knob only repeats steps 3 to 5. The same seed always gives the same luck, which makes
changes comparable.

`mix.py` puts several radios together, for one that starts from what someone has been playing.
`station.py` turns the picks into a playlist. `renew.py` changes part of it on a schedule: it chooses
who goes, draws replacements the same way, and leaves the others where they are. `facts.py` finds
years and genres, only for radios with limits on them.

`live.py` is the radio inside a music app. The plugin in `navidrome-plugin/` passes on what an app asks
Navidrome for and what it plays; `live.py` answers with songs from the library within seconds (steps 3
to 5 again), and works out from the reports what was played and what was skipped. The plugin itself decides nothing.

## What must always hold

If you change something, these are what to keep. Most have a test that fails when they don't.

1. **People only reach what's theirs.** Someone else's playlist looks as if it didn't exist, not as if
   it were forbidden. Each playlist is written with its owner's own Navidrome key.
2. **A song that was taken out stays out** of that playlist, whatever asks for it. Many songs gone at
   once, or a file that's missing for a moment, isn't taken for a wish.
3. **When in doubt, the playlist stays as it was.** A failed run, a service that's down or an empty
   answer never empties a playlist. One deleted in the music app doesn't come back.
4. **The limit holds** for runs nobody is watching. A song counts from before it's asked for, so a
   crash can't lose the count.
5. **One run at a time** for each playlist, also between the service and the command line
   (`state.only_one`).
6. **An older version can still open the database.** Changes only add to it, and a copy is kept first.
7. **Private things stay private.** Passwords are checked with Navidrome and not kept. The bug report is
   built from a list of what may be in it.

## Where things are

| Files | What they do |
| --- | --- |
| `availability.py`, `fetching.py`, `delivery.py` | the three layers |
| `importer.py`, `follow.py`, `limits.py`, `unsure.py` | running them, following up, and the rules for asking |
| `tools.py`, `sources.py`, `gather.py`, `sound.py`, `facts.py` | asking the outside world |
| `radio.py`, `mix.py`, `previews.py`, `station.py`, `renew.py`, `live.py` | the radio |
| `subscriptions.py` | playlists brought over on a schedule |
| `memory.py` | songs, runs, and what people did with them |
| `state.py` | the database, its layouts, plans and settings made on the page |
| `clients.py`, `servers.py` | trawlerr, and Navidrome |
| `api.py`, `web.py`, `signin.py`, `keys.py`, `web/` | the API, the page, signing in |
| `navidrome-plugin/` | the Navidrome plugin, in Go |
| `config.py`, `report.py`, `cli.py` | settings, the bug report, the command line |

Another music server needs a class in `servers.py` and a line in `SERVERS`; nothing else knows about
Navidrome's API, apart from signing in.

**The database** is `reckonerr.db`. `state.STEPS` has each change to its layout, in order. To change it,
add a step; never edit an old one.

**The loop** in `cmd_serve` looks every minute for subscriptions, radios and playlist readings that are
due. The follower and the web page have threads of their own.

**The page** is plain JavaScript that only uses the API, as any other player could.

## Where a review would help most

How playlists get replaced (`delivery.py`, `renew.py`), who may see what (`api.py`, `signin.py`,
`keys.py`), and the radio's scoring (`radio.py`), where the numbers come from trying, not from theory.

## Working on it

```sh
pip install -e . pytest ruff
pytest
ruff check src tests && ruff format src tests
```

Examples and tests use placeholder names or public-domain music only.
