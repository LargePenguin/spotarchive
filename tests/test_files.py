import builtins
import os

import pytest
from conftest import SILENT_MP3
from mutagen import MutagenError

from spotarchive import files
from spotarchive.backends.util import move_into
from spotarchive.tags import write_tags


@pytest.fixture(autouse=True)
def windows_retries(monkeypatch):
    monkeypatch.setattr(files, "RETRIES", True)
    monkeypatch.setattr(files, "RETRY_DELAYS", (0, 0))


def denied(times, then, error=lambda: PermissionError(13, "Access is denied")):
    """*then*, after failing *times* times; also returns the list of calls."""
    calls = []

    def operation(*args, **kwargs):
        calls.append(args)
        if len(calls) <= times:
            raise error()
        return then(*args, **kwargs)

    return operation, calls


def test_retries_until_access_is_granted():
    operation, calls = denied(2, lambda: "done")
    assert files.retry_locked(operation) == "done"
    assert len(calls) == 3


def test_gives_up_with_the_last_error():
    operation, calls = denied(9, lambda: None)
    with pytest.raises(PermissionError):
        files.retry_locked(operation)
    assert len(calls) == 3


def test_other_errors_are_not_retried():
    operation, calls = denied(9, lambda: None, lambda: FileNotFoundError("gone"))
    with pytest.raises(FileNotFoundError):
        files.retry_locked(operation)
    assert len(calls) == 1


def test_no_retries_outside_windows(monkeypatch):
    monkeypatch.setattr(files, "RETRIES", False)
    operation, calls = denied(1, lambda: None)
    with pytest.raises(PermissionError):
        files.retry_locked(operation)
    assert len(calls) == 1


def test_mutagen_wrapped_errors_count():
    def wrapped():
        error = MutagenError("denied")
        error.__cause__ = PermissionError(13, "Permission denied")
        return error

    operation, calls = denied(1, lambda: "done", wrapped)
    assert files.retry_locked(operation) == "done"


def test_move_waits_for_a_locked_target(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    song = staging / "Fake Artist - Song.mp3"
    song.write_bytes(SILENT_MP3)
    replace, calls = denied(1, os.replace)
    monkeypatch.setattr(os, "replace", replace)
    assert move_into(staging, tmp_path, [song]) == [tmp_path / song.name]
    assert len(calls) == 2


def test_tagging_waits_for_a_locked_file(tmp_path, monkeypatch):
    song = tmp_path / "song.mp3"
    song.write_bytes(SILENT_MP3)
    real_open = builtins.open
    failures = []

    def locked_open(file, mode="r", *args, **kwargs):
        if str(file) == str(song) and mode == "rb+" and not failures:
            failures.append(file)
            raise PermissionError(13, "Permission denied")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", locked_open)
    assert write_tags(song, {"title": ["Song"]})
    assert failures
