# Quickstart

> [!WARNING]
> Spotarchive is still in early development. If you encounter any problems, please open an issue.

## Legal note

Spotarchive never acquires music from Spotify. The only data taken from Spotify is your account's name and ID and information about the contents of your playlists. Audio is sourced through a download backend of your choice (currently SomeDL, with yt-dlp as the fallback; please feel free to request/implement other backends and open a PR)

## Requirements

- Python 3.10 or newer
- Linux or Windows
- A web browser for the login step
- [SomeDL](https://github.com/ChemistryGull/SomeDL) (the default download backend) and [FFmpeg](https://ffmpeg.org/). Both should be fetched by the included install scripts.

## 1. Install

You need Python. Then run one command.

**Linux:**

```bash
curl -fsSL https://raw.githubusercontent.com/LargePenguin/spotarchive/main/install.sh | bash
```

**Windows** (PowerShell):

```powershell
irm https://raw.githubusercontent.com/LargePenguin/spotarchive/main/install.ps1 | iex
```

The install script:

1. downloads Spotarchive from GitHub into `~/spotarchive` (`%USERPROFILE%\spotarchive` on Windows), or refreshes the files there if it's already installed (your settings and data are kept). No git needed;
2. creates a virtualenv `.venv` in that folder and installs Spotarchive with all its Python dependencies, including SomeDL, the default [download backend](backends.md), and the Deno runtime its downloader yt-dlp needs for YouTube;
3. downloads the Chromium browser used for [logging in](authentication.md#which-browser-is-used);
4. installs [FFmpeg](https://ffmpeg.org/), which SomeDL needs, if it's missing. It asks first, then uses your package manager (apt, dnf, pacman, zypper or apk) or winget on Windows;
5. creates the [configuration file](configuration.md) `spotarchive.toml` in that folder from `spotarchive.example.toml`, unless it already exists;
6. asks whether to put the `spotarchive` command on your `PATH` (`--yes`/`-Yes` says yes, `--no-link`/`-NoLink` skips the question; without a terminal it's skipped). On Linux it's linked into `~/.local/bin`. On Windows it goes into `%LOCALAPPDATA%\spotarchive\bin`, which is added to your user `PATH`, so open a new terminal afterwards.

Running it again repairs or updates the install. If you already have a clone, run `./install.sh` or `powershell -ExecutionPolicy Bypass -File install.ps1` inside it to install that clone instead.

> [!TIP]
> Options: `--dir`/`-Dir` (where to install it), `--bin-dir`/`-BinDir` (where the command goes), `--no-browser`/`-NoBrowser` (skip Chromium if you use Chrome or Edge), `--no-ffmpeg`/`-NoFfmpeg`, `--no-link`/`-NoLink`, `--dev`/`-Dev` (test dependencies) and `--yes`/`-Yes` (don't ask, say yes to everything). When piping the script, pass Linux options as `bash -s -- --no-browser`. On Windows, set `SPOTARCHIVE_DIR` or `SPOTARCHIVE_BIN_DIR` beforehand instead.

<details>
<summary>Installing by hand</summary>

```bash
git clone https://github.com/LargePenguin/spotarchive.git
cd spotarchive
python -m venv .venv
```

Activate the virtualenv (`source .venv/bin/activate` on Linux, `.venv\Scripts\activate` on Windows), then:

```bash
pip install -e ".[somedl]"
python -m playwright install chromium
```

The first command installs Spotarchive together with SomeDL and Deno. SomeDL also needs [FFmpeg](https://ffmpeg.org/) on your `PATH`; see [installing SomeDL](backends.md#installing-it). The last command downloads the browser used for logging in. You can skip it if Google Chrome or Microsoft Edge is installed. To change settings, copy `spotarchive.example.toml` to `spotarchive.toml` (see [Configuration](configuration.md)).

</details>

Spotarchive keeps its data in a `data/` folder inside the folder you run it from, so run it from wherever your music should go, or set a fixed folder with [`data_dir`](configuration.md#data_dir) in `spotarchive.toml`.

## 2. Log in

Log in to the sites you have playlists on: Spotify, YouTube Music or both. For Spotify:

```bash
spotarchive --login spotify
```

A browser window opens at Spotify's login page. Sign in; once Spotify forwards you to the web player, Spotarchive closes the window by itself, captures the session and caches it in the data folder. Running plain `spotarchive` starts this step automatically if there is no working login: logged in to no site at all, it asks whether to log in to Spotify, YouTube or all sites. Never share or commit the session file. Details: [Authentication](authentication.md).

For your YouTube Music playlists, log in to YouTube. The same login lets age-restricted songs download, so it can be useful even if you only use Spotify:

```bash
spotarchive --login youtube
```

Sign in to Google in the window that opens, and close the window yourself once YouTube shows you logged in. `spotarchive --login all` does both logins in one window, a tab each; close it once you've finished both ([details](authentication.md#logging-in-to-all-sites-at-once)). When you already have a Spotify login, plain `spotarchive` offers this (yes, not now, or don't ask again). If the window doesn't work for you, `spotarchive --login youtube --cookies cookies.txt` imports a login exported from your own browser. Details: [Logging in to YouTube](authentication.md#logging-in-to-youtube-optional).


> [!NOTE]
> Spotarchive does not directly capture or save your credentials. Your session info (stored in `data_dir/session.json`) is as important as credentials, so please treat the file as though it did contain raw credentials. Do not upload it; do not include it in any issues; never check it into source control.

## 3. Fetch your playlists

```bash
spotarchive --fetch
```

Choose which playlists to cache. If you're logged in to both sites, Spotarchive first asks whether to use YouTube Music, Spotify or all sites; name one to skip the question (`spotarchive -f youtube`). Each playlist gets a folder in its site's folder (by default `data/spotify/MyPlaylistName/` or `data/ytmusic/MyPlaylistName/`) containing a `setlist.csv` with each song's name, artist, album, dates, duration and link, as far as the site provides them. Use `--fetch --noselect` (`-fn`) to reuse your previous selection. Details: [Fetching playlists](fetching.md).

## 4. Download

```bash
spotarchive --download
```

SomeDL downloads each song of your setlists into the playlist's folder: YouTube Music songs from their own link, Spotify songs after finding them on YouTube Music. Several songs download at once (`-t N` sets how many; `-t 1` shows SomeDL's own output). Songs already present are skipped, so running it again only downloads what's new or failed before. `spotarchive -fnd` refreshes your setlists and downloads in one go. Details: [Downloading](downloading.md).

## 5. Fix the metadata

```bash
spotarchive --meta
```

Gives the downloaded songs proper tags (title, artists, album, ...), from the download helper (default) or from the metadata in the setlists. `spotarchive -dm` downloads and fixes in one go. Details: [Metadata cleanup](metadata.md).

## 6. Everything at once

```bash
spotarchive
```

Checks GitHub for a newer version first and asks before installing it. Then it logs in if needed (or offers the YouTube login), asks which site to use if you're logged in to both, fetches (asking which playlists), downloads and fixes the metadata.

To update at any time, run `spotarchive --update` (`-u`). Details: [Updating](updating.md).

## Next steps

See [Configuration](configuration.md) to change the download and playlist folders, the audio format or where the tags come from.

Back to the [documentation index](README.md).
