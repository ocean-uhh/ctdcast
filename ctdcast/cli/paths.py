"""``ctdcast paths`` — print the paths file a cruise config's data paths become."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ctdcast.config.loader import load_config
from ctdcast.paths import BLOCK as PATHS_BLOCK
from ctdcast.paths import DATA_KEYS, PATHS_FILE_SUFFIX, paths_text


def build_parser(
    subparsers: argparse._SubParsersAction | None = None,  # type: ignore[type-arg]
) -> argparse.ArgumentParser:
    """Build the argument parser for ``ctdcast paths``."""
    _epilog = f"""
Reads the data paths still written in a cruise config (data: ctd_root, cnv_dir, ...
and output: dir) and prints them as a paths file under the new key names, ready to
save beside the config as <config stem>{PATHS_FILE_SUFFIX}, which every command then
reads.  The values are copied as written, so relative paths keep meaning the same
folder when the paths file sits beside the config.  Then delete the listed lines from
the config.  The config is not changed.

Examples:
  ctdcast paths msm142.yaml
  ctdcast paths msm142.yaml -o msm142{PATHS_FILE_SUFFIX}
  ctdcast paths config/ctd/msm142.yaml --block   # to paste into a shared paths file
"""
    kwargs: dict = {
        "description": "Print the paths file a cruise config's data paths become.",
        "formatter_class": argparse.RawDescriptionHelpFormatter,
        "epilog": _epilog,
    }
    if subparsers is not None:
        parser = subparsers.add_parser(
            "paths",
            help="Print the paths file a config's data paths become.",
            **kwargs,
        )
        parser.set_defaults(func=run)
    else:
        parser = argparse.ArgumentParser(prog="ctdcast paths", **kwargs)
    parser.add_argument("config", type=Path, help="Path to config YAML file.")
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=None,
        metavar="FILE",
        help="Write the paths file here instead of printing it.",
    )
    parser.add_argument(
        "--force", action="store_true", help="Overwrite FILE when it exists."
    )
    parser.add_argument(
        "--block",
        action="store_true",
        help=f"Put the entries under '{PATHS_BLOCK}:', for a paths file shared with other tools.",
    )
    return parser


def config_paths(cfg: dict) -> tuple[dict[str, str], list[str]]:
    """Return a config's data paths under paths-file keys, and the config lines they came from.

    Parameters
    ----------
    cfg : dict
        A cruise config as written (:func:`ctdcast.config.loader.load_config`).

    Returns
    -------
    entries : dict of str to str
        Paths-file key -> the path as written in the config.
    moved : list of str
        The config keys read, as ``block.key``, to delete from the config.
    """
    entries: dict[str, str] = {}
    moved: list[str] = []
    for key in DATA_KEYS:
        block, _, name = key.config_key.rpartition(".")
        section = cfg.get(block or "data") or {}
        for spelled in (name, *key.aliases):
            value = section.get(spelled)
            if value is None or str(value).strip() == "":
                continue
            moved.append(f"{block or 'data'}.{spelled}")
            entries.setdefault(key.paths_key, str(value))
    return entries, moved


def run(args: argparse.Namespace) -> int:
    """Execute ``ctdcast paths``."""
    cfg_path: Path = args.config
    if not cfg_path.exists():
        print(f"ERROR: config file not found: {cfg_path}", file=sys.stderr)
        return 1
    entries, moved = config_paths(load_config(cfg_path))
    if not entries:
        print(f"{cfg_path} holds no data paths; nothing to move.", file=sys.stderr)
        return 0
    text = paths_text(entries, header=f"# ctdcast paths file, from {cfg_path.name}\n")
    if getattr(args, "block", False):
        head, _, body = text.partition("\n")
        indented = "".join(f"  {line}\n" for line in body.splitlines())
        text = f"{head}\n{PATHS_BLOCK}:\n{indented}"
    out: Path | None = args.out
    if out is None:
        sys.stdout.write(text)
    else:
        if out.exists() and out.samefile(cfg_path):
            print(f"ERROR: -o names the config itself: {cfg_path}", file=sys.stderr)
            return 1
        if out.exists() and not args.force:
            print(
                f"ERROR: {out} already exists. Use --force to overwrite.",
                file=sys.stderr,
            )
            return 1
        out.write_text(text, encoding="utf-8")
        print(f"Written: {out}", file=sys.stderr)
    print(f"Then delete from {cfg_path.name}: {', '.join(moved)}", file=sys.stderr)
    return 0
