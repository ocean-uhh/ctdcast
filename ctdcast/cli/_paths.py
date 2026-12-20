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
            "in it are relative to the file. A *.paths.yaml given anywhere without --paths "
            "is read the same way."
        ),
    )


#: The commands that take ``--paths``.
PATHS_COMMANDS = frozenset({"run", "process", "report", "clock", "fit", "validate"})


def move_paths_file(argv: list[str]) -> list[str]:
    """Return *argv* with a ``*.paths.yaml`` given as an argument turned into ``--paths``.

    ``ctdcast run msm142.paths.yaml msm142.yaml`` then reads as
    ``ctdcast run msm142.yaml --paths msm142.paths.yaml``, the order oceanarray takes; the
    paths file may stand anywhere after the command.

    Parameters
    ----------
    argv : list of str
        The arguments after ``ctdcast``.

    Returns
    -------
    list of str
        The arguments with the first ``*.paths.yaml`` moved behind ``--paths``, for a command in :data:`PATHS_COMMANDS`; otherwise unchanged.
    """
    given = any(a == "--paths" or a.startswith("--paths=") for a in argv)
    if not argv or argv[0] not in PATHS_COMMANDS or given:
        return list(argv)
    for i, arg in enumerate(argv[1:], start=1):
        if arg.endswith(PATHS_FILE_SUFFIX):
            return [*argv[:i], *argv[i + 1 :], "--paths", arg]
    return list(argv)
