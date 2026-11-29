import pytest
import requests
from ytmusicapi.exceptions import YTMusicServerError

from spotarchive.session import YouTubeSession
from spotarchive.spotify.models import Playlist
from spotarchive.youtube import client as ytclient
from spotarchive.youtube.client import YouTubeApiError, YouTubeMusicClient, auth_headers, parse_playlist, parse_track


def cookie(name, value="dummy-cookie", expires=-1):
    return {"name": name, "value": value, "domain": ".youtube.com", "path": "/", "expires": expires}


def session(*cookies, user_agent="dummy-agent"):
    return YouTubeSession(cookies=list(cookies or [cookie("__Secure-3PAPISID")]), user_agent=user_agent)


def track_item(video_id="vid1", title="Song A", **extra):
    item = {
        "videoId": video_id,
        "title": title,
        "artists": [{"name": "Fake Artist", "id": "a1"}, {"name": "Other", "id": "a2"}],
        "album": {"name": "Fake Album", "id": "b1"},
        "duration": "3:20",
        "duration_seconds": 200,
        "isAvailable": True,
        "videoType": "MUSIC_VIDEO_TYPE_ATV",
    }
    item.update(extra)
    return item


class FakeApi:
    def __init__(self, library=(), playlists=None, error=None):
        self.library = list(library)
        self.lists = playlists or {}
        self.error = error
        self.calls = []

    def get_library_playlists(self, limit=25):
        self.calls.append(("library", limit))
        if self.error:
            raise self.error
        return self.library

    def get_playlist(self, playlist_id, limit=100):
        self.calls.append((playlist_id, limit))
        if self.error:
            raise self.error
        return {"id": playlist_id, "tracks": self.lists.get(playlist_id, [])}


def make_client(api, login=None):
    headers = []

    def factory(h):
        headers.append(h)
        return api
    client = YouTubeMusicClient(login or session(), api_factory=factory)
    return client, headers


# --- the login headers


def test_headers_carry_the_cookies_and_mark_a_browser_login():
    headers = auth_headers(session(cookie("__Secure-3PAPISID", "abc"), cookie("SID", "def")))
    assert headers["cookie"] == "__Secure-3PAPISID=abc; SID=def"
    assert headers["authorization"].startswith("SAPISIDHASH")
    assert headers["origin"] == "https://music.youtube.com"
    assert headers["x-goog-authuser"] == "0"
    assert headers["user-agent"] == "dummy-agent"


def test_headers_sign_with_sapisid_when_the_secure_cookie_is_missing():
    headers = auth_headers(session(cookie("SAPISID", "abc"), user_agent=""))
    assert headers["cookie"] == "SAPISID=abc; __Secure-3PAPISID=abc"
    # Imported cookies have no user agent.
    assert headers["user-agent"] == ytclient.DEFAULT_USER_AGENT


def test_headers_leave_out_expired_cookies():
    with pytest.raises(YouTubeApiError, match="spotarchive -l youtube"):
        auth_headers(session(cookie("__Secure-3PAPISID", expires=1000), cookie("SID")), at_s=2000)


class OfflineSession(requests.Session):
    """Answers ytmusicapi's visitor-ID page load with an empty page; nothing reaches YouTube."""

    def __init__(self):
        super().__init__()
        self.urls = []

    def request(self, method, url, *args, **kwargs):
        self.urls.append(url)
        response = requests.Response()
        response.status_code, response._content = 200, b""
        return response


def test_the_real_ytmusicapi_takes_the_headers_as_a_browser_login():
    from ytmusicapi.auth.types import AuthType
    from ytmusicapi import YTMusic

    http = OfflineSession()
    api = YTMusic(auth=auth_headers(session(cookie("__Secure-3PAPISID", "abc"))), requests_session=http)
    assert api.auth_type == AuthType.BROWSER
    assert api.sapisid == "abc"
    assert api.headers["authorization"].startswith("SAPISIDHASH ")
    assert api.headers["authorization"] != "SAPISIDHASH 0_0"
    assert all(url.startswith("https://music.youtube.com") for url in http.urls)


# --- parsing


def test_parse_playlist():
    playlist = parse_playlist({"playlistId": "PL1", "title": "Road Trip", "count": "1,204 songs",
                               "author": [{"name": "Fake User"}]})
    assert playlist == Playlist("PL1", "Road Trip", owner="Fake User", total=1204)
    assert parse_playlist({"playlistId": "PL2", "title": "No count"}).total is None
    assert parse_playlist({"title": "No ID"}) is None


def test_parse_track():
    track = parse_track(track_item())
    assert (track.name, track.artists, track.album, track.duration_ms) == (
        "Song A", ["Fake Artist", "Other"], "Fake Album", 200_000)
    assert track.youtube_url == "https://music.youtube.com/watch?v=vid1"
    assert (track.spotify_url, track.release_date, track.date_added) == ("", "", "")


def test_parse_track_without_album_or_length():
    track = parse_track(track_item(album=None, duration_seconds=None))
    assert (track.album, track.duration_ms) == ("", None)


@pytest.mark.parametrize("extra", [
    {"videoId": None},
    {"isAvailable": False},
    {"videoType": "MUSIC_VIDEO_TYPE_PODCAST_EPISODE"},
])
def test_parse_track_skips_what_cant_be_downloaded(extra):
    assert parse_track(track_item(**extra)) is None


# --- the client


def test_playlists_put_liked_music_first_when_missing():
    api = FakeApi([{"playlistId": "PL1", "title": "Road Trip"}, {"playlistId": "PL1", "title": "Road Trip"}])
    client, headers = make_client(api)
    assert [(p.id, p.name) for p in client.playlists()] == [("LM", "Liked Music"), ("PL1", "Road Trip")]
    assert api.calls == [("library", None)]
    assert headers[0]["user-agent"] == "dummy-agent"


def test_playlists_keep_liked_music_where_it_is():
    api = FakeApi([{"playlistId": "PL1", "title": "Road Trip"}, {"playlistId": "LM", "title": "Liked Music"}])
    client, _ = make_client(api)
    assert [p.id for p in client.playlists()] == ["PL1", "LM"]


def test_playlist_tracks_reads_every_song_and_reports_progress():
    api = FakeApi(playlists={"PL1": [track_item("v1"), track_item("v2", "Song B"), track_item(None)]})
    client, _ = make_client(api)
    progress = []
    tracks = client.playlist_tracks(Playlist("PL1", "Road Trip"), lambda done, total: progress.append((done, total)))
    assert [t.name for t in tracks] == ["Song A", "Song B"]
    assert api.calls == [("PL1", None)]
    assert progress == [(2, 2)]


@pytest.mark.parametrize("error, message", [
    (YTMusicServerError("Server returned HTTP 401"), "refused"),
    (requests.ConnectionError("no network"), "Couldn't reach YouTube Music"),
    (KeyError("contents"), "couldn't be read"),
])
def test_errors_become_youtube_api_errors(error, message):
    client, _ = make_client(FakeApi(error=error))
    with pytest.raises(YouTubeApiError, match=message):
        client.playlists()
    with pytest.raises(YouTubeApiError, match=message):
        client.playlist_tracks(Playlist("PL1", "Road Trip"))
