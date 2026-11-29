"""YouTube Music playlists next to Spotify's, and choosing the site to work on."""

import pytest

from conftest import FakeBackend
from spotarchive import cli, ui
from spotarchive.session import PlaylistState, SessionStore
from spotarchive.setlist import read_setlist
from spotarchive.sites import parse_site
from spotarchive.spotify.auth import LoginCancelled
from spotarchive.spotify.models import Playlist, Track
from spotarchive.youtube.client import YouTubeApiError
from test_cli import (  # noqa: F401 (fixtures)
    FakeClient,
    answer_prompts,
    fake_backend,
    fake_client,
    fake_login,
    fake_login_all,
    fake_youtube_login,
    logged_in,
    youtube_session,
)

YT_PLAYLISTS = [Playlist("LM", "Liked Music", total=1), Playlist("PL1", "Road Trip", total=1)]
YT_TRACKS = {
    "LM": [Track("Liked Song", ["Fake Artist"], youtube_url="https://music.youtube.com/watch?v=dummy1")],
    "PL1": [Track("Song Y", ["Fake Artist"], youtube_url="https://music.youtube.com/watch?v=dummy2")],
}


@pytest.fixture
def fake_youtube(monkeypatch):
    client = FakeClient(YT_PLAYLISTS, YT_TRACKS)
    monkeypatch.setattr(cli, "make_youtube_client", lambda store: client)
    return client


@pytest.fixture
def both(logged_in):
    store = SessionStore.load(logged_in)
    store.youtube = youtube_session()
    store.save()
    return logged_in


def choose_per_site(monkeypatch, spotify, youtube):
    sites = []

    def fake_choose(playlists, preselected, site=""):
        sites.append(site)
        return youtube if site == "YouTube Music" else spotify

    monkeypatch.setattr(ui, "choose_playlists", fake_choose)
    return sites


def fetch_both(both, monkeypatch):
    choose_per_site(monkeypatch, ["p1"], ["PL1"])
    assert cli.main(["-f", "all"], data_dir=both) == 0


@pytest.mark.parametrize("value, site", [
    ("spotify", "spotify"), ("Spotify", "spotify"), ("youtube", "youtube"), ("ytmusic", "youtube"),
    ("all", "all"), ("ALL", "all"), ("https://example.com", None), ("", None), (None, None),
])
def test_parse_site(value, site):
    assert parse_site(value) == site


# --- fetching


def test_fetch_asks_which_site_when_logged_in_to_both(both, fake_client, fake_youtube, monkeypatch):
    sites = choose_per_site(monkeypatch, ["p1"], ["PL1"])
    questions = answer_prompts(monkeypatch, "youtube")
    assert cli.main(["-f"], data_dir=both) == 0

    assert [values for _, values, _ in questions] == [["youtube", "spotify", "all"]]
    assert sites == ["YouTube Music"]
    [row] = read_setlist(both / "ytmusic" / "Road Trip")
    assert (row["name"], row["youtube_url"], row["spotify_url"]) == (
        "Song Y", "https://music.youtube.com/watch?v=dummy2", "")
    store = SessionStore.load(both)
    assert store.selected_ids("youtube") == ["PL1"]
    assert store.youtube_playlists["PL1"].folder == "Road Trip"
    assert store.playlists == {}
    assert not (both / "spotify").exists()


def test_fetch_all_sites(both, fake_client, fake_youtube, monkeypatch):
    choose_per_site(monkeypatch, ["p1"], ["LM", "PL1"])
    questions = answer_prompts(monkeypatch, "all")
    assert cli.main(["-f"], data_dir=both) == 0
    assert len(questions) == 1
    assert (both / "spotify" / "Road Trip" / "setlist.csv").exists()
    # The same name on the other site: a folder of its own.
    assert (both / "ytmusic" / "Road Trip" / "setlist.csv").exists()
    assert (both / "ytmusic" / "Liked Music" / "setlist.csv").exists()


@pytest.mark.parametrize("argv, fetched", [
    (["-f", "youtube"], {"ytmusic"}),
    (["-f", "YouTube"], {"ytmusic"}),
    (["-f", "spotify"], {"spotify"}),
    (["-f", "all"], {"spotify", "ytmusic"}),
    (["--fetch", "all"], {"spotify", "ytmusic"}),
])
def test_a_site_after_fetch_skips_the_question(both, fake_client, fake_youtube, monkeypatch, argv, fetched):
    choose_per_site(monkeypatch, ["p1"], ["PL1"])
    answer_prompts(monkeypatch)  # Any question would fail.
    assert cli.main(argv, data_dir=both) == 0
    assert {p.name for p in both.iterdir() if p.is_dir()} == fetched


def test_site_folders_come_from_the_config(both, fake_client, fake_youtube, monkeypatch, tmp_path):
    path = tmp_path / "custom.toml"
    path.write_text('spotify_dir = "music/sp"\nyt_dir = "music/yt"\n', encoding="utf-8")
    choose_per_site(monkeypatch, ["p1"], ["PL1"])
    assert cli.main(["-f", "all", "-c", str(path)], data_dir=both) == 0
    assert (both / "music" / "sp" / "Road Trip" / "setlist.csv").exists()
    assert (both / "music" / "yt" / "Road Trip" / "setlist.csv").exists()
    assert cli.main(["-d", "youtube", "-c", str(path)], data_dir=both) == 0
    assert (both / "music" / "yt" / "Road Trip" / "YT Fake Artist - Song Y.mp3").is_file()


def test_no_question_when_logged_in_to_one_site(logged_in, fake_client, monkeypatch):
    choose_per_site(monkeypatch, ["p1"], [])
    answer_prompts(monkeypatch)
    assert cli.main(["-f"], data_dir=logged_in) == 0
    assert (logged_in / "spotify" / "Road Trip" / "setlist.csv").exists()


def test_an_expired_youtube_login_doesnt_count(logged_in, fake_client, monkeypatch, capsys):
    store = SessionStore.load(logged_in)
    store.youtube = youtube_session(expires=1000)
    store.save()
    choose_per_site(monkeypatch, ["p1"], [])
    answer_prompts(monkeypatch)
    assert cli.main(["-f"], data_dir=logged_in) == 0
    assert cli.main(["-f", "youtube"], data_dir=logged_in) == 1
    assert "expired" in capsys.readouterr().out


def test_fetch_youtube_needs_the_youtube_login(logged_in, fake_youtube, capsys):
    assert cli.main(["-f", "youtube"], data_dir=logged_in) == 1
    assert "spotarchive -l youtube" in " ".join(capsys.readouterr().out.split())


def test_fetch_spotify_needs_the_spotify_login(tmp_path, capsys):
    store = SessionStore.load(tmp_path)
    store.youtube = youtube_session()
    store.save()
    assert cli.main(["-f", "spotify"], data_dir=tmp_path) == 1
    assert "--login spotify" in capsys.readouterr().out


def test_without_a_terminal_every_site_is_used(both, fake_client, fake_youtube, monkeypatch, capsys):
    choose_per_site(monkeypatch, ["p1"], ["PL1"])
    monkeypatch.setattr(ui, "can_prompt", lambda: False)
    assert cli.main(["-f"], data_dir=both) == 0
    assert (both / "spotify" / "Road Trip").is_dir() and (both / "ytmusic" / "Road Trip").is_dir()
    assert "Using Spotify and YouTube Music" in " ".join(capsys.readouterr().out.split())


def test_a_failing_site_doesnt_stop_the_other(both, fake_client, fake_youtube, monkeypatch, capsys):
    def broken():
        raise YouTubeApiError("YouTube Music refused to list your playlists")
    fake_youtube.playlists = broken
    choose_per_site(monkeypatch, ["p1"], ["PL1"])
    assert cli.main(["-f", "all"], data_dir=both) == 1
    assert (both / "spotify" / "Road Trip" / "setlist.csv").exists()
    out = " ".join(capsys.readouterr().out.split())
    assert "YouTube Music: YouTube Music refused" in out
    assert "YouTube Music couldn't be fetched." in out


def test_a_failing_site_alone_is_an_error(both, fake_youtube, monkeypatch, capsys):
    def broken():
        raise YouTubeApiError("YouTube Music refused to list your playlists")
    fake_youtube.playlists = broken
    assert cli.main(["-f", "youtube"], data_dir=both) == 1
    assert "refused" in capsys.readouterr().out


def test_noselect_skips_a_site_without_a_previous_selection(both, fake_client, fake_youtube, monkeypatch, capsys):
    choose_per_site(monkeypatch, ["p1"], [])
    cli.main(["-f", "spotify"], data_dir=both)
    monkeypatch.setattr(ui, "choose_playlists", lambda *a, **kw: pytest.fail("should not prompt"))
    assert cli.main(["-fn", "all"], data_dir=both) == 0
    assert "No previous playlist selection for YouTube Music" in " ".join(capsys.readouterr().out.split())
    assert cli.main(["-fn", "youtube"], data_dir=both) == 1


# --- downloading and tagging


@pytest.mark.parametrize("argv, answer, downloaded", [
    (["-d"], "youtube", ["Song Y"]),
    (["-d"], "spotify", ["Song A", "Song B"]),
    (["-d"], "all", ["Song A", "Song B", "Song Y"]),
    (["-d", "youtube"], None, ["Song Y"]),
    (["-d", "all"], None, ["Song A", "Song B", "Song Y"]),
])
def test_download_asks_or_takes_the_site(both, fake_client, fake_youtube, fake_backend, monkeypatch, argv, answer,
                                         downloaded):
    fetch_both(both, monkeypatch)
    questions = answer_prompts(monkeypatch, *([answer] if answer else []))
    assert cli.main(argv, data_dir=both) == 0
    assert len(questions) == (1 if answer else 0)
    assert sorted(fake_backend.requested) == downloaded
    if "Song Y" in downloaded:
        assert (both / "ytmusic" / "Road Trip" / "YT Fake Artist - Song Y.mp3").is_file()


def test_download_hands_over_the_youtube_music_link(both, fake_client, fake_youtube, monkeypatch):
    fetch_both(both, monkeypatch)
    songs = []

    class Recording(FakeBackend):
        def download(self, song, folder, events=None):
            songs.append(song)
            return super().download(song, folder, events)

    backend = Recording()
    monkeypatch.setattr(cli, "make_backend", lambda settings: backend)
    assert cli.main(["-d", "youtube"], data_dir=both) == 0
    assert [s.youtube_url for s in songs] == ["https://music.youtube.com/watch?v=dummy2"]
    assert songs[0].key == "https://music.youtube.com/watch?v=dummy2"


def test_download_and_meta_ask_once(both, fake_client, fake_youtube, monkeypatch, capsys):
    fetch_both(both, monkeypatch)
    capsys.readouterr()
    questions = answer_prompts(monkeypatch, "all")
    assert cli.main(["-dm"], data_dir=both) == 0
    assert len(questions) == 1
    out = " ".join(capsys.readouterr().out.split())
    # Playlists of both sites: their names say which.
    assert "Road Trip (YouTube Music): 1 downloaded" in out
    assert "Road Trip (Spotify): 2 downloaded" in out


def test_meta_takes_the_site(both, fake_client, fake_youtube, monkeypatch, capsys):
    fetch_both(both, monkeypatch)
    answer_prompts(monkeypatch)
    assert cli.main(["-d", "all"], data_dir=both) == 0
    capsys.readouterr()
    assert cli.main(["-m", "youtube"], data_dir=both) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Road Trip: 1 fixed" in out or "Road Trip: 0 fixed, 1 already fine" in out
    assert "Spotify" not in out


def test_download_without_any_login_uses_every_site(tmp_path, fake_backend):
    store = SessionStore.load(tmp_path)
    store.youtube_playlists["PL1"] = PlaylistState("Road Trip", selected=True, folder="Road Trip")
    store.save()
    folder = tmp_path / "ytmusic" / "Road Trip"
    folder.mkdir(parents=True)
    (folder / "setlist.csv").write_text("name,artist\nSong Y,Fake Artist\n", encoding="utf-8")
    assert cli.main(["-d"], data_dir=tmp_path) == 0
    assert fake_backend.requested == ["Song Y"]


def test_download_of_a_site_with_nothing_fetched(both, capsys):
    assert cli.main(["-d", "youtube"], data_dir=both) == 1
    assert "spotarchive --fetch youtube" in " ".join(capsys.readouterr().out.split())


# --- plain runs


def test_default_run_asks_for_the_site_after_logging_in(tmp_path, fake_client, fake_youtube, fake_backend,
                                                         monkeypatch):
    calls = []
    fake_login_all(monkeypatch, calls)
    choose_per_site(monkeypatch, ["p1"], ["PL1"])
    questions = answer_prompts(monkeypatch, "all", "youtube")
    assert cli.main([], data_dir=tmp_path) == 0
    # Which sites to log in to (both at once, no extra YouTube offer), then which site to use.
    assert calls == ["browser-profile-youtube"]
    assert [values for _, values, _ in questions] == [["spotify", "youtube", "all"], ["youtube", "spotify", "all"]]
    assert fake_backend.requested == ["Song Y"]


def test_default_run_without_any_login_can_log_in_to_youtube_only(tmp_path, fake_youtube, fake_backend,
                                                                   monkeypatch):
    calls = []
    fake_youtube_login(monkeypatch, calls)
    monkeypatch.setattr(cli, "interactive_login", lambda *a, **kw: pytest.fail("should not log in to Spotify"))
    choose_per_site(monkeypatch, [], ["PL1"])
    questions = answer_prompts(monkeypatch, "youtube")
    assert cli.main([], data_dir=tmp_path) == 0
    assert calls == ["browser-profile-youtube"]
    assert len(questions) == 1
    assert fake_backend.requested == ["Song Y"]


def test_default_run_keeps_the_login_that_worked(tmp_path, fake_client, fake_youtube, fake_backend, monkeypatch,
                                                 capsys):
    fake_login_all(monkeypatch, [], spotify=LoginCancelled("The browser was closed before the Spotify login finished."))
    choose_per_site(monkeypatch, [], ["PL1"])
    # Only YouTube is logged in afterwards, so the site isn't asked.
    questions = answer_prompts(monkeypatch, "all")
    assert cli.main([], data_dir=tmp_path) == 0
    assert len(questions) == 1
    assert fake_backend.requested == ["Song Y"]
    assert "The Spotify login didn't work" in capsys.readouterr().out


def test_default_run_with_only_a_youtube_login(tmp_path, fake_youtube, fake_backend, monkeypatch, capsys):
    store = SessionStore.load(tmp_path)
    store.youtube = youtube_session()
    store.save()
    monkeypatch.setattr(cli, "interactive_login", lambda *a, **kw: pytest.fail("should not log in to Spotify"))
    choose_per_site(monkeypatch, [], ["PL1"])
    answer_prompts(monkeypatch)
    assert cli.main([], data_dir=tmp_path) == 0
    assert fake_backend.requested == ["Song Y"]
    assert "spotarchive -l spotify" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("argv", [
    ["youtube"],
    ["-l", "spotify", "all"],
    ["-u", "youtube"],
    ["-o", "Fake Artist - Song A", "https://example.com/v", "youtube"],
    ["-f", "nowhere"],
    ["-m", "nowhere"],
])
def test_site_argument_needs_fetch_download_or_meta(tmp_path, argv):
    with pytest.raises(SystemExit):
        cli.main(argv, data_dir=tmp_path)
