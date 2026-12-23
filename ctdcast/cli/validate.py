"""``ctdcast validate`` — check a config and the files it names before a run."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from ctdcast.cli._paths import add_paths_argument
from ctdcast.config.global_attrs import cruise_name
from ctdcast.config.layout import processing_view
from ctdcast.config.loader import (
    ConfigError,
    SectionsConfig,
    groupings_path,
    load_cruise_config,
)
from ctdcast.config.people import check_contributors, contributor_attrs
from ctdcast.config.preferred_sensors import GROUPS
from ctdcast.identity import cast_id_from_name, expand_cast_ids, format_cast_id
from ctdcast.paths import output_folder_problem
from ctdcast.processors import StagePaths
from ctdcast.processors.profiles import validate_preferred_against_catalog
from ctdcast.processors.sensor_catalog import (
    catalog_by_cast_number,
    read_cast_sensor_catalog,
)
from ctdcast.processors.stage_layout import select_best_available


def build_parser(
    subparsers: argparse._SubParsersAction | None = None,  # type: ignore[type-arg]
) -> argparse.ArgumentParser:
    """Build the argument parser for ``ctdcast validate``."""
    _epilog = """
Checks performed:
  - config YAML is readable and has required keys
  - data.ctd_root exists and some stageN/ under it holds at least one .nc file
  - first cast netCDF opens without error
  - profiles_nc exists (if sections or timeseries are enabled)
  - groupings_yaml exists and is valid YAML (if sections are enabled)
  - output directory is writable (or can be created)
  - cruise_info platform/start_date are set (else the EXPOCODE is a placeholder)
  - cruise_info contributors: no ";" or "," inside any value (they would split
    one person into two), every role is a term of the declared vocabulary
    (NERC C89 by default), every institution
    resolves in config/institutions.yaml, emails and ORCIDs are well formed

With --strict:
  - every cast number in groupings_yaml exists under data.ctd_root

Examples:
  ctdcast validate config.yaml
  ctdcast validate config.yaml --strict
"""
    kwargs: dict = {
        "description": "Validate config file and data paths without writing any output.",
        "formatter_class": argparse.RawDescriptionHelpFormatter,
        "epilog": _epilog,
    }
    if subparsers is not None:
        parser = subparsers.add_parser(
            "validate",
            help="Check a config and the files it names before a run.",
            **kwargs,
        )
        parser.set_defaults(func=run)
    else:
        parser = argparse.ArgumentParser(prog="ctdcast validate", **kwargs)

    parser.add_argument("config", type=Path, help="Path to config YAML file.")

    add_paths_argument(parser)
    parser.add_argument(
        "--strict",
        action="store_true",
        default=False,
        help="Also verify every cast number in groupings_yaml exists under ctd_root.",
    )
    return parser


def run(args: argparse.Namespace) -> int:
    """Execute ``ctdcast validate``."""
    errors: list[str] = []
    warnings: list[str] = []

    cfg_path: Path = args.config
    if not cfg_path.exists():
        print(f"ERROR: config file not found: {cfg_path}", file=sys.stderr)
        return 1

    try:
        cfg = load_cruise_config(cfg_path, getattr(args, "paths", None))
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    # PyYAML resolves a repeated mapping key to the LAST occurrence and says
    # nothing, so a second `cruise_info:` block silently discards the first --
    # ship, cruise_id and project vanish from a file that still parses.  Cheap
    # to detect, and invisible without the check.
    for key, count in _duplicate_top_level_keys(cfg_path).items():
        errors.append(
            f"config defines top-level key '{key}' {count} times; YAML keeps "
            f"only the last, silently discarding the earlier block(s). Merge them."
        )

    if not isinstance(cfg, dict):
        print("ERROR: config file is empty or not a YAML mapping.", file=sys.stderr)
        return 1

    data = cfg.get("data") or {}
    output = cfg.get("output") or {}
    gen_cfg = cfg.get("generate", {})

    # Required keys
    if not (data.get("ctd_root") or data.get("nc_dir")):
        errors.append("proc_dir (paths file) is missing or blank")
    if not output.get("dir"):
        errors.append("report_dir (paths file) is missing or blank")

    # Resolved by the same function the processors use, so validate cannot
    # green-light a config that `process` would read differently.
    _paths = StagePaths.from_config(data)
    nc_dir: Path | None = _paths.ctd_root
    out_dir: Path | None = Path(output["dir"]) if output.get("dir") else None

    _check_write_folders(_paths, out_dir, errors, warnings)
    _check_profiles(data, _paths, gen_cfg, errors, warnings)
    _check_cruise_info(cfg.get("cruise_info") or {}, errors, warnings)
    sections_cfg = _read_groupings(data, gen_cfg, errors, warnings)
    _check_gebco(data, warnings)
    if out_dir is not None:
        _check_out_dir(out_dir, errors)
    expanded_sections = _check_sections(sections_cfg, errors, warnings)
    # Strict: verify the station numbers in groupings_yaml exist under the root
    if args.strict and nc_dir and nc_dir.exists() and expanded_sections:
        _check_section_casts_exist(nc_dir, expanded_sections, errors)
    _check_preferred_sensors(cfg, nc_dir, errors, warnings)

    return _print_report(errors, warnings)


def _print_report(errors: list[str], warnings: list[str]) -> int:
    """Print the warnings and errors and return the exit code."""
    for w in warnings:
        print(f"  WARNING: {w}")
    for e in errors:
        print(f"  ERROR: {e}", file=sys.stderr)

    if errors:
        print(f"\nValidation failed: {len(errors)} error(s).", file=sys.stderr)
        return 1

    print("\nValidation passed.")
    return 0


def _check_write_folders(
    paths: StagePaths, out_dir: Path | None, errors: list[str], warnings: list[str]
) -> None:
    """Check the folders ctdcast writes into: the LADCP root, the report folder, the CTD root."""
    # ctd_root, ladcp_root and output.dir are folders ctdcast WRITES INTO, so a fresh,
    # valid config points at folders that do not exist yet: that is a warning naming every
    # folder the first run creates, so a typo shows in the list.  It is an error only when
    # the path stops at a mount folder, the filesystem root or an empty folder -- a drive
    # that is not mounted, where a run would otherwise write to the local disk.  The same
    # check stops `process` before it creates a stage folder.
    for label, folder in (
        ("data.ladcp_root", paths.ladcp_root),
        ("output.dir", out_dir),
    ):
        if folder is not None:
            _check_output_folder(label, folder, errors, warnings)
    if paths.ctd_root is not None:
        _check_ctd_root(paths.ctd_root, errors, warnings)


def _check_ctd_root(nc_dir: Path, errors: list[str], warnings: list[str]) -> None:
    """Check the CTD root: not there yet, empty, or holding readable cast files."""
    if not nc_dir.exists():
        _check_output_folder("data.ctd_root", nc_dir, errors, warnings)
    else:
        nc_files = sorted(nc_dir.glob("stage*/*.nc")) or sorted(nc_dir.glob("*.nc"))
        if not nc_files:
            warnings.append(
                f"data.ctd_root holds no per-cast .nc files, in stage1/…stage3/ "
                f"or directly: {nc_dir}. Run `ctdcast process --stage 1` first."
            )
        else:
            # Report casts and stage files separately: with per-stage files the
            # file count is casts x stages, so a bare "364 cast file(s)" for a
            # 182-cast cruise reads as twice as many casts as exist.  The
            # per-stage breakdown is also the answer to "how far has this
            # cruise been processed".
            _casts = {
                parsed[0]
                for f in nc_files
                if (parsed := cast_id_from_name(f.stem)) is not None
            }
            _by_stage: dict[str, int] = {}
            for f in nc_files:
                _by_stage[f.parent.name if f.parent != nc_dir else "flat"] = (
                    _by_stage.get(f.parent.name if f.parent != nc_dir else "flat", 0)
                    + 1
                )
            _detail = ", ".join(
                f"{name} {count}" for name, count in sorted(_by_stage.items())
            )
            print(
                f"  ctd_root: {len(_casts)} cast(s), "
                f"{len(nc_files)} stage file(s) — {_detail}"
            )
            # Try opening the first cast
            try:
                import xarray as xr

                with xr.open_dataset(
                    nc_files[0], engine="netcdf4", decode_timedelta=False
                ):
                    pass
                print(f"  first cast opens ok: {nc_files[0].name}")
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    f"first cast netCDF unreadable: {nc_files[0].name}: {exc}"
                )


def _check_profiles(
    data: dict,
    paths: StagePaths,
    gen_cfg: dict,
    errors: list[str],
    warnings: list[str],
) -> None:
    """Check the compiled profiles file the section and time-series pages read."""
    # profiles_nc
    need_profiles = gen_cfg.get("sections", True) or gen_cfg.get("timeseries", True)
    # Derived from the root unless a config names it explicitly.  The distinction
    # matters for a *missing* file: profiles.nc is an OUTPUT of ``process --stage
    # profiles``, so a fresh, valid config that has not been processed yet has no
    # profiles.nc.  A file the config names explicitly but that is absent is an
    # error (a wrong path); a derived path that is simply not built yet is a
    # warning (run the profiles stage before reporting).
    profiles_explicit = data.get("profiles_nc")
    profiles_raw = str(paths.profiles_path) if paths.profiles_path else None
    if need_profiles and not profiles_raw:
        warnings.append(
            "data.profiles_nc not set; sections and timeseries pages will be skipped"
        )
    elif profiles_raw:
        profiles_path = Path(profiles_raw)
        if profiles_path.exists():
            print(f"  profiles_nc: ok ({profiles_path})")
        elif profiles_explicit:
            errors.append(f"data.profiles_nc not found: {profiles_path}")
        else:
            warnings.append(
                f"profiles.nc not built yet at {profiles_path}; run "
                "'process --stage profiles' before generating a report"
            )


def _check_cruise_info(
    cruise_info: dict, errors: list[str], warnings: list[str]
) -> None:
    """Check the cruise name, the EXPOCODE parts and the contributors."""
    # Nothing names the cruise -> every page header and the compiled file read
    # UNKCRUISE.  Worth a warning rather than a silent default: the failure is
    # cosmetic-looking but it reaches the published file, and the usual cause is
    # a config written with `name:` or `cruise_id:` alone.
    if not cruise_name(cruise_info):
        _present = [k for k in ("name", "cruise_id") if cruise_info.get(k)]
        _hint = (
            f" (found cruise_info.{_present[0]}, which is not read — rename it "
            f"to `cruise`)"
            if _present
            else ""
        )
        warnings.append(
            f"cruise_info.cruise is not set{_hint}: page headers and the "
            f"compiled file will say UNKCRUISE."
        )

    # EXPOCODE: a missing half is not an error (the cruise may not have settled
    # its departure date) but it does mean the compiled file carries a
    # placeholder and keeps a fallback name, so say so here rather than letting
    # it surface as a warning at the end of a long build.
    _missing_expo = [
        k
        for k in ("platform", "start_date")
        if not (
            cruise_info.get(k) or (k == "platform" and cruise_info.get("ship_slug"))
        )
    ]
    if _missing_expo:
        warnings.append(
            f"cruise_info.{' and '.join(_missing_expo)} not set: the compiled "
            f"file will carry a placeholder EXPOCODE and keep its fallback "
            f"name. Fine mid-cruise; not publishable."
        )
    people_errors, people_warnings = check_contributors(cruise_info)
    errors.extend(people_errors)
    warnings.extend(people_warnings)
    if not people_errors:
        n_contrib = len(cruise_info.get("contributors") or [])
        if n_contrib:
            attrs = contributor_attrs(cruise_info)
            n_inst = (
                len((attrs.get("contributing_institutions") or "").split(";"))
                if attrs.get("contributing_institutions")
                else 0
            )
            print(
                f"  contributors: {n_contrib} person(s), "
                f"{n_inst} institution(s) resolved"
            )


def _read_groupings(
    data: dict, gen_cfg: dict, errors: list[str], warnings: list[str]
) -> dict:
    """Check and read the groupings file."""
    # groupings_yaml (sections + timeseries) — both page types read this file, so
    # mirror need_profiles above and require it when either is enabled.
    need_groupings = gen_cfg.get("sections", True) or gen_cfg.get("timeseries", True)
    groupings_yaml = groupings_path(data)
    sections_cfg: dict = {}
    if need_groupings and not groupings_yaml:
        warnings.append(
            "data.groupings_yaml not set; section and timeseries pages will be skipped"
        )
    elif groupings_yaml:
        if not groupings_yaml.exists():
            errors.append(f"data.groupings_yaml not found: {groupings_yaml}")
        else:
            try:
                _sec_cfg = SectionsConfig.from_yaml(groupings_yaml)
                sections_cfg = _sec_cfg.sections
                print(f"  groupings_yaml: {len(sections_cfg)} section(s) defined")
            except yaml.YAMLError as exc:
                errors.append(f"data.groupings_yaml parse error: {exc}")

    return sections_cfg


def _check_gebco(data: dict, warnings: list[str]) -> None:
    """Warn when a configured GEBCO file is missing."""
    # gebco_nc (optional, just warn if set but missing)
    gebco_raw = data.get("gebco_nc")
    if gebco_raw:
        gebco_path = Path(gebco_raw)
        if not gebco_path.exists():
            warnings.append(
                f"data.gebco_nc not found (maps will render without bathymetry): {gebco_path}"
            )
        else:
            print(f"  gebco_nc: ok ({gebco_path})")


def _check_out_dir(out_dir: Path, errors: list[str]) -> None:
    """Check that the report folder is a folder and can be created."""
    if out_dir.exists() and not out_dir.is_dir():
        errors.append(f"output.dir exists but is not a directory: {out_dir}")
    elif output_folder_problem(out_dir)[0] != "error":
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            print(f"  output.dir: ok ({out_dir})")
        except OSError as exc:
            errors.append(f"output.dir not writable: {exc}")


def _check_sections(
    sections_cfg: dict, errors: list[str], warnings: list[str]
) -> dict[str, list[tuple[int, str]]]:
    """Expand and check each section's ``cast_numbers`` and ``key_cast``."""
    # Validate each section's cast_numbers: expand once, reporting a malformed
    # spec as an error and duplicated casts as a warning (duplicates are allowed
    # but will double-plot).
    expanded_sections: dict[str, list[tuple[int, str]]] = {}
    for sec_name, sec_cfg in sections_cfg.items():
        try:
            expanded = expand_cast_ids(sec_cfg.get("cast_numbers", []))
        except ValueError as exc:
            errors.append(f"section '{sec_name}': invalid cast_numbers: {exc}")
            continue
        expanded_sections[sec_name] = expanded
        # A plain cast and its lettered sibling are distinct, so dedupe on the
        # (number, suffix) pair.
        dupes = sorted(
            {format_cast_id(n, s) for (n, s) in expanded if expanded.count((n, s)) > 1}
        )
        if dupes:
            warnings.append(
                f"section '{sec_name}': duplicate cast(s) {dupes} listed more "
                "than once (will be plotted more than once)"
            )
        _check_key_cast(sec_name, sec_cfg.get("key_cast"), expanded, errors)
    return expanded_sections


def _check_key_cast(
    sec_name: str,
    key_cfg: object,
    expanded: list[tuple[int, str]],
    errors: list[str],
) -> None:
    """Check that a section's ``key_cast``, if set, is one of its casts."""
    # key_cast, if set, must be a SINGLE cast that is one of the section's casts.
    if key_cfg is None:
        return
    try:
        key_ids = expand_cast_ids([key_cfg])
    except ValueError:
        key_ids = []
    if len(key_ids) != 1:
        errors.append(
            f"section '{sec_name}': key_cast {key_cfg!r} must be a single "
            "cast (an int or a 'NNNb' string), not a range or list."
        )
    elif key_ids[0] not in expanded:
        errors.append(
            f"section '{sec_name}': key_cast {key_cfg!r} is not one of "
            "the section's cast_numbers."
        )


def _check_section_casts_exist(
    nc_dir: Path,
    expanded_sections: dict[str, list[tuple[int, str]]],
    errors: list[str],
) -> None:
    """Check that each section's casts have files under the CTD root (``--strict``)."""
    nc_cast_nums = _parse_cast_nums_from_dir(nc_dir)
    for sec_name, cast_list in expanded_sections.items():
        for cast_num, _suffix in cast_list:
            if cast_num not in nc_cast_nums:
                errors.append(
                    f"section '{sec_name}': cast {cast_num} not found in {nc_dir}"
                )


def _check_preferred_sensors(
    cfg: dict, nc_dir: Path | None, errors: list[str], warnings: list[str]
) -> None:
    """Reconcile the preferred-sensor declaration with the per-cast sensor serials."""
    # Preferred-sensor declaration (preferred_sensor.tc / preferred_sensor.oxygen)
    # reconciled against the per-cast sensor serials, so a bad declaration surfaces here
    # rather than at compile.  Read-only: warnings, never an error.  Uses the same
    # reconciliation the compile runs, so both report identically.
    try:
        processing_cfg = processing_view(cfg)
    except ValueError as exc:
        errors.append(str(exc))
        processing_cfg = {}
    if (
        nc_dir is not None
        and nc_dir.exists()
        and any(processing_cfg.get(g.config_key) for g in GROUPS)
    ):
        catalog_by_cast = _read_catalog_by_cast(nc_dir, warnings)
        if catalog_by_cast:
            warnings.extend(
                validate_preferred_against_catalog(processing_cfg, catalog_by_cast)
            )


def _read_catalog_by_cast(nc_dir: Path, warnings: list[str]) -> dict[int, list[dict]]:
    """Read each cast's ``SENSOR_*`` catalog, keyed by integer cast number.

    Uses :func:`~ctdcast.processors.stage_layout.select_best_available` — the one place the
    best-available stage precedence lives — so validate reconciles against the same file the
    compile does, and opens one file per cast (not one per stage).  Collapses to one catalog
    per cast number via :func:`~ctdcast.processors.sensor_catalog.catalog_by_cast_number`,
    which also warns when a lettered sibling (010/010b) carries different serials.  Serials
    are stage-invariant, so any stage file answers the reconciliation.  A file that fails to
    open is reported as a warning and skipped — this is a read-only check, never an error.
    """
    import xarray as xr

    per_identity: list[tuple[tuple[int, str], list[dict]]] = []
    for cast_id, path, _stage in select_best_available(nc_dir):
        try:
            with xr.open_dataset(path, engine="netcdf4", decode_timedelta=False) as ds:
                records = read_cast_sensor_catalog(ds)
        except Exception as exc:  # noqa: BLE001  # I/O boundary: skip, do not fail validate
            warnings.append(f"could not read sensor catalog from {path.name}: {exc}")
            continue
        if records:
            per_identity.append((cast_id, records))
    catalog_by_cast, sibling_warnings = catalog_by_cast_number(per_identity)
    warnings.extend(sibling_warnings)
    return catalog_by_cast


def _duplicate_top_level_keys(path: Path) -> dict[str, int]:
    """Return ``{key: count}`` for any top-level YAML key appearing more than once.

    Scans the raw text rather than the parsed object, because parsing is exactly
    what destroys the evidence: ``yaml.safe_load`` keeps the last occurrence of a
    repeated key and reports nothing.

    Parameters
    ----------
    path : Path
        Config file to scan.

    Returns
    -------
    dict of str to int
        Keys seen more than once, with their occurrence counts. Empty when the
        file is well formed or unreadable.
    """
    counts: dict[str, int] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    for line in text.splitlines():
        # A top-level key starts in column 0 and is not a comment or list item.
        if not line or line[0] in " \t#-":
            continue
        key, sep, _ = line.partition(":")
        if not sep:
            continue
        key = key.strip()
        if key:
            counts[key] = counts.get(key, 0) + 1
    return {k: n for k, n in counts.items() if n > 1}


def _parse_cast_nums_from_dir(nc_dir: Path) -> set[int]:
    """Return the cast numbers present under a stage root.

    Walks ``stageN/`` as well as the root itself and defers to
    :func:`ctdcast.identity.cast_id_from_name`, which already knows that the cast
    number is the *last* 3+-digit group — so a cruise or leg number earlier in the
    stem is not mistaken for it — and that a letter suffix may be appended or
    underscore-separated.

    A local re-implementation drifted from that: taking the digits of the final
    underscore-separated field read ``msm_142_1_029_1sec_stage1`` as cast 1 and
    dropped ``mixsed2_030_b_stage1`` entirely, so ``--strict`` could pass on the
    wrong casts or report present casts as missing.

    Parameters
    ----------
    nc_dir : Path
        The instrument stage root.

    Returns
    -------
    set of int
        Cast numbers found; a lettered cast contributes its number.
    """
    nums: set[int] = set()
    for path in [*nc_dir.glob("stage*/*.nc"), *nc_dir.glob("*.nc")]:
        # A compiled product sits at the root beside the stage directories, and a
        # non-default name containing digits parses as a cast: `msm_142_profiles`
        # reads as cast 142. No per-cast file ends in `profiles`, so that is the
        # discriminator.
        if path.stem.endswith("profiles"):
            continue
        parsed = cast_id_from_name(path.stem)
        if parsed is not None:
            nums.add(parsed[0])
    return nums


def _check_output_folder(
    label: str, folder: Path, errors: list[str], warnings: list[str]
) -> None:
    """Add an error or a warning for an output folder that does not exist yet.

    Parameters
    ----------
    label : str
        The config key, for the message.
    folder : pathlib.Path
        The folder.
    errors, warnings : list of str
        Collected messages; one is appended unless the folder exists.
    """
    kind, text = output_folder_problem(folder)
    if kind == "error":
        errors.append(f"{label}: {text}")
    elif kind == "create":
        warnings.append(f"{label} does not exist yet: {text}.")
