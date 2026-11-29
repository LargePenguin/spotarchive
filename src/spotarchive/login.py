"""Logging in to every site at once, in one browser window.

Each site gets a tab of one window (see :func:`spotarchive.browser.capture_logins`),
which the user closes once done. Every login is judged on its own, so a site
whose login failed doesn't lose the others.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Union

from spotarchive.browser import (
    LOGIN_TIMEOUT_S,
    AuthError,
    LoginWindow,
    capture_logins,
    open_headless_browser,
    open_login_browser,
)
from spotarchive.session import SpotifySession, YouTubeSession
from spotarchive.sites import SPOTIFY, YOUTUBE
from spotarchive.spotify import auth as spotify_auth
from spotarchive.youtube import auth as youtube_auth

LoginResult = Union[SpotifySession, YouTubeSession, AuthError]


def interactive_login_all(
    profile_dir: Path,
    timeout_s: int = LOGIN_TIMEOUT_S,
    on_status: Callable[[str], None] = lambda msg: None,
    open_browser: Callable[..., LoginWindow] = open_login_browser,
    browser: str | None = None,
    open_headless: Callable[[Path | str, Path], LoginWindow] = open_headless_browser,
    configure_context: Callable[[object], None] | None = None,
) -> dict[str, LoginResult]:
    """Log in to Spotify and YouTube in two tabs of one window.

    Returns, per site (``spotify``/``youtube``), its new session or the
    :class:`AuthError` saying why there's none. Problems that hit both (no
    browser, the window left open too long) are raised. The window has no
    DevTools port, since Google's sign-in refuses one, so the Spotify login
    too is read from the profile once the user has closed the window.
    *open_browser*, *open_headless* and *configure_context* (passed on to
    :func:`spotarchive.spotify.auth.refresh_session`) exist for tests.
    """
    spotify, youtube = capture_logins(
        [spotify_auth.SPOTIFY, youtube_auth.YOUTUBE], profile_dir, timeout_s, on_status,
        open_browser, browser, open_headless,
    )
    results: dict[str, LoginResult] = {}
    results[YOUTUBE] = youtube if isinstance(youtube, AuthError) else youtube_auth.finish_login(*youtube)
    if isinstance(spotify, AuthError):
        results[SPOTIFY] = spotify
    else:
        on_status("Logged in to Spotify; getting an access token...")
        try:
            results[SPOTIFY] = spotify_auth.finish_login(*spotify, configure_context=configure_context)
        except AuthError as exc:
            results[SPOTIFY] = exc
    return results
