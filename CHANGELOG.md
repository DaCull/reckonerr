# What's new in reckonerr

## 0.29.0 (2026-12-29)

- A new page, Listening: what you played in your music app and whether it counted as played or
  skipped, and the settings for skips. Each person has their own; `[skips]` in the config is for
  those who haven't changed anything. (It takes the Navidrome plugin.)

The database gets a new layout; the one before is kept beside it as `.before-layout-13`. The
plugin only has a new version number; an older one works just as well.

## 0.28.0 (2026-12-29)

- What the radio in your music app makes of skips can be set: what counts as a skip, how many it
  takes, how long a song or an artist stays out, and how soon songs may repeat. For everyone in the
  new section `[skips]`, or for one person. See docs/navidrome.md.
- Playing a song to the end, or most of it, makes up for having skipped it before.

The Navidrome plugin only has a new version number; the one from 0.27.0 works just as well.

## 0.27.0 (2026-12-28)

- A plugin for Navidrome: the Instant Mix or radio button of the app you use plays reckonerr's
  radio, with songs from your library, and what you skip stays away. See docs/navidrome.md for how
  to install it; `reckonerr.ndp` is attached to this release.
- `reckonerr heard` shows what you played lately, if Navidrome has the plugin.

The database gets a new layout; the one before is kept beside it as `.before-layout-12`.

## 0.26.0 (2026-12-28)

- Playlists with more than 500 songs to get work. trawlerr takes 500 at once, so the whole
  import failed; now they're asked for in parts.
- A radio doesn't wait for MusicBrainz any more before it asks Deezer and YouTube Music, which
  saves several seconds for a song it hasn't looked up before.
- Limits on years and genres stay quick as more songs are known.
- Behind a reverse proxy with TLS, the sign-in cookie is only sent over TLS.
- In the terminal, a file's name can't write over the line it's shown in.

## 0.25.0 (2026-12-27)

- A radio can keep to certain years and genres, or stay away from a genre (`--years`,
  `--genres`; More settings on the web page).

The database gets a new layout; the one before is kept beside it as `.before-layout-11`.

## 0.24.0 (2026-12-27)

- Songs trawlerr isn't sure of can be taken without asking you: for everything, only for
  playlists that renew themselves, or for one playlist (Activity, a playlist's page, or
  `reckonerr unsure`). For a whole server: `[import] scheduled`.
- "Take all of its picks" on the Review page.

As before, they wait for your answer unless you change it. The database gets a new layout; the
one before is kept beside it as `.before-layout-10`.

## 0.23.0 (2026-12-27)

- A radio can start from what you've been playing, and from what you're playing by then each time
  it renews itself (`--from-listening`).
- "Don't suggest this artist", for all your radios, and back again (`reckonerr hide`).
- "Keep a copy" of a playlist as it is now, which nothing changes any more.
- Two new settings, both off at first: `old_favourites` (songs you like but haven't played for a
  month) and `avoid_artists` (artists take turns).

The database gets a new layout; the one before is kept beside it as `.before-layout-9`.

## 0.22.0 (2026-12-26)

- A bug report to paste into an issue (Activity, or `reckonerr report`), with nothing private
  in it.

## 0.21.0 (2026-12-26)

The first numbered release, with ready-made images (`ghcr.io/dacull/reckonerr`, x86-64 and ARM).
trawlerr's compose file starts it together with everything it needs.

- Settings can come from the environment (`RECKONERR__SECTION__KEY`), and one listener too, so
  the config file is optional for one person.

Earlier versions weren't released; the commits tell their story.
