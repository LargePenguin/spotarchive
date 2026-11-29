from pathlib import Path

import pytest

from spotarchive import config
from spotarchive.backends import get_backend
from spotarchive.backends.somedl import SomeDLBackend
from spotarchive.backends.ytdlp import YtDlpBackend
from spotarchive.config import Config, ConfigError

# Before the autouse fixture in conftest.py pins it to 1.
DEFAULT_THREADS = config.default_threads
EXAMPLE = Path(__file__).resolve().parents[1] / "spotarchive.example.toml"


def write(tmp_path, text):
    path = tmp_path / "spotarchive.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_missing_default_file_means_defaults():
    settings = config.load()
    assert settings == Config()
    assert (settings.data_dir, settings.backend, settings.metadata_source) == (Path("data"), "somedl", "backend")


def test_missing_explicit_file_is_an_error(tmp_path):
    with pytest.raises(ConfigError, match="Can't read"):
        config.load(tmp_path / "nope.toml")


def test_example_file_matches_the_defaults():
    settings = config.load(EXAMPLE)
    assert (settings.data_dir, settings.backend, settings.metadata_source, settings.threads) == (
        Config.data_dir, Config.backend, Config.metadata_source, Config.threads)
    assert settings.fallback == Config.fallback
    assert settings.import_dir == Config().import_dir
    backend = get_backend(settings.backend, **settings.options_for(settings.backend))
    default = SomeDLBackend()
    assert vars(backend) == vars(default)
    fallback = get_backend(settings.fallback, **settings.options_for(settings.fallback))
    assert vars(fallback) == vars(YtDlpBackend())


def test_reads_every_setting(tmp_path):
    settings = config.load(write(tmp_path, """
data_dir = "~/music"
[download]
backend = "somedl"
[metadata]
source = "setlist"
[backends.somedl]
executable = ""
audio_format = "opus"
flat = false
extra_args = ["--sleep", "5"]
"""))
    assert settings.data_dir == Path("~/music").expanduser()
    assert settings.metadata_source == "setlist"
    assert settings.options_for("somedl") == {"audio_format": "opus", "flat": False, "extra_args": ["--sleep", "5"]}
    assert settings.options_for("other") == {}


@pytest.mark.parametrize("text, message", [
    ("data_dir = [", "Can't read"),
    ("dta_dir = 'x'", "unknown setting 'dta_dir'"),
    ("data_dir = ''", "data_dir must be a non-empty string"),
    ("[metadata]\nsource = 'spotify'", "metadata.source must be one of"),
    ("[metadata]\nsorce = 'setlist'", "unknown setting 'sorce' in metadata"),
    ("download = 'somedl'", "download must be a table"),
    ("[download]\nthreads = -1", "download.threads must be a whole number"),
    ("[download]\nthreads = 'four'", "download.threads must be a whole number"),
    ("[download]\nthreads = true", "download.threads must be a whole number"),
    ("[backends]\nsomedl = 1", "backends.somedl must be a table"),
    ("[download]\nfallback = 1", "download.fallback must be a string"),
    ("[download]\nfallback = 'somedl'", "download.fallback must be another backend"),
])
def test_bad_files(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        config.load(write(tmp_path, text))


def test_threads_default_to_half_the_cpu(monkeypatch):
    monkeypatch.setattr(config, "default_threads", DEFAULT_THREADS)
    monkeypatch.setattr(config.os, "cpu_count", lambda: 8)
    assert Config().download_threads() == 4
    monkeypatch.setattr(config.os, "cpu_count", lambda: 1)
    assert Config().download_threads() == 1
    monkeypatch.setattr(config.os, "cpu_count", lambda: None)
    assert Config().download_threads() == 1


def test_threads_setting(tmp_path):
    settings = config.load(write(tmp_path, "[download]\nthreads = 3\n"))
    assert settings.threads == 3 and settings.download_threads() == 3


def test_login_browser(tmp_path):
    path = tmp_path / "spotarchive.toml"
    path.write_text('[login]\nbrowser = " Brave "\n')
    assert config.load(path).login_browser == "brave"
    path.write_text('[login]\nbrowser = "msedge"\n')
    assert config.load(path).login_browser == "edge"
    path.write_text('[login]\nbrowser = ""\n')
    assert config.load(path).login_browser == ""


def test_login_browser_unknown(tmp_path):
    path = tmp_path / "spotarchive.toml"
    path.write_text('[login]\nbrowser = "firefox"\n')
    with pytest.raises(ConfigError, match="login.browser"):
        config.load(path)


def test_fallback(tmp_path):
    assert config.load(write(tmp_path, "[download]\nfallback = ''")).fallback == ""
    settings = config.load(write(tmp_path, "[download]\nbackend = 'ytdlp'\nfallback = 'somedl'"))
    assert (settings.backend, settings.fallback) == ("ytdlp", "somedl")
    # Only the backend set to the default fallback: no fallback, not an error.
    assert config.load(write(tmp_path, "[download]\nbackend = 'ytdlp'")).fallback == ""


def test_import_dir(tmp_path):
    data = tmp_path / "data"
    assert Config().imports_path(data) == data / "imports"
    settings = config.load(write(tmp_path, 'import_dir = "music/links"'))
    assert settings.imports_path(data) == data / "music" / "links"
    outside = tmp_path / "elsewhere"
    settings = config.load(write(tmp_path, f'import_dir = "{outside.as_posix()}"'))
    assert settings.imports_path(data) == outside
    settings = config.load(write(tmp_path, 'import_dir = "~/links"'))
    assert settings.imports_path(data) == Path("~/links").expanduser()


@pytest.mark.parametrize("import_dir", [".", "..", "imports/.."])
def test_import_dir_cant_be_or_hold_the_data_folder(tmp_path, import_dir):
    with pytest.raises(ConfigError, match="import_dir can't be data_dir"):
        config.load(write(tmp_path, f'import_dir = "{import_dir}"'))


def test_empty_import_dir(tmp_path):
    with pytest.raises(ConfigError, match="import_dir must be a non-empty string"):
        config.load(write(tmp_path, 'import_dir = ""'))


def test_site_dirs_default_to_folders_in_the_data_folder(tmp_path):
    settings = config.load(write(tmp_path, ""))
    data = Path("data")
    assert settings.site_path("spotify", data) == data / "spotify"
    assert settings.site_path("youtube", data) == data / "ytmusic"
    assert config.load(EXAMPLE).site_dirs == Config().site_dirs


def test_site_dirs(tmp_path):
    outside = tmp_path / "elsewhere"
    settings = config.load(write(tmp_path, f'spotify_dir = "music/sp"\nyt_dir = "{outside.as_posix()}"'))
    data = Path("data")
    assert settings.site_path("spotify", data) == data / "music" / "sp"
    assert settings.site_path("youtube", data) == outside


@pytest.mark.parametrize("text, message", [
    ('spotify_dir = "."', "spotify_dir can't be data_dir"),
    ('yt_dir = ".."', "yt_dir can't be data_dir"),
    ('spotify_dir = "music"\nyt_dir = "music"', "must be separate folders"),
    ('spotify_dir = "music"\nyt_dir = "music/yt"', "must be separate folders"),
    ('spotify_dir = "music/sp"\nyt_dir = "music"', "must be separate folders"),
    ('import_dir = "spotify"', "import_dir can't be spotify_dir"),
    ('yt_dir = "links/yt"\nimport_dir = "links"', "import_dir can't be yt_dir"),
    ('yt_dir = ""', "yt_dir must be a non-empty string"),
])
def test_bad_site_dirs(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        config.load(write(tmp_path, text))


def test_import_dir_may_be_inside_a_site_folder(tmp_path):
    settings = config.load(write(tmp_path, 'import_dir = "spotify/links"'))
    assert settings.import_dir == Path("spotify/links")
