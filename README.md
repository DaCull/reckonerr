<img src="assets/logo.svg" alt="reckonerr's logo: a record with a compass needle" width="120">

# reckonerr

Makes playlists for your own music server: radios grown from a song you like, and playlists brought
over from elsewhere. Songs you don't have yet are fetched by
[trawlerr](https://github.com/DaCull/trawlerr). The playlists land in Navidrome, under each person's
own account, so any app can play them.

- **Radio**: pick a song or a few, or let it start from what you've been playing. It shows its picks
  and why, and you turn the knobs until you like them. A saved radio can renew itself every day or
  week.
- **Import**: a Spotify playlist (as a CSV), a ListenBrainz playlist, an M3U or a plain text file, with
  the same songs in the same order.
- **Subscriptions**: ListenBrainz playlists that change, such as your weekly ones, brought over on a
  schedule.
- **In the app you use**: with the [Navidrome plugin](docs/navidrome.md), the Instant Mix button plays
  reckonerr's radio from your library, and learns from what you skip.
- **It remembers.** A song you take out of a playlist stays out of it. An artist you don't want isn't
  suggested again.

Status: v0.29, personal use. Navidrome is the only music server it works with.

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

[ARCHITECTURE.md](ARCHITECTURE.md) is the place to start reading.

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
      TZ: Europe/Berlin
      RECKONERR_TRAWLERR_API_KEY: ...         # trawlerr's fetch key
      RECKONERR_USER: ...                     # your Navidrome user name
      RECKONERR_USER_NAVIDROME_API_KEY: ...   # Navidrome: your name, top right > Players & API keys
    ports: ["7980:7980"]
    volumes: ["./data/reckonerr:/config"]
```

It expects them at `http://trawlerr:7979` and `http://navidrome:4533`; `RECKONERR__TRAWLERR__URL`
and `RECKONERR__NAVIDROME__URL` say otherwise. Then `reckonerr check-config` (in the container)
tries each connection. What changed between versions is in [CHANGELOG.md](CHANGELOG.md).

## Using it

Open `http://<your server>:7980` and sign in with your Navidrome account. Everything a listener needs
is there. The same from the command line (in a container, with `docker compose exec reckonerr` in
front):

```sh
reckonerr radio "Scott Joplin - Maple Leaf Rag"                 # what it would play
reckonerr radio "Scott Joplin - Maple Leaf Rag" --save          # as a playlist
reckonerr radio --from-listening --save "Lately"                # from what you've been playing
reckonerr import plan "Road Trip.csv"                           # what an import would do
```

What it does by default, and can be told to do otherwise:

- Previews download nothing. Saving a radio does, up to 50 songs at a time and 100 a day per person.
- When trawlerr isn't sure it found the right song, it waits for your answer. You can have it take its
  best guess instead, everywhere or in some playlists.
- A radio starts out with half songs you have and half new ones on the web page.

## Documentation

- [docs/radio.md](docs/radio.md): starting songs, renewal, limits on years and genres, every knob
- [docs/playlists.md](docs/playlists.md): imports, subscriptions, songs trawlerr isn't sure of, the
  download limit, songs you add or take out
- [docs/navidrome.md](docs/navidrome.md): the Navidrome plugin, for radio in your music app
- [docs/settings.md](docs/settings.md): the config, several people, the web page, the database
- [docs/api.md](docs/api.md): keys, and every request
- [ARCHITECTURE.md](ARCHITECTURE.md): how it's built, for reading or changing the code
- [config.example.toml](config.example.toml): every setting
- [CHANGELOG.md](CHANGELOG.md): what changed

## Something's wrong?

Open an issue with what you did, what happened, and the text from **Activity > Bug report**. It's
made for posting in public: it has versions, counts and kinds of errors, and no songs, people,
playlists, addresses or keys. (`reckonerr report` prints it too, without the latest warnings.)

## Similar projects

I started trawlerr, and then reckonerr, because none of the other projects in this space did quite
what I was looking for. One of them may well suit you better:
[Aurral](https://github.com/lklynet/aurral), [Curatorr](https://github.com/MickyGX/curatorr),
[digarr](https://github.com/iuliandita/digarr), [Explo](https://github.com/LumePart/Explo) and
[Soulbeet](https://github.com/terry90/soulbeet). They make playlists or find new music for a
self-hosted server too, each in its own way.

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
