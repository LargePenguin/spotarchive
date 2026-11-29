"""The configuration file, ``spotarchive.toml`` in the project folder.

Every setting is optional; a missing file means the defaults. The install
scripts copy ``spotarchive.example.toml`` (which lists every setting) into
place. See ``docs/configuration.md``.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from spotarchive.session import DEFAULT_DATA_DIR
from spotarchive.setlist import IMPORTS_FOLDER, contains, folder_in_data_dir
from spotarchive.sites import SITES, SPOTIFY, YOUTUBE

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

CONFIG_FILENAME = "spotarchive.toml"
# Where the metadata cleanup takes the tags from.
METADATA_SOURCES = ("backend", "setlist")

# Where each site's playlist folders go, in the data folder.
DEFAULT_SITE_DIRS = {SPOTIFY: Path("spotify"), YOUTUBE: Path("ytmusic")}
# The setting that holds each site's folder.
SITE_DIR_KEYS = {SPOTIFY: "spotify_dir", YOUTUBE: "yt_dir"}

_TOP_LEVEL = {"data_dir", "import_dir", *SITE_DIR_KEYS.values(), "login", "download", "metadata", "backends"}


class ConfigError(Exception):
    """The configuration file exists but can't be used."""


@dataclass
class Config:
    # The file the settings came from; None when the defaults are used.
    path: Path | None = None
    # Relative paths are relative to the current directory.
    data_dir: Path = DEFAULT_DATA_DIR
    # Where imported links go; a relative path is relative to data_dir.
    import_dir: Path = Path(IMPORTS_FOLDER)
    # Where each site's playlist folders go; a relative path is relative to data_dir.
    site_dirs: dict[str, Path] = field(default_factory=lambda: dict(DEFAULT_SITE_DIRS))
    # Browser for the login window; "" = first of Chrome, Edge, bundled Chromium.
    login_browser: str = ""
    backend: str = "somedl"
    # Backend tried for the songs the main one can't download; "" = none.
    fallback: str = "ytdlp"
    # Songs downloaded at once; 0 means half of the CPU's threads.
    threads: int = 0
    metadata_source: str = "backend"
    # Backend name -> keyword arguments for its constructor.
    backend_options: dict[str, dict] = field(default_factory=dict)

    def download_threads(self) -> int:
        return self.threads or default_threads()

    def imports_path(self, data_dir: Path) -> Path:
        """The folder imported links go to, for the data folder *data_dir*."""
        # Joining an absolute path replaces data_dir.
        return data_dir / self.import_dir

    def site_path(self, site: str, data_dir: Path) -> Path:
        """The folder *site*'s playlist folders go to, for the data folder *data_dir*."""
        return data_dir / self.site_dirs[site]

    def options_for(self, backend: str) -> dict:
        # An empty string means "use the backend's default".
        return {k: v for k, v in self.backend_options.get(backend, {}).items() if v != ""}


def default_threads() -> int:
    """Half of the threads this computer's CPU runs at once, at least one."""
    return max(1, (os.cpu_count() or 1) // 2)


def default_path() -> Path:
    """``spotarchive.toml`` in the project folder, or the current directory when not run from a clone."""
    project = Path(__file__).resolve().parents[2]
    if (project / "pyproject.toml").is_file():
        return project / CONFIG_FILENAME
    return Path(CONFIG_FILENAME)


def load(path: Path | None = None) -> Config:
    """Read the configuration; *path* must exist when given, the default one may be missing."""
    if path is None:
        path = default_path()
        if not path.is_file():
            return Config()
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Can't read the configuration file {path}: {exc}") from exc
    return parse(raw, Path(path))


def parse(raw: dict, path: Path) -> Config:
    def fail(message: str) -> ConfigError:
        return ConfigError(f"{path}: {message}")

    def table(value, name: str, allowed: set[str] | None = None) -> dict:
        if not isinstance(value, dict):
            raise fail(f"{name} must be a table ([{name}])")
        unknown = sorted(set(value) - allowed) if allowed is not None else []
        if unknown:
            raise fail(f"unknown setting {unknown[0]!r} in {name}")
        return value

    def text(value, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise fail(f"{name} must be a non-empty string")
        return value.strip()

    raw = table(raw, "the file", _TOP_LEVEL)
    config = Config(path=path)
    if "data_dir" in raw:
        config.data_dir = Path(text(raw["data_dir"], "data_dir")).expanduser()
    if "import_dir" in raw:
        config.import_dir = Path(text(raw["import_dir"], "import_dir")).expanduser()
    for site, key in SITE_DIR_KEYS.items():
        if key in raw:
            config.site_dirs[site] = Path(text(raw[key], key)).expanduser()
    data_dir = config.data_dir
    imports = config.imports_path(data_dir)
    if folder_in_data_dir(data_dir, imports) == "":
        raise fail("import_dir can't be data_dir or a folder that contains it")
    for i, site in enumerate(SITES):
        key, folder = SITE_DIR_KEYS[site], config.site_path(site, data_dir)
        # session.json, the logs and the login profiles stay in the data folder.
        if folder_in_data_dir(data_dir, folder) == "":
            raise fail(f"{key} can't be data_dir or a folder that contains it")
        for other in SITES[:i]:
            other_folder = config.site_path(other, data_dir)
            if contains(folder, other_folder) or contains(other_folder, folder):
                raise fail(f"{key} and {SITE_DIR_KEYS[other]} must be separate folders, neither inside the other")
        # An import folder inside a site's folder is kept free of playlists; one around it can't be.
        if contains(imports, folder):
            raise fail(f"import_dir can't be {key} or a folder that contains it")
    login = table(raw.get("login", {}), "login", {"browser"})
    if "browser" in login:
        if not isinstance(login["browser"], str):
            raise fail("login.browser must be a string")
        browser = login["browser"].strip().lower()
        if browser:
            from spotarchive.browser import NAMED_BROWSERS, canonical_browser

            key = canonical_browser(browser)
            if key is None:
                names = ", ".join(map(repr, NAMED_BROWSERS))
                raise fail(f"login.browser must be one of {names} (or empty), not {browser!r}")
            browser = key
        config.login_browser = browser
    download = table(raw.get("download", {}), "download", {"backend", "fallback", "threads"})
    if "backend" in download:
        config.backend = text(download["backend"], "download.backend")
    if "fallback" in download:
        if not isinstance(download["fallback"], str):
            raise fail("download.fallback must be a string (empty: no fallback)")
        config.fallback = download["fallback"].strip()
        if config.fallback == config.backend:
            raise fail(f"download.fallback must be another backend than download.backend ({config.backend!r}), "
                       'or "" for none')
    elif config.fallback == config.backend:
        # The main backend was set to the default fallback: no fallback.
        config.fallback = ""
    if "threads" in download:
        threads = download["threads"]
        # bool is an int in Python, but `threads = true` is a mistake.
        if isinstance(threads, bool) or not isinstance(threads, int) or threads < 0:
            raise fail("download.threads must be a whole number: 0 (half of the CPU threads) or more")
        config.threads = threads
    metadata = table(raw.get("metadata", {}), "metadata", {"source"})
    if "source" in metadata:
        source = text(metadata["source"], "metadata.source")
        if source not in METADATA_SOURCES:
            raise fail(f"metadata.source must be one of {', '.join(map(repr, METADATA_SOURCES))}, not {source!r}")
        config.metadata_source = source
    backends = table(raw.get("backends", {}), "backends")
    config.backend_options = {name: dict(table(options, f"backends.{name}")) for name, options in backends.items()}
    return config
