# Radio in your music app

With reckonerr's plugin for Navidrome, the **Instant Mix** or radio button of the app you already
use plays reckonerr's radio. It works in Navidrome's own web page, and in apps that ask Navidrome for
similar songs, such as Tempus. It plays only songs that are in your library, and downloads nothing.

It also listens along. Navidrome tells it what's being played, and reckonerr draws conclusions:

- a song you skipped stays out of these mixes for a month, unless you play it after all
- skip two songs by an artist without playing one, and they have a rest for six hours
- what you've just heard, or were just offered, doesn't come again for six hours, if there's
  enough else

All of that can be changed on the **Listening** page of reckonerr's web page, which also shows what you
played lately and what it counted as.

Artists you've hidden stay out too, and your own radio defaults count (web page: Radio > More settings).

An app gets a list of songs at once, so a skip changes the next list and not the one that's
playing. Tempus asks for the next one by itself when its queue runs out ("continuous play"); in
Navidrome's page, start another Instant Mix.

## Skips

Each person can set their own on the **Listening** page. For everyone who hasn't, the config decides:
`/config/reckonerr.toml` (restart reckonerr afterwards). This is what it does if you change nothing:

```toml
[skips]
played_percent = 50       # from here on a song counts as played, and leaving it isn't a skip
played_seconds = 240      # or from here on, if that's sooner (0: only the percentage counts)
ignore_seconds = 2        # left sooner than this, it's ignored: you were going through the queue
moved_on_seconds = 10     # a song you stopped was skipped if the next one starts this soon

song_times = 1            # skipped this often, a song stays out ...
song_days = 30            # ... for this many days (0: it may come back at once)
artist_times = 2          # this many skips of one artist within artist_hours, and they have a rest (0: never)
artist_hours = 6
forgive = true            # playing a song makes up for earlier skips of it, and for its artist's
repeat_hours = 6          # songs you just heard or were just offered don't come again for this long
```

Someone can have their own there too, in their `[[users]]` entry; what isn't in it is as in `[skips]`:

```toml
[[users]]
name = "sam"
skips = { song_times = 2, song_days = 7, artist_times = 0 }
```

Without a file, `RECKONERR__SKIPS__SONG_DAYS=7` does it. The lower half counts at once, also for
earlier skips; the upper half decides about a song when it's over, so it counts from then on. To have
skips ignored: `song_days = 0` and `artist_times = 0`.

## Install

Needs Navidrome 0.65 or newer.

1. Get `reckonerr.ndp` from the [newest release](https://github.com/DaCull/reckonerr/releases/latest)
   and put it in the folder `plugins` of Navidrome's data folder.
2. Make a key for it: `reckonerr keys --add navidrome --everyone`
3. Tell Navidrome to ask reckonerr first, with an environment variable, and restart it:
   `ND_AGENTS=reckonerr,deezer,listenbrainz` (if you've set `ND_AGENTS` before, put `reckonerr,` in front)
4. In Navidrome, as an administrator, open **Plugins > reckonerr** from the menu at the top right. Fill in
   the key, and reckonerr's address as Navidrome reaches it (`http://reckonerr:7980` if they're in
   the same compose file). Choose the users, save, and turn it on.

To update it, replace the file and restart Navidrome. **Navidrome turns a plugin off when its file
changes**, so turn it on again; the settings stay.

## Is it working?

Start an Instant Mix, and look at reckonerr's log: `live radio for sam: 25 of 25 songs in 4.1 s`.
The first one for a song takes a few seconds, while it asks the services; after that it's immediate.
The Listening page, or `reckonerr heard`, shows what you played lately and what it counted as.

If reckonerr is off or takes too long, or no service knows the song, Navidrome picks the songs as it
would without the plugin. Its log says why.

## What it sees

The plugin talks to reckonerr and nothing else. It passes on the song an app asks about or plays, how far
it got, and whose account it is. reckonerr keeps that for 180 days (longer if `song_days` is) in its own database, and
`reckonerr forget` deletes it. Accounts that aren't in reckonerr's config are left alone.

The source is one short file, [main.go](../navidrome-plugin/main.go); `navidrome-plugin/build.sh` builds it.
