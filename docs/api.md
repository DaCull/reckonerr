# API (v1)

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
| `POST /live/next` | `{"account", "kind": "song", "album" or "artist", "id", "artist", "title", "mbid", "count"}`: songs of the library to go on with, for a music server's plugin; `account` is the listener's name there. It takes up to 22 seconds, then it's a 503 |
| `POST /live/heard`, `GET /live/heard` | `{"account", "player", "state": "starting", "playing", "paused", "stopped" or "expired", "song": {"id", "artist", "title", "length"}, "position", "rate"}`: what a player is doing; what was played lately |
| `GET /skips`, `POST /skips` | the rules for skips: theirs now, which of them are their own, and the server's; `{"settings": {name: value, or null for the server's}}`, or `{"settings": null}` for all of the server's |
| `GET /listen/<song>`, `GET /clip?artist=&title=` | a song from the library; Deezer's clip of one |

What's for one person needs `?user=` if the key is for several. `[server] port = 0` turns the
API and the web page off.
