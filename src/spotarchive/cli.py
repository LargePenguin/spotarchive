"""Command-line entry point."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

from spotarchive import __version__, config, login, override, ui, update
from spotarchive.backends import (
    IMPORT_BACKEND,
    BackendUnavailable,
    DownloadBackend,
    DownloadEvents,
    DownloadFailed,
    get_backend,
)
from spotarchive.config import Config, ConfigError
from spotarchive.download import (
    DownloadListener,
    PlaylistDownload,
    SongDownload,
    download_all,
    prepare_playlist,
    selected_folders,
)
from spotarchive.downloadlog import DownloadLog
from spotarchive.fetch import fetch_setlists, update_selection
from spotarchive.importer import (
    ImportRefused,
    LinkImporter,
    check_imports_root,
    check_link,
    import_folder,
    prepare_import,
)
from spotarchive.meta import PlaylistMeta, fix_playlist_metadata
from spotarchive.session import SessionError, SessionStore, SpotifySession, YouTubeSession
from spotarchive.sites import ALL, SITE_ARGUMENTS, SITES, SPOTIFY, YOUTUBE, label, parse_site
from spotarchive.spotify.auth import (
    AuthError,
    LoginRequired,
    SessionTokenProvider,
    interactive_login,
)
from spotarchive.spotify.client import QueryOutdated, RateLimited, SpotifyApiError, SpotifyClient
from spotarchive.tags import TAGGABLE_EXTENSIONS
from spotarchive.youtube import auth as youtube_auth
from spotarchive.youtube.client import YouTubeApiError, YouTubeMusicClient

# Profiles of the login browser windows, next to session.json. Logging in to
# all sites at once uses YouTube's: like YouTube's own, that window has no
# DevTools port.
BROWSER_PROFILE_DIRNAME = "browser-profile"
YOUTUBE_PROFILE_DIRNAME = "browser-profile-youtube"
LOGIN_SITES = ("spotify", "youtube", ALL)
YOUTUBE_LOGIN_HINT = "You can log in to YouTube any time with `spotarchive -l youtube`."
LOGIN_COMMANDS = "`spotarchive -l spotify`, `spotarchive -l youtube` or `spotarchive -l all`"
# The tests replace these.
youtube_login = youtube_auth.interactive_login
login_all = login.interactive_login_all


class CliError(Exception):
    """A user-facing error that ends the run."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spotarchive",
        description=(
            "Cache metadata about your Spotify and YouTube Music playlists into per-playlist "
            "setlist.csv files, then source the songs legally through a download "
            "backend. No audio is ever taken from Spotify."
        ),
        epilog=(
            "With no options: check for updates, log in if needed (asking to which sites when "
            "logged in to none, else offering the YouTube login), "
            "ask which site to use when logged in to both, fetch, download, then fix the metadata. "
            "-f, -d and -m take a SITE (spotify, youtube or all) instead of asking."
        ),
    )
    parser.add_argument(
        "-l", "--login", nargs="?", const=True, metavar="SITE",
        help="log in to SITE (spotify, youtube or all: both, in two tabs of one browser window) "
             "in a browser window; asks which without SITE",
    )
    parser.add_argument(
        "--cookies", type=Path, metavar="FILE",
        help="with --login youtube: import the login from a cookies.txt exported from your browser instead",
    )
    parser.add_argument("-f", "--fetch", action="store_true", help="choose playlists and rebuild their setlist.csv files")
    parser.add_argument(
        "-n", "--noselect", action="store_true",
        help="with --fetch: skip the selection and reuse the previous one (-fn)",
    )
    parser.add_argument(
        "-d", "--download", action="store_true",
        help="download the songs of the fetched setlists that aren't there yet; "
             "with a LINK, download what it points to instead",
    )
    # Not -d's value: argparse would then read -dm as -d with the value "m".
    parser.add_argument(
        "link", nargs="?", metavar="SITE|LINK",
        help="with --fetch, --download or --meta: the site to use (spotify, youtube or all) instead of "
             "asking; with --download: a YouTube (or other site yt-dlp supports) video or playlist to import",
    )
    parser.add_argument(
        "-m", "--meta", action="store_true",
        help="fix the metadata (tags) of the downloaded songs (-dm: download, then fix)",
    )
    parser.add_argument(
        "-o", "--overwrite", nargs=2, metavar=("SONG", "URL"),
        help='fix a wrong match: download URL and use it for every copy of SONG ("Artist - Song") '
             "in the data folder",
    )
    parser.add_argument(
        "-t", "--threads", type=_thread_count, metavar="N",
        help="download N songs at once (default: [download] threads in the config, "
             "else half of the CPU threads); 1 shows the download helper's own output",
    )
    parser.add_argument(
        "-c", "--config", type=Path, metavar="FILE",
        help=f"configuration file to use (default: {config.CONFIG_FILENAME} in the project folder)",
    )
    parser.add_argument(
        "-u", "--update", action="store_true",
        help="update Spotarchive to the latest version on GitHub",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _thread_count(value: str) -> int:
    try:
        threads = int(value)
    except ValueError:
        threads = 0
    if threads < 1:
        raise argparse.ArgumentTypeError(f"must be a whole number of 1 or more, not {value!r}")
    return threads


def make_client(store: SessionStore) -> SpotifyClient:
    if store.spotify is None:
        raise LoginRequired("Not logged in to Spotify.")
    return SpotifyClient(
        SessionTokenProvider(store),
        user_agent=store.spotify.user_agent,
        on_wait=lambda s: ui.warn(f"Spotify is rate-limiting requests; retrying in {s:.0f}s..."),
    )


def make_youtube_client(store: SessionStore) -> YouTubeMusicClient:
    if not youtube_auth.is_logged_in(store.youtube):
        raise CliError(_youtube_login_needed(store))
    return YouTubeMusicClient(store.youtube)


def _youtube_login_needed(store: SessionStore) -> str:
    state = "The saved YouTube login has expired" if store.youtube is not None else "Not logged in to YouTube"
    return f"{state}, which YouTube Music playlists need; run `spotarchive -l youtube` to log in."


def make_site_client(store: SessionStore, site: str):
    return make_youtube_client(store) if site == YOUTUBE else make_client(store)


def logged_in_sites(store: SessionStore) -> list[str]:
    """The sites with a saved login (an unexpired one, for YouTube)."""
    logged_in = {SPOTIFY: store.spotify is not None, YOUTUBE: youtube_auth.is_logged_in(store.youtube)}
    return [site for site in SITES if logged_in[site]]


def choose_sites(store: SessionStore, requested: str | None, need_login: bool) -> list[str]:
    """The sites to fetch, download or tag: *requested* (a site or ``"all"``), else asked.

    Only the sites the user is logged in to count, and the question is only
    asked when that's more than one. With *need_login* (fetching) a site
    without a login is an error; downloading and tagging don't need one, so
    without any login they use every site.
    """
    logged_in = logged_in_sites(store)
    if requested in SITES:
        if need_login and requested not in logged_in:
            if requested == YOUTUBE:
                raise CliError(_youtube_login_needed(store))
            raise LoginRequired("Not logged in to Spotify.")
        return [requested]
    if requested == ALL and not need_login:
        return list(SITES)
    available = logged_in if logged_in or need_login else list(SITES)
    if not available:
        raise CliError(f"Not logged in to any site; log in first with {LOGIN_COMMANDS}.")
    if requested == ALL or len(available) == 1:
        return available
    if not ui.can_prompt():
        ui.info(f"Using {' and '.join(map(label, available))}; give a site (e.g. `-f spotify`) to use only one.")
        return available
    choices = [(label(YOUTUBE), YOUTUBE), (label(SPOTIFY), SPOTIFY), ("All sites", ALL)]
    answer = ui.choose_one("Which site do you want to fetch and update from?", choices)
    if answer is None:
        raise KeyboardInterrupt
    return available if answer == ALL else [answer]


def _site_folders(store: SessionStore, data_dir: Path, settings: Config, sites) -> list[tuple[str, Path]]:
    """The selected, fetched playlists of *sites* as (name, folder).

    The names say the site when there are playlists of several.
    """
    found = [
        (site, name, folder)
        for site in sites
        for name, folder in selected_folders(store, settings.site_path(site, data_dir), site)
    ]
    several = len({site for site, _, _ in found}) > 1
    return [(f"{name} ({label(site)})" if several else name, folder) for site, name, folder in found]


def _nothing_fetched(sites) -> CliError:
    which = "" if len(sites) > 1 else f"{label(sites[0])} "
    arg = "" if len(sites) > 1 else f" {sites[0]}"
    return CliError(f"No {which}playlists have been fetched yet; run `spotarchive --fetch{arg}` first.")


def rate_limit_message(exc: RateLimited) -> str:
    wait = ""
    if exc.retry_after_s:
        wait = f" Spotify asked to wait {_duration(exc.retry_after_s)}."
    return f"Spotify is rate-limiting this login's requests ({exc}).{wait} Try again later."


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 2:
        return f"{seconds:.0f} seconds"
    if minutes < 120:
        return f"about {minutes} minutes"
    return f"about {round(minutes / 60)} hours"


def run_login(store: SessionStore, site: str | bool, browser: str = "", cookies: Path | None = None) -> None:
    """``--login [SITE]``: log in to *site* (``"all"``: every site), or ask which (``True``).

    With *cookies* (``--cookies``) the YouTube login comes from that file.
    """
    if cookies is not None:
        import_youtube_cookies(store, cookies)
        return
    if site is True:
        site = choose_login_site("Which site do you want to log in to?")
    if site == ALL:
        run_all_logins(store, browser)
    elif site == YOUTUBE:
        run_youtube_login(store, browser)
    else:
        run_spotify_login(store, browser)


def choose_login_site(question: str) -> str:
    """``spotify``, ``youtube`` or ``all``, asked; without a terminal an error saying how to choose."""
    if not ui.can_prompt():
        raise CliError(f"Say which site to log in to: {LOGIN_COMMANDS}.")
    site = ui.choose_one(
        question,
        [("Spotify", SPOTIFY), ("YouTube", YOUTUBE), ("All sites (one browser window, a tab each)", ALL)],
    )
    if site is None:
        raise KeyboardInterrupt
    return site


def run_spotify_login(store: SessionStore, browser: str = "") -> None:
    with ui.working("Opening a browser for the Spotify login...") as status:
        store.spotify = interactive_login(
            store.path.parent / BROWSER_PROFILE_DIRNAME, on_status=status.update, browser=browser or None
        )
        # Keep the login even if the next request fails (e.g. rate limiting).
        store.save()
    _load_spotify_profile(store)


def _load_spotify_profile(store: SessionStore) -> None:
    """Fill in the user of the Spotify login just saved."""
    with ui.working("Loading your Spotify profile..."):
        user = make_client(store).current_user()
    store.spotify.user_id = user.get("id")
    store.spotify.display_name = user.get("display_name") or user.get("id")
    store.save()
    ui.ok(f"Logged in to Spotify as {store.spotify.display_name}.")


def run_all_logins(store: SessionStore, browser: str = "") -> None:
    """Log in to Spotify and YouTube in one browser window.

    Each login that worked is saved even when the other didn't, which only
    gets a warning; it's an error when neither worked.
    """
    with ui.working("Opening a browser for the Spotify and YouTube logins...") as status:
        results = login_all(
            store.path.parent / YOUTUBE_PROFILE_DIRNAME, on_status=status.update, browser=browser or None
        )
    spotify, youtube = results[SPOTIFY], results[YOUTUBE]
    if isinstance(spotify, AuthError) and isinstance(youtube, AuthError):
        raise AuthError(f"Neither login worked. Spotify: {spotify} YouTube: {youtube}")
    if isinstance(youtube, YouTubeSession):
        store.youtube = youtube
        store.offer_youtube_login = True
    if isinstance(spotify, SpotifySession):
        store.spotify = spotify
    # Before loading the Spotify profile, which may fail (e.g. rate limiting).
    store.save()
    if isinstance(youtube, AuthError):
        ui.warn(f"The YouTube login didn't work ({youtube}); try again with `spotarchive -l youtube`.")
    else:
        ui.ok(_YOUTUBE_LOGGED_IN)
    if isinstance(spotify, AuthError):
        ui.warn(f"The Spotify login didn't work ({spotify}); try again with `spotarchive -l spotify`.")
    else:
        _load_spotify_profile(store)


_YOUTUBE_LOGGED_IN = (
    "Logged in to YouTube; your YouTube Music playlists and age-restricted songs can be downloaded now."
)


def run_youtube_login(store: SessionStore, browser: str = "") -> None:
    with ui.working("Opening a browser for the YouTube login...") as status:
        store.youtube = youtube_login(
            store.path.parent / YOUTUBE_PROFILE_DIRNAME, on_status=status.update, browser=browser or None
        )
    # Someone who logged in wants to hear about it when the login expires.
    store.offer_youtube_login = True
    store.save()
    ui.ok(_YOUTUBE_LOGGED_IN)


def import_youtube_cookies(store: SessionStore, path: Path) -> None:
    store.youtube = youtube_auth.import_cookies(path)
    store.offer_youtube_login = True
    store.save()
    ui.ok(f"Imported the YouTube login ({len(store.youtube.cookies)} youtube.com cookies).")
    ui.warn(f"{path} still holds your login; delete it unless you need it.")


def offer_youtube_login(store: SessionStore, browser: str = "") -> None:
    """Plain runs: offer the optional YouTube login when there's no working one.

    A failed YouTube login doesn't stop the run; downloads go on without it.
    """
    if youtube_auth.is_logged_in(store.youtube) or not store.offer_youtube_login or not ui.can_prompt():
        return
    if store.youtube is not None:
        ui.warn("The saved YouTube login has expired.")
    answer = ui.choose_one(
        "Log in to YouTube too? It's needed for your YouTube Music playlists, and some age-restricted "
        "songs only download with a login.",
        [("Yes, log in now", "yes"), ("No, not now", "no"), ("No, and don't ask again", "never")],
        instruction="(arrow keys: move, enter: confirm; `spotarchive -l youtube` logs in any time)",
    )
    if answer is None:
        raise KeyboardInterrupt
    if answer == "never":
        store.offer_youtube_login = False
        store.save()
    if answer != "yes":
        ui.info(YOUTUBE_LOGIN_HINT)
        return
    try:
        run_youtube_login(store, browser)
    except AuthError as exc:
        ui.warn(f"The YouTube login didn't work ({exc}); continuing without it. {YOUTUBE_LOGIN_HINT}")


def ensure_login(store: SessionStore, browser: str = "") -> bool:
    """Run the login helper unless the saved login still works.

    Someone logged in to YouTube only isn't made to log in to Spotify:
    their YouTube Music playlists work without it. Someone logged in to
    neither is asked which site(s) to log in to; then True is returned (the
    YouTube login needn't be offered again).
    """
    if store.spotify is None:
        if youtube_auth.is_logged_in(store.youtube):
            ui.info("Not logged in to Spotify, so only YouTube Music is used; `spotarchive -l spotify` logs in.")
            return False
        if store.youtube is not None:
            ui.warn("The saved YouTube login has expired.")
        site = choose_login_site("You're not logged in to any site yet. Which do you want to log in to?")
        run_login(store, site, browser)
        return True
    try:
        with ui.working("Checking the saved Spotify login..."):
            make_client(store).current_user()
    except (RateLimited, QueryOutdated):
        # The login is fine; logging in again wouldn't help.
        raise
    except (AuthError, SpotifyApiError) as exc:
        ui.warn(f"The saved Spotify login doesn't work ({exc}).")
        run_spotify_login(store, browser)
    return False


def run_fetch(store: SessionStore, data_dir: Path, settings: Config, noselect: bool,
              sites: list[str] | tuple[str, ...] = (SPOTIFY,)) -> None:
    """Choose playlists and write their setlists, for each of *sites* in turn.

    With several sites, one that fails is reported and the others go on.
    """
    failed, total, broken = 0, 0, []
    for site in sites:
        try:
            site_failed, site_total = _fetch_site(store, data_dir, settings, noselect, site, len(sites) > 1)
        except (AuthError, SpotifyApiError, YouTubeApiError, CliError, requests.RequestException) as exc:
            if len(sites) == 1:
                raise
            ui.error(f"{label(site)}: {describe_error(exc)}")
            broken.append(label(site))
            continue
        failed += site_failed
        total += site_total
    problems = []
    if broken:
        problems.append(f"{' and '.join(broken)} couldn't be fetched.")
    if failed:
        problems.append(f"{failed} of {total} playlists couldn't be fetched.")
    if problems:
        raise CliError(" ".join(problems))


def _fetch_site(store: SessionStore, data_dir: Path, settings: Config, noselect: bool, site: str,
                several: bool) -> tuple[int, int]:
    """Fetch one site's playlists; returns (failed, fetched or failed) playlist counts."""
    name = label(site)
    client = make_site_client(store, site)
    with ui.working(f"Loading your {name} playlists..." if several else "Loading your playlists..."):
        playlists = client.playlists()

    if noselect:
        selected_ids = store.selected_ids(site)
        if not selected_ids:
            message = (f"No previous playlist selection for {name}; run `spotarchive --fetch {site}` "
                       "without --noselect first.")
            if several:
                ui.warn(f"{message} Skipping it.")
                return 0, 0
            raise CliError(message)
    else:
        selected_ids = ui.choose_playlists(playlists, preselected=store.selected_ids(site), site=name)
        if selected_ids is None:
            raise KeyboardInterrupt

    for gone in update_selection(store, playlists, selected_ids, site):
        ui.warn(f"Playlist {gone!r} is no longer in your {name} library; skipping it.")
    store.save()

    states = store.playlists_of(site)
    chosen = [p for p in playlists if states[p.id].selected]
    if not chosen:
        ui.warn(f"No {name} playlists selected; nothing to fetch." if several else "No playlists selected; nothing to fetch.")
        return 0, 0

    with ui.progress() as bar:
        def progress_for(playlist):
            task = bar.add_task(playlist.name, total=playlist.total)

            def update(done, total):
                bar.update(task, completed=done, total=total)
            return update

        results = fetch_setlists(
            client, store, settings.site_path(site, data_dir), chosen, progress_for,
            import_root=settings.imports_path(data_dir), site=site,
        )

    failed = 0
    for result in results:
        if result.error:
            failed += 1
            ui.error(f"{result.playlist.name}: {result.error}")
        else:
            ui.ok(f"{result.playlist.name}: {result.track_count} songs -> {result.folder}")
    return failed, len(results)


def _build_backend(settings: Config, name: str) -> DownloadBackend:
    try:
        return get_backend(name, **settings.options_for(name))
    except (TypeError, ValueError) as exc:
        # An option the backend doesn't take, or a bad value.
        raise ConfigError(f"{settings.path}: bad setting in [backends.{name}]: {exc}") from exc


def make_backend(settings: Config) -> DownloadBackend:
    """The main download backend."""
    return _build_backend(settings, settings.backend)


def make_fallback(settings: Config) -> DownloadBackend | None:
    """The backend for the songs the main one can't download, if one is configured."""
    return _build_backend(settings, settings.fallback) if settings.fallback else None


def _usable_fallback(settings: Config, log: DownloadLog | None = None) -> DownloadBackend | None:
    """The fallback backend if it can run; a warning (not an error) when it can't."""
    try:
        fallback = make_fallback(settings)
        if fallback is not None:
            fallback.check()
        return fallback
    except BackendUnavailable as exc:
        message = f"The fallback backend {settings.fallback} can't be used, so it's left out: {exc}"
        ui.warn(message)
        if log:
            log.warning(message)
        return None


def make_importer(settings: Config) -> DownloadBackend:
    """The backend that imports links."""
    return _build_backend(settings, IMPORT_BACKEND)


def _show_warnings(backends: list[DownloadBackend], log: DownloadLog) -> None:
    shown = set()
    for warning in (w for b in backends for w in b.warnings()):
        # Both run yt-dlp, so they may warn the same.
        if warning not in shown:
            shown.add(warning)
            ui.warn(warning)
            log.warning(warning)


def _hand_over_youtube_login(store: SessionStore, backends: list[DownloadBackend], log: DownloadLog) -> None:
    if youtube_auth.is_logged_in(store.youtube):
        for b in backends:
            b.use_youtube_login(store.youtube)
    elif store.youtube is not None:
        expired = (
            "The saved YouTube login has expired, so age-restricted songs may fail; "
            "run `spotarchive -l youtube` to log in again."
        )
        ui.warn(expired)
        log.warning(expired)


def _download(backends: list[DownloadBackend], playlists: list[PlaylistDownload], threads: int,
              log: DownloadLog) -> None:
    """Download the pending songs, with the display that fits."""
    if threads > 1:
        pending = sum(len(p.pending) for p in playlists)
        if pending:
            ui.info(f"Downloading {pending} songs, up to {min(threads, pending)} at a time...")
        with ui.DownloadBoard() as board:
            download_all(backends, playlists, threads, _BoardListener(board, len(playlists) > 1), log)
    elif all(b.shows_own_output for b in backends):
        download_all(backends, playlists, 1, _OwnOutputListener(), log)
    else:
        with ui.progress() as bar:
            download_all(backends, playlists, 1, _ProgressListener(bar), log)


def _show_log(log: DownloadLog) -> None:
    if log.written:
        ui.info(f"{_plural(log.errors, 'error')} and {_plural(log.warnings, 'warning')} were logged to {log.path}")


def run_import(store: SessionStore, data_dir: Path, settings: Config, link: str, threads: int | None = None) -> None:
    """``--download LINK``: download what the link points to. Never talks to Spotify."""
    link = check_link(link)
    root = check_imports_root(
        store, {site: settings.site_path(site, data_dir) for site in SITES}, settings.imports_path(data_dir)
    )
    backend = make_importer(settings)
    backend.check()
    log = DownloadLog.for_run(data_dir)
    _show_warnings([backend], log)
    _hand_over_youtube_login(store, [backend], log)
    try:
        with ui.working("Reading the link..."):
            listing = backend.list_url(link)
    except DownloadFailed as exc:
        raise CliError(f"Couldn't import the link: {exc}") from exc

    folder = import_folder(root, listing)
    try:
        result = prepare_import(listing, folder)
    except OSError as exc:
        raise CliError(f"Can't use the import folder {folder}: {exc}") from exc
    _download([LinkImporter(backend)], [result], threads or settings.download_threads(), log)

    summary = f"{result.name}: {result.downloaded} downloaded, {result.already_present} already there"
    if result.failed:
        ui.error(f"{summary}, {len(result.failed)} failed")
    else:
        ui.ok(f"{summary} -> {result.folder}")
    _show_log(log)
    if result.failed:
        raise CliError(
            f"{len(result.failed)} of {result.total} items couldn't be imported; "
            "run the same command again to retry them."
        )


def run_overwrite(store: SessionStore, data_dir: Path, settings: Config, song: str, url: str) -> None:
    """``--overwrite``: put what's at *url* in place of every copy of *song*."""
    backend = make_importer(settings)
    # Look first: with nothing to replace there's nothing to download.
    found = override.find_copies(data_dir, song, backend.audio_extensions | TAGGABLE_EXTENSIONS)
    for note in found.notes:
        ui.warn(note)
    if not found.copies:
        if found.missing:
            raise CliError(
                f"{song!r} is in the setlist of {', '.join(found.missing)} but hasn't been downloaded, so "
                "there's nothing to replace; run `spotarchive --download` first."
            )
        raise CliError(
            f'No copy of {song!r} was found in {data_dir}. Give "Artist - Song" as in setlist.csv, '
            "or as the file is named."
        )
    backend.check()
    log = DownloadLog.for_run(data_dir)
    _show_warnings([backend], log)
    _hand_over_youtube_login(store, [backend], log)

    for copy in found.copies:
        for file in copy.files:
            ui.info(f"Found {copy.folder / file}")
    failed = 0
    # Hidden, so a leftover is never taken for a downloaded song.
    with tempfile.TemporaryDirectory(prefix=".override-", dir=data_dir) as staging:
        try:
            with ui.working("Reading the link..."):
                listing = backend.list_url(url)
            if listing.playlist is not None:
                raise CliError("The link must be a single video or track, not a playlist. Nothing was changed.")
            ui.info(f"Downloading {url} with {backend.name}...")
            source = backend.import_item(listing.items[0], Path(staging), DownloadEvents())[0]
        except DownloadFailed as exc:
            raise CliError(f"Couldn't download {url}: {exc}. Nothing was changed.") from exc
        for copy in found.copies:
            try:
                result = override.replace_copy(copy, source, url)
            except (OSError, DownloadFailed) as exc:
                failed += 1
                ui.error(f"Couldn't replace {copy.folder / copy.files[0]}: {exc}")
                continue
            for warning in result.warnings:
                ui.warn(warning)
            ui.ok(f"Replaced {', '.join(copy.files)} with {result.file} in {copy.folder}")
    if found.missing:
        ui.warn(
            f"Not downloaded yet in {', '.join(found.missing)}, so nothing was replaced there. "
            "To use your link there too, run this again after downloading."
        )
    _show_log(log)
    if failed:
        raise CliError(f"{failed} of {len(found.copies)} copies couldn't be replaced.")


def run_download(store: SessionStore, data_dir: Path, settings: Config, threads: int | None = None,
                 sites: list[str] | tuple[str, ...] = (SPOTIFY,)) -> None:
    """Download what's missing in the playlists of *sites*; *threads* (from --threads) overrides the configured number."""
    folders = _site_folders(store, data_dir, settings, sites)
    if not folders:
        raise _nothing_fetched(sites)
    backend = make_backend(settings)
    backend.check()
    log = DownloadLog.for_run(data_dir)
    fallback = _usable_fallback(settings, log)
    # Every song is tried with these in turn.
    backends = [backend] if fallback is None else [backend, fallback]
    _show_warnings(backends, log)
    _hand_over_youtube_login(store, backends, log)
    threads = threads or settings.download_threads()

    playlists, unfetched = [], 0
    for name, folder in folders:
        try:
            playlists.append(prepare_playlist(backends, name, folder))
        except FileNotFoundError as exc:
            unfetched += 1
            ui.error(f"{name}: {exc}")
            log.error(str(exc), name)
    pending = sum(len(p.pending) for p in playlists)

    if fallback is not None and pending:
        ui.info(f"Songs {backend.name} can't download are tried with {fallback.name}.")
    _download(backends, playlists, threads, log)

    failed_songs = 0
    for result in playlists:
        failed_songs += len(result.failed)
        summary = f"{result.name}: {result.downloaded} downloaded, {result.already_present} already there"
        if result.failed:
            ui.error(f"{summary}, {len(result.failed)} failed")
        else:
            ui.ok(summary)
    if playlists:
        downloaded = sum(p.downloaded for p in playlists)
        total = f"Total: {downloaded} downloaded, {failed_songs} failed"
        (ui.error if failed_songs else ui.ok)(f"{total}, {sum(p.already_present for p in playlists)} already there.")
    _show_log(log)

    problems = []
    if failed_songs:
        problems.append(
            f"{failed_songs} songs couldn't be downloaded; run `spotarchive --download` again to retry them."
        )
    if unfetched:
        problems.append(f"{unfetched} playlists have no setlist; run `spotarchive --fetch` first.")
    if problems:
        raise CliError(" ".join(problems))


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


class _OwnOutputListener(DownloadListener):
    """One song at a time, with the backend's own output under a line per song."""

    def __init__(self):
        self._playlist = None

    def started(self, job: SongDownload) -> None:
        if job.playlist is not self._playlist:
            self._playlist = job.playlist
            ui.info(f"{job.playlist.name}: {job.count} songs to download")
        ui.info(f"[{job.position}/{job.count}] {job.song.label}")

    def retrying(self, job: SongDownload, failed: DownloadBackend, reason: str, next: DownloadBackend) -> None:
        ui.warn(f"{job.song.label}: {failed.name} couldn't download it ({reason}); trying {next.name}")

    def finished(self, job: SongDownload) -> None:
        if not job.ok:
            ui.error(f"{job.song.label}: {job.playlist.failed[-1][1]}")


class _ProgressListener(DownloadListener):
    """One song at a time, with a progress bar per playlist (backends that print nothing)."""

    def __init__(self, bar):
        self.bar = bar
        self._tasks: dict[int, int] = {}

    def started(self, job: SongDownload) -> None:
        key = id(job.playlist)
        if key not in self._tasks:
            self._tasks[key] = self.bar.add_task(job.playlist.name, total=job.count)

    def retrying(self, job: SongDownload, failed: DownloadBackend, reason: str, next: DownloadBackend) -> None:
        ui.warn(f"{job.song.label}: {failed.name} couldn't download it ({reason}); trying {next.name}")

    def finished(self, job: SongDownload) -> None:
        self.bar.advance(self._tasks[id(job.playlist)])
        if not job.ok:
            # Printed above the progress bars.
            ui.error(f"{job.song.label}: {job.playlist.failed[-1][1]}")


class _BoardListener(DownloadListener):
    """Several songs at once, on a :class:`ui.DownloadBoard`."""

    def __init__(self, board: ui.DownloadBoard, show_playlist: bool):
        self.board = board
        self.show_playlist = show_playlist

    def _label(self, job: SongDownload) -> str:
        return f"{job.playlist.name}: {job.song.label}" if self.show_playlist else job.song.label

    def started(self, job: SongDownload) -> None:
        self.board.start(job, self._label(job))

    def progress(self, job: SongDownload, fraction: float) -> None:
        self.board.progress(job, fraction)

    def finished(self, job: SongDownload) -> None:
        self.board.finish(job, self._label(job), job.ok, len(job.files or []), len(job.errors), len(job.warnings))


def run_meta(store: SessionStore, data_dir: Path, settings: Config,
             sites: list[str] | tuple[str, ...] = (SPOTIFY,)) -> None:
    folders = _site_folders(store, data_dir, settings, sites)
    if not folders:
        raise _nothing_fetched(sites)
    backends: list[DownloadBackend] = []
    if settings.metadata_source == "backend":
        backend = make_backend(settings)
        if backend.can_tag:
            backend.check()
            backends.append(backend)
        fallback = _usable_fallback(settings)
        if fallback is not None and fallback.can_tag:
            backends.append(fallback)
        if backends:
            names = " (or ".join(b.name for b in backends) + ")" * (len(backends) - 1)
            ui.info(f"Fixing metadata with {names}...")
        else:
            ui.info(f"The {backend.name} backend can't tag files; using the setlists' metadata instead.")
    if not backends:
        ui.info("Fixing metadata from the setlists...")

    failed_songs = unfetched = 0
    for name, folder in folders:
        try:
            result = _fix_with_progress(backends or None, name, folder)
        except FileNotFoundError as exc:
            unfetched += 1
            ui.error(f"{name}: {exc}")
            continue
        failed_songs += len(result.failed)
        summary = f"{name}: {result.updated} fixed, {result.unchanged} already fine"
        if result.failed:
            ui.error(f"{summary}, {len(result.failed)} failed")
        else:
            ui.ok(summary)

    problems = []
    if failed_songs:
        problems.append(f"{failed_songs} songs' metadata couldn't be fixed.")
    if unfetched:
        problems.append(f"{unfetched} playlists have no setlist; run `spotarchive --fetch` first.")
    if problems:
        raise CliError(" ".join(problems))


def _fix_with_progress(backend: list[DownloadBackend] | None, name: str, folder: Path) -> PlaylistMeta:
    failures = []
    with ui.progress() as bar:
        task = bar.add_task(name, total=None)

        def on_start(song, i, n):
            bar.update(task, completed=i - 1, total=n)

        def on_done(song, error):
            bar.advance(task)
            if error:
                failures.append(f"{song.label}: {error}")

        result = fix_playlist_metadata(name, folder, backend, on_start, on_done)
        done = result.updated + result.unchanged + len(result.failed)
        bar.update(task, completed=done, total=done)
    for failure in failures:
        ui.error(failure)
    return result


def run_update() -> None:
    try:
        with ui.working("Checking for updates..."):
            latest = update.latest_version()
    except update.UpdateError as exc:
        raise CliError(f"Couldn't check for updates: {exc}") from exc
    if not update.is_newer(latest, __version__):
        ui.ok(f"Spotarchive {__version__} is up to date.")
        return
    _install_update(latest)


def _install_update(latest: str) -> None:
    root = update.project_root()
    if root is None:
        raise CliError(
            f"Spotarchive {latest} is available, but this install isn't an editable checkout, so it can't "
            f"update itself. Run the install script to update: {update.REPO_URL}#quick-start"
        )
    # No spinner: pip's output would be drawn over it.
    ui.info(f"Updating Spotarchive {__version__} -> {latest} in {root}...")
    try:
        installed = update.install_update(root)
    except update.UpdateError as exc:
        raise CliError(f"Update failed: {exc}") from exc
    ui.ok(f"Updated Spotarchive to {installed}.")


def check_for_update() -> bool:
    """The update check of a plain run; returns whether an update was installed.

    Never fails the run: a failed check or update carries on with the
    installed version.
    """
    if update.skip_check_requested():
        return False
    try:
        with ui.working("Checking for updates..."):
            latest = update.latest_version(timeout=5)
    except update.UpdateError as exc:
        ui.warn(f"Couldn't check for updates ({exc}); continuing.")
        return False
    if not update.is_newer(latest, __version__):
        return False
    ui.info(f"Spotarchive {latest} is available (you have {__version__}).")
    if update.project_root() is None:
        ui.warn(f"This install can't update itself; run the install script to update: {update.REPO_URL}#quick-start")
        return False
    if not ui.can_prompt():
        ui.info("Run `spotarchive --update` to install it.")
        return False
    answer = ui.confirm("Install the update now?")
    if answer is None:
        raise KeyboardInterrupt
    if not answer:
        return False
    try:
        _install_update(latest)
    except CliError as exc:
        ui.warn(f"{exc} Continuing with {__version__}.")
        return False
    return True


def relaunch(argv: list[str]) -> int:
    """Run the updated code in a new process; this one still has the old code loaded."""
    env = {**os.environ, update.SKIP_CHECK_ENV: "1"}
    return subprocess.run([sys.executable, "-m", "spotarchive", *argv], env=env).returncode


def main(argv: list[str] | None = None, data_dir: Path | None = None) -> int:
    """Run the CLI; *data_dir* overrides the configured data folder (for tests)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if isinstance(args.login, str):
        args.login = args.login.lower()
        if args.login not in LOGIN_SITES:
            parser.error(f"unknown login site {args.login!r}: use `-l spotify`, `-l youtube` or `-l all`")
    if args.cookies is not None:
        if args.login is True:
            args.login = "youtube"
        if args.login != "youtube":
            parser.error("--cookies only works together with --login youtube")
    if args.noselect and not args.fetch:
        parser.error("--noselect only works together with --fetch (e.g. -fn)")
    if args.update and (args.login or args.fetch or args.download or args.meta or args.threads or args.overwrite):
        parser.error("--update can't be combined with other options")
    if args.overwrite:
        if args.login or args.fetch or args.download or args.meta or args.threads is not None or args.link:
            parser.error("--overwrite can only be combined with --config")
        args.overwrite = [value.strip() for value in args.overwrite]
        problem = override.check_arguments(*args.overwrite)
        if problem:
            parser.error(problem)
    site = parse_site(args.link)
    if site is not None:
        if not (args.fetch or args.download or args.meta) or args.overwrite or args.update:
            parser.error(f"a SITE ({', '.join(SITE_ARGUMENTS)}) only works with --fetch, --download or --meta "
                         "(e.g. -f youtube)")
        args.link = None
    if args.link is not None:
        if not args.download:
            if args.fetch or args.meta:
                parser.error(f"unknown site {args.link!r}: use {', '.join(SITE_ARGUMENTS)}")
            parser.error("a LINK only works with --download (spotarchive -d LINK)")
        if args.login or args.fetch or args.meta:
            parser.error(
                "-d LINK can't be combined with --login, --fetch or --meta (imports are tagged as they download)"
            )
    plain = not (args.login or args.fetch or args.download or args.meta or args.overwrite)
    if args.threads is not None and not (args.download or plain):
        parser.error("--threads only works when downloading (e.g. -d -t 4)")

    try:
        if args.update:
            run_update()
            return 0
        if plain and check_for_update():
            return relaunch(sys.argv[1:] if argv is None else argv)
        settings = config.load(args.config)
        data_dir = settings.data_dir if data_dir is None else data_dir
        store = SessionStore.load(data_dir)
        if args.overwrite:
            run_overwrite(store, data_dir, settings, *args.overwrite)
            return 0
        if args.link is not None:
            run_import(store, data_dir, settings, args.link, args.threads)
            return 0
        if args.login:
            run_login(store, args.login, settings.login_browser, args.cookies)
        sites: list[str] = []
        if plain:
            if not ensure_login(store, settings.login_browser):
                offer_youtube_login(store, settings.login_browser)
            # After the login: which sites there are to choose from depends on it.
            sites = choose_sites(store, None, need_login=True)
            run_fetch(store, data_dir, settings, noselect=False, sites=sites)
            # With nothing selected, fetching has already said so.
            if not _site_folders(store, data_dir, settings, sites):
                return 0
            args.download = args.meta = True
        elif args.fetch or args.download or args.meta:
            sites = choose_sites(store, site, need_login=args.fetch)
            if args.fetch:
                run_fetch(store, data_dir, settings, args.noselect, sites)
        download_error = None
        if args.download:
            try:
                run_download(store, data_dir, settings, args.threads, sites)
            except CliError as exc:
                if not args.meta:
                    raise
                # Still fix the songs that did download.
                download_error = exc
        if args.meta:
            try:
                run_meta(store, data_dir, settings, sites)
            except CliError as exc:
                if download_error:
                    raise CliError(f"{download_error} {exc}") from exc
                raise
        if download_error:
            raise download_error
    except KeyboardInterrupt:
        ui.warn("Cancelled.")
        return 130
    except (AuthError, BackendUnavailable, ConfigError, ImportRefused, SessionError, SpotifyApiError,
            YouTubeApiError, CliError, requests.RequestException) as exc:
        ui.error(describe_error(exc))
        return 1
    return 0


def describe_error(exc: Exception) -> str:
    """The message shown for an error that ends the run (or a site's part of it)."""
    if isinstance(exc, LoginRequired):
        return f"{exc} Run `spotarchive --login spotify` to log in."
    if isinstance(exc, RateLimited):
        return rate_limit_message(exc)
    if isinstance(exc, requests.RequestException):
        # YouTube Music's client reports its own as YouTubeApiError.
        return f"Couldn't reach Spotify: {exc}"
    return str(exc)
