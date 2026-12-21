"""The paths file: ``ctdcast.paths.Paths`` and how a command reads it with the cruise config."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ctdcast.cli._paths import move_paths_file
from ctdcast.config.loader import ConfigError, load_cruise_config
from ctdcast.paths import Paths, output_folder_problem

HEX_SLICE = Path(__file__).parent / "fixtures" / "hex_slice"


# Tests of a path written in the config: supported, with a warning, until 0.7.0.
CONFIG_FORM = pytest.mark.filterwarnings(
    "ignore:config. .(data|output)\\.:DeprecationWarning"
)


def _write(path: Path, content: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def test_relative_entries_are_relative_to_the_paths_file(tmp_path):
    f = _write(tmp_path / "repo" / "msm142.paths.yaml", {"hex_dir": "../data/raw"})
    assert Paths.from_file(f).hex_dir == tmp_path / "data" / "raw"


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


@CONFIG_FORM
def test_config_paths_are_relative_to_the_config_file(tmp_path, monkeypatch):
    cfg = _write(
        tmp_path / "repo" / "config" / "ctd" / "cruise.yaml",
        {"data": {"ctd_root": "../../ctd"}, "output": {"dir": "report"}},
    )
    monkeypatch.chdir(tmp_path)
    loaded = load_cruise_config(cfg)
    assert loaded["data"]["ctd_root"] == str(tmp_path / "repo" / "ctd")
    assert loaded["output"]["dir"] == str(cfg.parent / "report")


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
        ({"ctd_root": ""}, {}, "proc_dir"),
        ({"ctd_root": None}, {}, "proc_dir"),
    ],
)
@CONFIG_FORM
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


def test_paths_file_anywhere_after_the_command():
    argv = ["run", "--force", "c.paths.yaml", "c.yaml"]
    assert move_paths_file(argv) == [
        "run",
        "--force",
        "c.yaml",
        "--paths",
        "c.paths.yaml",
    ]


@pytest.mark.parametrize("command", ["convert", "draft", "init", "list", "inspect"])
def test_commands_without_paths_option_are_left_alone(command):
    argv = [command, "c.paths.yaml", "c.yaml"]
    assert move_paths_file(argv) == argv


@CONFIG_FORM
def test_symlinked_folder_is_kept_in_config_and_paths_file(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "SHIPDRIVE"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    cfg = _write(link / "cruise.yaml", {"data": {"hex_dir": "raw"}})
    paths = _write(link / "c.paths.yaml", {"proc_dir": "ctd"})
    data = load_cruise_config(cfg, paths)["data"]
    assert data["hex_dir"] == str(link / "raw")
    assert data["ctd_root"] == str(link / "ctd")


def test_institutions_file_is_relative_to_the_config(tmp_path):
    cfg = _write(
        tmp_path / "repo" / "cruise.yaml",
        {"cruise_info": {"institutions_file": "institutions.yaml"}},
    )
    loaded = load_cruise_config(cfg)
    assert loaded["cruise_info"]["institutions_file"] == str(
        cfg.parent / "institutions.yaml"
    )


def test_output_folder_that_exists_is_ok(tmp_path):
    assert output_folder_problem(tmp_path) == ("ok", "")


def test_output_folders_below_an_existing_one_are_listed(tmp_path):
    (tmp_path / "keep").write_text("x")
    kind, text = output_folder_problem(tmp_path / "a" / "b")
    assert kind == "create"
    assert "2 folder(s)" in text
    assert str(tmp_path / "a") in text


def test_output_folder_below_an_empty_folder_is_created_with_a_note(tmp_path):
    empty = tmp_path / "msm152"
    empty.mkdir()
    kind, text = output_folder_problem(empty / "CTD" / "ctdcast")
    assert kind == "create"
    assert "is empty: if a drive should be mounted there" in text


def test_empty_mount_point_inside_a_mount_folder_is_an_error(monkeypatch, tmp_path):
    import ctdcast.paths as paths_mod

    mount_folder = tmp_path / "mnt"
    (mount_folder / "ship").mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "MOUNT_FOLDERS", (mount_folder.as_posix(),))
    kind, text = output_folder_problem(mount_folder / "ship" / "SHIPDRIVE" / "CTD")
    assert kind == "error"
    assert "an empty mount point" in text


@pytest.mark.parametrize(
    "folder", ["/Volumes/ctdcast-no-such-drive/CTD", "/ctdcast-no-such/x"]
)
def test_output_folder_on_a_missing_drive_is_an_error(folder):
    assert output_folder_problem(Path(folder))[0] == "error"


@pytest.fixture
def unmounted(monkeypatch, tmp_path):
    """An empty mount point (``<tmp>/mnt/ship``) inside a mount folder, drive not mounted."""
    import ctdcast.paths as paths_mod

    mount_folder = tmp_path / "mnt"
    mount_point = mount_folder / "ship"
    mount_point.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "MOUNT_FOLDERS", (mount_folder.as_posix(),))
    return mount_point


def test_existing_empty_mount_point_is_an_error(unmounted):
    kind, text = output_folder_problem(unmounted)
    assert kind == "error"
    assert f"{unmounted} is an empty mount point" in text


def test_process_writes_nothing_on_an_unmounted_drive(unmounted):
    from ctdcast import process

    root = unmounted / "SHIPDRIVE" / "CTD" / "ctdcast"
    for stage in (1, 2, 3, "profiles"):
        with pytest.raises(FileNotFoundError, match="is the drive mounted"):
            process(stage=stage, hex_dir=HEX_SLICE, ctd_root=root)
    assert not any(unmounted.iterdir())


def test_report_writes_nothing_on_an_unmounted_drive(unmounted):
    from ctdcast.reports.index import report

    with pytest.raises(FileNotFoundError, match="is the drive mounted"):
        report(
            nc_dir=Path(__file__).parent / "fixtures" / "nc",
            profiles_path=Path(__file__).parent / "fixtures" / "profiles_demo.nc",
            groupings_yaml=None,
            out_dir=unmounted / "report",
        )
    assert not any(unmounted.iterdir())


def test_paths_option_with_equals_is_left_alone():
    argv = ["run", "c.yaml", "--paths=c.paths.yaml"]
    assert move_paths_file(argv) == argv


def test_missing_paths_file_is_a_one_line_cli_error(tmp_path, monkeypatch, capsys):
    import sys

    from ctdcast.cli import main

    cfg = _write(tmp_path / "c.yaml", {"cruise_info": {"cruise": "X"}})
    monkeypatch.setattr(
        sys,
        "argv",
        ["ctdcast", "validate", str(cfg), "--paths", str(tmp_path / "x.paths.yaml")],
    )
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 1
    assert "Paths file not found" in capsys.readouterr().err


@pytest.mark.parametrize("block", ["data", "output", "cruise_info"])
def test_a_block_that_is_not_a_mapping_is_a_config_error(tmp_path, block):
    cfg = _write(tmp_path / "c.yaml", {block: "/some/path"})
    with pytest.raises(ConfigError, match=f"{block}: must be a block of keys"):
        load_cruise_config(cfg)
