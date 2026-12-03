"""File operations that wait out Windows' passing "access denied".

Windows refuses to move, replace or open a file while another program holds it:
a virus scanner or the search indexer looking at a file that was just written,
a sync client, a media library that picks up new songs, or another download
thread working on a file of the same name. Most let go within seconds.
"""

from __future__ import annotations

import sys
import time
from typing import Callable, TypeVar

T = TypeVar("T")

# Seconds to wait before each further attempt (about 12 in all).
RETRY_DELAYS = (0.1, 0.2, 0.5, 1.0, 2.0, 4.0, 4.0)
# Elsewhere "permission denied" doesn't pass by waiting.
RETRIES = sys.platform == "win32"


def retry_locked(operation: Callable[[], T]) -> T:
    """Run *operation*, again after a pause while Windows denies access to a file.

    The last attempt's error is raised. *operation* must be safe to repeat.
    """
    for delay in RETRY_DELAYS if RETRIES else ():
        try:
            return operation()
        except Exception as exc:
            if not _access_denied(exc):
                raise
        time.sleep(delay)
    return operation()


def _access_denied(exc: BaseException) -> bool:
    # mutagen wraps the OSError in its own error.
    return isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError)
