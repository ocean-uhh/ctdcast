"""The paths file: ``ctdcast.paths.Paths`` and how a command reads it with the cruise config."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import xarray as xr
import yaml

from ctdcast.cli import process as _process
from ctdcast.cli._paths import move_paths_file
from ctdcast.config.loader import ConfigError, load_cruise_config
from ctdcast.paths import Paths

HEX_SLICE = Path(__file__).parent / "fixtures" / "hex_slice"


def _write(path: Path, content: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def test_relative_entries_are_relative_to_the_paths_file(tmp_path):
    f = _write(tmp_path / "repo" / "msm142.paths.yaml", {"hex_dir": "../data/raw"})
    assert Paths.from_file(f).hex_dir == tmp_path / "repo" / ".." / "data" / "raw"


def test_ctdcast_block_is_read_and_other_tools_blocks_ignored(tmp_path):
    f = _write(
        tmp_path / "cruise.paths.yaml",
        {
            "ctdcast": {"proc_dir": "ctd", "report_dir": "outputs/ctd"},
            "caldip": {"raw_dir": "caldip/raw"},
        },
    )
    found = Paths.from_file(f)
    assert found.proc_dir == tmp_path / "ctd"
    assert found.report_dir == tmp_path / "outputs" / "ctd"
    assert set(found.given()) == {"proc_dir", "report_dir"}


def test_tilde_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    f = _write(tmp_path / "p.paths.yaml", {"bathy_path": "~/gebco/GEBCO_2025.nc"})
    assert Paths.from_file(f).bathy_path == tmp_path / "gebco" / "GEBCO_2025.nc"


def test_unknown_key_names_the_allowed_keys(tmp_path):
    f = _write(tmp_path / "p.paths.yaml", {"ctd_root": "ctd"})
    with pytest.raises(ConfigError, match=r"unknown key\(s\) \['ctd_root'\].*proc_dir"):
        Paths.from_file(f)


def test_value_that_is_not_a_path_is_refused(tmp_path):
    f = _write(tmp_path / "p.paths.yaml", {"proc_dir": ["a", "b"]})
    with pytest.raises(ConfigError, match="proc_dir must be a path"):
        Paths.from_file(f)


def test_missing_paths_file(tmp_path):
    with pytest.raises(FileNotFoundError, match="Paths file not found"):
        Paths.from_file(tmp_path / "none.paths.yaml")


def test_config_paths_are_relative_to_the_config_file(tmp_path, monkeypatch):
    cfg = _write(
        tmp_path / "repo" / "config" / "ctd" / "cruise.yaml",
        {"data": {"ctd_root": "../../ctd"}, "output": {"dir": "report"}},
    )
    monkeypatch.chdir(tmp_path)
    loaded = load_cruise_config(cfg)
    folder = cfg.resolve().parent
    assert loaded["data"]["ctd_root"] == str(folder / "../../ctd")
    assert loaded["output"]["dir"] == str(folder / "report")


def test_paths_file_fills_the_config_under_its_own_keys(tmp_path):
    cfg = _write(tmp_path / "cruise.yaml", {"cruise_info": {"cruise_id": "x"}})
    paths = _write(
        tmp_path / "drive" / "ctdcast.paths.yaml",
        {
            "hex_dir": "raw",
            "proc_dir": "ctd",
            "ladcp_proc_dir": "ladcp",
            "report_dir": "report",
            "bathy_path": "GEBCO.nc",
        },
    )
    data = load_cruise_config(cfg, paths)
    drive = tmp_path / "drive"
    assert data["data"]["hex_dir"] == str(drive / "raw")
    assert data["data"]["ctd_root"] == str(drive / "ctd")
    assert data["data"]["ladcp_root"] == str(drive / "ladcp")
    assert data["data"]["gebco_nc"] == str(drive / "GEBCO.nc")
    assert data["output"]["dir"] == str(drive / "report")


@pytest.mark.parametrize(
    ("config_data", "config_output", "paths_key"),
    [
        ({"ctd_root": "/a"}, {}, "proc_dir"),
        ({"nc_dir": "/a"}, {}, "proc_dir"),
        ({}, {"dir": "/r"}, "report_dir"),
    ],
)
def test_a_path_in_both_files_is_an_error(
    tmp_path, config_data, config_output, paths_key
):
    content: dict = {"data": config_data}
    if config_output:
        content["output"] = config_output
    cfg = _write(tmp_path / "cruise.yaml", content)
    paths = _write(tmp_path / "p.paths.yaml", {paths_key: "x"})
    with pytest.raises(ConfigError, match=f"{paths_key} is in the paths file"):
        load_cruise_config(cfg, paths)


def test_paths_file_before_the_config_becomes_the_paths_option():
    argv = ["run", "msm142.paths.yaml", "msm142.yaml", "--stage", "1"]
    assert move_paths_file(argv) == [
        "run",
        "msm142.yaml",
        "--stage",
        "1",
        "--paths",
        "msm142.paths.yaml",
    ]
    assert move_paths_file(["run", "msm142.yaml"]) == ["run", "msm142.yaml"]


def _stage1_from_drive(drive: Path, cfg: Path) -> xr.Dataset:
    args = _process.build_parser().parse_args(
        [str(cfg), "--paths", str(drive / "CTD" / "ctdcast" / "ctdcast.paths.yaml")]
        + ["--stage", "1", "--force"]
    )
    assert _process.run(args) == 0
    (stage1,) = sorted((drive / "CTD" / "ctdcast" / "proc" / "stage1").glob("*.nc"))
    with xr.open_dataset(stage1, engine="netcdf4") as ds:
        return ds.load()


def test_a_drive_mounted_in_two_places_gives_the_same_stage_files(tmp_path):
    """The at-sea case: the paths file sits on the drive, each laptop mounts it elsewhere."""
    cfg = _write(tmp_path / "repo" / "config" / "ctd" / "cruise.yaml", {})
    first = tmp_path / "laptop_a" / "SHIPDRIVE"
    shutil.copytree(HEX_SLICE, first / "CTD" / "raw")
    _write(
        first / "CTD" / "ctdcast" / "ctdcast.paths.yaml",
        {"hex_dir": "../raw", "proc_dir": "proc"},
    )
    a = _stage1_from_drive(first, cfg)

    second = tmp_path / "laptop_b" / "mnt" / "SHIPDRIVE"
    second.parent.mkdir(parents=True)
    shutil.move(first, second)
    shutil.rmtree(second / "CTD" / "ctdcast" / "proc")
    b = _stage1_from_drive(second, cfg)

    assert sorted(a.data_vars) == sorted(b.data_vars)
    xr.testing.assert_identical(a.drop_attrs(), b.drop_attrs())
