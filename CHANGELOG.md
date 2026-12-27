# What's new in reckonerr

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
