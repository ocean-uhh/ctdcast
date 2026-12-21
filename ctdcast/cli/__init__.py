"""CLI entry point for ctdcast."""

from __future__ import annotations

import argparse
import sys

from ctdcast._version import __version__

from . import clock as _clock
from . import convert as _convert
from . import draft as _draft
from . import fit as _fit
from . import init as _init
from . import inspect as _inspect
from . import list as _list
from . import paths as _paths_cmd
from . import process as _process
from . import report as _report
from . import run as _run
from . import validate as _validate

_EPILOG = """
Typical mid-cruise workflow:
  ctdcast init                                  write config.yaml + config.paths.yaml
  ctdcast validate config.yaml                  check the config before a run
  ctdcast process config.yaml --stage 1         raw → per-cast netCDF (CTD + LADCP)
  ctdcast process config.yaml --stage 2 3       soak/deck flags, QC + calibration
  ctdcast process config.yaml --stage profiles  compile profiles.nc (+ ladcp_profiles.nc)
  ctdcast report config.yaml                    generate HTML reports
  ctdcast run config.yaml                       every stage, then the HTML

config.paths.yaml beside config.yaml says where the data are; it is read without
--paths.  'ctdcast paths config.yaml' prints one from an older config's data paths.

Run 'ctdcast <command> --help' for command-specific options.
"""


def main() -> None:
    """Run the ctdcast command-line interface."""
    parser = argparse.ArgumentParser(
        prog="ctdcast",
        description=(
            "Process and report shipboard CTD and LADCP data: from raw files to QC'd netCDF to self-contained HTML."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOG,
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )

    subparsers = parser.add_subparsers(
        dest="command",
        title="commands",
        metavar="<command>",
    )
    subparsers.required = True

    _draft.build_parser(subparsers)
    _init.build_parser(subparsers)
    _convert.build_parser(subparsers)
    _process.build_parser(subparsers)
    _report.build_parser(subparsers)
    _run.build_parser(subparsers)
    _validate.build_parser(subparsers)
    _inspect.build_parser(subparsers)
    _clock.build_parser(subparsers)
    _fit.build_parser(subparsers)
    _list.build_parser(subparsers)
    _paths_cmd.build_parser(subparsers)

    from ctdcast.cli._paths import move_paths_file

    args = parser.parse_args(move_paths_file(sys.argv[1:]))
    import warnings

    from ctdcast.config.loader import ConfigDeprecationWarning

    with warnings.catch_warnings():
        # Python hides a DeprecationWarning outside __main__; a config key that will stop being
        # read is for the person running the command, so print each one once, plainly.
        warnings.filterwarnings("once", category=ConfigDeprecationWarning)
        _show = warnings.showwarning

        def _show_config(
            message: Warning | str,
            category: type[Warning],
            *rest: object,
            **kw: object,
        ) -> None:
            if issubclass(category, ConfigDeprecationWarning):
                print(f"WARNING: {message}", file=sys.stderr)
            else:
                _show(message, category, *rest, **kw)  # type: ignore[arg-type]

        warnings.showwarning = _show_config
        _run_command(args)


def _run_command(args: argparse.Namespace) -> None:
    """Run the chosen command and exit with its code; a config error is one line, no traceback."""
    from ctdcast.config.loader import ConfigError

    try:
        sys.exit(args.func(args))
    except (ConfigError, FileNotFoundError) as exc:
        # A config that cannot be used as written: say where and why, without a traceback.
        print(f"Config error: {exc}", file=sys.stderr)
        sys.exit(1)
