# Settings

reckonerr runs as a container next to trawlerr and Navidrome. Its web page and schedules run by
themselves, and commands go through `docker exec`:

```sh
docker exec reckonerr reckonerr import plan /config/imports/Road\ Trip.csv
```

The settings are in `/config/reckonerr.toml` (keep it `chmod 600`);
[config.example.toml](../config.example.toml) has them all. For one person the file is optional: any setting
can come from the environment as `RECKONERR__SECTION__KEY` (two underscores, as in the *arr
apps), and then wins over the file, and `RECKONERR_USER` and `RECKONERR_USER_NAVIDROME_API_KEY`
name the listener. Several people, and subscriptions, need the file. Apart from the radio's optional
YouTube Music source, it needs only Python's standard library. Set the container's time zone (`TZ=Europe/Berlin`, say, under
`environment:` in compose) so times in reckonerr's output, like "answer by 14:03",
are local. reckonerr keeps the newest `[state] keep_plans` (10) plans for each user
and source; the newest applied one always stays.

When an update changes the layout of reckonerr's database, it first keeps a copy next to
it (`reckonerr.db.before-layout-2`, say). Changes only add to the database, so the
version before still opens it; a setting that version doesn't know has to come out of
the config first.

## Users

Each person in the config has their own Navidrome API key (Navidrome: user menu →
Players & API keys), and their playlists are made with it, so they show up only
in their apps. With more than one user, pick with `--user`. trawlerr and the
library are shared.

## The web page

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
- **Listening**: with the [Navidrome plugin](navidrome.md), what you played in your music app and
  whether it counted as skipped, and what skips do.
- **Activity**: downloads used, what was made, and songs trawlerr isn't sure of, which you can
  answer there.

Publish the port in compose (`ports: ["7980:7980"]`). It speaks plain HTTP, so keep it on a
private network, or behind a proxy that adds TLS. `[server] web = false` turns the page off
and leaves the API.
