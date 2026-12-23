"""Integrity tests for the index section-manifest (``reports/_index.py``).

The index panels are pre-rendered, so these resolve ``INDEX_DEFAULT`` against a
hand-built ``IndexPageCtx`` (payloads are opaque base64 placeholders — the test
exercises numbering, gating and anchors, not figure content) plus static checks.
The rendered index HTML is covered end-to-end by the golden/integration suite.
"""

from __future__ import annotations

from ctdcast.reports._plots import RenderedPanel
from ctdcast.reports.index import (
    INDEX_DEFAULT,
    INDEX_PANELS,
    IndexPageCtx,
    resolve_index,
)
from ctdcast.reports.section import SECTION_DEFAULT


def _ctx(
    *, map_b64="MAP", physics=("CT", "SA"), biogeo=("O2",), velocity=("U", "V"), ts=True
) -> IndexPageCtx:
    """Build an IndexPageCtx with placeholder payloads for the requested panels."""
    return IndexPageCtx(
        map_b64=map_b64,
        physics_panels=tuple(RenderedPanel(b64="x", title=t, short=t) for t in physics),
        biogeo_panels=tuple(RenderedPanel(b64="x", title=t, short=t) for t in biogeo),
        velocity_panels=tuple(
            RenderedPanel(b64="x", title=t, short=t) for t in velocity
        ),
        ts_panels=(RenderedPanel(b64="x", title="hist"),) if ts else (),
    )


def test_registry_ids_match_profile_references() -> None:
    """Every string panel id referenced by the profile exists in the registry."""
    referenced = {
        p for sec in INDEX_DEFAULT.entries for p in sec.panels if isinstance(p, str)
    }
    assert referenced <= set(INDEX_PANELS)


def test_ids_are_subset_of_section_page_ids() -> None:
    """The index reuses the section page's slugs, including Velocity."""
    index_ids = {sec.id for sec in INDEX_DEFAULT.entries}
    section_ids = {sec.id for sec in SECTION_DEFAULT.entries}
    assert index_ids <= section_ids
    assert "velocity" in index_ids


def test_numbering_contiguous_full_page() -> None:
    """A complete cruise numbers Map..T–S as 1..5 with no stubs."""
    report = resolve_index(_ctx())
    assert [s.number for s in report.sections] == ["1", "2", "3", "4", "5"]
    assert not any(p.is_stub for s in report.sections for p in s.panels)


def test_empty_velocity_omits_the_section() -> None:
    """No LADCP velocity panels → the Velocity section is dropped, not stubbed."""
    report = resolve_index(_ctx(velocity=()))
    assert "velocity" not in {s.id for s in report.sections}
    assert not any(p.is_stub for s in report.sections for p in s.panels)


def test_velocity_present_when_panels_exist() -> None:
    """LADCP velocity panels present → a Velocity section renders both U and V."""
    report = resolve_index(_ctx())
    vel = next(s for s in report.sections if s.id == "velocity")
    assert len(vel.panels) == 2


def test_map_dropped_and_renumbered_when_absent() -> None:
    """No map → Hydrography leads and the survivors renumber over it."""
    report = resolve_index(_ctx(map_b64=None))
    ids = [s.id for s in report.sections]
    assert "map" not in ids
    assert ids[0] == "hydrography"
    assert report.sections[0].number == "1"


def test_empty_ts_omits_the_section() -> None:
    """An empty T–S group drops the section rather than stubbing it."""
    report = resolve_index(_ctx(ts=False))
    assert "ts_diagram" not in {s.id for s in report.sections}


def test_has_velocity_section_reads_the_section_id(tmp_path):
    """A built page with the velocity section is recognised by its heading id, not the old anchor."""
    from ctdcast.reports.index import _has_velocity_section

    with_velocity = tmp_path / "with.html"
    with_velocity.write_text('<h2 id="velocity">6 Velocity (bottom track)</h2>')
    old_anchor_only = tmp_path / "old.html"
    old_anchor_only.write_text('<span id="s-ladcp"></span><h2 id="hydrography">1</h2>')
    assert _has_velocity_section(with_velocity)
    assert not _has_velocity_section(old_anchor_only)


def test_a_page_that_fails_to_import_does_not_stop_the_others(
    tmp_path, monkeypatch, capsys
):
    """A processing page that cannot be imported is reported FAILED; the sensors page is still built."""
    import sys

    from ctdcast.config.report_config import DEFAULT_REPORT_CONFIG
    from ctdcast.reports import _sensors, index

    built = []
    monkeypatch.setattr(index, "inventory_sources", lambda *_a: ([], True))
    monkeypatch.setattr(
        _sensors, "generate_sensors_page", lambda *a, **_k: built.append(a[1].name)
    )
    monkeypatch.setitem(sys.modules, "ctdcast.reports.processing", None)
    build = index._PageBuild(
        out_dir=tmp_path,
        force=False,
        skip_existing=False,
        profiles_path=tmp_path / "profiles.nc",
        ladcp_dir=None,
        ladcp_pattern=None,
        vmin_override={},
        vmax_override={},
        dbar_step=1,
        cruise_info={},
        inventory=None,
        generated_at="now",
        cfg=DEFAULT_REPORT_CONFIG,
    )
    failed = index._build_inventory_pages(build, "X", None, tmp_path / "missing.nc")
    assert failed == 1
    assert built == ["sbe_sensors.html"]
    assert "processing.html: FAILED" in capsys.readouterr().out
