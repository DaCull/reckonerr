# Radio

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
what arrives later. It's held to the [download limit](playlists.md#download-limit), unless you add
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
never does. New songs count towards the [download limit](playlists.md#download-limit). A renewal that fails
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
