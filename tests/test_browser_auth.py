"""Drive the real browser code against a fake Spotify and a fake YouTube.

Every request the browser makes is answered by the fakes below (anything
else is aborted), so nothing reaches Spotify. Skipped when no browser
Playwright can drive is installed.
"""

import json
import threading
from urllib.parse import urlparse

import pytest

pytest.importorskip("playwright")

from spotarchive.session import SpotifySession  # noqa: E402
from spotarchive.spotify.auth import (  # noqa: E402
    BrowserUnavailable,
    LoginCancelled,
    LoginRequired,
    _launch,
    interactive_login,
    read_debug_port,
    refresh_session,
)
from spotarchive import login  # noqa: E402
from spotarchive.session import YouTubeSession  # noqa: E402
from spotarchive.youtube import auth as youtube_auth  # noqa: E402

GOOD_COOKIE = "dummy-cookie"

# A persistent cookie (max-age), like the real sp_dc, so it survives the
# browser being closed.
LOGIN_PAGE = f"""<html><body>Fake login<script>
document.cookie = "sp_dc={GOOD_COOKIE}; domain=.spotify.com; path=/; secure; max-age=3600";
</script></body></html>"""

FAKE_HASH = "a" * 64
# Like the real web player, the main script defines the queries and then asks
# for a token.
WEB_PLAYER_SCRIPT = f"""
function Query() {{}}
var fetchPlaylistQuery = new Query("fetchPlaylist","query","{FAKE_HASH}",null);
fetch("/api/token?reason=init&productType=web-player");
"""
WEB_PLAYER = """<html><body>Fake web player
<script src="https://open.spotifycdn.com/cdn/build/web-player/web-player.0123abcd.js"></script>
</body></html>"""


def fake_spotify(context):
    def handle(route):
        request = route.request
        url = urlparse(request.url)
        if url.hostname == "accounts.spotify.com":
            route.fulfill(status=200, content_type="text/html", body=LOGIN_PAGE)
        elif url.hostname == "open.spotify.com" and url.path == "/api/token":
            logged_in = f"sp_dc={GOOD_COOKIE}" in request.all_headers().get("cookie", "")
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "accessToken": "dummy-token" if logged_in else "anonymous-token",
                "accessTokenExpirationTimestampMs": 4_000_000_000_000,
                "isAnonymous": not logged_in,
            }))
        elif url.hostname == "open.spotifycdn.com" and url.path.endswith("/web-player.0123abcd.js"):
            route.fulfill(status=200, content_type="application/javascript", body=WEB_PLAYER_SCRIPT)
        elif url.hostname == "open.spotify.com":
            route.fulfill(status=200, content_type="text/html", body=WEB_PLAYER)
        else:
            route.abort()

    context.route("**/*", handle)


# YouTube's sign-in handler sets the youtube.com login cookies, then opens the
# home page.
YOUTUBE_SIGNIN = f"""<html><body>Signing in<script>
document.cookie = "SAPISID={GOOD_COOKIE}; domain=.youtube.com; path=/; secure; max-age=3600";
location.href = "https://www.youtube.com/";
</script></body></html>"""


def fake_youtube(context):
    def handle(route):
        url = urlparse(route.request.url)
        if url.hostname == "accounts.google.com":
            route.fulfill(status=200, content_type="text/html", body="<html><body>Fake Google</body></html>")
        elif url.hostname == "www.youtube.com" and url.path == "/signin":
            route.fulfill(status=200, content_type="text/html", body=YOUTUBE_SIGNIN)
        elif url.hostname == "www.youtube.com":
            route.fulfill(status=200, content_type="text/html", body="<html><body>Fake YouTube</body></html>")
        else:
            route.abort()

    context.route("**/*", handle)


def spotify_user(log_in, reach_player):
    def steps(page, url):
        if log_in:
            # The fake login page sets the login cookie as it loads.
            page.goto(url)
            page.wait_for_function("document.cookie.includes('sp_dc=')")
        if log_in or reach_player:
            page.goto("https://open.spotify.com/")
    return steps


def youtube_user(page, url):
    page.goto(url)
    # Google sends the window on to YouTube's sign-in handler.
    page.goto("https://www.youtube.com/signin?action_handle_signin=true")
    page.wait_for_url("https://www.youtube.com/")


@pytest.fixture(scope="module", autouse=True)
def require_browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            _launch(p, headless=True).close()
        except BrowserUnavailable:
            pytest.skip("no browser installed for Playwright")


def cookie(value):
    return {"name": "sp_dc", "value": value, "domain": ".spotify.com", "path": "/", "secure": True}


class FakeWindow:
    """Stands in for the login window: a headless browser (with a DevTools
    port if *debug_port*) on the *site* fakes, where a fake user goes through
    *steps* (logging in or not), then lingers and closes the window unless
    spotarchive closes it first."""

    def __init__(self, executable, profile_dir, url, site, steps, linger, debug_port=True):
        self.profile_dir = profile_dir
        self.debug_port_enabled = debug_port
        self.errors = []
        # The sync API can't nest in one thread, and interactive_login already
        # runs Playwright in this one.
        self.thread = threading.Thread(
            target=_record, args=(lambda: self._run(executable, url, site, steps, linger), self.errors),
        )
        self.thread.start()

    def _run(self, executable, url, site, steps, linger):
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                str(self.profile_dir), executable_path=str(executable), headless=True,
                args=["--remote-debugging-port=0"] if self.debug_port_enabled else [],
            )
            closed = threading.Event()
            context.on("close", lambda _: closed.set())
            site(context)
            page = context.pages[0] if context.pages else context.new_page()
            steps(page, url)
            # Linger like a user would (longer than spotarchive waits for the
            # login cookie); spotarchive closes the window on success.
            for _ in range(linger):
                if closed.is_set():
                    return
                try:
                    page.wait_for_timeout(500)
                except PlaywrightError:
                    return
            context.close()

    def is_open(self):
        return self.thread.is_alive()

    def debug_port(self):
        return read_debug_port(self.profile_dir)

    def close(self):
        self.thread.join(30)
        if self.errors:
            raise self.errors[0]


def fake_user(log_in, reach_player=False, site=fake_spotify, steps=None):
    steps = steps or spotify_user(log_in, reach_player)

    def open_browser(executable, profile_dir, url, debug_port=True):
        # Without a port nobody closes the window for the user, who closes it
        # right after logging in.
        linger = (30 if log_in else 10) if debug_port else 1
        window = FakeWindow(executable, profile_dir, url, site, steps, linger, debug_port)
        windows.append(window)
        return window

    windows = []
    open_browser.windows = windows
    return open_browser


def _record(fn, errors):
    try:
        fn()
    except Exception as exc:
        errors.append(exc)


def test_interactive_login_captures_session_and_closes_window(tmp_path):
    open_browser = fake_user(log_in=True)
    session = interactive_login(
        tmp_path / "profile", timeout_s=30,
        open_browser=open_browser, configure_context=fake_spotify,
    )
    assert session.access_token == "dummy-token"
    assert session.expires_at_ms == 4_000_000_000_000
    assert any(c["name"] == "sp_dc" and c["value"] == GOOD_COOKIE for c in session.cookies)
    assert session.user_agent and "HeadlessChrome" not in session.user_agent
    # Closed by spotarchive right after the redirect, not by the user's timeout.
    assert not open_browser.windows[0].is_open()


def test_interactive_login_closed_without_logging_in(tmp_path):
    with pytest.raises(LoginCancelled):
        interactive_login(
            tmp_path / "profile", timeout_s=30,
            open_browser=fake_user(log_in=False), configure_context=fake_spotify,
        )


def test_interactive_login_ignores_logged_out_web_player(tmp_path):
    with pytest.raises(LoginCancelled):
        interactive_login(
            tmp_path / "profile", timeout_s=30,
            open_browser=fake_user(log_in=False, reach_player=True), configure_context=fake_spotify,
        )


def test_refresh_gets_new_token_from_cookies():
    old = SpotifySession(cookies=[cookie(GOOD_COOKIE)], user_agent="Mozilla/5.0 dummy", display_name="Fake")
    new = refresh_session(old, timeout_s=30, configure_context=fake_spotify)
    assert new.access_token == "dummy-token"
    assert new.display_name == "Fake"
    assert new.query_hashes == {"fetchPlaylist": FAKE_HASH}


def test_refresh_with_dead_cookie_requires_login():
    old = SpotifySession(cookies=[cookie("expired-cookie")], user_agent="Mozilla/5.0 dummy")
    with pytest.raises(LoginRequired):
        refresh_session(old, timeout_s=30, configure_context=fake_spotify)


def test_headless_browser_hides_automation():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch(p, headless=True)
        try:
            page = browser.new_page()
            assert page.evaluate("navigator.webdriver") is False
        finally:
            browser.close()


def test_youtube_login_captures_youtube_cookies_and_closes_window(tmp_path):
    open_browser = fake_user(log_in=True, site=fake_youtube, steps=youtube_user)
    session = youtube_auth.interactive_login(tmp_path / "profile", timeout_s=30, open_browser=open_browser)
    assert any(c["name"] == "SAPISID" and c["value"] == GOOD_COOKIE for c in session.cookies)
    assert all(c["domain"].endswith("youtube.com") for c in session.cookies)
    assert youtube_auth.is_logged_in(session)
    assert session.user_agent and "HeadlessChrome" not in session.user_agent
    assert not open_browser.windows[0].is_open()
    # Google's sign-in refuses a browser with a DevTools port.
    assert not open_browser.windows[0].debug_port_enabled


def test_youtube_login_closed_without_logging_in(tmp_path):
    with pytest.raises(LoginCancelled):
        youtube_auth.interactive_login(
            tmp_path / "profile", timeout_s=30,
            open_browser=fake_user(log_in=False, site=fake_youtube, steps=lambda page, url: page.goto(url)),
        )


def fake_both(context):
    """Spotify's and YouTube's fakes in one browser."""
    spotify_routes, youtube_routes = [], []

    class Recorder:
        def __init__(self, routes):
            self.routes = routes

        def route(self, pattern, handler):
            self.routes.append(handler)

    fake_spotify(Recorder(spotify_routes))
    fake_youtube(Recorder(youtube_routes))

    def handle(route):
        host = urlparse(route.request.url).hostname or ""
        is_youtube = host.endswith(("youtube.com", "google.com"))
        (youtube_routes if is_youtube else spotify_routes)[0](route)

    context.route("**/*", handle)


def both_users(log_in_spotify):
    """A user with a tab per login page, who logs in to YouTube and maybe Spotify."""
    def steps(page, urls):
        assert isinstance(urls, list) and len(urls) == 2
        spotify_url, youtube_url = urls
        youtube_user(page, youtube_url)
        other = page.context.new_page()
        spotify_user(log_in_spotify, False)(other, spotify_url)
    return steps


@pytest.mark.parametrize("log_in_spotify", [True, False])
def test_login_all_in_one_window(tmp_path, log_in_spotify):
    open_browser = fake_user(log_in=True, site=fake_both, steps=both_users(log_in_spotify))
    results = login.interactive_login_all(
        tmp_path / "profile", timeout_s=30, open_browser=open_browser, configure_context=fake_spotify,
    )
    # One window, without a DevTools port (Google's sign-in refuses one).
    assert len(open_browser.windows) == 1
    assert not open_browser.windows[0].debug_port_enabled
    youtube = results["youtube"]
    assert isinstance(youtube, YouTubeSession) and youtube_auth.is_logged_in(youtube)
    assert all(c["domain"].endswith("youtube.com") for c in youtube.cookies)
    spotify = results["spotify"]
    if log_in_spotify:
        assert isinstance(spotify, SpotifySession) and spotify.access_token == "dummy-token"
        assert all(c["domain"].endswith("spotify.com") for c in spotify.cookies)
    else:
        # The YouTube login is still there to keep.
        assert isinstance(spotify, LoginCancelled)
