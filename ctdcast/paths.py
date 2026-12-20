"""Where a cruise's CTD and LADCP data are: the paths file (``<project>.paths.yaml``).

A cruise config says how to process the casts; the paths file says where the files are, so one
config runs on any machine that has the data. A relative path in the paths file is relative to
the paths file's folder, and ``~`` is expanded, so a paths file kept beside the data on a ship
drive works wherever each laptop mounts the drive.

The file holds the keys of :data:`PATHS_FIELDS` either at the top level or in a ``ctdcast:``
block (one paths file per repo, one block per tool); with a ``ctdcast:`` block, only that block
is read::

    ctdcast:
      hex_dir: ~/Dropbox/data/cruises/msm142/CTD/raw
      proc_dir: ~/Dropbox/data/cruises/msm142/CTD/ctdcast
      report_dir: outputs/report/ctd
      bathy_path: ../cruiseplan/data/bathymetry/GEBCO_2025.nc

Names follow the family rule: ``*_dir`` is a folder, ``*_path`` a file.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from ctdcast.config.loader import ConfigError, load_yaml

#: Each paths-file key, with the cruise-config key it replaces (``data:`` unless dotted).
PATHS_FIELDS: dict[str, str] = {
    "hex_dir": "hex_dir",
    "cnv_dir": "cnv_dir",
    "ladcp_dir": "ladcp_dir",
    "proc_dir": "ctd_root",
    "ladcp_proc_dir": "ladcp_root",
    "report_dir": "output.dir",
    "bathy_path": "gebco_nc",
    "ship_track_path": "ship_track",
    "profiles_path": "profiles_nc",
    "ladcp_profiles_path": "ladcp_profiles_nc",
}

#: Older spellings of cruise-config keys, read as the key they stand for.
CONFIG_ALIASES: dict[str, str] = {"nc_dir": "ctd_root", "ladcp_nc": "ladcp_root"}

#: The block a shared paths file keeps ctdcast's keys in.
BLOCK = "ctdcast"


@dataclass(frozen=True)
class Paths:
    """The folders and files of one cruise's CTD and LADCP data.

    Attributes
    ----------
    hex_dir : pathlib.Path or None
        Raw SBE 911plus ``.hex`` files with their ``.xmlcon``, one per cast.
    cnv_dir : pathlib.Path or None
        Sea-Bird CNV files, one per cast.
    ladcp_dir : pathlib.Path or None
        Processed LADCP profiles (``.mat``), one per cast.
    proc_dir : pathlib.Path or None
        The CTD folder ctdcast writes: ``stage1/`` to ``stage3/``, products and ``profiles.nc``.
    ladcp_proc_dir : pathlib.Path or None
        The LADCP folder ctdcast writes, with ``ladcp_profiles.nc``.
    report_dir : pathlib.Path or None
        The folder the report pages are written to.
    bathy_path : pathlib.Path or None
        The bathymetry netCDF (GEBCO) drawn on the maps.
    ship_track_path : pathlib.Path or None
        The ship track netCDF drawn on the maps.
    profiles_path : pathlib.Path or None
        ``profiles.nc`` when it is not ``<proc_dir>/profiles.nc``.
    ladcp_profiles_path : pathlib.Path or None
        ``ladcp_profiles.nc`` when it is not ``<ladcp_proc_dir>/ladcp_profiles.nc``.
    """

    hex_dir: Path | None = None
    cnv_dir: Path | None = None
    ladcp_dir: Path | None = None
    proc_dir: Path | None = None
    ladcp_proc_dir: Path | None = None
    report_dir: Path | None = None
    bathy_path: Path | None = None
    ship_track_path: Path | None = None
    profiles_path: Path | None = None
    ladcp_profiles_path: Path | None = None

    @classmethod
    def from_file(cls, path: Path | str) -> Paths:
        """Read a paths file.

        Parameters
        ----------
        path : str or pathlib.Path
            The paths file; ``~`` is expanded.

        Returns
        -------
        Paths
            Every path absolute: a relative entry is joined to the paths file's folder.

        Raises
        ------
        ConfigError
            The file is not YAML, is not a mapping, or has a key that is not in
            :data:`PATHS_FIELDS`, or a value that is not a string.
        FileNotFoundError
            The file does not exist.
        """
        path = Path(path).expanduser()
        if not path.is_file():
            msg = f"Paths file not found: {path}"
            raise FileNotFoundError(msg)
        content = load_yaml(path)
        content = {} if content is None else content
        if isinstance(content, dict) and BLOCK in content:
            content = content[BLOCK] or {}
        allowed = list(PATHS_FIELDS)
        if not isinstance(content, dict):
            msg = f"{path}: a paths file is a mapping with keys {allowed}."
            raise ConfigError(msg)
        unknown = sorted(str(k) for k in set(content) - set(allowed))
        if unknown:
            msg = f"{path}: unknown key(s) {unknown}; a paths file takes {allowed}."
            raise ConfigError(msg)
        found: dict[str, Path | None] = {}
        for key in allowed:
            value = content.get(key)
            if value is not None and not isinstance(value, str):
                msg = f"{path}: {key} must be a path, not {value!r}."
                raise ConfigError(msg)
            found[key] = resolve_path(value, path.parent)
        return cls(**found)

    def given(self) -> dict[str, Path]:
        """Return the fields that are set, by paths-file key.

        Returns
        -------
        dict of str to pathlib.Path
            Only the fields that are not ``None``.
        """
        return {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if getattr(self, f.name) is not None
        }


def resolve_path(value: Any, base: Path) -> Path | None:  # noqa: ANN401  # a YAML value
    """Return *value* as an absolute path: ``~`` expanded, a relative path joined to *base*.

    Parameters
    ----------
    value : str, pathlib.Path or None
        The path as written.
    base : pathlib.Path
        The folder a relative path is relative to.

    Returns
    -------
    pathlib.Path or None
        ``None`` for an empty value.
    """
    if value is None or str(value).strip() == "":
        return None
    given = Path(str(value)).expanduser()
    return given if given.is_absolute() else base / given
