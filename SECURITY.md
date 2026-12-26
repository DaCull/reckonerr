# Security

## Reporting a problem

Please report security problems privately, through GitHub's **Report a
vulnerability** button on this repository's Security tab, not in a public issue.
Say what you found, how to reproduce it, and what it lets someone do. You'll get
an answer within a week; fixes go into the next release, with credit if you like.

## Supported versions

Only the latest release is supported. reckonerr is a personal project in early
releases (0.x): there are no backported fixes.

## How reckonerr handles keys

- People sign in to the web page with their Navidrome name and password. The password is
  passed to Navidrome once, never stored or logged, and guessing is stopped after five
  tries in five minutes, per address and per name. That count is kept in memory, so a
  restart clears it: Navidrome's own limit on sign-ins is the one that lasts. Only people in reckonerr's config get in, and each sees only their own things. A
  session is a random token in an HttpOnly, SameSite=Strict cookie, for 30 days; only its
  fingerprint is stored. Changes need a header that other sites' pages can't send.
- An API key (`reckonerr keys`) is for one service, and only reaches the things of the people it's for (or
  everyone's). Only a fingerprint of each is stored. It can read, make and change
  playlists, answer reviews and start runs within the download limit; deleting a playlist
  needs a key made with `--manage`. It speaks plain
  HTTP, so keep it on a private network.
- Give it trawlerr's **fetch key**, not the admin key: `reckonerr check-config`
  warns if it has the admin key. With the fetch key it can only read, ask for
  tracks and answer their reviews (rejecting a wrong download deletes that file,
  unless someone has starred it or rated it 4 or 5). It can never approve album
  downloads or remove anything else.
- Each user's Navidrome API key comes from their own account, and every playlist
  belongs to that user.
- Keys live in `reckonerr.toml` (keep it `chmod 600`) or the environment. Requests
  never follow redirects, so a key can't be carried to another host.

## What reckonerr remembers about listeners

What each user was offered, played, rated, starred and took out is kept in
`reckonerr.db`, next to the config, until it's deleted with `reckonerr forget <user>`.
It isn't sent anywhere. (The radio does look up its starting song, by artist
and title, at Deezer, YouTube Music, ListenBrainz and MusicBrainz.) Anyone who can read that folder can read it.

Out of scope: problems in trawlerr, Navidrome or ListenBrainz themselves (report
those to their projects).
