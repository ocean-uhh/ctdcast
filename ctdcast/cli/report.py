"""``ctdcast report`` — generate HTML report pages."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ctdcast.cli._deprecate import DeprecatedAlias, warn_deprecated
from ctdcast.cli._paths import add_paths_argument
from ctdcast.config.loader import groupings_path, load_cruise_config


def build_parser(
    subparsers: argparse._SubParsersAction | None = None,  # type: ignore[type-arg]
) -> argparse.ArgumentParser:
    """Build the argument parser for ``ctdcast report``."""
    _epilog = """
If any page-type flag is given, only those page types are built.
With no flags, all page types are built (respecting config generate.* values).

Examples:
  # Smart update — only rebuild pages whose source is newer than the output:
  ctdcast report config.yaml

  # Force-rebuild everything:
  ctdcast report config.yaml --force

  # Quick check of a single new cast:
  ctdcast report config.yaml --only 42

  # Rebuild section and time series pages after adding 10 new casts:
  ctdcast report config.yaml --sections --timeseries --force
"""
    kwargs: dict = {
        "description": "Generate HTML report pages from a config file.",
        "formatter_class": argparse.RawDescriptionHelpFormatter,
        "epilog": _epilog,
    }
    if subparsers is not None:
        parser = subparsers.add_parser(
            "report",
            help="Generate HTML report pages from a config file.",
            **kwargs,
        )
        parser.set_defaults(func=run)
    else:
        parser = argparse.ArgumentParser(prog="ctdcast report", **kwargs)

    parser.add_argument("config", type=Path, help="Path to config YAML file.")

    add_paths_argument(parser)

    # Page-type selection
    page = parser.add_argument_group("page selection")
    page.add_argument(
        "--casts",
        dest="casts",
        action="store_true",
        default=False,
        help="Generate per-cast pages.",
    )
    page.add_argument(
        "--stations",
        dest="casts",
        nargs=0,
        action=DeprecatedAlias,
        help=argparse.SUPPRESS,
    )
    page.add_argument(
        "--sections",
        action="store_true",
        default=False,
        help="Generate transect section pages.",
    )
    page.add_argument(
        "--timeseries",
        action="store_true",
        default=False,
        help="Generate cruise-wide time series page.",
    )
    page.add_argument(
        "--index",
        action="store_true",
        default=False,
        help="Generate the cruise-wide pages: index, casts, sections and timeseries "
        "index pages, each compiled file's inventory, SBE sensors, processing, and "
        "T/S corrections when fits.nc exists.",
    )
    page.add_argument(
        "--map",
        action="store_true",
        default=False,
        help="Generate interactive Leaflet map page.",
    )
    page.add_argument(
        "--all",
        dest="all_pages",
        action="store_true",
        default=False,
        help="Generate every page type.",
    )

    # Per-cast targeting
    parser.add_argument(
        "--only",
        dest="only",
        type=int,
        nargs="+",
        metavar="N",
        default=None,
        help="Rebuild only these casts' pages (no other page type). "
        "Example: --only 42  or  --only 42 43 44",
    )
    parser.add_argument(
        "--cast",
        dest="only",
        type=int,
        nargs="+",
        metavar="N",
        action=DeprecatedAlias,
        help=argparse.SUPPRESS,
    )

    parser.add_argument(
        "--sal",
        nargs=2,
        type=float,
        metavar=("MIN", "MAX"),
        default=None,
        help=(
            "Salinity range [MIN MAX] for plot trimming: records whose salinity "
            "(ctd_salinity, else ctd_salinity_1) is outside it are left out of the cast "
            "page plots; the netCDF files are not changed.  An up-to-date page is rebuilt "
            "only with --force.  Example: --sal 30 36"
        ),
    )
    parser.add_argument(
        "--trim-soak",
        action="store_true",
        default=False,
        help=(
            "Leave the surface soak and the back-on-deck records out of the cast page "
            "plots, found with stage 2's default rules (the last scan above 10 dbar before "
            "the descent, searched back 20 s; the deck from the pressure of the last 20 s; "
            "processing.trim is not read).  The netCDF files are not changed; an up-to-date "
            "page is rebuilt only with --force."
        ),
    )

    parser.add_argument(
        "--dbar-step",
        type=int,
        default=1,
        metavar="N",
        help=(
            "Plot every Nth pressure level from profiles.nc in the section and "
            "timeseries figures (default: 1, every level).  This thins the plot, not "
            "the data; the grid itself is set by processing.profiles_dbar."
        ),
    )

    # Run behaviour
    parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Regenerate all pages regardless of mtime.",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        default=False,
        help="Skip any page that already exists (old behaviour; ignores mtime).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Print what would be generated without writing any files.",
    )
    parser.add_argument(
        "--drop-stub",
        action="store_true",
        default=False,
        help=(
            "Drop cast-page sections whose figures all failed to render, instead "
            'of showing them as an "<section> — unavailable" placeholder.  Off by '
            "default: such sections stay visible as warnings, so a failed figure is "
            "noticed rather than silently hidden."
        ),
    )

    return parser


def run(args: argparse.Namespace) -> int:  # noqa: C901  # complexity 12; to split
    """Execute ``ctdcast report``."""
    warn_deprecated(args)
    cfg_path: Path = args.config
    if not cfg_path.exists():
        print(f"Config file not found: {cfg_path}", file=sys.stderr)
        return 1

    cfg = load_cruise_config(cfg_path, getattr(args, "paths", None))

    data = cfg.get("data") or {}
    output = cfg.get("output") or {}
    display = cfg.get("display") or {}
    # _cruise_info_cfg: local dict for map-bounds lookup (always a dict).
    # cruise_info: passed to report() — None tells report() to use YAML block.
    _cruise_info_cfg: dict = cfg.get("cruise_info") or {}
    cruise_info: dict | None = cfg.get("cruise_info") or None

    nc_dir_raw = data.get("ctd_root") or data.get("nc_dir")
    out_dir_raw = output.get("dir")
    if not nc_dir_raw:
        print("Config error: data.ctd_root is required.", file=sys.stderr)
        return 1
    if not out_dir_raw:
        print("Config error: output.dir is required.", file=sys.stderr)
        return 1

    nc_dir = Path(nc_dir_raw)
    out_dir = Path(out_dir_raw)

    # Derived from the root unless the config names it explicitly.  Without this
    # a config on the new keys yields None here, and the report silently skips
    # every section and timeseries page rather than reporting a missing file.
    profiles_path: Path | None = (
        Path(str(data["profiles_nc"]))
        if data.get("profiles_nc")
        else nc_dir / "profiles.nc"
    )
    groupings_yaml: Path | None = groupings_path(data)
    ladcp_dir: Path | None = Path(data["ladcp_dir"]) if data.get("ladcp_dir") else None
    _ladcp_root = data.get("ladcp_root") or data.get("ladcp_nc")
    ladcp_profiles_path: Path | None = (
        Path(str(data["ladcp_profiles_nc"]))
        if data.get("ladcp_profiles_nc")
        else (Path(str(_ladcp_root)) / "ladcp_profiles.nc" if _ladcp_root else None)
    )
    ladcp_pattern: str | None = data.get("ladcp_pattern") or None
    ship_track_nc: Path | None = (
        Path(data["ship_track"]) if data.get("ship_track") else None
    )
    gebco_path: Path | None = Path(data["gebco_nc"]) if data.get("gebco_nc") else None

    # Resolve which page types to generate.
    # CLI flags override config; --only implies casts-only. The internal generate
    # keys stay "stations" etc. (report()'s API); only the CLI flag names changed.
    cli_page_flags = {
        "stations": args.casts,
        "sections": args.sections,
        "timeseries": args.timeseries,
        "index": args.index,
        "map": args.map,
    }
    any_cli_flag = any(cli_page_flags.values())
    gen_cfg = cfg.get("generate", {})

    if args.only is not None:
        gen: dict[str, bool] = {
            "stations": True,
            "sections": False,
            "timeseries": False,
            "index": False,
            "map": False,
        }
    elif args.all_pages:
        gen = dict.fromkeys(cli_page_flags, True)
    elif any_cli_flag:
        gen = cli_page_flags
    else:
        gen = {
            "stations": gen_cfg.get("stations", True),
            "sections": gen_cfg.get("sections", True),
            "timeseries": gen_cfg.get("timeseries", True),
            "index": gen_cfg.get("index", True),
            "map": gen_cfg.get("leaflet", True),
        }

    force: bool = args.force or bool(cfg.get("force", False))
    skip_existing: bool = args.skip_existing
    dry_run: bool = args.dry_run

    if dry_run:
        print(f"[dry-run] config: {cfg_path}")
        print(f"[dry-run] nc_dir: {nc_dir}")
        print(f"[dry-run] out_dir: {out_dir}")
        print(f"[dry-run] pages: {[k for k, v in gen.items() if v]}")
        print(f"[dry-run] force={force} skip_existing={skip_existing}")
        if args.only is not None:
            print(f"[dry-run] --only {args.only}: rebuild cast page only")
        return 0

    # Build the frozen display config once and pass it down (no module globals).
    from ctdcast.config.report_config import DEFAULT_REPORT_CONFIG, ReportConfig

    pf = display.get("profile_figsize", DEFAULT_REPORT_CONFIG.profile_figsize)
    ov = display.get("overview_figsize", DEFAULT_REPORT_CONFIG.overview_figsize)
    var_cmaps = dict(DEFAULT_REPORT_CONFIG.var_cmaps)
    if display.get("var_cmaps"):
        var_cmaps.update(display["var_cmaps"])

    def _bound(key: str) -> float | None:
        val = _cruise_info_cfg.get(key)
        return float(val) if val is not None else None

    report_config = ReportConfig(
        gebco_path=gebco_path if gebco_path else None,
        clean_spines=bool(display.get("clean_spines", True)),
        profile_figsize=(float(pf[0]), float(pf[1])),
        overview_figsize=(float(ov[0]), float(ov[1])),
        map_lat_min=_bound("map_lat_min"),
        map_lat_max=_bound("map_lat_max"),
        map_lon_min=_bound("map_lon_min"),
        map_lon_max=_bound("map_lon_max"),
        var_cmaps=var_cmaps,
    )

    vmin_override: dict = {
        k: v for k, v in (display.get("vmin") or {}).items() if v is not None
    }
    vmax_override: dict = {
        k: v for k, v in (display.get("vmax") or {}).items() if v is not None
    }

    from ctdcast.reports.index import report

    failed = report(
        nc_dir,
        out_dir,
        profiles_path=profiles_path,
        groupings_yaml=groupings_yaml,
        ladcp_dir=ladcp_dir,
        ladcp_profiles_path=ladcp_profiles_path,
        ladcp_pattern=ladcp_pattern,
        ship_track_nc=ship_track_nc,
        generate=gen,
        force=force,
        skip_existing=skip_existing,
        section_style=display.get("section_style", "pcolormesh"),
        timeseries_style=display.get("timeseries_style", "pcolormesh"),
        vmin_override=vmin_override,
        vmax_override=vmax_override,
        cruise_info=cruise_info,
        config=report_config,
        cast_filter=args.only,
        sal_range=(args.sal[0], args.sal[1]) if args.sal else None,
        trim_soak=args.trim_soak,
        dbar_step=args.dbar_step,
        drop_stub=args.drop_stub,
    )
    if failed:
        print(f"\n{failed} page(s) failed to build.", file=sys.stderr)
        return 1
    return 0
