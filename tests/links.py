"""How a test tells a linked worker entry from a private copy, on every OS."""

import os
from pathlib import Path

from mutator.workers import is_link


def linked(path: Path) -> bool:
    """A symlink, a Windows junction, or a hard link: not a private copy."""

    return is_link(path) or (path.is_file() and os.stat(path).st_nlink > 1)


def can_symlink(directory: Path) -> bool:
    """Windows creates symlinks only with Developer Mode or elevation."""

    probe = directory / ".symlink-probe"
    try:
        probe.symlink_to(directory, target_is_directory=True)
    except OSError:
        return False
    probe.unlink()
    return True
