"""A small read-only client for the user's YouTube Music playlists.

It talks to YouTube Music's own (web) API through ``ytmusicapi``, logged in
with the youtube.com cookies of the saved YouTube login (see
:mod:`spotarchive.youtube.auth`), the way the YouTube Music web page does.
Only playlist metadata is requested here; the songs are downloaded by the
download backend, from each song's own link.

The results are the same :class:`~spotarchive.spotify.models.Playlist` and
:class:`~spotarchive.spotify.models.Track` objects the Spotify client
returns, so fetching and the setlists work the same for both sites. A track
gets its ``music.youtube.com`` link in ``youtube_url``; YouTube Music has no
ISRCs or "date added", and no release date in playlists, so those stay empty.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

import requests

from spotarchive.session import YouTubeSession
from spotarchive.spotify.client import ProgressCallback
from spotarchive.spotify.models import Playlist, Track

ORIGIN = "https://music.youtube.com"
WATCH_URL = f"{ORIGIN}/watch?v="
# The user's liked songs, as YouTube Music lists them.
LIKED_MUSIC_ID = "LM"
LIKED_MUSIC_NAME = "Liked Music"
# ytmusicapi signs each request with this cookie (as the web page does).
SIGNING_COOKIE = "__Secure-3PAPISID"
# Older or exported logins may only have the plain one; it holds the same value.
_SIGNING_FALLBACKS = ("SAPISID", "__Secure-1PAPISID")
# A desktop browser, for logins without a user agent (imported cookies.txt).
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
# Video types that aren't music.
_SKIPPED_TYPES = {"MUSIC_VIDEO_TYPE_PODCAST_EPISODE"}


class YouTubeApiError(Exception):
    """YouTube Music couldn't be asked, or its answer couldn't be read."""


def auth_headers(session: YouTubeSession, at_s: float | None = None) -> dict[str, str]:
    """The request headers ytmusicapi's browser login takes, built from the saved cookies."""
    at_s = time.time() if at_s is None else at_s
    cookies: dict[str, str] = {}
    for c in session.cookies:
        name, value, expires = c.get("name"), c.get("value"), c.get("expires", -1)
        if not name or not value or (expires is not None and 0 < expires <= at_s):
            continue
        cookies.setdefault(name, value)
    if SIGNING_COOKIE not in cookies:
        fallback = next((cookies[n] for n in _SIGNING_FALLBACKS if n in cookies), None)
        if fallback is None:
            raise YouTubeApiError(
                "The saved YouTube login has no unexpired login cookie; run `spotarchive -l youtube` to log in again."
            )
        cookies[SIGNING_COOKIE] = fallback
    return {
        "cookie": "; ".join(f"{name}={value}" for name, value in cookies.items()),
        # ytmusicapi recognizes a browser login by this; it signs every request anew.
        "authorization": "SAPISIDHASH 0_0",
        "origin": ORIGIN,
        "x-origin": ORIGIN,
        "x-goog-authuser": "0",
        "user-agent": session.user_agent or DEFAULT_USER_AGENT,
        "accept": "*/*",
        "content-type": "application/json",
    }


def _ytmusic(headers: dict[str, str]) -> Any:
    from ytmusicapi import YTMusic

    return YTMusic(auth=headers)


def _count(value) -> int | None:
    """``"1,234 songs"``/``"25"``/``25`` -> the number; ``None`` when there's none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    match = re.match(r"\s*([\d.,\s]+)", str(value or ""))
    digits = re.sub(r"\D", "", match.group(1)) if match else ""
    return int(digits) if digits else None


def parse_playlist(item: dict) -> Playlist | None:
    """One entry of ``get_library_playlists``; ``None`` without an ID."""
    playlist_id = item.get("playlistId")
    if not playlist_id:
        return None
    author = item.get("author")
    if isinstance(author, list):
        author = (author[0] or {}).get("name") if author else ""
    elif isinstance(author, dict):
        author = author.get("name")
    name = item.get("title") or (LIKED_MUSIC_NAME if playlist_id == LIKED_MUSIC_ID else playlist_id)
    return Playlist(id=playlist_id, name=name, owner=author or "", total=_count(item.get("count")))


def parse_track(item: dict | None) -> Track | None:
    """One entry of ``get_playlist``'s ``tracks``; ``None`` for what can't be downloaded or isn't music."""
    if not item or not item.get("videoId") or item.get("isAvailable") is False:
        return None
    if item.get("videoType") in _SKIPPED_TYPES:
        return None
    seconds = item.get("duration_seconds")
    album = item.get("album") or {}
    return Track(
        name=item.get("title") or "",
        artists=[a["name"] for a in item.get("artists") or [] if a and a.get("name")],
        album=album.get("name") or "" if isinstance(album, dict) else "",
        duration_ms=int(seconds) * 1000 if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None,
        youtube_url=WATCH_URL + item["videoId"],
    )


class YouTubeMusicClient:
    def __init__(self, session: YouTubeSession, api_factory: Callable[[dict[str, str]], Any] = _ytmusic):
        self.session = session
        self._api_factory = api_factory
        self._api = None

    @property
    def api(self) -> Any:
        if self._api is None:
            headers = auth_headers(self.session)
            self._api = self._call(lambda: self._api_factory(headers), "log in to YouTube Music")
        return self._api

    def _call(self, request: Callable[[], Any], what: str) -> Any:
        from ytmusicapi.exceptions import YTMusicError

        try:
            return request()
        except requests.RequestException as exc:
            raise YouTubeApiError(f"Couldn't reach YouTube Music to {what}: {exc}") from exc
        except YTMusicError as exc:
            raise YouTubeApiError(
                f"YouTube Music refused to {what} ({exc}). If the YouTube login has expired, "
                "run `spotarchive -l youtube` to log in again."
            ) from exc
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            # ytmusicapi couldn't read the page: usually no (working) login.
            raise YouTubeApiError(
                f"Couldn't {what}: YouTube Music's answer couldn't be read ({type(exc).__name__}: {exc}). "
                "The YouTube login may have expired (`spotarchive -l youtube` logs in again), "
                "or YouTube Music changed and spotarchive needs an update."
            ) from exc

    def playlists(self) -> list[Playlist]:
        """The playlists in the user's library, Liked Music first."""
        items = self._call(lambda: self.api.get_library_playlists(limit=None), "list your playlists") or []
        playlists, seen = [], set()
        for item in items:
            playlist = parse_playlist(item or {})
            if playlist is not None and playlist.id not in seen:
                seen.add(playlist.id)
                playlists.append(playlist)
        if LIKED_MUSIC_ID not in seen:
            playlists.insert(0, Playlist(id=LIKED_MUSIC_ID, name=LIKED_MUSIC_NAME))
        return playlists

    def playlist_tracks(self, playlist: Playlist, on_progress: ProgressCallback | None = None) -> list[Track]:
        data = self._call(lambda: self.api.get_playlist(playlist.id, limit=None), f"read {playlist.name!r}") or {}
        tracks = [t for t in map(parse_track, data.get("tracks") or []) if t is not None]
        if on_progress:
            on_progress(len(tracks), len(tracks))
        return tracks
