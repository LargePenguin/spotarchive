from pathlib import Path

import pytest

from spotarchive import browser
from spotarchive.session import SessionStore, SpotifySession
from spotarchive.spotify import auth
from spotarchive.spotify.auth import (
    LOGIN_URL,
    LoginRequired,
    SessionTokenProvider,
    extract_query_hashes,
    has_login_cookie,
    installed_browsers,
    is_token_url,
    is_web_player_script,
    login_browser_command,
    normalize_user_agent,
    parse_token_response,
    spotify_cookies,
)


@pytest.mark.parametrize("url, expected", [
    ("https://open.spotify.com/api/token?reason=init&productType=web-player", True),
    ("https://open.spotify.com/get_access_token?reason=transport", True),
    ("https://open.spotify.com/playlist/fake", False),
    ("https://evil.example.com/api/token", False),
    ("https://api.spotify.com/api/token", False),
])
def test_is_token_url(url, expected):
    assert is_token_url(url) is expected


@pytest.mark.parametrize("url, expected", [
    ("https://open.spotifycdn.com/cdn/build/web-player/web-player.c7335fd5.js", True),
    ("https://open.spotifycdn.com/cdn/build/web-player/vendor~web-player.c7335fd5.js", False),
    ("https://open.spotifycdn.com/cdn/build/web-player/xpui-routes-search.2aa27db9.js", False),
    ("https://open.spotifycdn.com/cdn/build/web-player/web-player.c7335fd5.css", False),
])
def test_is_web_player_script(url, expected):
    assert is_web_player_script(url) is expected


def test_extract_query_hashes():
    script = (
        'let a=new X.l("libraryV3","query","' + "1" * 64 + '",null);'
        'let b=new X.l("addToLibrary","mutation","' + "2" * 64 + '",null);'
        'let c=new X.l("tooShort","query","abc",null);'
    )
    assert extract_query_hashes(script) == {"libraryV3": "1" * 64}


def test_parse_token_response():
    info = parse_token_response({
        "accessToken": "dummy-token",
        "accessTokenExpirationTimestampMs": 1234,
        "isAnonymous": False,
    })
    assert (info.access_token, info.expires_at_ms, info.anonymous) == ("dummy-token", 1234, False)
    assert parse_token_response({"isAnonymous": True}) is None
    assert parse_token_response("not a dict") is None


def test_spotify_cookies_keeps_only_spotify_domains():
    cookies = [
        {"name": "sp_dc", "value": "dummy", "domain": ".spotify.com"},
        {"name": "x", "value": "dummy", "domain": "open.spotify.com"},
        {"name": "y", "value": "dummy", "domain": ".example.com"},
        {"name": "z", "value": "dummy", "domain": "notspotify.com"},
    ]
    assert [c["name"] for c in spotify_cookies(cookies)] == ["sp_dc", "x"]


def test_has_login_cookie():
    assert has_login_cookie([{"name": "sp_dc", "value": "dummy"}])
    assert not has_login_cookie([{"name": "sp_dc", "value": ""}])
    assert not has_login_cookie([{"name": "sp_t", "value": "dummy"}])


def test_normalize_user_agent():
    assert normalize_user_agent("Mozilla/5.0 HeadlessChrome/120.0") == "Mozilla/5.0 Chrome/120.0"


def _store(tmp_path, **kwargs):
    store = SessionStore.load(tmp_path)
    store.spotify = SpotifySession(cookies=[], user_agent="dummy-agent", **kwargs)
    return store


def test_provider_uses_fresh_cached_token(tmp_path):
    store = _store(tmp_path, access_token="cached-token", expires_at_ms=2**62)
    provider = SessionTokenProvider(store, refresh=lambda s: pytest.fail("should not refresh"))
    assert provider.get_token() == "cached-token"


def test_provider_refreshes_expired_token_and_saves(tmp_path):
    store = _store(tmp_path, access_token="old-token", expires_at_ms=0)

    def refresh(session):
        return SpotifySession(cookies=[], user_agent=session.user_agent, access_token="new-token", expires_at_ms=2**62)

    assert SessionTokenProvider(store, refresh=refresh).get_token() == "new-token"
    assert SessionStore.load(tmp_path).spotify.access_token == "new-token"


def test_provider_force_refresh(tmp_path):
    store = _store(tmp_path, access_token="cached-token", expires_at_ms=2**62)
    calls = []

    def refresh(session):
        calls.append(1)
        return SpotifySession(cookies=[], user_agent="dummy-agent", access_token="new-token", expires_at_ms=2**62)

    assert SessionTokenProvider(store, refresh=refresh).get_token(force_refresh=True) == "new-token"
    assert calls == [1]


def test_provider_hands_out_saved_query_hashes(tmp_path):
    store = _store(tmp_path, access_token="cached-token", expires_at_ms=2**62)
    store.spotify.query_hashes = {"fetchPlaylist": "a" * 64}
    store.save()
    provider = SessionTokenProvider(SessionStore.load(tmp_path))
    assert provider.query_hashes() == {"fetchPlaylist": "a" * 64}


def test_provider_without_login(tmp_path):
    with pytest.raises(LoginRequired):
        SessionTokenProvider(SessionStore.load(tmp_path)).get_token()


def test_login_browser_is_not_automated(tmp_path):
    cmd = login_browser_command(Path("/fake/chrome"), tmp_path / "profile", LOGIN_URL)
    assert cmd[0] == str(Path("/fake/chrome"))
    assert f"--user-data-dir={tmp_path / 'profile'}" in cmd
    assert cmd[-1] == LOGIN_URL
    # Flags that make Spotify's captcha treat the window as a bot. A DevTools
    # port alone is fine: it's only polled for tab URLs during the login.
    assert not any(arg.startswith(("--enable-automation", "--remote-debugging-pipe", "--headless")) for arg in cmd)
    assert "--remote-debugging-port=0" in cmd
    # Chrome warns about this flag being unsupported, so the window mustn't get it.
    assert not any(arg.startswith("--disable-blink-features") for arg in cmd)


def test_unwatched_login_window_has_no_debug_port(tmp_path):
    # Any DevTools port turns navigator.webdriver on, which Google's sign-in refuses.
    cmd = login_browser_command(Path("/fake/chrome"), tmp_path / "profile", LOGIN_URL, debug_port=False)
    assert not any("remote-debugging" in arg or arg.startswith("--headless") for arg in cmd)
    assert "--new-window" in cmd


def test_login_window_with_a_tab_per_site(tmp_path):
    urls = [LOGIN_URL, "https://accounts.example.com/login"]
    cmd = login_browser_command(Path("/fake/chrome"), tmp_path / "profile", urls, debug_port=False)
    assert cmd[-2:] == urls
    assert cmd.index("--new-window") < cmd.index(LOGIN_URL)


def test_headless_profile_reader_command(tmp_path):
    cmd = login_browser_command(Path("/fake/chrome"), tmp_path / "profile", "about:blank", headless=True)
    assert "--headless=new" in cmd and "--remote-debugging-port=0" in cmd
    assert "--new-window" not in cmd
    # Same cookie encryption settings as the window, so it can read its cookies.
    assert "--password-store=basic" in cmd


class OpenWindow:
    def is_open(self):
        return True


def test_unwatched_window_left_open_times_out():
    with pytest.raises(browser.LoginCancelled, match="still open"):
        browser._wait_for_close(OpenWindow(), timeout_s=0)


def test_installed_browsers_on_linux(tmp_path, monkeypatch):
    chrome = tmp_path / "google-chrome"
    chrome.write_text("")
    monkeypatch.setattr(browser.os, "name", "posix")
    monkeypatch.setattr(browser.shutil, "which", lambda name: str(chrome) if name == "google-chrome" else None)
    assert installed_browsers() == [chrome]


class _FakePlaywright:
    class chromium:
        executable_path = "/nonexistent/chromium"


def test_named_browser_is_used_or_reported_missing(tmp_path, monkeypatch):
    brave = tmp_path / "brave-browser"
    brave.write_text("")
    monkeypatch.setattr(browser.os, "name", "posix")
    monkeypatch.setattr(browser.shutil, "which", lambda name: str(brave) if name == "brave-browser" else None)
    assert browser.login_browser(_FakePlaywright, "Brave") == brave
    with pytest.raises(browser.BrowserUnavailable, match="edge"):
        browser.login_browser(_FakePlaywright, "edge")
    with pytest.raises(browser.BrowserUnavailable, match="Unknown"):
        browser.login_browser(_FakePlaywright, "netscape")


def test_flatpak_browser_is_found_and_launched(tmp_path, monkeypatch):
    monkeypatch.setattr(browser.os, "name", "posix")
    monkeypatch.setattr(browser.shutil, "which", lambda name: None)
    monkeypatch.setattr(browser, "flatpak_installed", lambda app_id: app_id == "com.brave.Browser")
    found = browser.login_browser(_FakePlaywright, "brave")
    assert found == "flatpak:com.brave.Browser"
    cmd = browser.login_browser_command(found, tmp_path / "profile", "https://example.com")
    assert cmd[:4] == ["flatpak", "run", f"--filesystem={tmp_path / 'profile'}", "com.brave.Browser"]
    assert f"--user-data-dir={tmp_path / 'profile'}" in cmd
