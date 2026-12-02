# Fetching playlists

Fetching reads the contents of your Spotify and YouTube Music playlists and writes them to a `setlist.csv` per playlist. Only metadata is read; no audio is ever taken from Spotify.

```bash
spotarchive --fetch        # choose playlists, then rebuild their setlists
spotarchive -fn            # same, reusing the previous choice (--fetch --noselect)
spotarchive -f youtube     # YouTube Music playlists only (or: spotify, all)
```

You need a working [login](authentication.md) for each site you fetch from: the Spotify login for Spotify playlists, the [YouTube login](authentication.md#logging-in-to-youtube-optional) for YouTube Music playlists. Either one is enough on its own.

## Choosing a site

`--fetch`, [`--download`](downloading.md) and [`--meta`](metadata.md) work on Spotify, YouTube Music or both. To pick, name the site (`spotify`, `youtube` or `all`) after the options, for example `spotarchive -f youtube`, `spotarchive -fnd spotify` or `spotarchive -m all`. Without a name, what happens depends on which sites you're logged in to. A site counts as logged in when a Spotify login is saved, or a YouTube login whose cookies haven't expired.

| Logged in to | What happens without a name |
| --- | --- |
| Both sites | Spotarchive asks which to use. Without a terminal to ask in, it uses both and says so. |
| One site | That site is used, without asking. |
| Neither | `--fetch` stops and tells you to log in. `--download` and `--meta` need no login, so they use both sites. |

```text
? Which site do you want to fetch and update from?
 » YouTube Music
   Spotify
   All sites
```

The site is chosen once per run, so `-fd` downloads from the sites it just fetched. [Plain `spotarchive`](quickstart.md#6-everything-at-once) asks after the [login step](authentication.md#logging-in).

When you do name a site:

- `--fetch` needs that site's login. `--download` and `--meta` don't.
- `all` means every site you're logged in to for `--fetch`, and both sites for `--download` and `--meta`.

> [!NOTE]
> When you're logged in to one site only, `--download` and `--meta` without a name leave the other site's playlists alone, even if you fetched them earlier. Name that site, or use `all`, to include them.

With both sites, they're handled one at a time, Spotify first. If one can't be fetched (say its login stopped working), Spotarchive reports it, still fetches the other, and then ends with an error. In that case nothing is downloaded or tagged in the same run.

A site name only works with `--fetch`, `--download` or `--meta`. With `--download`, anything that isn't a site name is taken as a [link to import](downloading.md#importing-a-link).

## Choosing playlists

`spotarchive --fetch` lists the playlists of each chosen site in turn, with a checkbox each. For Spotify these are your Liked Songs plus every playlist you own or follow; for YouTube Music, [Liked Music and the playlists in your library](#youtube-music).

- <kbd>Space</kbd> toggles a playlist, <kbd>A</kbd> toggles all of them, <kbd>Enter</kbd> confirms.
- Your previous choice is pre-ticked.
- <kbd>Ctrl</kbd>+<kbd>C</kbd> cancels without changing anything.

Each site's choice is saved separately in `session.json` in the download folder, so `spotarchive -fn` can refresh the same playlists without asking. Playlists that have disappeared from your library since are reported and dropped from the choice. If you have no previous choice for a site, `-fn` stops with an error; when it's working on both sites, it warns and skips that one instead.

## Spotify playlists

Playlists inside folders are listed too. Spotarchive reads your library through the same API the web player uses ([why](#where-the-data-comes-from)), so every playlist you can open in the web player can be fetched.

## YouTube Music

Spotarchive lists **Liked Music** first, followed by the other playlists in your YouTube Music library. It reads them with the saved [YouTube login](authentication.md#logging-in-to-youtube-optional), so log in once (`spotarchive --login youtube`) before the first fetch.

Every song keeps its own `music.youtube.com` link in the [setlist](#the-setlistcsv-format), and [downloading](downloading.md#youtube-music-songs) gets exactly that link instead of searching for the song.

Playlists give less information about a song than Spotify does: the release date, the date it was added and the ISRC stay empty, and some songs have no album. Unavailable songs, entries without a video and podcast episodes are left out.

## When a playlist fails

A playlist that can't be read (for example, one that was deleted) is reported as failed; the rest are still fetched.

## Folders

Every selected playlist gets a folder inside its site's folder: [`spotify_dir`](configuration.md#spotify_dir-and-yt_dir) for Spotify and [`yt_dir`](configuration.md#spotify_dir-and-yt_dir) for YouTube Music. By default these are `spotify` and `ytmusic` in the download folder (default `data/` in the current directory):

```text
data/
├── session.json
├── spotify/
│   ├── Liked Songs/
│   │   └── setlist.csv
│   └── Road Trip/
│       └── setlist.csv
└── ytmusic/
    ├── Liked Music/
    │   └── setlist.csv
    └── Road Trip/
        └── setlist.csv
```

> [!IMPORTANT]
> If your Spotify playlist folders are directly in the download folder, where earlier versions put them, [move them into `spotify_dir`](configuration.md#moving-playlist-folders-from-an-earlier-version) before your next fetch.

[Downloading](downloading.md) later puts the songs into the same folders.

Folder names are the playlist names, adjusted to be valid on both Linux and Windows:

- `< > : " / \ | ? *` and control characters become `_`, and repeated whitespace collapses to one space.
- Trailing dots and spaces are removed, and names are capped at 100 characters.
- Names Windows reserves (`CON`, `NUL`, `COM1`, ...) get a leading `_`.
- If you put [`import_dir`](configuration.md#import_dir) inside a site's folder, the name it takes there is [kept for imported links](downloading.md#the-import-folder-and-playlists): a playlist with that name (ignoring case) gets its ID appended, and one already in that folder is moved on the site's next fetch, even if it isn't selected then. With the default settings, no name is reserved.
- Two playlists of the same site whose names would clash (ignoring case) are told apart by appending the playlist ID, e.g. `Chill (abc123)`. A playlist that already had the plain name keeps it.

When you rename a playlist on Spotify or YouTube Music, its folder is renamed on the next fetch, together with anything already downloaded into it.

## The `setlist.csv` format

A UTF-8 CSV file with a header row and one row per song, in playlist order. Each fetch rebuilds the file from scratch.

| Column | Example | Notes |
| --- | --- | --- |
| `name` | `Example Song` | Song title |
| `artist` | `First Artist; Second Artist` | All artists, separated by `; ` (artist names can contain commas) |
| `album` | `Example Album` | Some YouTube Music songs have none |
| `release_date` | `2001-02-03` | Album release date; Spotify sometimes only knows the year (`2001`) or month (`2001-02`). Empty for Spotify's Liked Songs and for YouTube Music |
| `date_added` | `2024-05-06T07:08:09Z` | When the song was added to the playlist (UTC). Empty for YouTube Music |
| `duration_ms` | `180000` | Length in milliseconds |
| `isrc` | | International Standard Recording Code. Currently always empty: the web player's API doesn't return it. The column is kept so the file layout stays stable |
| `spotify_url` | `https://open.spotify.com/track/...` | Empty for local files and YouTube Music |
| `youtube_url` | `https://music.youtube.com/watch?v=...` | The song's own link. Empty for Spotify |

Both sites use the same columns. Podcast episodes and songs that are no longer available are left out.

## Where the data comes from

For Spotify, Spotarchive reads your library through the API Spotify's own web player uses, with the token the web player issues (see [Authentication](authentication.md#how-tokens-are-refreshed)). Spotify's public Web API (`api.spotify.com`) rate-limits those tokens so heavily that it's unusable for this.

The web player identifies each of its requests by a hash defined in its JavaScript. Spotarchive reads these hashes from the web player each time it refreshes the token. If Spotify changes them in between, Spotarchive notices, refreshes and tries again. If a request still fails after that, Spotify has changed the web player in a way Spotarchive doesn't know yet. You'll see an error asking you to update Spotarchive.

For YouTube Music, Spotarchive uses [ytmusicapi](https://github.com/sigma67/ytmusicapi), which talks to the same API as the YouTube Music web page, signed in with the cookies of your [YouTube login](authentication.md#what-is-stored). It only reads your playlists; nothing in your account is changed. If a request is refused or the answer can't be read, the login has usually expired: run `spotarchive --login youtube` again. If that doesn't help, YouTube Music may have changed, and Spotarchive needs an update.

Back to the [documentation index](README.md).
