"""Rebuild ``setlist.csv`` files for the selected playlists of a site."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from spotarchive.session import PlaylistState, SessionStore
from spotarchive.setlist import (
    IMPORTS_FOLDER,
    assign_folders,
    folder_in_data_dir,
    prepare_folder,
    write_setlist,
)
from spotarchive.sites import SPOTIFY
from spotarchive.spotify.client import ProgressCallback, SpotifyApiError
from spotarchive.spotify.models import Playlist, Track
from spotarchive.youtube.client import YouTubeApiError

# What fetching one playlist may fail with, without stopping the others.
FETCH_ERRORS = (SpotifyApiError, YouTubeApiError)


class PlaylistClient(Protocol):
    """What fetching needs from a site's client (Spotify's or YouTube Music's)."""

    def playlists(self) -> list[Playlist]: ...

    def playlist_tracks(self, playlist: Playlist, on_progress: ProgressCallback | None = None) -> list[Track]: ...


@dataclass
class FetchResult:
    playlist: Playlist
    folder: Path | None = None
    track_count: int = 0
    error: str | None = None


def update_selection(store: SessionStore, playlists: list[Playlist], selected_ids: list[str],
                     site: str = SPOTIFY) -> list[str]:
    """Record the selection for every listed playlist of *site*.

    Returns the names of previously selected playlists that are no longer in
    the user's library; they are dropped from the session.
    """
    states = store.playlists_of(site)
    listed = {p.id for p in playlists}
    missing = [s.name for pid, s in states.items() if s.selected and pid not in listed]
    chosen = set(selected_ids)
    store.set_playlists(site, {
        p.id: PlaylistState(
            name=p.name,
            selected=p.id in chosen,
            folder=states[p.id].folder if p.id in states else None,
        )
        for p in playlists
    })
    return missing


def fetch_setlists(
    client: PlaylistClient,
    store: SessionStore,
    data_dir: Path,
    playlists: list[Playlist],
    progress_for: Callable[[Playlist], ProgressCallback | None] = lambda p: None,
    import_root: Path | None = None,
    site: str = SPOTIFY,
) -> list[FetchResult]:
    """Write a ``setlist.csv`` for each playlist in *playlists* of *site*.

    *data_dir* is the folder that holds the site's playlist folders. A
    failure on one playlist is reported in its result and doesn't stop the
    others. The session is saved after each playlist so folder moves are
    never forgotten. If *import_root*, the folder imported links go to
    (default: ``imports``), is in *data_dir*, no playlist gets the folder there
    that is or holds it; one already in it is moved out, even when it isn't
    being fetched.
    """
    states = store.playlists_of(site)
    top = folder_in_data_dir(data_dir, import_root or data_dir / IMPORTS_FOLDER)
    kept_free = {top} if top else set()
    fetching = {p.id for p in playlists}
    evicted = {
        pid: state for pid, state in states.items()
        if pid not in fetching and (state.folder or "").casefold() in {n.casefold() for n in kept_free}
    }
    folders = assign_folders(
        {**{p.id: p.name for p in playlists}, **{pid: s.name for pid, s in evicted.items()}},
        {pid: state.folder for pid, state in states.items()},
        # Folders of playlists not being fetched now still hold their files.
        reserved=kept_free | {
            s.folder for pid, s in states.items()
            if s.folder and pid not in fetching and pid not in evicted
        },
    )
    for pid, state in evicted.items():
        if (data_dir / state.folder).is_dir():
            prepare_folder(data_dir, folders[pid], state.folder)
        state.folder = folders[pid]
        store.save()
    results = []
    for playlist in playlists:
        try:
            tracks = client.playlist_tracks(playlist, progress_for(playlist))
        except FETCH_ERRORS as exc:
            results.append(FetchResult(playlist, error=str(exc)))
            continue
        state = states.setdefault(playlist.id, PlaylistState(name=playlist.name, selected=True))
        folder = prepare_folder(data_dir, folders[playlist.id], state.folder)
        write_setlist(folder, tracks)
        state.folder = folder.name
        store.save()
        results.append(FetchResult(playlist, folder=folder, track_count=len(tracks)))
    return results
