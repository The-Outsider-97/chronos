"""Where the style policy's checkpoints are kept. Normally beside everything else that was learned; in a short folder when Windows could not open the paths there.

Windows refuses paths of 260 characters and more unless it was set up otherwise. SLAI's checkpoint store works with resolved paths and adds up to 142 characters to the folder it
is given (a staging folder, a component, a temporary name). Python from the Microsoft Store keeps ``%LOCALAPPDATA%`` in a package folder whose real path can be 160 characters
long. The two do not fit together, and every save then fails. ``checkpoint_folder`` sees that beforehand, from the length alone, so the same installation always gets the same answer."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

LONGEST = 150                       # what SLAI's checkpoint store adds to its folder at most (142 measured, tests/test_checkpoints.py), and a little to spare
WINDOWS_LIMIT = 259


def fits(folder: Path, limit: int | None = None) -> bool:
    """Whether checkpoints can be written in ``folder``. Judged by the real path, which is what SLAI's store uses."""
    limit = limit if limit is not None else WINDOWS_LIMIT if os.name == "nt" else None
    return limit is None or len(os.path.realpath(folder)) + LONGEST <= limit


def short_home(data_dir: Path, default: Path) -> Path | None:
    """The short folder for the installation's own data. ``None`` when a data directory was chosen by hand: nothing is then written outside it."""
    return Path.home() / ".slai" / "chronos" if os.path.abspath(data_dir) == os.path.abspath(default) else None


def _has_checkpoints(folder: Path) -> bool:
    try:
        return any(d.name.startswith("s") and (d / "manifest.json").is_file() for d in folder.iterdir())
    except OSError:
        return False


def checkpoint_folder(state_dir: Path, name: str, short: Path | None = None, *, limit: int | None = None) -> tuple[Path, str | None]:
    """(the folder, what is wrong with it or ``None``). ``short`` is used only when the usual folder's path is too long and holds no checkpoint yet."""
    usual = state_dir / name
    if fits(usual, limit) or _has_checkpoints(usual):
        return usual, None
    if short is not None:
        owner = hashlib.sha256(os.path.normcase(os.path.realpath(state_dir)).encode("utf-8")).hexdigest()[:8]      # two installations never share a policy
        other = short / owner / name
        if fits(other, limit):
            return other, None
    return usual, f"The path of {usual} is too long for Windows, so what is learned there cannot be saved. Choose a shorter folder with --data-dir."
