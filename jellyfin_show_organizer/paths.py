"""Shared filesystem path checks used by every stage that touches media roots.

Inventory, sidecar discovery, preflight, apply, rollback, and quarantine must
agree on what counts as a link, so they share one fail-closed definition.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_ON_WINDOWS = os.name == "nt"
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def has_drive_prefix(value: str, *, windows: bool = _ON_WINDOWS) -> bool:
    """Whether a relative path is really a Windows drive path.

    Other systems allow a colon in names.  There, a letter, colon and space
    (``M: Season 1``) is an ordinary title, not a drive.
    """

    if _DRIVE_PREFIX.match(value) is None:
        return False
    return windows or value[2:3] != " "


def is_junction(path: Path) -> bool:
    """Whether ``path`` is a Windows junction; uncertain answers count as yes."""

    checker = getattr(path, "is_junction", None)
    if checker is None:
        return False
    try:
        return bool(checker())
    except OSError:
        return True


def is_link(path: Path, *, entry_is_symlink: bool = False) -> bool:
    """Whether ``path`` is a symlink or junction that must not be followed.

    ``entry_is_symlink`` lets directory walkers pass the answer they already
    have from ``os.DirEntry``. Any filesystem error while checking counts as a
    link, so callers refuse the path instead of following it.
    """

    if entry_is_symlink:
        return True
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    return is_junction(path)
