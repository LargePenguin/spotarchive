import json

import pytest

from spotarchive import cli, ui
from spotarchive.backends import BackendUnavailable
from spotarchive.download import RECORD_FILENAME
from spotarchive.session import PlaylistState, SessionStore, SpotifySession, YouTubeSession
from spotarchive.setlist import read_setlist
from spotarchive.spotify.auth import LoginCancelled, LoginRequired
from spotarchive.spotify.client import RateLimited, SpotifyApiError
from spotarchive.spotify.models import Playlist, Track


class FakeClient:
    def __init__(self, playlists, tracks, failing=(), user_ok=True):
        self._playlists = playlists
        self._tracks = tracks
        self._failing = set(failing)
        self._user_ok = user_ok

    def current_user(self):
        if not self._user_ok:
            raise LoginRequired("The saved Spotify login has expired.")
        return {"id": "fake-user", "display_name": "Fake User"}

    def playlists(self):
        return self._playlists

    def playlist_tracks(self, playlist, on_progress=None):
        if playlist.id in self._failing:
            raise SpotifyApiError(403, "Forbidden")
        tracks = self._tracks.get(playlist.id, [])
        if on_progress:
            on_progress(len(tracks), len(tracks))
        return tracks


REAL_MAKE_BACKEND = cli.make_backend
REAL_MAKE_FALLBACK = cli.make_fallback
PLAYLISTS = [Playlist("p1", "Road Trip", total=2), Playlist("p2", "Focus/Work", total=1)]
TRACKS = {"p1": [Track("Song A", ["Fake Artist"]), Track("Song B", ["Fake Artist"])], "p2": [Track("Song C")]}


@pytest.fixture
def logged_in(tmp_path):
    store = SessionStore.load(tmp_path)
    store.spotify = SpotifySession(cookies=[], user_agent="dummy-agent", access_token="dummy-token")
    store.save()
    return tmp_path


@pytest.fixture(autouse=True)
def fake_backend(backend, monkeypatch):
    # Tests never run a real download helper.
    monkeypatch.setattr(cli, "make_backend", lambda settings: backend)
    return backend


@pytest.fixture
def fake_client(monkeypatch):
    client = FakeClient(PLAYLISTS, TRACKS)
    monkeypatch.setattr(cli, "make_client", lambda store: client)
    return client


def choose(monkeypatch, ids):
    seen = {}

    def fake_choose(playlists, preselected, **_):
        seen["preselected"] = preselected
        return ids

    monkeypatch.setattr(ui, "choose_playlists", fake_choose)
    return seen


def test_fetch_writes_setlists_and_selection(logged_in, fake_client, monkeypatch):
    choose(monkeypatch, ["p1", "p2"])
    assert cli.main(["--fetch"], data_dir=logged_in) == 0

    assert [r["name"] for r in read_setlist(logged_in / "spotify" / "Road Trip")] == ["Song A", "Song B"]
    assert [r["name"] for r in read_setlist(logged_in / "spotify" / "Focus_Work")] == ["Song C"]
    store = SessionStore.load(logged_in)
    assert store.selected_ids() == ["p1", "p2"]
    assert store.playlists["p2"].folder == "Focus_Work"


def test_fetch_preselects_previous_choice(logged_in, fake_client, monkeypatch):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    seen = choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    assert seen["preselected"] == ["p1"]


def test_noselect_reuses_previous_selection(logged_in, fake_client, monkeypatch):
    choose(monkeypatch, ["p2"])
    cli.main(["-f"], data_dir=logged_in)
    (logged_in / "spotify" / "Focus_Work" / "setlist.csv").unlink()
    monkeypatch.setattr(ui, "choose_playlists", lambda *a: pytest.fail("should not prompt"))

    assert cli.main(["-fn"], data_dir=logged_in) == 0
    assert (logged_in / "spotify" / "Focus_Work" / "setlist.csv").exists()
    assert not (logged_in / "spotify" / "Road Trip").exists()


def test_noselect_without_previous_selection_fails(logged_in, fake_client):
    assert cli.main(["-fn"], data_dir=logged_in) == 1


def test_noselect_requires_fetch(logged_in):
    with pytest.raises(SystemExit):
        cli.main(["--noselect"], data_dir=logged_in)


def test_renamed_playlist_moves_its_folder(logged_in, fake_client, monkeypatch):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    (logged_in / "spotify" / "Road Trip" / "song.mp3").write_bytes(b"fake")

    fake_client._playlists = [Playlist("p1", "Road Trip 2024"), PLAYLISTS[1]]
    cli.main(["-fn"], data_dir=logged_in)
    assert (logged_in / "spotify" / "Road Trip 2024" / "song.mp3").exists()
    assert not (logged_in / "spotify" / "Road Trip").exists()


def test_failed_playlist_doesnt_stop_others(logged_in, fake_client, monkeypatch):
    fake_client._failing = {"p1"}
    choose(monkeypatch, ["p1", "p2"])
    assert cli.main(["-f"], data_dir=logged_in) == 1
    assert (logged_in / "spotify" / "Focus_Work" / "setlist.csv").exists()


def test_cancelled_selection_exits_130(logged_in, fake_client, monkeypatch):
    choose(monkeypatch, None)
    assert cli.main(["-f"], data_dir=logged_in) == 130


def test_vanished_playlist_is_dropped(logged_in, fake_client, monkeypatch):
    store = SessionStore.load(logged_in)
    store.playlists = {"gone": PlaylistState("Deleted Mix", selected=True), "p1": PlaylistState("Road Trip", True)}
    store.save()
    assert cli.main(["-fn"], data_dir=logged_in) == 0
    assert "gone" not in SessionStore.load(logged_in).playlists


def test_fetch_without_login_asks_to_log_in(tmp_path, capsys):
    assert cli.main(["-f"], data_dir=tmp_path) == 1
    assert "spotarchive -l all" in " ".join(capsys.readouterr().out.split())


def fake_login(monkeypatch, calls):
    def login(profile_dir, on_status=None, browser=None):
        calls.append(1)
        return SpotifySession(cookies=[], user_agent="dummy-agent", access_token="dummy-token")

    monkeypatch.setattr(cli, "interactive_login", login)


def test_login_saves_user(tmp_path, fake_client, monkeypatch):
    calls = []
    fake_login(monkeypatch, calls)
    assert cli.main(["-l", "spotify"], data_dir=tmp_path) == 0
    assert calls == [1]
    assert SessionStore.load(tmp_path).spotify.display_name == "Fake User"


def test_default_run_logs_in_when_needed_then_fetches(tmp_path, fake_client, monkeypatch):
    calls = []
    fake_login(monkeypatch, calls)
    choose(monkeypatch, ["p1"])
    questions = answer_prompts(monkeypatch, "spotify")
    assert cli.main([], data_dir=tmp_path) == 0
    assert calls == [1]
    # Asked which site to log in to; the YouTube login isn't offered on top.
    assert [values for _, values, _ in questions] == [["spotify", "youtube", "all"]]
    assert (tmp_path / "spotify" / "Road Trip" / "setlist.csv").exists()


def test_default_run_without_any_login_or_terminal_says_how_to_log_in(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "interactive_login", lambda *a, **kw: pytest.fail("should not log in"))
    assert cli.main([], data_dir=tmp_path) == 1
    out = " ".join(capsys.readouterr().out.split())
    assert "spotarchive -l spotify" in out and "spotarchive -l all" in out


def test_default_run_skips_login_when_it_works(logged_in, fake_client, monkeypatch):
    monkeypatch.setattr(cli, "interactive_login", lambda **kw: pytest.fail("should not log in"))
    choose(monkeypatch, ["p1"])
    assert cli.main([], data_dir=logged_in) == 0


def test_default_run_relogs_in_when_login_expired(logged_in, fake_client, monkeypatch):
    calls = []
    fake_login(monkeypatch, calls)
    fake_client._user_ok = False
    choose(monkeypatch, [])

    def login(profile_dir, on_status=None, browser=None):
        calls.append(1)
        fake_client._user_ok = True
        return SpotifySession(cookies=[], user_agent="dummy-agent", access_token="dummy-token")

    monkeypatch.setattr(cli, "interactive_login", login)
    assert cli.main([], data_dir=logged_in) == 0
    assert calls == [1]


def rate_limited():
    raise RateLimited("API rate limit exceeded", retry_after_s=7200)


def test_login_is_kept_when_rate_limited(tmp_path, fake_client, monkeypatch, capsys):
    fake_login(monkeypatch, [])
    fake_client.current_user = rate_limited
    assert cli.main(["--login", "spotify"], data_dir=tmp_path) == 1
    assert SessionStore.load(tmp_path).spotify.access_token == "dummy-token"
    out = capsys.readouterr().out
    assert "rate-limiting" in out
    assert "about 2 hours" in out


def test_rate_limit_doesnt_trigger_relogin(logged_in, fake_client, monkeypatch):
    monkeypatch.setattr(cli, "interactive_login", lambda *a, **kw: pytest.fail("should not log in"))
    fake_client.current_user = rate_limited
    assert cli.main([], data_dir=logged_in) == 1


def test_default_run_downloads_after_fetching(logged_in, fake_client, fake_backend, monkeypatch):
    choose(monkeypatch, ["p1"])
    assert cli.main([], data_dir=logged_in) == 0
    assert fake_backend.requested == ["Song A", "Song B"]
    assert (logged_in / "spotify" / "Road Trip" / "YT Fake Artist - Song A.mp3").exists()


def test_download_skips_songs_already_there(logged_in, fake_client, fake_backend, monkeypatch):
    choose(monkeypatch, ["p1", "p2"])
    cli.main(["-fd"], data_dir=logged_in)
    assert fake_backend.requested == ["Song A", "Song B", "Song C"]

    fake_backend.requested.clear()
    (logged_in / "spotify" / "Road Trip" / "YT Fake Artist - Song B.mp3").unlink()
    assert cli.main(["-d"], data_dir=logged_in) == 0
    assert fake_backend.requested == ["Song B"]


def test_download_doesnt_need_spotify(logged_in, fake_client, fake_backend, monkeypatch):
    choose(monkeypatch, ["p2"])
    cli.main(["-f"], data_dir=logged_in)
    monkeypatch.setattr(cli, "make_client", lambda store: pytest.fail("should not talk to Spotify"))
    assert cli.main(["--download"], data_dir=logged_in) == 0
    record = json.loads((logged_in / "spotify" / "Focus_Work" / RECORD_FILENAME).read_text(encoding="utf-8"))
    assert [s["files"] for s in record["songs"].values()] == [["YT Song C.mp3"]]


def test_failed_song_doesnt_stop_others(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    fake_backend.failing = {"Song A"}
    assert cli.main(["-d"], data_dir=logged_in) == 1
    assert fake_backend.requested == ["Song A", "Song B"]
    assert "1 songs couldn't be downloaded" in capsys.readouterr().out

    fake_backend.failing = set()
    fake_backend.requested.clear()
    assert cli.main(["-d"], data_dir=logged_in) == 0
    assert fake_backend.requested == ["Song A"]


def test_download_before_fetch_fails(logged_in, capsys):
    assert cli.main(["-d"], data_dir=logged_in) == 1
    assert "--fetch" in capsys.readouterr().out


def test_download_reports_missing_setlist(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1", "p2"])
    cli.main(["-f"], data_dir=logged_in)
    (logged_in / "spotify" / "Road Trip" / "setlist.csv").unlink()
    assert cli.main(["-d"], data_dir=logged_in) == 1
    assert fake_backend.requested == ["Song C"]
    assert "1 playlists have no setlist" in capsys.readouterr().out


def test_unavailable_backend_is_reported(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    fake_backend.unavailable = BackendUnavailable("SomeDL isn't installed.")
    assert cli.main(["-d"], data_dir=logged_in) == 1
    assert "SomeDL isn't installed." in capsys.readouterr().out
    assert fake_backend.requested == []


def test_backend_warnings_dont_stop_downloads(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    monkeypatch.setattr(fake_backend, "warnings", lambda: ["Deno isn't installed."])
    assert cli.main(["-d"], data_dir=logged_in) == 0
    assert "Deno isn't installed." in capsys.readouterr().out
    assert fake_backend.requested == ["Song A", "Song B"]


def test_backend_with_own_output_gets_a_line_per_song(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    fake_backend.shows_own_output = True
    fake_backend.failing = {"Song B"}
    assert cli.main(["-d"], data_dir=logged_in) == 1
    out = capsys.readouterr().out
    assert "[1/2] Fake Artist - Song A" in out
    assert "Fake Artist - Song B: not found" in out


def test_threads_flag_downloads_several_at_once(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1", "p2"])
    cli.main(["-f"], data_dir=logged_in)
    fake_backend.failing = {"Song B"}
    fake_backend.song_warnings = {"Song A": ["lyrics not found"]}
    assert cli.main(["-d", "-t", "3"], data_dir=logged_in) == 1
    assert sorted(fake_backend.requested) == ["Song A", "Song B", "Song C"]
    assert fake_backend.shown == [False, False, False]
    out = capsys.readouterr().out
    assert "Road Trip: Fake Artist - Song A: 1 downloaded; 0 errors; 1 warning" in out
    assert "Road Trip: Fake Artist - Song B: 0 downloaded; 1 error; 0 warnings" in out
    assert "Total: 2 downloaded, 1 failed, 0 already there." in out
    logs = list((logged_in / "logs").glob("download-*.log"))
    assert len(logs) == 1
    assert "1 error and 1 warning were logged to" in out
    text = logs[0].read_text(encoding="utf-8")
    assert "Fake Artist - Song B\n    not found" in text and "lyrics not found" in text


def test_threads_come_from_the_config(logged_in, fake_client, fake_backend, monkeypatch, tmp_path_factory):
    path = tmp_path_factory.mktemp("cfg") / "spotarchive.toml"
    path.write_text("[download]\nthreads = 2\n", encoding="utf-8")
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    assert cli.main(["-d", "-c", str(path)], data_dir=logged_in) == 0
    assert fake_backend.shown == [False, False]
    # --threads wins over the config.
    fake_backend.shown.clear()
    (logged_in / "spotify" / "Road Trip" / "YT Fake Artist - Song A.mp3").unlink()
    assert cli.main(["-d", "-t", "1", "-c", str(path)], data_dir=logged_in) == 0
    assert fake_backend.shown == [True]


def test_one_thread_logs_too(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    fake_backend.failing = {"Song A"}
    assert cli.main(["-d", "-t", "1"], data_dir=logged_in) == 1
    [log] = (logged_in / "logs").glob("download-*.log")
    assert "Fake Artist - Song A\n    not found" in log.read_text(encoding="utf-8")
    assert str(log) in capsys.readouterr().out.replace("\n", "")


@pytest.mark.parametrize("argv", [["-d", "-t", "0"], ["-d", "-t", "x"], ["-f", "-t", "2"], ["-u", "-t", "2"]])
def test_bad_threads_flag(argv, logged_in):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv, data_dir=logged_in)
    assert exc.value.code == 2


def song_tags(path):
    import mutagen

    return dict(mutagen.File(path, easy=True))


def test_default_run_fixes_metadata_after_downloading(logged_in, fake_client, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    assert cli.main([], data_dir=logged_in) == 0
    # The fake backend can't tag, so the setlist's metadata is used.
    assert song_tags(logged_in / "spotify" / "Road Trip" / "YT Fake Artist - Song A.mp3")["title"] == ["Song A"]
    assert "Road Trip: 2 fixed, 0 already fine" in capsys.readouterr().out


def test_meta_uses_the_backend_when_it_can_tag(logged_in, fake_client, fake_backend, monkeypatch):
    fake_backend.can_tag = True
    choose(monkeypatch, ["p1"])
    cli.main(["-fd"], data_dir=logged_in)
    assert cli.main(["-m"], data_dir=logged_in) == 0
    assert fake_backend.tagged == ["YT Fake Artist - Song A.mp3", "YT Fake Artist - Song B.mp3"]


def test_meta_source_from_config(logged_in, fake_client, fake_backend, monkeypatch, tmp_path_factory):
    fake_backend.can_tag = True
    path = tmp_path_factory.mktemp("cfg") / "spotarchive.toml"
    path.write_text('[metadata]\nsource = "setlist"\n', encoding="utf-8")
    choose(monkeypatch, ["p1"])
    assert cli.main(["-fdm", "--config", str(path)], data_dir=logged_in) == 0
    assert fake_backend.tagged == []
    assert song_tags(logged_in / "spotify" / "Road Trip" / "YT Fake Artist - Song B.mp3")["artist"] == ["Fake Artist"]


def test_meta_still_runs_when_a_download_failed(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    fake_backend.failing = {"Song A"}
    assert cli.main(["-dm"], data_dir=logged_in) == 1
    assert "Road Trip: 1 fixed" in capsys.readouterr().out


@pytest.fixture
def spare(monkeypatch):
    from conftest import FakeBackend

    spare = FakeBackend(name="spare")
    monkeypatch.setattr(cli, "make_fallback", lambda settings: spare)
    return spare


def test_fallback_downloads_what_the_backend_cant(logged_in, fake_client, fake_backend, spare, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    fake_backend.shows_own_output = spare.shows_own_output = True
    fake_backend.failing = {"Song B"}
    store = SessionStore.load(logged_in)
    store.youtube = youtube_session()
    store.save()

    assert cli.main(["-d"], data_dir=logged_in) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert spare.requested == ["Song B"]
    assert "Songs fake can't download are tried with spare." in out
    assert "Fake Artist - Song B: fake couldn't download it (not found); trying spare" in out
    assert "Road Trip: 2 downloaded" in out
    assert spare.youtube_login == fake_backend.youtube_login == youtube_session()


def test_unavailable_fallback_only_warns(logged_in, fake_client, fake_backend, spare, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    spare.unavailable = BackendUnavailable("yt-dlp isn't installed.")
    fake_backend.failing = {"Song B"}

    assert cli.main(["-d"], data_dir=logged_in) == 1

    out = " ".join(capsys.readouterr().out.split())
    assert "The fallback backend ytdlp can't be used, so it's left out: yt-dlp isn't installed." in out
    assert spare.requested == []
    assert fake_backend.requested == ["Song A", "Song B"]


def test_meta_tags_with_the_fallback_what_it_downloaded(logged_in, fake_client, fake_backend, spare, monkeypatch):
    fake_backend.can_tag = spare.can_tag = True
    fake_backend.failing = {"Song B"}
    choose(monkeypatch, ["p1"])
    cli.main(["-fd"], data_dir=logged_in)
    fake_backend.failing = set()

    assert cli.main(["-m"], data_dir=logged_in) == 0

    assert fake_backend.tagged == ["YT Fake Artist - Song A.mp3"]
    assert spare.tagged == ["spare Fake Artist - Song B.mp3"]


def test_bad_fallback_option_fails(tmp_path):
    settings = cli.Config(path=tmp_path / "spotarchive.toml", backend_options={"ytdlp": {"audio_format": "mp4"}})
    with pytest.raises(cli.ConfigError, match=r"\[backends.ytdlp\].*audio_format"):
        REAL_MAKE_FALLBACK(settings)
    assert REAL_MAKE_FALLBACK(cli.Config(fallback="")) is None


def test_meta_before_fetch_fails(logged_in):
    assert cli.main(["-m"], data_dir=logged_in) == 1


def test_config_sets_backend_and_data_dir(tmp_path, monkeypatch, capsys):
    data = tmp_path / "music"
    path = tmp_path / "spotarchive.toml"
    path.write_text(f'data_dir = "{data.as_posix()}"\n[download]\nbackend = "nope"\n', encoding="utf-8")
    store = SessionStore.load(data)
    store.playlists["p1"] = PlaylistState("Road Trip", selected=True, folder="Road Trip")
    store.save()
    monkeypatch.setattr(cli, "make_backend", REAL_MAKE_BACKEND)

    assert cli.main(["-d", "--config", str(path)]) == 1
    # Got past finding the fetched playlist in data_dir, then the backend.
    assert "Unknown download backend 'nope'" in capsys.readouterr().out


def test_bad_config_fails(logged_in, tmp_path, capsys):
    path = tmp_path / "bad.toml"
    path.write_text("[metadata]\nsource = 'spotify'\n", encoding="utf-8")
    assert cli.main(["-m", "--config", str(path)], data_dir=logged_in) == 1
    assert "metadata.source must be one of" in capsys.readouterr().out


def test_unknown_backend_option_fails(tmp_path):
    settings = cli.Config(path=tmp_path / "spotarchive.toml", backend_options={"somedl": {"colour": "blue"}})
    with pytest.raises(cli.ConfigError, match=r"\[backends.somedl\]"):
        REAL_MAKE_BACKEND(settings)


def youtube_session(expires=-1):
    cookie = {"name": "SAPISID", "value": "dummy-cookie", "domain": ".youtube.com", "path": "/",
              "expires": expires, "secure": True}
    return YouTubeSession(cookies=[cookie], user_agent="dummy-agent")


def fake_youtube_login(monkeypatch, calls, error=None):
    def login(profile_dir, on_status=None, browser=None):
        calls.append(profile_dir.name)
        if error:
            raise error
        return youtube_session()

    monkeypatch.setattr(cli, "youtube_login", login)


def answer_prompts(monkeypatch, *answers):
    """A terminal where the single-choice prompts get *answers* in order."""
    questions = []

    def choose_one(question, choices, instruction=None):
        questions.append((question, [value for _, value in choices], instruction))
        return answers[len(questions) - 1]

    monkeypatch.setattr(ui, "can_prompt", lambda: True)
    monkeypatch.setattr(ui, "choose_one", choose_one)
    return questions


def test_login_youtube_saves_youtube_session(tmp_path, monkeypatch):
    calls = []
    fake_youtube_login(monkeypatch, calls)
    monkeypatch.setattr(cli, "interactive_login", lambda *a, **kw: pytest.fail("should not log in to Spotify"))
    assert cli.main(["-l", "youtube"], data_dir=tmp_path) == 0
    assert calls == [cli.YOUTUBE_PROFILE_DIRNAME]
    store = SessionStore.load(tmp_path)
    assert store.youtube == youtube_session()
    assert store.spotify is None


def test_login_site_is_case_insensitive(tmp_path, monkeypatch):
    calls = []
    fake_youtube_login(monkeypatch, calls)
    assert cli.main(["--login", "YouTube"], data_dir=tmp_path) == 0
    assert calls


def test_login_unknown_site_is_a_usage_error(tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["-l", "nope"], data_dir=tmp_path)


def test_login_without_site_asks_which(tmp_path, monkeypatch):
    calls = []
    fake_youtube_login(monkeypatch, calls)
    questions = answer_prompts(monkeypatch, "youtube")
    assert cli.main(["-l"], data_dir=tmp_path) == 0
    assert questions[0][1] == ["spotify", "youtube", "all"]
    assert calls


def fake_login_all(monkeypatch, calls, spotify=None, youtube=None):
    """``login_all`` logging in to both, or failing with the *spotify*/*youtube* error."""
    def login_all(profile_dir, on_status=None, browser=None):
        calls.append(profile_dir.name)
        return {
            "spotify": spotify or SpotifySession(cookies=[], user_agent="dummy-agent", access_token="dummy-token"),
            "youtube": youtube or youtube_session(),
        }

    monkeypatch.setattr(cli, "login_all", login_all)
    monkeypatch.setattr(cli, "youtube_login", lambda *a, **kw: pytest.fail("should log in to all at once"))
    monkeypatch.setattr(cli, "interactive_login", lambda *a, **kw: pytest.fail("should log in to all at once"))


@pytest.mark.parametrize("argv", [["-l", "all"], ["-l", "ALL"]])
def test_login_all_saves_both_sessions(tmp_path, fake_client, monkeypatch, capsys, argv):
    calls = []
    fake_login_all(monkeypatch, calls)
    assert cli.main(argv, data_dir=tmp_path) == 0
    # One window, on the profile of the YouTube login (neither has a DevTools port).
    assert calls == [cli.YOUTUBE_PROFILE_DIRNAME]
    store = SessionStore.load(tmp_path)
    assert store.youtube == youtube_session()
    assert store.spotify.display_name == "Fake User"
    out = capsys.readouterr().out
    assert "Logged in to Spotify as Fake User" in out and "Logged in to YouTube" in out


def test_login_without_site_can_choose_all(tmp_path, fake_client, monkeypatch):
    calls = []
    fake_login_all(monkeypatch, calls)
    answer_prompts(monkeypatch, "all")
    assert cli.main(["-l"], data_dir=tmp_path) == 0
    assert calls
    store = SessionStore.load(tmp_path)
    assert store.spotify is not None and store.youtube is not None


def test_login_all_keeps_youtube_when_spotify_fails(tmp_path, fake_client, monkeypatch, capsys):
    fake_login_all(monkeypatch, [], spotify=LoginCancelled("The browser was closed before the Spotify login finished."))
    store = SessionStore.load(tmp_path)
    store.offer_youtube_login = False
    store.save()
    assert cli.main(["-l", "all"], data_dir=tmp_path) == 0
    store = SessionStore.load(tmp_path)
    assert store.youtube == youtube_session()
    assert store.offer_youtube_login is True
    assert store.spotify is None
    out = " ".join(capsys.readouterr().out.split())
    assert "The Spotify login didn't work" in out and "spotarchive -l spotify" in out


def test_login_all_keeps_spotify_when_youtube_fails(tmp_path, fake_client, monkeypatch, capsys):
    fake_login_all(monkeypatch, [], youtube=LoginCancelled("The browser was closed before the YouTube login finished."))
    assert cli.main(["-l", "all"], data_dir=tmp_path) == 0
    store = SessionStore.load(tmp_path)
    assert store.spotify.display_name == "Fake User"
    assert store.youtube is None
    out = " ".join(capsys.readouterr().out.split())
    assert "The YouTube login didn't work" in out and "spotarchive -l youtube" in out


def test_login_all_keeps_youtube_when_the_spotify_profile_fails(tmp_path, fake_client, monkeypatch):
    fake_login_all(monkeypatch, [])
    fake_client._user_ok = False
    assert cli.main(["-l", "all"], data_dir=tmp_path) == 1
    store = SessionStore.load(tmp_path)
    assert store.youtube == youtube_session()
    assert store.spotify is not None


def test_login_all_fails_when_neither_works(tmp_path, monkeypatch, capsys):
    fake_login_all(
        monkeypatch, [],
        spotify=LoginCancelled("Spotify not finished."), youtube=LoginCancelled("YouTube not finished."),
    )
    assert cli.main(["-l", "all"], data_dir=tmp_path) == 1
    store = SessionStore.load(tmp_path)
    assert store.spotify is None and store.youtube is None
    out = " ".join(capsys.readouterr().out.split())
    assert "Spotify not finished." in out and "YouTube not finished." in out


def test_login_without_site_and_terminal_fails(tmp_path, capsys):
    assert cli.main(["-l"], data_dir=tmp_path) == 1
    assert "-l youtube" in " ".join(capsys.readouterr().out.split())


FAKE_COOKIES_TXT = ".youtube.com\tTRUE\t/\tTRUE\t4102444800\tSAPISID\tdummy-cookie\n"


def no_browser_logins(monkeypatch):
    monkeypatch.setattr(cli, "youtube_login", lambda *a, **kw: pytest.fail("should not open a browser"))
    monkeypatch.setattr(cli, "interactive_login", lambda *a, **kw: pytest.fail("should not open a browser"))


@pytest.mark.parametrize("argv", [["-l", "youtube"], ["-l"]])
def test_login_youtube_from_cookie_file(tmp_path, monkeypatch, capsys, argv):
    no_browser_logins(monkeypatch)
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(FAKE_COOKIES_TXT)
    store = SessionStore.load(tmp_path)
    store.offer_youtube_login = False
    store.save()
    assert cli.main([*argv, "--cookies", str(cookies)], data_dir=tmp_path) == 0
    store = SessionStore.load(tmp_path)
    assert [c["value"] for c in store.youtube.cookies] == ["dummy-cookie"]
    assert store.offer_youtube_login is True
    # The exported file still holds the login.
    assert "delete it" in " ".join(capsys.readouterr().out.split())


def test_cookie_file_without_youtube_login_fails(tmp_path, monkeypatch, capsys):
    no_browser_logins(monkeypatch)
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n")
    assert cli.main(["-l", "youtube", "--cookies", str(cookies)], data_dir=tmp_path) == 1
    assert "no YouTube login" in " ".join(capsys.readouterr().out.split())
    assert SessionStore.load(tmp_path).youtube is None


@pytest.mark.parametrize("argv", [["--cookies", "c.txt"], ["-l", "spotify", "--cookies", "c.txt"],
                                  ["-l", "all", "--cookies", "c.txt"], ["-f", "--cookies", "c.txt"]])
def test_cookies_needs_youtube_login(tmp_path, argv):
    with pytest.raises(SystemExit):
        cli.main(argv, data_dir=tmp_path)


def test_login_without_site_cancelled(tmp_path, monkeypatch):
    answer_prompts(monkeypatch, None)
    assert cli.main(["-l"], data_dir=tmp_path) == 130


def test_default_run_offers_youtube_login(logged_in, fake_client, fake_backend, monkeypatch):
    calls = []
    fake_youtube_login(monkeypatch, calls)
    choose(monkeypatch, ["p1"])
    # Logged in to both sites then: which one is asked next.
    questions = answer_prompts(monkeypatch, "yes", "spotify")
    assert cli.main([], data_dir=logged_in) == 0
    question, values, instruction = questions[0]
    assert values == ["yes", "no", "never"]
    assert "spotarchive -l youtube" in instruction
    assert questions[1][1] == ["youtube", "spotify", "all"]
    assert calls
    # The new login reaches the backend.
    assert fake_backend.youtube_login == youtube_session()


def test_default_run_declined_youtube_login_asks_again(logged_in, fake_client, monkeypatch, capsys):
    fake_youtube_login(monkeypatch, [])
    choose(monkeypatch, [])
    questions = answer_prompts(monkeypatch, "no", "no")
    cli.main([], data_dir=logged_in)
    assert "spotarchive -l youtube" in capsys.readouterr().out
    cli.main([], data_dir=logged_in)
    assert len(questions) == 2
    assert SessionStore.load(logged_in).youtube is None


def test_default_run_youtube_login_dont_ask_again(logged_in, fake_client, monkeypatch):
    fake_youtube_login(monkeypatch, [])
    choose(monkeypatch, [])
    questions = answer_prompts(monkeypatch, "never")
    cli.main([], data_dir=logged_in)
    assert SessionStore.load(logged_in).offer_youtube_login is False
    cli.main([], data_dir=logged_in)
    assert len(questions) == 1


def test_youtube_login_brings_the_offer_back(logged_in, monkeypatch):
    store = SessionStore.load(logged_in)
    store.offer_youtube_login = False
    store.save()
    fake_youtube_login(monkeypatch, [])
    cli.main(["-l", "youtube"], data_dir=logged_in)
    assert SessionStore.load(logged_in).offer_youtube_login is True


def test_default_run_doesnt_offer_when_logged_in(logged_in, fake_client, monkeypatch):
    store = SessionStore.load(logged_in)
    store.youtube = youtube_session()
    store.save()
    choose(monkeypatch, [])
    questions = answer_prompts(monkeypatch, "spotify")
    assert cli.main([], data_dir=logged_in) == 0
    # Only which site to use.
    assert [values for _, values, _ in questions] == [["youtube", "spotify", "all"]]


def test_default_run_offers_again_when_youtube_login_expired(logged_in, fake_client, monkeypatch, capsys):
    store = SessionStore.load(logged_in)
    store.youtube = youtube_session(expires=1000)
    store.save()
    choose(monkeypatch, [])
    questions = answer_prompts(monkeypatch, "no")
    cli.main([], data_dir=logged_in)
    assert len(questions) == 1
    assert "expired" in capsys.readouterr().out


def test_failed_youtube_login_doesnt_stop_the_run(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    from spotarchive.browser import LoginCancelled

    fake_youtube_login(monkeypatch, [], error=LoginCancelled("The browser was closed before the login finished."))
    choose(monkeypatch, ["p1"])
    answer_prompts(monkeypatch, "yes")
    assert cli.main([], data_dir=logged_in) == 0
    assert fake_backend.requested == ["Song A", "Song B"]
    assert fake_backend.youtube_login is None
    assert "continuing without it" in capsys.readouterr().out


def test_default_run_without_terminal_doesnt_offer(logged_in, fake_client, monkeypatch):
    monkeypatch.setattr(ui, "choose_one", lambda *a, **kw: pytest.fail("should not prompt"))
    choose(monkeypatch, [])
    assert cli.main([], data_dir=logged_in) == 0


def test_download_passes_youtube_login_to_backend(logged_in, fake_client, fake_backend, monkeypatch):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    store = SessionStore.load(logged_in)
    store.youtube = youtube_session()
    store.save()
    assert cli.main(["-d"], data_dir=logged_in) == 0
    assert fake_backend.youtube_login == youtube_session()


def test_download_with_expired_youtube_login_warns(logged_in, fake_client, fake_backend, monkeypatch, capsys):
    choose(monkeypatch, ["p1"])
    cli.main(["-f"], data_dir=logged_in)
    store = SessionStore.load(logged_in)
    store.youtube = youtube_session(expires=1000)
    store.save()
    assert cli.main(["-d"], data_dir=logged_in) == 0
    assert fake_backend.youtube_login is None
    assert "-l youtube" in " ".join(capsys.readouterr().out.split())
