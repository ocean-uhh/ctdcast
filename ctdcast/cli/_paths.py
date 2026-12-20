"""The ``--paths`` option every command that reads data takes, and the paths-file argument."""

from __future__ import annotations

import argparse
from pathlib import Path

#: A paths file is recognised by this suffix when it is given where the config goes.
PATHS_FILE_SUFFIX = ".paths.yaml"


def add_paths_argument(parser: argparse.ArgumentParser) -> None:
    """Add ``--paths FILE`` to a command's parser.

    Parameters
    ----------
    parser : argparse.ArgumentParser
        The command's parser.
    """
    parser.add_argument(
        "--paths",
        type=Path,
        default=None,
        metavar="FILE",
        help=(
            "Paths file (<project>.paths.yaml) saying where the data are; relative paths "
            "in it are relative to the file. Also read when given before the config."
        ),
    )


def move_paths_file(argv: list[str]) -> list[str]:
    """Return *argv* with a ``*.paths.yaml`` given before the config turned into ``--paths``.

    ``ctdcast run msm142.paths.yaml msm142.yaml`` then reads as
    ``ctdcast run msm142.yaml --paths msm142.paths.yaml``, the order oceanarray takes.

    Parameters
    ----------
    argv : list of str
        The arguments after ``ctdcast``.

    Returns
    -------
    list of str
        The arguments, the paths file moved behind ``--paths`` when it is the command's
        first argument; otherwise unchanged.
    """
    if len(argv) >= 3 and argv[1].endswith(PATHS_FILE_SUFFIX) and "--paths" not in argv:
        return [argv[0], *argv[2:], "--paths", argv[1]]
    return list(argv)
