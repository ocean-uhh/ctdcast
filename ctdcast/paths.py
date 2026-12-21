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

import os
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from ctdcast.config.loader import ConfigError, load_yaml


@dataclass(frozen=True)
class DataKey:
    """One path a cruise's data need: its paths-file key and the config key it supplies.

    Attributes
    ----------
    paths_key : str
        The key in a paths file (``*_dir`` a folder, ``*_path`` a file).
    config_key : str
        The key in the cruise config's ``data:`` block, or ``output.dir``.
    aliases : tuple of str
        Older spellings of *config_key* still read.
    output : bool
        True for a folder ctdcast creates and writes into.
    """

    paths_key: str
    config_key: str
    aliases: tuple[str, ...] = ()
    output: bool = False


#: Every path a cruise's data need: the one table the paths file, the config loader and
#: ``validate`` read.
DATA_KEYS: tuple[DataKey, ...] = (
    DataKey("hex_dir", "hex_dir"),
    DataKey("cnv_dir", "cnv_dir"),
    DataKey("ladcp_dir", "ladcp_dir"),
    DataKey("proc_dir", "ctd_root", ("nc_dir",), output=True),
    DataKey("ladcp_proc_dir", "ladcp_root", ("ladcp_nc",), output=True),
    DataKey("report_dir", "output.dir", output=True),
    DataKey("bathy_path", "gebco_nc"),
    DataKey("ship_track_path", "ship_track"),
    DataKey("profiles_path", "profiles_nc"),
    DataKey("ladcp_profiles_path", "ladcp_profiles_nc"),
)

#: Each paths-file key, with the cruise-config key it supplies.
PATHS_FIELDS: dict[str, str] = {k.paths_key: k.config_key for k in DATA_KEYS}

#: Each cruise-config spelling of a data path, as ``block.key`` (old spellings included), ->
#: the paths-file key that replaces it.  The converter, the loader's deprecation warning and
#: the migration page's test read this one table.
CONFIG_PATH_KEYS: dict[str, str] = {
    f"{block or 'data'}.{spelled}": key.paths_key
    for key in DATA_KEYS
    for block, _, name in [key.config_key.rpartition(".")]
    for spelled in (name, *key.aliases)
}


def is_given(value: object) -> bool:
    """Return whether a config value names a path: not ``None`` and not blank.

    Parameters
    ----------
    value : object
        A value from a config or paths file.

    Returns
    -------
    bool
        ``False`` for ``None``, ``""`` and whitespace, which a template leaves as "not set".
    """
    return value is not None and str(value).strip() != ""


#: Config keys that name a file but are not data (the cast groupings), resolved the same way.
CONFIG_FILE_KEYS: tuple[str, ...] = ("groupings_yaml", "section_yaml")

#: A paths file's name ends with this; ``<config stem>.paths.yaml`` beside a config is read
#: with it.
PATHS_FILE_SUFFIX = ".paths.yaml"

#: The block a shared paths file keeps ctdcast's keys in.
BLOCK = "ctdcast"

#: Folders whose sub-folders are mount points: a path that exists only as far as one of
#: these names a drive that is not mounted.
MOUNT_FOLDERS: tuple[str, ...] = ("/Volumes", "/media", "/mnt", "/run/media")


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
        path = absolute(path)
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


def paths_file_beside(config: Path | str) -> Path | None:
    """Return ``<config stem>.paths.yaml`` beside *config* when it exists.

    Parameters
    ----------
    config : str or pathlib.Path
        A cruise config.

    Returns
    -------
    pathlib.Path or None
        The paths file, or ``None``.
    """
    config = Path(config)
    beside = config.with_name(f"{config.stem}{PATHS_FILE_SUFFIX}")
    return beside if beside.is_file() else None


def paths_text(entries: dict[str, str], header: str = "") -> str:
    """Return a paths file's text: *entries* in :data:`DATA_KEYS` order, one per line.

    Parameters
    ----------
    entries : dict of str to str
        Paths-file key -> path as it should be written.
    header : str, optional
        Comment lines (each starting ``#``) put at the top.

    Returns
    -------
    str
        YAML text; an empty mapping (``{}``) when *entries* is empty.
    """
    import yaml

    ordered = {
        k.paths_key: entries[k.paths_key] for k in DATA_KEYS if k.paths_key in entries
    }
    body = yaml.safe_dump(ordered, sort_keys=False) if ordered else "{}\n"
    return f"{header}{body}"


def absolute(path: Path | str) -> Path:
    """Return *path* absolute, ``~`` expanded, without following symlinks.

    A mounted drive reached through a symlink keeps the name it was given, so a path made
    relative to it stays on the drive wherever the drive is mounted.

    Parameters
    ----------
    path : str or pathlib.Path
        The path as given.

    Returns
    -------
    pathlib.Path
        The absolute path.
    """
    return Path(os.path.abspath(Path(path).expanduser()))  # noqa: PTH100  # resolve() follows symlinks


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
    return absolute(given if given.is_absolute() else base / given)


def output_folder_problem(folder: Path) -> tuple[str, str]:
    """Say whether ctdcast may write into the output folder *folder*, and what it would create.

    Parameters
    ----------
    folder : pathlib.Path
        An absolute output folder (a CTD or LADCP root, the report folder).

    Returns
    -------
    tuple of (str, str)
        ``("error", text)`` when *folder*, or the nearest existing folder above it, is the
        filesystem root, a mount folder (:data:`MOUNT_FOLDERS`, ``/media/<user>``), or an
        empty folder directly inside one that is not itself mounted (``/mnt/ship``): a drive
        that is not mounted, where a run would otherwise write to the local disk.
        Otherwise ``("ok", "")`` when it exists, or ``("create", text)`` naming the folders
        a run creates (and any empty folder on the way).
    """
    missing: list[Path] = []
    existing = folder
    while not existing.exists() and existing != existing.parent:
        missing.append(existing)
        existing = existing.parent
    missing.reverse()
    empty = existing.is_dir() and not any(existing.iterdir())
    why = _unmounted(existing, empty)
    if why:
        where = (
            f"{folder} is {why}"
            if existing == folder
            else f"{folder} does not exist, and the nearest folder above it that does, "
            f"{existing}, is {why}"
        )
        return "error", (
            f"{where}: is the drive mounted? Create the folder by hand if this is the "
            f"right place."
        )
    if not missing:
        return "ok", ""
    names = ", ".join(str(m) for m in missing)
    note = (
        f" ({existing} is empty: if a drive should be mounted there, it is not)"
        if empty
        else ""
    )
    return "create", f"the first run creates {len(missing)} folder(s): {names}{note}"


def require_output_folder(folder: Path | str) -> None:
    """Raise unless ctdcast may write into the output folder *folder*.

    Parameters
    ----------
    folder : str or pathlib.Path
        An output folder.

    Raises
    ------
    FileNotFoundError
        When :func:`output_folder_problem` reports an error: a drive that is not mounted.
    """
    kind, text = output_folder_problem(absolute(folder))
    if kind == "error":
        raise FileNotFoundError(text)


def _unmounted(existing: Path, empty: bool) -> str:
    """Return why *existing* looks like a drive that is not mounted, or ``""``."""
    text = existing.as_posix()
    parent = existing.parent.as_posix()
    if existing == existing.parent:
        return "the filesystem root"
    if text in MOUNT_FOLDERS:
        return "a mount folder"
    if parent in ("/media", "/run/media"):
        return "a user's mount folder"
    if parent in MOUNT_FOLDERS and empty and not os.path.ismount(existing):
        return "an empty mount point"
    return ""
