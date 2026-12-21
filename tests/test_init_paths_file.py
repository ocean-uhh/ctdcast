"""How a cruise is set up with a paths file: ``ctdcast init`` and ``ctdcast paths``."""

from __future__ import annotations

import argparse
import re
import warnings
from pathlib import Path

import pytest
import yaml

from ctdcast.cli import init as _init
from ctdcast.cli import paths as _paths_cmd
from ctdcast.config.loader import CONFIG_PATHS_REMOVED_IN, load_cruise_config
from ctdcast.paths import CONFIG_PATH_KEYS, DATA_KEYS, Paths

REPO = Path(__file__).resolve().parents[1]


def _write(path: Path, content: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def _paths_ns(
    config: Path, out: Path | None = None, force: bool = False, block: bool = False
) -> argparse.Namespace:
    return argparse.Namespace(config=config, out=out, force=force, block=block)


def test_init_writes_a_config_without_paths_and_a_paths_file(tmp_path):
    ns = argparse.Namespace(
        dest=tmp_path / "cruise.yaml",
        sections=False,
        force=False,
        interactive=False,
        auto_section=False,
        dx_diameter=1.0,
        dx_section=50.0,
        max_turn_deg=45.0,
        min_run_casts=4,
        max_section_casts=25,
    )
    assert _init.run(ns) == 0
    cfg = yaml.safe_load((tmp_path / "cruise.yaml").read_text())
    assert _paths_cmd.config_paths(cfg) == ({}, [])
    assert (tmp_path / "cruise.paths.yaml").is_file()
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        loaded = load_cruise_config(tmp_path / "cruise.yaml")
    assert Path(loaded["output"]["dir"]) == tmp_path / "outputs" / "ctd_report"


def test_paths_file_beside_the_config_is_read_without_paths_flag(tmp_path):
    _write(tmp_path / "msm142.yaml", {"cruise_info": {"name": "MSM142"}})
    _write(tmp_path / "msm142.paths.yaml", {"proc_dir": "nc", "bathy_path": "gebco.nc"})
    cfg = load_cruise_config(tmp_path / "msm142.yaml")
    assert Path(cfg["data"]["ctd_root"]) == tmp_path / "nc"
    assert Path(cfg["data"]["gebco_nc"]) == tmp_path / "gebco.nc"


def test_paths_flag_wins_over_the_file_beside_the_config(tmp_path):
    _write(tmp_path / "msm142.yaml", {})
    _write(tmp_path / "msm142.paths.yaml", {"proc_dir": "beside"})
    other = _write(tmp_path / "elsewhere" / "ship.paths.yaml", {"proc_dir": "nc"})
    cfg = load_cruise_config(tmp_path / "msm142.yaml", other)
    assert Path(cfg["data"]["ctd_root"]) == tmp_path / "elsewhere" / "nc"


def test_paths_command_output_resolves_like_the_config(tmp_path, capsys):
    data = {
        "ctd_root": "nc",
        "cnv_dir": "../raw/cnv",
        "gebco_nc": "/abs/gebco.nc",
        "groupings_yaml": "groups.yaml",
    }
    cfg_path = _write(
        tmp_path / "repo" / "msm142.yaml", {"data": data, "output": {"dir": "rep"}}
    )
    with pytest.warns(DeprecationWarning):
        old = load_cruise_config(cfg_path)
    assert _paths_cmd.run(_paths_ns(cfg_path)) == 0
    out, err = capsys.readouterr()
    assert "groupings_yaml" not in out
    assert "data.ctd_root" in err
    assert "output.dir" in err

    beside = tmp_path / "repo" / "msm142.paths.yaml"
    beside.write_text(out, encoding="utf-8")
    _write(cfg_path, {"data": {"groupings_yaml": "groups.yaml"}})
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        new = load_cruise_config(cfg_path)
    assert new["data"] == old["data"]
    assert new["output"]["dir"] == old["output"]["dir"]
    assert Paths.from_file(beside).proc_dir == tmp_path / "repo" / "nc"


def test_paths_command_writes_file_and_refuses_to_overwrite(tmp_path):
    cfg_path = _write(tmp_path / "c.yaml", {"data": {"ctd_root": "nc"}})
    out = tmp_path / "c.paths.yaml"
    assert _paths_cmd.run(_paths_ns(cfg_path, out)) == 0
    assert yaml.safe_load(out.read_text()) == {"proc_dir": "nc"}
    assert _paths_cmd.run(_paths_ns(cfg_path, out)) == 1
    assert _paths_cmd.run(_paths_ns(cfg_path, out, force=True)) == 0


def test_paths_command_on_a_config_without_paths(tmp_path, capsys):
    cfg_path = _write(tmp_path / "c.yaml", {"cruise_info": {"name": "X"}})
    assert _paths_cmd.run(_paths_ns(cfg_path)) == 0
    assert "nothing to move" in capsys.readouterr().err
    assert _paths_cmd.run(_paths_ns(tmp_path / "missing.yaml")) == 1


def test_demo_config_holds_no_paths():
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        cfg = load_cruise_config(REPO / "config_demo.yaml")
    assert Path(cfg["data"]["ctd_root"]) == REPO / "tests" / "fixtures" / "nc"
    assert {k.paths_key for k in DATA_KEYS} >= set(
        yaml.safe_load((REPO / "config_demo.paths.yaml").read_text())
    )


def test_wizard_prefills_from_the_paths_file_and_writes_it_back(tmp_path, monkeypatch):
    _write(
        tmp_path / "c.yaml",
        {"data": {"groupings_yaml": "g.yaml"}, "cruise_info": {"cruise": "MSM142"}},
    )
    given = {
        "proc_dir": "nc",
        "ladcp_dir": "ladcp",
        "bathy_path": "/x/gebco.nc",
        "report_dir": "rep",
    }
    _write(tmp_path / "c.paths.yaml", {"ctdcast": given})
    (tmp_path / "nc").mkdir()
    (tmp_path / "ladcp").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", lambda *_a, **_k: "")
    ns = argparse.Namespace(
        dest=Path("c.yaml"),
        sections=False,
        force=True,
        interactive=True,
        auto_section=False,
        dx_diameter=1.0,
        dx_section=50.0,
        max_turn_deg=45.0,
        min_run_casts=4,
        max_section_casts=25,
    )
    assert _init.run(ns) == 0
    written = yaml.safe_load((tmp_path / "c.paths.yaml").read_text())
    assert written == {"ctdcast": {**given, "ladcp_proc_dir": "ladcp_nc"}}
    cfg = yaml.safe_load((tmp_path / "c.yaml").read_text())
    assert "output" not in cfg
    assert set(cfg["data"]) == {"groupings_yaml"}


def test_paths_command_block_form_is_read_as_the_ctdcast_block(tmp_path, capsys):
    cfg_path = _write(
        tmp_path / "c.yaml", {"data": {"ctd_root": "nc", "gebco_nc": "g.nc"}}
    )
    assert _paths_cmd.run(_paths_ns(cfg_path, block=True)) == 0
    out = capsys.readouterr().out
    shared = tmp_path / "cruise.paths.yaml"
    shared.write_text(out + "caldip:\n  raw_dir: caldip/raw\n", encoding="utf-8")
    found = Paths.from_file(shared)
    assert found.proc_dir == tmp_path / "nc"
    assert found.bathy_path == tmp_path / "g.nc"


@pytest.mark.parametrize("old", sorted(CONFIG_PATH_KEYS))
def test_config_path_still_read_with_one_warning_naming_its_removal(tmp_path, old):
    block, name = old.split(".", 1)
    cfg_path = _write(tmp_path / "c.yaml", {block: {name: "somewhere"}})
    with pytest.warns(DeprecationWarning) as caught:
        cfg = load_cruise_config(cfg_path)
    texts = [str(w.message) for w in caught if f"`{old}`" in str(w.message)]
    assert len(texts) == 1
    assert CONFIG_PATHS_REMOVED_IN in texts[0]
    assert f"`{CONFIG_PATH_KEYS[old]}`" in texts[0]
    assert Path(cfg[block][name]) == tmp_path / "somewhere"


def test_migration_page_lists_each_moved_key():
    text = (REPO / "docs" / "source" / "migrating_0_5_0.rst").read_text(
        encoding="utf-8"
    )
    for old, new in CONFIG_PATH_KEYS.items():
        row = rf"\* - ``{re.escape(old)}``\n\s+- ``{re.escape(new)}``"
        assert re.search(row, text), old
    assert CONFIG_PATHS_REMOVED_IN in text


def _wizard_ns(dest: Path, force: bool = True) -> argparse.Namespace:
    return argparse.Namespace(
        dest=dest,
        sections=False,
        force=force,
        interactive=True,
        auto_section=False,
        dx_diameter=1.0,
        dx_section=50.0,
        max_turn_deg=45.0,
        min_run_casts=4,
        max_section_casts=25,
    )


def test_wizard_keeps_other_tools_and_unasked_keys_in_a_shared_paths_file(
    tmp_path, monkeypatch
):
    shared = {
        "caldip": {"raw_dir": "caldip/raw"},
        "ctdcast": {
            "proc_dir": "nc",
            "hex_dir": "raw",
            "ladcp_dir": "ladcp",
            "ladcp_proc_dir": "mine",
        },
    }
    _write(tmp_path / "c.paths.yaml", shared)
    (tmp_path / "nc").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", lambda *_a, **_k: "")
    assert not (tmp_path / "c.yaml").exists()
    assert _init.run(_wizard_ns(Path("c.yaml"), force=False)) == 0
    written = yaml.safe_load((tmp_path / "c.paths.yaml").read_text())
    assert written["caldip"] == shared["caldip"]
    assert written["ctdcast"] == {
        **shared["ctdcast"],
        "report_dir": "outputs/ctd_report",
    }


def test_wizard_keeps_unasked_keys_in_a_flat_paths_file(tmp_path, monkeypatch):
    _write(tmp_path / "c.yaml", {"data": {"groupings_yaml": "g.yaml"}})
    flat = {"proc_dir": "nc", "hex_dir": "raw", "report_dir": "rep"}
    _write(tmp_path / "c.paths.yaml", flat)
    (tmp_path / "nc").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", lambda *_a, **_k: "")
    assert _init.run(_wizard_ns(Path("c.yaml"))) == 0
    assert yaml.safe_load((tmp_path / "c.paths.yaml").read_text()) == flat


def test_paths_command_refuses_to_write_over_its_config(tmp_path):
    cfg_path = _write(tmp_path / "c.yaml", {"data": {"ctd_root": "nc"}})
    before = cfg_path.read_text()
    assert _paths_cmd.run(_paths_ns(cfg_path, cfg_path, force=True)) == 1
    assert cfg_path.read_text() == before


def test_config_path_table_maps_old_spellings_to_paths_file_keys():
    assert CONFIG_PATH_KEYS["data.ctd_root"] == "proc_dir"
    assert CONFIG_PATH_KEYS["data.nc_dir"] == "proc_dir"
    assert CONFIG_PATH_KEYS["data.ladcp_nc"] == "ladcp_proc_dir"
    assert CONFIG_PATH_KEYS["data.gebco_nc"] == "bathy_path"
    assert CONFIG_PATH_KEYS["output.dir"] == "report_dir"
    assert "data.groupings_yaml" not in CONFIG_PATH_KEYS


def test_a_blank_config_path_is_not_a_path_and_does_not_warn(tmp_path):
    cfg_path = _write(tmp_path / "c.yaml", {"data": {"ctd_root": "", "gebco_nc": None}})
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        load_cruise_config(cfg_path)
    assert _paths_cmd.config_paths(yaml.safe_load(cfg_path.read_text())) == ({}, [])


def test_cli_prints_each_config_path_warning_once(tmp_path, monkeypatch, capsys):
    import sys

    from ctdcast.cli import main

    cfg = _write(
        tmp_path / "c.yaml",
        {
            "data": {"ctd_root": str(tmp_path / "nc")},
            "output": {"dir": str(tmp_path / "rep")},
        },
    )
    monkeypatch.setattr(sys, "argv", ["ctdcast", "validate", str(cfg)])
    with pytest.raises(SystemExit):
        main()
    err = capsys.readouterr().err
    assert err.count("WARNING: config: `data.ctd_root` is deprecated") == 1
    assert err.count("WARNING: config: `output.dir` is deprecated") == 1
    assert "use `proc_dir` in the paths file" in err
