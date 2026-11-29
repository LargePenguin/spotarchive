"""The music sites playlists are fetched from."""

from __future__ import annotations

SPOTIFY = "spotify"
YOUTUBE = "youtube"
# In the order they're fetched, downloaded and tagged.
SITES = (SPOTIFY, YOUTUBE)
# Every site the user is logged in to.
ALL = "all"

LABELS = {SPOTIFY: "Spotify", YOUTUBE: "YouTube Music"}
# What `-f SITE`, `-d SITE` and `-m SITE` accept.
_NAMES = {
    "spotify": SPOTIFY,
    "youtube": YOUTUBE,
    "ytmusic": YOUTUBE,
    "youtube-music": YOUTUBE,
    "all": ALL,
}
SITE_ARGUMENTS = ("spotify", "youtube", "all")


def parse_site(value: str | None) -> str | None:
    """``"YouTube"`` -> ``"youtube"``; ``None`` when *value* isn't a site name."""
    if not isinstance(value, str):
        return None
    return _NAMES.get(value.strip().casefold())


def label(site: str) -> str:
    return LABELS[site]
