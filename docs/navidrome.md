# Radio in your music app

With reckonerr's plugin for Navidrome, the **Instant Mix** or radio button of the app you already
use plays reckonerr's radio. It works in Navidrome's own web page, and in apps that ask Navidrome for
similar songs, such as Tempus. It plays only songs that are in your library, and downloads nothing.

It also listens along. Navidrome tells it what's being played, and reckonerr draws conclusions:

- a song you skipped stays out of these mixes for a month
- skip two songs by an artist without playing one, and they have a rest for six hours
- what you've just heard, or were just offered, doesn't come again in those six hours, if there's
  enough else

Artists you've hidden stay out too, and your own radio defaults count (web page: Radio > More settings).

An app gets a list of songs at once, so a skip changes the next list and not the one that's
playing. Tempus asks for the next one by itself when its queue runs out ("continuous play"); in
Navidrome's page, start another Instant Mix.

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
`reckonerr heard` shows what you played lately, and what it made of it.

If reckonerr is off or takes too long, or no service knows the song, Navidrome picks the songs as it
would without the plugin. Its log says why.

## What it sees

The plugin talks to reckonerr and nothing else. It passes on the song an app asks about or plays, how far
it got, and whose account it is. reckonerr keeps that for 180 days in its own database, and
`reckonerr forget` deletes it. Accounts that aren't in reckonerr's config are left alone.

The source is one short file, [main.go](../navidrome-plugin/main.go); `navidrome-plugin/build.sh` builds it.
