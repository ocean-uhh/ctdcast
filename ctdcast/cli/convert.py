"""``ctdcast convert`` — convert raw CTD data to netCDF report inputs."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ctdcast.cli._deprecate import DeprecatedAlias, warn_deprecated
from ctdcast.config.loader import load_cruise_config


def run_ladcp_pipeline(
    data: dict,
    *,
    force: bool = False,
    dry_run: bool = False,
    required: bool = True,
) -> int:
    """Convert LADCP ``.mat`` files and compile ``ladcp_profiles.nc`` from config *data*.

    The LADCP analogue of ``convert --ctd --profiles``: reads ``ladcp_dir``,
    ``ladcp_root`` (``ladcp_proc_dir`` in the paths file; ``ladcp_nc`` its old spelling) and
    ``ladcp_profiles_nc`` (``ladcp_profiles_path``) from the loaded config's ``data`` block,
    converts every ``.mat`` to a per-cast netCDF, then compiles them onto a
    common depth grid.  Returns a process exit code (0 on success).

    When *required* is False (the ``run`` verb building products opportunistically)
    and no ``ladcp_dir`` is configured, the step is skipped and 0 returned so a
    cruise without LADCP is not an error.  When *required* is True (an explicit
    ``convert --ladcp``) a missing ``ladcp_dir`` is a configuration error.
    """
    from ctdcast.processors.ladcp import run_compile, run_convert

    ladcp_dir = Path(data["ladcp_dir"]) if data.get("ladcp_dir") else None
    # `ladcp_root` (or `ladcp_proc_dir` in a paths file) first; `ladcp_nc` is its old spelling.
    _root = data.get("ladcp_root") or data.get("ladcp_nc")
    ladcp_nc_dir = Path(_root) if _root else None
    ladcp_profiles_path = (
        Path(data["ladcp_profiles_nc"]) if data.get("ladcp_profiles_nc") else None
    )

    if not ladcp_dir:
        if required:
            print(
                "Config error: ladcp_dir (paths file) is required for --ladcp.",
                file=sys.stderr,
            )
            return 1
        return 0  # nothing configured — silently skip during a full run
    if not (ladcp_nc_dir and ladcp_profiles_path):
        msg = (
            "ladcp_proc_dir and ladcp_profiles_path (paths file) are required to build "
            "ladcp_profiles.nc."
        )
        if required:
            print(f"Config error: {msg}", file=sys.stderr)
            return 1
        # Opportunistic build during `run`: a partial LADCP config should not abort
        # the report — nudge the user and skip.
        print(f"NOTE: LADCP skipped — {msg}")
        return 0
    if not ladcp_dir.exists():
        print(f"ladcp_dir not found: {ladcp_dir}", file=sys.stderr)
        return 1

    ladcp_pattern = data.get("ladcp_pattern")
    n = run_convert(
        ladcp_dir,
        ladcp_nc_dir,
        force=force,
        dry_run=dry_run,
        ladcp_pattern=ladcp_pattern,
    )
    if not dry_run:
        print(f"Converted {n} LADCP cast(s).")
    written = run_compile(
        ladcp_nc_dir, ladcp_profiles_path, force=force, dry_run=dry_run
    )
    if not dry_run:
        if written:
            print(f"Built ladcp_profiles.nc → {ladcp_profiles_path}")
        else:
            print("Skipped (ladcp_profiles.nc already exists; use --force to rebuild).")
    return 0


def build_parser(
    subparsers: argparse._SubParsersAction | None = None,  # type: ignore[type-arg]
) -> argparse.ArgumentParser:
    """Build the argument parser for ``ctdcast convert``."""
    _epilog = """
Default (no step flag): runs --profiles only if data.profiles_nc is configured.
  --ctd must be requested explicitly; it requires an external backend.
  --ladcp converts every LADCP .mat and compiles ladcp_profiles.nc
    (requires ladcp_dir, ladcp_proc_dir and ladcp_profiles_path in the paths file).

Examples:
  # Build profiles.nc from existing per-cast netCDF files (most common):
  ctdcast convert config.yaml

  # Same, explicit:
  ctdcast convert config.yaml --profiles

  # CNV → per-cast netCDF using seasenselib (default backend), then profiles:
  ctdcast convert config.yaml --ctd
  ctdcast convert config.yaml --profiles

  # LADCP .mat → per-cast netCDF → compiled ladcp_profiles.nc:
  ctdcast convert config.yaml --ladcp

  # Force reprocess a single cast:
  ctdcast convert config.yaml --ctd --only 42 --force

  # Convert only 1 Hz files (skip 24 Hz variants):
  ctdcast convert config.yaml --ctd --pattern "msm*1sec.cnv"
"""
    kwargs: dict = {
        "description": "Deprecated — use 'ctdcast process --stage ...'. Convert raw CTD"
        " (CNV) files to netCDF inputs for ctdcast report.",
        "formatter_class": argparse.RawDescriptionHelpFormatter,
        "epilog": _epilog,
    }
    if subparsers is not None:
        parser = subparsers.add_parser(
            "convert",
            help="(deprecated, removed in 0.5.0) Convert CNV files to netCDF; use 'process'.",
            **kwargs,
        )
        parser.set_defaults(func=run)
    else:
        parser = argparse.ArgumentParser(prog="ctdcast convert", **kwargs)

    parser.add_argument("config", type=Path, help="Path to config YAML file.")

    # Step selection
    steps = parser.add_argument_group("step selection")
    steps.add_argument(
        "--ctd",
        action="store_true",
        default=False,
        help="Convert per-cast CNV files to netCDF (requires data.cnv_dir in config).",
    )
    steps.add_argument(
        "--profiles",
        action="store_true",
        default=False,
        help="Compile per-cast netCDF files into profiles.nc (requires data.profiles_nc in config).",
    )
    steps.add_argument(
        "--ladcp",
        action="store_true",
        default=False,
        help="Convert LADCP .mat files and compile ladcp_profiles.nc "
        "(requires ladcp_dir, ladcp_proc_dir, ladcp_profiles_path in the paths file).",
    )

    # Backend (applies only to --ctd)
    parser.add_argument(
        "--backend",
        choices=["seasenselib"],
        default="seasenselib",
        metavar="NAME",
        help="CTD conversion backend for --ctd (currently only 'seasenselib').",
    )

    # Per-cast targeting
    parser.add_argument(
        "--only",
        dest="only",
        type=int,
        metavar="N",
        default=None,
        help="Convert only the CNV file for cast N (implies --ctd).",
    )
    parser.add_argument(
        "--cast",
        dest="only",
        type=int,
        metavar="N",
        action=DeprecatedAlias,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--pattern",
        metavar="GLOB",
        default="*.cnv",
        help="Filename glob pattern for CNV files (default: '*.cnv'). Applies to --ctd only.",
    )

    # Run behaviour
    parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Overwrite existing output files.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Print what would be converted without writing any files.",
    )

    return parser


def run(args: argparse.Namespace) -> int:
    """Execute ``ctdcast convert`` (deprecated — use ``ctdcast process``)."""
    warn_deprecated(args)
    # `convert` is superseded by `process`, which runs the same steps as stages
    # across every configured source.  Kept working with a notice for one release.
    _equiv = {"--ctd": "--stage 1", "--profiles": "--stage profiles"}
    _flags = [f for f, on in (("--ctd", args.ctd), ("--profiles", args.profiles)) if on]
    if args.ladcp:
        _suggest = "process CONFIG --stage 1 profiles"
    elif _flags:
        _suggest = "process CONFIG " + " ".join(_equiv[f] for f in _flags)
    else:
        _suggest = "process CONFIG --stage profiles"
    print(
        f"NOTE: 'ctdcast convert' is deprecated and will be removed in 0.5.0; use "
        f"'ctdcast {_suggest}'.  On a config with only ctd_root (no data.profiles_nc) "
        "it may do nothing, and --ctd does not stamp cruise_info or sensor overrides "
        "as 'process --stage 1' does.",
        file=sys.stderr,
    )
    cfg_path: Path = args.config
    if not cfg_path.exists():
        print(f"Config file not found: {cfg_path}", file=sys.stderr)
        return 1

    cfg = load_cruise_config(cfg_path)

    data = cfg.get("data") or {}

    nc_dir_raw = data.get("ctd_root") or data.get("nc_dir")
    if not nc_dir_raw:
        print("Config error: data.ctd_root is required.", file=sys.stderr)
        return 1
    nc_dir = Path(str(nc_dir_raw))

    cnv_dir_raw = data.get("cnv_dir")
    # If cnv_dir contains a wildcard (e.g. "/path/msm*1sec.cnv"), split into
    # parent directory and pattern so that older configs keep working.
    if cnv_dir_raw and ("*" in cnv_dir_raw or "?" in cnv_dir_raw):
        _cnv_path = Path(cnv_dir_raw)
        if not _cnv_path.is_dir():
            if args.pattern == "*.cnv":
                args.pattern = _cnv_path.name
            cnv_dir_raw = str(_cnv_path.parent)
    # data.cnv_pattern overrides the CLI default ('*.cnv') but is itself overridden
    # when the user passes an explicit --pattern on the command line.
    cfg_pattern: str = data.get("cnv_pattern") or "*.cnv"
    if args.pattern == "*.cnv":
        args.pattern = cfg_pattern
    # Derived from the root unless the config names it explicitly.
    profiles_nc_raw = data.get("profiles_nc")
    profiles_path = (
        Path(str(profiles_nc_raw)) if profiles_nc_raw else nc_dir / "profiles.nc"
    )

    # Resolve which steps to run
    if args.only is not None:
        run_ctd, run_profiles, run_ladcp = True, False, False
    elif any([args.ctd, args.profiles, args.ladcp]):
        run_ctd, run_profiles, run_ladcp = args.ctd, args.profiles, args.ladcp
    else:
        # Default: only build profiles — CTD conversion requires explicit --ctd
        # (it needs an external backend and is not the common case).
        run_ctd = False
        run_profiles = bool(profiles_nc_raw)
        run_ladcp = False

    if run_ctd and not cnv_dir_raw:
        print(
            "Config error: data.cnv_dir is required for --ctd. "
            "Add it to config.yaml and point it at your raw CNV directory.",
            file=sys.stderr,
        )
        return 1

    if run_profiles and not profiles_nc_raw:
        print(
            "Config error: data.profiles_nc is required for --profiles.",
            file=sys.stderr,
        )
        return 1

    cnv_dir = Path(cnv_dir_raw) if cnv_dir_raw else None

    if args.dry_run:
        print(f"[dry-run] config:    {cfg_path}")
        if run_ctd:
            print(
                f"[dry-run] --ctd:     {cnv_dir} → {nc_dir}  "
                f"(backend={args.backend}, pattern={args.pattern})"
            )
        if run_profiles:
            print(f"[dry-run] --profiles: {nc_dir} → {profiles_path}")
        if run_ladcp:
            _ld = data.get("ladcp_dir")
            _lp = data.get("ladcp_profiles_nc")
            print(f"[dry-run] --ladcp:   {_ld} → {_lp}")
        if args.only is not None:
            print(f"[dry-run] --only {args.only}: single-cast only")
        print(f"[dry-run] force={args.force}")
        return 0

    from ctdcast.processors.profiles import build_profiles
    from ctdcast.processors.stage1 import stage1 as convert_ctd_files

    if run_ctd:
        assert cnv_dir is not None
        try:
            n = convert_ctd_files(
                cnv_dir,
                nc_dir,
                backend=args.backend,
                force=args.force,
                cast_filter=args.only,
                pattern=args.pattern,
            )
        except (NotImplementedError, ImportError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Converted {n} cast(s).")

    if run_profiles:
        assert profiles_path is not None
        try:
            written = build_profiles(nc_dir, profiles_path, force=args.force)
        except NotImplementedError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if written:
            print(f"Built profiles.nc → {profiles_path}")
        else:
            print("Skipped (profiles.nc already exists; use --force to rebuild).")

    if run_ladcp:
        rc = run_ladcp_pipeline(
            data, force=args.force, dry_run=args.dry_run, required=True
        )
        if rc != 0:
            return rc

    return 0
