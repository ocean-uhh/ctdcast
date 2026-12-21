"""Parse the acquisition (``*``) and start-time (``#``) header of an SBE CNV/HEX file.

These are pure functions over header text — no file I/O, no xarray. They recover
what a Sea-Bird deck unit and Seasave did to a cast *before* ctdcast ever read it:
the deck-unit conductivity advance (applied in hardware at acquisition and recorded
nowhere ctdcast previously looked), the system/NMEA clock pair, and which clock the
``start_time`` coordinate is anchored to.

The two verbatim blocks are ground truth; every typed field is a best-effort read on
top of them. A line the classifier does not recognise is kept in ``verbatim`` and
skipped — never dropped, never fatal. Absence of a deck-unit line means a different
instrument class, not "unaligned": it yields an empty :class:`DeckUnit`, not an error.

Header lines are matched with :meth:`str.splitlines`, which handles the CRLF endings
these Windows-written files carry, and whitespace inside a value is collapsed before
a timestamp is parsed (some writers emit ``NMEA UTC`` with a double space).

The header text is not read from a CNV file: it is already carried on every stage-1
file in the ``raw_metadata`` global attribute. :func:`header_from_raw_metadata`
extracts it from that JSON envelope, so nothing here opens a file.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime

from ctdcast.config.parameters import CNV_ALIASES

_SBE_TIME_FMT = "%b %d %Y %H:%M:%S"


def _canonical_var(channel: str, rename_map: dict[str, str] | None = None) -> str:
    """Rename an SBE channel to its ctdcast canonical name, or keep it if unmapped.

    *rename_map* is the cast's own ``{sbe_column_name: variable_name}`` built from each
    variable's ``original_name`` provenance — the authoritative, cast-specific rename that
    the reader actually applied. It wins over the static :data:`CNV_ALIASES` fallback, which
    does not cover every unit spelling (``c0mS/cm`` vs ``c0S/m``). A channel neither knows
    keeps its header name — a shown raw name is safer than a wrong rename.
    """
    key = channel.strip().lower()
    if rename_map and key in rename_map:
        return rename_map[key]
    return CNV_ALIASES.get(key, channel.strip())


# The SBE Data Processing step fields that name channels, read in one place each.  Every
# reader of a step's channels (the conformance ticks, the advisories, the stacked-advance
# check, the step parser) goes through these three.


def _adv_items(params: dict[str, str]) -> list[tuple[str, str]]:
    """Return Align CTD's ``adv`` field as ``(channel, seconds)`` pairs, in header order.

    ``adv = c0mS/cm 0.073, sbeox0V 3.000`` gives ``[("c0mS/cm", "0.073"), ("sbeox0V",
    "3.000")]``.  The seconds stay text (a caller decides what a non-number means); an item
    with no seconds gives ``(item, "")``.
    """
    out: list[tuple[str, str]] = []
    for item in (part.strip() for part in params.get("adv", "").split(",")):
        if not item:
            continue
        name, _, seconds = item.rpartition(" ")
        out.append((name.strip(), seconds) if name.strip() else (item, ""))
    return out


def _filter_groups(params: dict[str, str]) -> list[tuple[str, list[str], str]]:
    """Return Filter's two groups as ``(A or B, channels, time constant)``, A first, empty ones left out."""
    out: list[tuple[str, list[str], str]] = []
    for ab in ("A", "B"):
        chans = params.get(f"low_pass_{ab}_vars", "").split()
        if chans:
            out.append((ab, chans, params.get(f"low_pass_tc_{ab}", "")))
    return out


def _wfilter_actions(params: dict[str, str]) -> list[tuple[str, str, str]]:
    """Return Window Filter's ``action <channel> = <type>, <width>`` lines as ``(channel, type, width)``."""
    out: list[tuple[str, str, str]] = []
    for key, value in params.items():
        if key.startswith("action "):
            kind, _, width = (part.strip() for part in value.partition(","))
            out.append((key[len("action ") :].strip(), kind, width))
    return out


# One compiled pattern per recognised '*'-line shape. The '*' block is NOT
# ``key = value`` -- advance lines have no '=' at all -- so match by shape, never
# split on '='.
_RE_DECK_UNIT = re.compile(r"^\*\s*(SBE 11plus)\s+(V\s+[\d.]+[a-z]?)\b")
_RE_ADVANCE = re.compile(r"^\*\s*advance\s+(.+?)\s+([\d.]+)\s+seconds\s*$")
_RE_SCANS_AVG = re.compile(
    r"^\*\s*Number of Scans Averaged by the Deck Unit\s*=\s*(\d+)"
)
_RE_SYSTEM_UPLOAD = re.compile(r"^\*\s*System UpLoad Time\s*=\s*(.+?)\s*$")
_RE_SYSTEM_UTC = re.compile(r"^\*\s*System UTC\s*=\s*(.+?)\s*$")
_RE_NMEA_UTC = re.compile(r"^\*\s*NMEA UTC \(Time\)\s*=\s*(.+?)\s*$")
_RE_SEASAVE = re.compile(r"^\*\s*Software Version Seasave\s+(.+?)\s*$")
_RE_START_TIME = re.compile(r"^#\s*start_time\s*=\s*(.+?)\s*$")
# The provenance bracket is optional -- a start_time without one still yields its value.
_RE_START_BRACKET = re.compile(r"\[(.+?)\]")
_RE_INTERVAL = re.compile(
    r"^#\s*interval\s*=\s*(\w+)\s*:\s*([-+0-9.eE]+)", re.MULTILINE
)
# A '#' processing-module line (``# datcnv_date = ...``), used only to detect a chain
# that the bad_flag gate failed to capture. group(1) is the module token.
_RE_HASH_MODULE = re.compile(r"^#\s*(\w+)_\w[^=]*=")

# start_time bracket -> (clock, anchor). The bracket is "<clock>, <anchor>" and SBE is
# inconsistent with its own trailing period (the System form has one, the NMEA form does
# not), so it is split on the first comma and each half normalised (strip, drop a trailing
# period, casefold) before lookup -- never matched as a whole string. Absent or
# unrecognised halves resolve to "unknown".
_START_TIME_CLOCKS = {
    "system utc": "system",
    "nmea time": "nmea",
    "instrument's time stamp": "instrument",
}
_START_TIME_ANCHORS = {
    "first data scan": "first_scan",
    "header": "header",
}

# The salient parameters to surface per module in its ``correction_<module>`` summary;
# modules absent here fall back to all of their parameters bar the housekeeping ones.
# Every module in the chain gets a summary -- deciding which modules "count" as
# corrections would require predicting them, and the corpus already holds three nobody
# would (airpress, hex2py, binning). A later stage reads the order and these summaries.
_MODULE_SALIENT = {
    "celltm": ("alpha", "tau"),
    "binavg": ("bintype", "binsize"),
    "filter": ("low_pass_tc_A", "low_pass_tc_B"),
    "wildedit": ("pass1_nstd", "pass2_nstd", "npoint"),
}
_LEDGER_HOUSEKEEPING = frozenset({"date", "in"})

# SBE 11plus factory-default conductivity advance: +1.75 scans at 24 Hz = 0.073 s (manual
# p.85), the value that cancels the typical TC-duct / 3000-rpm lag. A conductivity channel
# advanced by anything else is flagged by provenance_advisories.
_DEFAULT_CONDUCTIVITY_ADVANCE = 0.073


@dataclass(frozen=True)
class DeckUnit:
    """The SBE 11plus deck unit's acquisition-time configuration.

    ``advance`` maps a channel name exactly as the header spells it (``"primary
    conductivity"``, ``"voltage 0"``) to its advance in seconds. It is a per-channel
    map, not a boolean or single value: a V 5.0 unit advances the two conductivity
    channels by different amounts, and that asymmetry is the whole reason this parse
    exists. An empty map with ``model`` ``None`` means no deck-unit line was found.
    """

    model: str | None = None
    firmware: str | None = None
    advance: dict[str, float] = field(default_factory=dict)
    scans_averaged: int | None = None


@dataclass(frozen=True)
class Clocks:
    """The two acquisition clocks and their offset.

    ``offset_seconds`` is ``nmea_utc - system_utc`` (positive when the system clock is
    slow relative to GPS), or ``None`` if either timestamp is absent or unparseable.
    ``system_dt`` / ``nmea_dt`` are the same two clocks already parsed to ``datetime`` while
    computing the offset, exposed so callers need not re-parse the verbatim strings;
    ``system_upload_dt`` is ``system_upload`` parsed the same way (the PC clock at the first
    scan of a ``.hex``).
    """

    system_upload: str | None = None
    system_utc: str | None = None
    nmea_utc: str | None = None
    offset_seconds: float | None = None
    system_dt: datetime | None = None
    nmea_dt: datetime | None = None
    system_upload_dt: datetime | None = None


@dataclass(frozen=True)
class StartTime:
    """The ``# start_time`` value and the provenance named in its bracket.

    ``source`` is the verbatim bracket text (``"System UTC, first data scan."``);
    ``clock`` and ``anchor`` are its resolved halves. ``source`` is ``""`` when the line
    carries no bracket.
    """

    value: str | None
    clock: str
    anchor: str
    source: str = ""


@dataclass(frozen=True)
class Acquisition:
    """Everything recovered from the ``*`` acquisition block of a CNV/HEX header."""

    deck_unit: DeckUnit
    clocks: Clocks
    seasave_version: str | None
    verbatim: str


@dataclass(frozen=True)
class ProcessingStep:
    """One SBE Data Processing module in the ``#`` chain.

    ``module`` is the name exactly as the header spells it (``datcnv``, ``wildedit``,
    ``Derive``). ``params`` maps each field to its verbatim value in file order — keys
    keep the SBE channel names the header uses (``low_pass_A_vars``, ``action t090C``);
    values are never split, so a comma-collection such as ``no, min = 0.000, ...`` and
    a date's trailing ``[datcnv_vars = 15]`` stay intact.
    """

    module: str
    params: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ProcessingChain:
    """The SBE Data Processing module chain, in file order.

    ``steps`` is one entry per contiguous run of a module's lines, so a module that
    runs twice (SBE sanctions running Wild Edit more than once) yields two steps and
    is never deduplicated. ``verbatim`` is the ``#`` processing region exactly as read,
    so an unrecognised line is preserved there even when it contributes no step.
    """

    steps: list[ProcessingStep] = field(default_factory=list)
    verbatim: str = ""


@dataclass(frozen=True)
class Correction:
    """One correction in the ledger, split into producer, version and parameters.

    The deck-unit alignment and each Sea-Bird Data Processing module become a record.
    ``label`` is the display name (``"align (deck)"``, ``"celltm"``, ``"celltm (2)"`` for
    a repeat); ``key`` is the attribute suffix (``"align"``, ``"celltm"``, ``"celltm_2"``).
    ``parameters`` is the salient parameter string, possibly empty.
    """

    label: str
    key: str
    producer: str
    version: str
    parameters: str


@dataclass(frozen=True)
class SbeHistoryNote:
    """One SBE Data Processing module rendered as a ``history`` line's components.

    ``timestamp`` is the module's verbatim SBE stamp (no ``Z``); ``stage`` is the module
    name as spelled; ``note`` is its salient-parameter body. The deck-unit align has no
    timestamp and is not a history note (it is ``correction_align``).
    """

    timestamp: str
    version: str
    stage: str
    note: str


@dataclass(frozen=True)
class SensorCalibration:
    """A frequency sensor's drift Slope/Offset, read from the CNV ``<Sensors>`` config.

    Answers "was a calibration correction already applied before ctdcast read the cast?"
    Sea-Bird applies ``corrected = slope * computed + offset`` at ``datcnv`` to the
    *derived physical value* (not the raw frequency), so a non-identity slope/offset means
    a drift or span correction is already baked into the data. ``kind`` is
    ``"temperature"``/``"conductivity"``/``"pressure"``; ``label`` disambiguates dual
    sensors (``"temperature_1"``, ``"temperature_2"``), or is the bare kind when a sensor
    is single. ``slope`` and ``offset`` are kept verbatim as the config spells them, so no
    precision is lost. ``slope_nondefault`` / ``offset_nondefault`` flag each value that
    departs from its identity (slope 1.0, offset 0.0) independently, so the display can
    mark exactly which one carries a correction; ``drift_applied`` is True when either
    does. Only the frequency sensors are read: a voltage sensor's Slope/Offset (pH,
    transmissometer) is a native calibration, not a drift knob.
    """

    kind: str
    label: str
    serial: str
    slope: str
    offset: str
    slope_nondefault: bool
    offset_nondefault: bool

    @property
    def drift_applied(self) -> bool:
        """True when a drift or span correction is baked into either value."""
        return self.slope_nondefault or self.offset_nondefault


@dataclass(frozen=True)
class ConformanceTick:
    """One correction row's agreement with a documented reference value.

    ``state`` is :data:`CONFORMANCE_MATCH` / :data:`CONFORMANCE_DIFFER` /
    :data:`CONFORMANCE_NO_REFERENCE`, rendered ✓ / ✗ / — and never conflated: a dash means
    "no reference to check against", not "differs". A *match* means the value equals a
    documented **typical** value, NOT that it is "correct"; a *differ* is a deviation to
    judge, NOT "wrong" — every reference is configuration-dependent, so ``source`` names
    where the reference came from and the tick is a match indicator, not a verdict. ``key``
    aligns the tick to the :class:`Correction` it belongs to (``"celltm"``, ``"align"``,
    a suffixed ``"wildedit_2"``); several ticks share one key when a correction expands
    per sensor/channel (``label`` disambiguates the sub-rows). ``detail`` is the
    parsed-vs-reference text; ``variables`` names the variable(s) the step *modified*, for a
    display column (``conductivity_1`` for a cell-thermal-mass row, the smoothed channels for
    a filter row, ``all channels: raw→physical`` for datcnv). The comparison is
    producer-agnostic: it checks the parameters, not who applied them, so the same references
    serve a future stage-3 correction ledger.
    """

    key: str
    label: str
    state: str
    reference: str
    source: str
    detail: str
    variables: str = ""


def _collapse(value: str) -> str:
    """Collapse internal whitespace runs to single spaces and strip the ends."""
    return re.sub(r"\s+", " ", value.strip())


def _parse_sbe_time(value: str | None) -> datetime | None:
    """Parse an SBE timestamp (``Apr 01 2026 18:02:29``), tolerating extra spaces."""
    if value is None:
        return None
    try:
        return datetime.strptime(_collapse(value), _SBE_TIME_FMT)
    except ValueError:
        return None


def _star_verbatim(lines: list[str]) -> str:
    """Return the ``*`` acquisition lines, minus ``*END*`` and the ``**`` user header.

    The ``<Sensors>`` calibration XML lives in the ``#`` namespace (``# <Sensors ...>``),
    so the ``*`` block carries no sensor XML to exclude — it is kept verbatim elsewhere
    as ``raw_metadata``. ``**`` lines are a separate user-header namespace.
    """
    kept: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith(("**", "*END*")):
            continue
        if stripped.startswith("*"):
            kept.append(raw.rstrip())
    return "\n".join(kept)


def parse_star_block(header_text: str) -> Acquisition:
    """Parse the ``*`` acquisition block of an SBE CNV/HEX header.

    Recognised lines populate the typed fields; every ``*`` line (bar the sensor XML)
    is preserved in :attr:`Acquisition.verbatim`. Unrecognised lines are not fatal.
    Absence of the deck-unit line yields an empty :class:`DeckUnit`.
    """
    lines = header_text.splitlines()

    model: str | None = None
    firmware: str | None = None
    advance: dict[str, float] = {}
    scans_averaged: int | None = None
    system_upload: str | None = None
    system_utc: str | None = None
    nmea_utc: str | None = None
    seasave_version: str | None = None

    for line in lines:
        if (m := _RE_DECK_UNIT.match(line)) is not None:
            model, firmware = m.group(1), _collapse(m.group(2))
        elif (m := _RE_ADVANCE.match(line)) is not None:
            advance[_collapse(m.group(1))] = float(m.group(2))
        elif (m := _RE_SCANS_AVG.match(line)) is not None:
            scans_averaged = int(m.group(1))
        elif (m := _RE_SYSTEM_UPLOAD.match(line)) is not None:
            system_upload = m.group(1)
        elif (m := _RE_SYSTEM_UTC.match(line)) is not None:
            system_utc = m.group(1)
        elif (m := _RE_NMEA_UTC.match(line)) is not None:
            nmea_utc = m.group(1)
        elif (m := _RE_SEASAVE.match(line)) is not None:
            seasave_version = m.group(1)

    sys_dt = _parse_sbe_time(system_utc)
    nmea_dt = _parse_sbe_time(nmea_utc)
    offset_seconds = (
        (nmea_dt - sys_dt).total_seconds()
        if sys_dt is not None and nmea_dt is not None
        else None
    )

    deck_unit = DeckUnit(
        model=model, firmware=firmware, advance=advance, scans_averaged=scans_averaged
    )
    clocks = Clocks(
        system_upload=system_upload,
        system_utc=system_utc,
        nmea_utc=nmea_utc,
        offset_seconds=offset_seconds,
        system_dt=sys_dt,
        nmea_dt=nmea_dt,
        system_upload_dt=_parse_sbe_time(system_upload),
    )
    return Acquisition(
        deck_unit=deck_unit,
        clocks=clocks,
        seasave_version=seasave_version,
        verbatim=_star_verbatim(lines),
    )


def header_from_raw_metadata(raw_metadata: str | None) -> str | None:
    """Extract the verbatim SBE header text from a stage-1 file's ``raw_metadata`` attr.

    ``raw_metadata`` is the JSON envelope seasenselib writes and stage 1 carries
    through: ``{"schema": ..., "raw_format": "sbe-cnv", "blocks": {"header": "<* and #
    lines>", ...}}``. Returns the ``blocks.header`` string, or ``None`` if the
    attribute is absent, is not JSON, or does not carry a header string. The schema
    string is not required to match, so a schema bump degrades gracefully rather than
    raising — only a change to the envelope *shape* yields ``None``.
    """
    return raw_metadata_block(raw_metadata, "header")


def raw_metadata_block(raw_metadata: str | None, name: str) -> str | None:
    """Return one named text block of a stage-1 ``raw_metadata`` envelope, or None.

    Parameters
    ----------
    raw_metadata : str or None
        The ``raw_metadata`` attribute (JSON).
    name : str
        The block: ``"header"`` (CNV or ``.hex`` header) or ``"xmlcon"`` (a ``.hex``
        cast's ``.xmlcon``).

    Returns
    -------
    str or None
        The block's text; ``None`` if the attribute is absent, not JSON, or has no
        non-empty string under ``blocks.<name>``.
    """
    if not raw_metadata:
        return None
    try:
        envelope = json.loads(raw_metadata)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(envelope, dict):
        return None
    blocks = envelope.get("blocks")
    if not isinstance(blocks, dict):
        return None
    block = blocks.get(name)
    return block if isinstance(block, str) and block else None


def parse_start_time(header_text: str) -> StartTime:
    """Parse ``# start_time`` and resolve its bracket to a ``(clock, anchor)`` pair.

    The provenance bracket is optional: a ``start_time`` line without one still yields
    its timestamp value, with ``clock``/``anchor`` ``"unknown"``. A file with no
    ``start_time`` line at all (e.g. a raw HEX, which carries no ``#`` block) returns
    ``value=None``.
    """
    for line in header_text.splitlines():
        if (m := _RE_START_TIME.match(line)) is not None:
            rhs = m.group(1)
            bracket = _RE_START_BRACKET.search(rhs)
            if bracket is None:
                return StartTime(
                    value=_collapse(rhs), clock="unknown", anchor="unknown"
                )
            clock, anchor = _resolve_start_time_bracket(bracket.group(1))
            return StartTime(
                value=_collapse(rhs[: bracket.start()]),
                clock=clock,
                anchor=anchor,
                source=_collapse(bracket.group(1)),
            )
    return StartTime(value=None, clock="unknown", anchor="unknown")


def start_time_clock(bracket: str) -> str:
    """Classify a ``time_coordinate_source`` bracket to its clock: ``system``/``nmea``/``unknown``.

    The public single point of truth for "which clock is the time coordinate anchored to", used by
    the stage-2 clock applier's gate so it does not re-parse the bracket with a fragile substring.
    An empty or unrecognised bracket resolves to ``"unknown"``.
    """
    return _resolve_start_time_bracket(bracket)[0]


def _resolve_start_time_bracket(bracket: str) -> tuple[str, str]:
    """Resolve a ``start_time`` bracket ``<clock>, <anchor>`` to ``(clock, anchor)``.

    Split on the first comma and normalise each half independently, so every
    clock/anchor combination resolves and SBE's inconsistent trailing period does not
    matter. A missing or unrecognised half is ``"unknown"``.
    """
    clock_part, _, anchor_part = bracket.partition(",")
    clock = _START_TIME_CLOCKS.get(_norm_bracket_part(clock_part), "unknown")
    anchor = _START_TIME_ANCHORS.get(_norm_bracket_part(anchor_part), "unknown")
    return clock, anchor


def _norm_bracket_part(part: str) -> str:
    """Normalise one half of a bracket: strip, drop a trailing period, casefold."""
    return part.strip().rstrip(".").strip().casefold()


def _processing_region(lines: list[str]) -> list[str]:
    """Return the ``#`` module-chain lines: from the first module line to ``file_type``.

    The chain is found by its first module-shaped line (``# <module>_<field> = ...``),
    not by the ``# bad_flag`` delimiter, so the verbatim block survives a header that
    omits bad_flag rather than vanishing. The ``# <Sensors>`` XML is skipped, and the
    data-table preamble (``# name 0 = ...``, ``# start_time = ...``) is excluded because
    it is not module-shaped — ``start`` and ``bad`` are the only underscore-keyed
    preamble tokens. Once the chain is entered, every ``#`` line is kept (so a module's
    continuation lines survive) until ``# file_type`` or ``*END*``.
    """
    region: list[str] = []
    in_chain = False
    in_sensors = False
    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("*END*"):
            break
        if stripped.startswith(("# <Sensors", "# <sensors")):
            in_sensors = True
            continue
        if in_sensors:
            if stripped.startswith(("# </Sensors", "# </sensors")):
                in_sensors = False
            continue
        if not stripped.startswith("#"):
            continue
        if stripped[1:].strip().startswith("file_type"):
            break
        if not in_chain:
            m = _RE_HASH_MODULE.match(stripped)
            if m is None or m.group(1) in ("start", "bad"):
                continue
            in_chain = True
        region.append(raw.rstrip())
    return region


def parse_processing_chain(header_text: str) -> ProcessingChain:
    """Parse the ``#`` SBE Data Processing module chain into ordered steps.

    Module identity is the token before the first ``_`` (``datcnv_date`` -> ``datcnv``),
    which is correct for every SBE ``#``-block module — they are all single tokens.

    A new step starts when the module changes **or** when a field reappears within the
    current run. The second rule catches a module run twice as *adjacent* blocks — the
    case SBE's manual explicitly sanctions for Wild Edit — where the module name never
    changes: the repeat of ``wildedit_date`` (or any field already seen) opens a fresh
    step, so the first run's parameters are never overwritten. This works even for a
    dialect that emits no ``_date`` line at all, unlike splitting on ``_date``. Repeats
    are therefore kept, never deduplicated.

    Values are split on the first ``=`` only, leaving comma-collections and bracketed
    second fields verbatim. A line that is not ``key = value`` is preserved in
    :attr:`ProcessingChain.verbatim` but adds no step, so an unrecognised dialect
    degrades to verbatim rather than to an empty chain.
    """
    region = _processing_region(header_text.splitlines())
    groups: list[tuple[str, dict[str, str]]] = []
    for line in region:
        body = line.strip()[1:].strip()
        rawkey, sep, value = body.partition("=")
        rawkey = rawkey.strip()
        if not sep or "_" not in rawkey:
            continue
        module, field_name = rawkey.split("_", 1)
        if not groups or groups[-1][0] != module or field_name in groups[-1][1]:
            groups.append((module, {}))
        groups[-1][1][field_name] = value.strip()
    steps = [ProcessingStep(module=name, params=params) for name, params in groups]
    return ProcessingChain(steps=steps, verbatim="\n".join(region))


def _module_date_parts(params: dict[str, str]) -> tuple[str, str]:
    """Split a module's ``date`` value into ``(timestamp, version)``.

    The date is ``<timestamp>, <version> [<module>_vars = N]``; the bracket is stripped
    *before* the comma split so a comma inside it cannot corrupt either half. A date with
    no comma (no version recorded) is all timestamp; an absent date gives ``("", "")``.
    :func:`_module_version` and :func:`_module_timestamp` share this so they cannot drift.
    """
    date = re.sub(r"\[.*\]", "", params.get("date", ""))
    if "," not in date:
        return date.strip(), ""
    timestamp, version = date.rsplit(",", 1)
    return timestamp.strip(), version.strip()


def _module_version(params: dict[str, str]) -> str:
    """Return the SBE Data Processing version from a module's ``date`` value, or ``""``."""
    return _module_date_parts(params)[1]


def _wfilter_body(step: ProcessingStep) -> str:
    """Summarise wfilter: collapse the per-variable ``action <var> = ...`` fields.

    Every variable typically gets the same action (e.g. ``median, 10``), so the eight
    identical lines collapse to a single ``median, 10`` — the channels each action touched
    are named in the Variables column, not repeated here.
    """
    actions: list[str] = []
    other: list[str] = []
    for k, v in step.params.items():
        if k.startswith("action "):
            if v not in actions:
                actions.append(v)
        elif k not in _LEDGER_HOUSEKEEPING:
            other.append(f"{k}={v}")
    return " ".join(other + actions)


def _correction_body(step: ProcessingStep) -> str:
    """Return the salient parameter string for a module.

    Salient-listed modules show only those fields; wfilter collapses its per-variable
    actions to one; anything else falls back to all non-housekeeping parameters.  The
    channels a step touched are named in the Variables column, not here.  The verbatim
    ``sbe_processing`` block keeps every field regardless, so a trimmed summary loses nothing.
    """
    if step.module == "wfilter":
        return _wfilter_body(step)
    fields = _MODULE_SALIENT.get(step.module)
    if fields is None:
        parts = [
            f"{k}={v}" for k, v in step.params.items() if k not in _LEDGER_HOUSEKEEPING
        ]
        return " ".join(parts)
    parts = [f"{k}={step.params[k]}" for k in fields if k in step.params]
    return " ".join(parts)


def _deck_advances(deck: DeckUnit) -> str:
    """Return the deck-unit advance string, keeping SBE channel names (``primary conductivity``)."""
    return ", ".join(f"{chan} +{sec:.3f} s" for chan, sec in deck.advance.items())


def _correction_records(acq: Acquisition, chain: ProcessingChain) -> list[Correction]:
    """Build the structured corrections from a parsed acquisition and chain, in file order."""
    records: list[Correction] = []
    if acq.deck_unit.advance:
        records.append(
            Correction(
                label="align",
                key="align",
                producer=f"{acq.deck_unit.model or 'SBE'} deck unit",
                version=acq.deck_unit.firmware or "",
                parameters=_deck_advances(acq.deck_unit),
            )
        )
    run_count: dict[str, int] = {}
    for step in chain.steps:
        run_count[step.module] = run_count.get(step.module, 0) + 1
        n = run_count[step.module]
        records.append(
            Correction(
                label=step.module if n == 1 else f"{step.module} ({n})",
                key=step.module if n == 1 else f"{step.module}_{n}",
                producer="SBE Data Processing",
                version=_module_version(step.params),
                parameters=_correction_body(step),
            )
        )
    return records


def correction_records(header_text: str) -> list[Correction]:
    """Return the structured corrections (deck-unit align + each module) in file order.

    The display counterpart of the flat ``correction_<key>`` ledger attributes: same
    records, split into producer / version / parameters instead of one string.
    """
    if not header_text:
        return []
    return _correction_records(
        parse_star_block(header_text), parse_processing_chain(header_text)
    )


def sbe_history_notes(header_text: str) -> list[SbeHistoryNote]:
    """Return one history note per **timestamped** SBE Data Processing module, file order.

    Attributed to Sea-Bird so a stage-1 file's ``history`` shows what SBE did before
    ctdcast, oldest-first. A module with no ``_date`` line — the third-party dialect that
    emits none — is skipped, because a history line needs a stamp and it has none: such a
    module still appears in ``correction_<module>`` and ``sbe_processing_order`` but not in
    ``history``. The deck-unit align has no timestamp either and is recorded only as
    ``correction_align``. The note body is the same summary the ledger uses.
    """
    if not header_text:
        return []
    notes: list[SbeHistoryNote] = []
    for step in parse_processing_chain(header_text).steps:
        timestamp, version = _module_date_parts(step.params)
        if not timestamp:  # no date -> no stamp -> no history line
            continue
        notes.append(
            SbeHistoryNote(
                timestamp=timestamp,
                version=version,
                stage=step.module,
                note=_correction_body(step),
            )
        )
    return notes


def _is_pressure_bin(bintype: str) -> bool:
    """Return True when a ``binavg`` bin type is a pressure axis.

    Only ``decibars`` is confirmed in the corpus. SBE's Bin Average also offers depth and
    scan-number bins; do not match a guessed ``meters`` string — verify what SBE writes for
    a depth bin before adding it here.
    """
    return bintype.strip().casefold() == "decibars"


def provenance_advisories(header_text: str) -> list[str]:
    """Structural implications of the SBE ledger — what the file *is* and what was done.

    Each is a fact about the cast and its consequence, not a comparison to any
    recommendation. The single source for both a stage-1 warning and the note under the
    cast-page provenance table, so the two never drift. (The SBE-conformance check — where a
    cast deviates from Sea-Bird's *published* recommendation — is a separate, later concern
    and deliberately not here.)
    """
    if not header_text:
        return []
    acq = parse_star_block(header_text)
    start = parse_start_time(header_text)
    chain = parse_processing_chain(header_text)
    advisories: list[str] = []

    if any(
        step.module == "binavg" and _is_pressure_bin(step.params.get("bintype", ""))
        for step in chain.steps
    ):
        advisories.append(
            "Already binned to a pressure grid before ctdcast read it — a terminal product "
            "entering mid-sequence. No time-domain correction (conductivity alignment, cell "
            "thermal mass, loop edit) can be applied to it, because pressure-binning discarded "
            "the scan-level time series they need."
        )

    # A conductivity advance other than the factory default is worth flagging: the SBE manual
    # allows channels to need different lags (plumbing differs), so a non-default value is not
    # necessarily a residual — but it is a deviation the reader should judge.
    # Compare rounded to the 3 decimals the message shows, so a value that displays as the
    # default is never flagged as differing from it.
    nondefault = {
        ch: sec
        for ch, sec in acq.deck_unit.advance.items()
        if "conductivity" in ch
        and round(sec, 3) != round(_DEFAULT_CONDUCTIVITY_ADVANCE, 3)
    }
    if nondefault:
        parts = ", ".join(f"{ch} +{sec:.3f} s" for ch, sec in nondefault.items())
        advisories.append(
            f"Deck-unit conductivity advance is non-default ({parts}; SBE's factory value is "
            f"+{_DEFAULT_CONDUCTIVITY_ADVANCE:.3f} s). The correct advance depends on the "
            "channel's plumbing, so this may be deliberate or may leave a residual that spikes "
            "salinity at sharp temperature steps — confirm from the data."
        )

    for stack in stacked_advances(header_text):
        advisories.append(
            f"{stack.sentence()} The deck unit's advance is already in the raw scans, so this is "
            "either a deliberate residual or the same advance applied twice — confirm from the data."
        )

    # Only claim an offset when both clocks parsed; offset_seconds is None otherwise.
    if start.clock == "system" and acq.clocks.offset_seconds is not None:
        advisories.append(
            "The time coordinate is on the ship's system clock, not GPS — the two differed by "
            f"{acq.clocks.offset_seconds} s at acquisition."
        )

    return advisories


#: Config ``<Sensors>`` element tag -> frequency-sensor kind. Voltage sensors (pH,
#: oxygen, altimeter, transmissometer…) are absent by design: their Slope/Offset is a
#: native calibration, not the datcnv drift knob this reads.
_FREQUENCY_SENSOR_TAGS = {
    "TemperatureSensor": "temperature",
    "ConductivitySensor": "conductivity",
    "PressureSensor": "pressure",
}
#: Slope/offset within this tolerance of the identity (slope 1, offset 0) read as "no
#: drift correction applied" -- sub-ppm departures are calibration noise, not a correction.
_CAL_IDENTITY_TOL = 5e-7


# The CNV ``<Sensors>`` config block, parsed per ``<sensor Channel="N">`` entry with regex
# rather than ElementTree: the role lives in an XML *comment* (``<!-- Frequency 0,
# Temperature -->``), which ElementTree discards. One reader for the block; both
# :func:`sensor_calibrations` and :func:`readers.metadata.parse_sensor_channels` project it.
_RE_SENSORS_BLOCK = re.compile(r"<Sensors count.*?</Sensors>", re.DOTALL)
_RE_SENSOR_ENTRY = re.compile(r'<sensor Channel="(\d+)"\s*>(.*?)</sensor>', re.DOTALL)
_RE_SENSOR_ELEM = re.compile(r'<([A-Za-z_]\w*)\s+SensorID="(\d+)"')
_RE_SENSOR_SERIAL = re.compile(r"<SerialNumber>\s*([^<\s]*)\s*</SerialNumber>")
_RE_SENSOR_CALDATE = re.compile(r"<CalibrationDate>\s*([^<]*?)\s*</CalibrationDate>")
# Slope/Offset are the sensor-level drift knobs, one per sensor body in an SBE config (a
# frequency sensor's <Coefficients> hold G/H/I/J/CPcor/CTcor, never a Slope), so the first
# match per entry is the right one -- verified across the corpus.
_RE_SENSOR_SLOPE = re.compile(r"<Slope>\s*([^<]*?)\s*</Slope>")
_RE_SENSOR_OFFSET = re.compile(r"<Offset>\s*([^<]*?)\s*</Offset>")
_RE_SENSOR_COMMENT = re.compile(
    r"<!--\s*(?:Frequency|A/D voltage)\s+\d+,\s*(.*?)\s*-->"
)


def parse_sensor_block(header_text: str) -> list[dict]:
    """Parse the CNV ``<Sensors>`` config block into one raw record per channel.

    The single reader of the block. Each record has ``channel`` (int), ``element`` (the
    type tag, e.g. ``"TemperatureSensor"``), ``sensor_id``, ``serial``, ``calibration_date``
    (verbatim), ``slope`` and ``offset`` (defaulting ``"1.0"`` / ``"0.0"`` when absent),
    ``comment`` (the sensor-comment body, e.g. ``"Temperature, 2"`` or ``"Free"``) for the
    caller to resolve to a role, and ``raw_block`` (the whole ``<sensor>`` element verbatim,
    for provenance). Returns ``[]`` for an empty header or one with no
    ``<Sensors>`` block. Role interpretation and calibration-date normalisation are the
    reader's concern (see :func:`ctdcast.readers.metadata.parse_sensor_channels`), so they
    stay out of here to keep the parser free of the sensor-role vocabulary.
    """
    text = re.sub(r"(?m)^#\s?", "", header_text or "")  # drop CNV comment prefixes
    block = _RE_SENSORS_BLOCK.search(text)
    if block is None:
        return []
    records: list[dict] = []
    for m in _RE_SENSOR_ENTRY.finditer(block.group(0)):
        body = m.group(2)
        elem = _RE_SENSOR_ELEM.search(body)
        serial = _RE_SENSOR_SERIAL.search(body)
        cal = _RE_SENSOR_CALDATE.search(body)
        slope = _RE_SENSOR_SLOPE.search(body)
        offset = _RE_SENSOR_OFFSET.search(body)
        comment = _RE_SENSOR_COMMENT.search(body)
        records.append(
            {
                "channel": int(m.group(1)),
                "element": elem.group(1) if elem else "",
                "sensor_id": elem.group(2) if elem else "",
                "serial": serial.group(1) if serial and serial.group(1) else "",
                "calibration_date": cal.group(1) if cal else "",
                "slope": slope.group(1) if slope else "1.0",
                "offset": offset.group(1) if offset else "0.0",
                "comment": comment.group(1) if comment else "",
                # The whole ``<sensor Channel="N">…</sensor>`` block, verbatim — every
                # calibration coefficient and its type context (CellConst, both equation
                # versions), so the raw→physical conversion is reconstructable from the file
                # alone.  Kept schema-free, like the sbe_acquisition/sbe_processing blobs.
                "raw_block": m.group(0),
            }
        )
    records.sort(key=lambda r: r["channel"])
    return records


def cal_value_nondefault(value: str, default: float) -> bool:
    """Return whether a calibration *value* departs from its default beyond tolerance.

    Decides whether a stored slope (default 1.0) or offset (default 0.0) carries a
    drift/span correction, so the cast page can amber-tint and bold it — used both on
    the ``sensor_calibrations`` header parse and, since the sensor catalog, on the
    per-cast ``SENSOR_*`` attributes.

    Parameters
    ----------
    value : str
        The stored slope or offset, verbatim as read from the SBE header or a
        ``SENSOR_*`` catalog attribute.
    default : float
        The identity value it is compared against — ``1.0`` for a slope, ``0.0`` for
        an offset.

    Returns
    -------
    bool
        True when *value* parses and lies more than the identity tolerance
        (``_CAL_IDENTITY_TOL``, 5e-7) from *default*; False when it is within
        tolerance or cannot be parsed — a drift that cannot be read is not claimed.
    """
    try:
        return abs(float(value) - default) > _CAL_IDENTITY_TOL
    except ValueError:
        return False


def sensor_calibrations(header_text: str) -> list[SensorCalibration]:
    """Read each frequency sensor's drift Slope/Offset from the CNV ``<Sensors>`` config.

    Surfaces whether a drift or span correction is already baked into the data before
    ctdcast read it (see :class:`SensorCalibration`). A projection over
    :func:`parse_sensor_block`: only temperature, conductivity and pressure sensors are
    returned, in config order; voltage sensors are skipped because their Slope/Offset is a
    native calibration rather than a datcnv drift knob. Dual sensors are labelled
    ``<kind>_1``/``<kind>_2`` and a lone sensor keeps the bare kind. Returns an empty list
    for an empty header or a header with no ``<Sensors>`` block.
    """
    freq = [
        (_FREQUENCY_SENSOR_TAGS[r["element"]], r["serial"], r["slope"], r["offset"])
        for r in parse_sensor_block(header_text)
        if r["element"] in _FREQUENCY_SENSOR_TAGS
    ]
    totals: dict[str, int] = {}
    for kind, *_ in freq:
        totals[kind] = totals.get(kind, 0) + 1
    seen: dict[str, int] = {}
    calibrations: list[SensorCalibration] = []
    for kind, serial, slope, offset in freq:
        seen[kind] = seen.get(kind, 0) + 1
        label = kind if totals[kind] == 1 else f"{kind}_{seen[kind]}"
        calibrations.append(
            SensorCalibration(
                kind=kind,
                label=label,
                serial=serial,
                slope=slope,
                offset=offset,
                slope_nondefault=cal_value_nondefault(slope, 1.0),
                offset_nondefault=cal_value_nondefault(offset, 0.0),
            )
        )
    return calibrations


#: Conformance-tick states for the "Matches reference" column. Three states, never two:
#: a dash (no reference) must never read as a cross (differs).
CONFORMANCE_MATCH = "match"
CONFORMANCE_DIFFER = "differ"
CONFORMANCE_NO_REFERENCE = "no_reference"

#: Documented reference values a cast's processing is compared against, each ``(value,
#: source)``. A *match* means "equals this typical value", not "correct"; every reference
#: is configuration-dependent, so the source is cited on every tick. One place, so the tick
#: column and the emitted advisory can never cite different numbers. Wild Edit is absent on
#: purpose: SBE publishes no default (only example dialog values) and the manual says the
#: right thresholds are data-dependent, so its tick is a dash with example defaults shown,
#: never a comparison. Field names mirror the salient params in :data:`_MODULE_SALIENT`.
_CONFORMANCE_REFS: dict[str, tuple[float, str]] = {
    "celltm_alpha": (0.03, "SBE manual p.92 (TC duct, 3000-rpm pump)"),
    "celltm_tau": (7.0, "SBE manual p.92"),
    "filter_pressure_tc": (0.15, "SBE manual p.100 (= 4 / scan-rate)"),
    "deck_conductivity_advance": (_DEFAULT_CONDUCTIVITY_ADVANCE, "SBE manual p.85"),
}

#: Wild Edit's example dialog values (SBE) and GEOMAR's reimplementation default, shown as
#: *suggested* thresholds a first-pass processing choice could adopt — never a reference to
#: tick against (see :data:`_CONFORMANCE_REFS`).
_WILDEDIT_SUGGESTED = "SBE example 2/20/100 · GEOMAR 3/10/50"

#: `wfilter` window types that SMOOTH (weighted averages). `median` is spike removal, NOT
#: smoothing (SBE manual, Window Filter section), so it never trips the T/C-smoothing flag.
_WFILTER_SMOOTHERS = frozenset({"boxcar", "cosine", "triangle", "gaussian"})

_RE_TEMPERATURE_CH = re.compile(r"^tv?\d")  # t090C, t190C, tv290C
_RE_CONDUCTIVITY_CH = re.compile(r"^c\d")  # c0S/m, c1S/m, c0mS/cm

#: The instrument model on the header's first ``* Sea-Bird …`` line (``SBE 9``, ``SBE19plus``).
_RE_INSTRUMENT = re.compile(
    r"^\*\s*Sea-Bird\s+(SBE\s*\w+)", re.IGNORECASE | re.MULTILINE
)


def _channel_kind(col: str) -> str | None:
    """Classify an SBE data-channel column name as temperature/conductivity/oxygen/pressure.

    Uses Sea-Bird column-name conventions, not ``CNV_ALIASES``: the alias map does not cover
    every conductivity unit spelling in the corpus (``c0S/m`` vs ``c0mS/cm``), so an
    alias-only classifier would miss a real T/C smoothing. An unrecognised column returns
    None and is never flagged — a false negative is safer than a false "wrong".
    """
    c = col.strip().lower()
    if _RE_TEMPERATURE_CH.match(c):
        return "temperature"
    if _RE_CONDUCTIVITY_CH.match(c):
        return "conductivity"
    if c.startswith(("sbeox", "sbox")):
        return "oxygen"
    if c.startswith("pr"):
        return "pressure"
    return None


def _conductivity_cell(descriptor: str) -> str:
    """Map a ``primary``/``secondary`` cell or channel descriptor to ``conductivity_1``/``_2``.

    Both the deck conductivity advance and cell thermal mass modify a conductivity cell; the
    cell is named ``primary``/``secondary`` in the header, so the modified variable is
    ``conductivity_1`` / ``conductivity_2``. An unrecognised descriptor yields ``""``.
    """
    d = descriptor.lower()
    if "secondary" in d:
        return "conductivity_2"
    if "primary" in d:
        return "conductivity_1"
    return ""


def _as_float(value: str) -> float | None:
    """Parse *value* to a float, or None when it does not parse."""
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _conf_close(value: str, reference: float, tol: float) -> bool:
    """Return True when *value* parses and lies within *tol* of *reference*."""
    number = _as_float(value)
    return number is not None and abs(number - reference) <= tol


def _is_numeric(value: str) -> bool:
    """Return True when *value* parses as a float, so a comparison against it is meaningful."""
    return _as_float(value) is not None


def celltm_reference_tick(
    key: str, label: str, alpha: float, tau: float, variables: str = ""
) -> ConformanceTick:
    """Compare one cell thermal mass ``(alpha, tau)`` pair with SBE's documented reference.

    The same reference and tolerances as the Sea-Bird ``celltm`` rows, so a correction made in
    ctdcast stage 3 is judged exactly as one made by SBE Data Processing.

    Parameters
    ----------
    key, label : str
        The row's key and display label.
    alpha, tau : float
        The applied amplitude and time constant (s).
    variables : str, optional
        The variable the step modified, for the display column.

    Returns
    -------
    ConformanceTick
        A match (✓) or differ (✗) tick citing SBE manual p.92.
    """
    a_ref, source = _CONFORMANCE_REFS["celltm_alpha"]
    t_ref, _ = _CONFORMANCE_REFS["celltm_tau"]
    match = abs(alpha - a_ref) <= 0.005 and abs(tau - t_ref) <= 0.5
    return ConformanceTick(
        key=key,
        label=label,
        state=CONFORMANCE_MATCH if match else CONFORMANCE_DIFFER,
        reference=f"(α,τ)=({a_ref:g},{t_ref:g})",
        source=source,
        detail=f"alpha={alpha:g} tau={tau:g}",
        variables=variables,
    )


def conductivity_advance_reference_tick(
    key: str, label: str, total_seconds: float, variables: str = ""
) -> ConformanceTick:
    """Compare a conductivity channel's *total* advance (deck unit + software) with SBE's 0.073 s.

    Parameters
    ----------
    key, label : str
        The row's key and display label.
    total_seconds : float
        The deck unit's advance plus any software alignment, in seconds.
    variables : str, optional
        The variable the step modified, for the display column.

    Returns
    -------
    ConformanceTick
        A match (✓) or differ (✗) tick citing SBE manual p.85, with the same tolerance as the
        deck-unit rows.
    """
    ref, source = _CONFORMANCE_REFS["deck_conductivity_advance"]
    return ConformanceTick(
        key=key,
        label=label,
        state=CONFORMANCE_MATCH
        if abs(total_seconds - ref) <= 0.0005
        else CONFORMANCE_DIFFER,
        reference=f"{ref:.3f} s",
        source=source,
        detail=f"total advance {total_seconds:.3f} s",
        variables=variables,
    )


def pressure_filter_reference_tick(
    key: str, label: str, time_constant: float, variables: str = ""
) -> ConformanceTick:
    """Compare a low-pass time constant applied to pressure with SBE's documented 0.15 s.

    The same reference and tolerance as the Sea-Bird ``filter`` rows.

    Parameters
    ----------
    key, label : str
        The row's key and display label.
    time_constant : float
        The applied time constant (s).
    variables : str, optional
        The variables the filter changed, for the display column.

    Returns
    -------
    ConformanceTick
        A match (✓) or differ (✗) tick citing SBE manual p.100.
    """
    ref, source = _CONFORMANCE_REFS["filter_pressure_tc"]
    return ConformanceTick(
        key=key,
        label=label,
        state=CONFORMANCE_MATCH
        if _conf_close(str(time_constant), ref, 0.02)
        else CONFORMANCE_DIFFER,
        reference=f"pressure {ref:g} s",
        source=source,
        detail=f"filtered at {time_constant:g} s",
        variables=variables,
    )


def no_reference_tick(key: str, label: str, variables: str = "") -> ConformanceTick:
    """Return a dash tick (no documented reference) for a display row.

    Parameters
    ----------
    key, label : str
        The row's key and display label.
    variables : str, optional
        The variable the step modified, for the display column.

    Returns
    -------
    ConformanceTick
        A :data:`CONFORMANCE_NO_REFERENCE` tick.
    """
    return _no_ref_tick(key, label, "", variables)


def _no_ref_tick(
    key: str, label: str, detail: str = "", variables: str = ""
) -> ConformanceTick:
    """Return a tick for a step with no documented reference: a dash, no reference or source."""
    return ConformanceTick(
        key, label, CONFORMANCE_NO_REFERENCE, "", "", detail, variables
    )


def _celltm_ticks(key: str, step: ProcessingStep) -> list[ConformanceTick]:
    """One tick per conductivity cell: the coupled (alpha, tau) pair vs the reference.

    A cell's pair *differs* if either alpha or tau departs from its reference; the detail
    shows the whole pair. A cell whose alpha or tau is missing or non-numeric is
    :data:`CONFORMANCE_NO_REFERENCE` (a dash), never a differ — an unrecorded value is not a
    measured deviation. Cell labels come from ``temp_sensor_use_for_cond``.
    """
    alphas = [a.strip() for a in step.params.get("alpha", "").split(",")]
    taus = [t.strip() for t in step.params.get("tau", "").split(",")]
    cells = [
        c.strip() for c in step.params.get("temp_sensor_use_for_cond", "").split(",")
    ]
    a_ref, source = _CONFORMANCE_REFS["celltm_alpha"]
    t_ref, _ = _CONFORMANCE_REFS["celltm_tau"]
    ticks: list[ConformanceTick] = []
    for i in range(max(len(alphas), len(taus))):
        alpha = alphas[i] if i < len(alphas) else ""
        tau = taus[i] if i < len(taus) else ""
        cell = cells[i] if i < len(cells) and cells[i] else f"cell {i + 1}"
        if not (_is_numeric(alpha) and _is_numeric(tau)):
            state = CONFORMANCE_NO_REFERENCE
        elif _conf_close(alpha, a_ref, 0.005) and _conf_close(tau, t_ref, 0.5):
            state = CONFORMANCE_MATCH
        else:
            state = CONFORMANCE_DIFFER
        ticks.append(
            ConformanceTick(
                key=key,
                label="celltm",
                state=state,
                reference=f"(α,τ)=({a_ref:g},{t_ref:g})",
                source=source,
                detail=f"alpha={alpha} tau={tau}",
                variables=_conductivity_cell(cell),
            )
        )
    return ticks


def _filter_ticks(
    key: str, step: ProcessingStep, rename_map: dict[str, str] | None = None
) -> list[ConformanceTick]:
    """One tick per low-pass group (A and B): the group containing pressure is checked vs 0.15 s.

    A low-pass filter runs two channel groups at two time constants; splitting them into a
    row each shows what was filtered at what constant — so a ✓ against the pressure reference
    sits next to the pressure channel, not next to an unrelated aux time constant. The group
    without a pressure channel has no reference (a dash).
    """
    ref, source = _CONFORMANCE_REFS["filter_pressure_tc"]
    ticks: list[ConformanceTick] = []
    for _ab, chans, tc in _filter_groups(step.params):
        variables = ", ".join(_canonical_var(c, rename_map) for c in chans)
        detail = f"filtered at {tc} s"
        if any(_channel_kind(c) == "pressure" for c in chans) and _is_numeric(tc):
            state = (
                CONFORMANCE_MATCH if _conf_close(tc, ref, 0.02) else CONFORMANCE_DIFFER
            )
            ticks.append(
                ConformanceTick(
                    key=key,
                    label="filter",
                    state=state,
                    reference=f"pressure {ref:g} s",
                    source=source,
                    detail=detail,
                    variables=variables,
                )
            )
        else:
            ticks.append(_no_ref_tick(key, "filter", detail, variables))
    if not ticks:
        ticks.append(_no_ref_tick(key, "filter", "no low-pass channels"))
    return ticks


def _wildedit_ticks(
    key: str, step: ProcessingStep, rename_map: dict[str, str] | None = None
) -> list[ConformanceTick]:
    """One tick for Wild Edit: a dash, with example thresholds shown as suggested defaults.

    Wild Edit is the most configuration-dependent module — SBE publishes no hard default
    (only example dialog values) and states the right thresholds are data-dependent — so
    there is nothing authoritative to tick against. The state is
    :data:`CONFORMANCE_NO_REFERENCE` (a dash, never a cross); ``reference`` carries SBE's and
    GEOMAR's example thresholds as *suggested* starting points, and ``detail`` shows the
    cast's own values.
    """
    parts = [
        f"{label} {step.params.get(name, '')}"
        for label, name in (
            ("pass1", "pass1_nstd"),
            ("pass2", "pass2_nstd"),
            ("npoint", "npoint"),
        )
    ]
    variables = ", ".join(
        _canonical_var(v, rename_map) for v in step.params.get("vars", "").split()
    )
    return [
        ConformanceTick(
            key=key,
            label="wildedit",
            state=CONFORMANCE_NO_REFERENCE,
            reference=_WILDEDIT_SUGGESTED,
            source="SBE Data Processing example; ctdam wildedit_geomar default",
            detail=" / ".join(parts),
            variables=variables,
        )
    ]


def _deck_align_ticks(deck: DeckUnit) -> list[ConformanceTick]:
    """One tick per advanced channel: each conductivity advance vs 0.073 s; voltage → dash.

    The step is just ``align`` (the deck unit is already named in the Producer column); the
    detail echoes the header's own wording, ``advance primary conductivity 0.073 s``.
    """
    ref, source = _CONFORMANCE_REFS["deck_conductivity_advance"]
    ticks: list[ConformanceTick] = []
    for chan, sec in deck.advance.items():
        detail = f"advance {chan} {sec:.3f} s"
        variables = _conductivity_cell(chan)
        if "conductivity" in chan:
            # Tight tolerance so the tick agrees with provenance_advisories' non-default
            # check (round to 3 dp): a value it calls non-default must not read here as ✓.
            state = (
                CONFORMANCE_MATCH if abs(sec - ref) <= 0.0005 else CONFORMANCE_DIFFER
            )
            ticks.append(
                ConformanceTick(
                    key="align",
                    label="align",
                    state=state,
                    reference=f"{ref:.3f} s",
                    source=source,
                    detail=detail,
                    variables=variables,
                )
            )
        else:
            ticks.append(_no_ref_tick("align", "align", detail, variables))
    return ticks


def detect_instrument(header_text: str) -> str | None:
    """Return the CTD model from the header's first ``* Sea-Bird …`` line, or None.

    The spelling's spacing is inconsistent across firmware (``SBE 9`` vs ``SBE19plus``), so
    it is normalised to a single space after ``SBE`` (``SBE19plus`` → ``SBE 19plus``).
    Returns None for a header with no such line (a bare hex, a LADCP file, an empty header).
    """
    match = _RE_INSTRUMENT.search(header_text or "")
    if match is None:
        return None
    return re.sub(r"^SBE\s*", "SBE ", _collapse(match.group(1)), flags=re.IGNORECASE)


def conformance_supported(header_text: str) -> bool:
    """Return True when documented references exist for this cast's instrument (the SBE 9 family).

    The values in :data:`_CONFORMANCE_REFS` (celltm α/τ, filter-pressure tc, deck
    conductivity advance) are the SBE 9 / 11plus defaults. Other instruments (SBE 19plus,
    25, …) have different documented defaults that are not yet encoded, so conformance is
    reported only for the SBE 9 family; every other instrument yields no ticks and, on the
    report, a note naming it. An unrecognised header is unsupported.
    """
    instrument = detect_instrument(header_text)
    return instrument is not None and instrument.upper().startswith("SBE 9")


_RE_CONDUCTIVITY_CHANNEL = re.compile(r"^c([01])", re.IGNORECASE)


@dataclass(frozen=True)
class StackedAdvance:
    """A software conductivity advance applied on top of the deck unit's advance of the same channel.

    ``channel`` is the SBE column (``c0S/m``); ``deck`` and ``software`` are the two advances in
    seconds and ``total`` their sum, which is what the data carry.
    """

    channel: str
    deck: float
    software: float

    @property
    def total(self) -> float:
        """The advance the data carry: the deck unit's plus the software one."""
        return self.deck + self.software

    def sentence(self) -> str:
        """Return the finding as one sentence."""
        return (
            f"{self.channel} was advanced {self.software:+.3f} s by Align CTD on top of the deck "
            f"unit's {self.deck:+.3f} s: {self.total:+.3f} s in all."
        )


def stacked_advances(header_text: str) -> list[StackedAdvance]:
    """Return each conductivity that Align CTD advanced again after the deck unit advanced it.

    The SBE 11plus deck unit advances primary and secondary conductivity in hardware (0.073 s by
    default), so the advance is already in the raw scans.  An ``alignctd`` advance of the same
    channel adds to it.  That can be deliberate (a residual found from the data), but more often
    the deck unit's advance has been applied twice.

    Parameters
    ----------
    header_text : str
        The verbatim CNV header.

    Returns
    -------
    list of StackedAdvance
        In the order the channels appear in the ``alignctd`` step; empty when nothing stacks.
    """
    deck = parse_star_block(header_text or "").deck_unit.advance
    found: list[StackedAdvance] = []
    for step in parse_processing_chain(header_text or "").steps:
        if step.module.casefold() != "alignctd":
            continue
        for name, seconds in _adv_items(step.params):
            m = _RE_CONDUCTIVITY_CHANNEL.match(name)
            if m is None:
                continue
            role = "primary" if m.group(1) == "0" else "secondary"
            hw = deck.get(f"{role} conductivity")
            try:
                sw = float(seconds)
            except ValueError:
                continue
            if hw and sw:
                found.append(StackedAdvance(name, hw, sw))
    return found


def _alignctd_ticks(
    key: str,
    step: ProcessingStep,
    stacked: list[StackedAdvance],
    rename_map: dict[str, str] | None,
) -> list[ConformanceTick]:
    """One tick per Align CTD channel: ✗ where it stacks on the deck unit's advance, else a dash."""
    by_channel = {s.channel: s for s in stacked}
    ticks: list[ConformanceTick] = []
    for name, seconds in _adv_items(step.params):
        item = f"{name} {seconds}".strip()
        var = _canonical_var(name, rename_map)
        s = by_channel.get(name)
        if s is None:
            ticks.append(_no_ref_tick(key, "alignctd", f"advance {item} s", var))
            continue
        ticks.append(
            ConformanceTick(
                key=key,
                label="alignctd",
                state=CONFORMANCE_DIFFER,
                reference="no further advance of a conductivity the deck unit already advanced",
                source="the deck unit's advance in the same header",
                detail=f"{name} {s.software:+.3f} s on top of the deck unit's {s.deck:+.3f} s "
                f"= {s.total:+.3f} s",
                variables=var,
            )
        )
    return ticks or [_no_ref_tick(key, "alignctd", variables="")]


def conformance_ticks(
    header_text: str, rename_map: dict[str, str] | None = None
) -> list[ConformanceTick]:
    """Compare a cast's processing parameters against documented references, one tick per row.

    A sibling of :func:`correction_records`: the ticks align to those records by ``key``,
    and a correction whose parameters are per-sensor/per-channel lists (deck align, cell
    thermal mass) expands into one tick per channel/cell. Modules with no documented
    reference (datcnv, binavg, loop edit, wfilter, Derive, …) get a single
    :data:`CONFORMANCE_NO_REFERENCE` tick — a dash, never a cross. The comparison reads the
    structured :class:`ProcessingStep` parameters and is producer-agnostic, so the same
    references serve a future stage-3 ledger. *rename_map* is the cast's
    ``{sbe_column_name: variable_name}`` (from each variable's ``original_name``), used to
    canonicalise the Variables column to the names the reader actually applied — see
    :func:`_canonical_var`. Returns an empty list for an empty header, or for an instrument
    outside the SBE 9 family (see :func:`conformance_supported`).
    """
    if not header_text or not conformance_supported(header_text):
        return []
    acq = parse_star_block(header_text)
    chain = parse_processing_chain(header_text)
    stacked = stacked_advances(header_text)
    ticks: list[ConformanceTick] = []
    if acq.deck_unit.advance:
        ticks.extend(_deck_align_ticks(acq.deck_unit))
    run_count: dict[str, int] = {}
    for step in chain.steps:
        run_count[step.module] = run_count.get(step.module, 0) + 1
        n = run_count[step.module]
        key = step.module if n == 1 else f"{step.module}_{n}"
        if step.module == "celltm":
            ticks.extend(_celltm_ticks(key, step))
        elif step.module == "filter":
            ticks.extend(_filter_ticks(key, step, rename_map))
        elif step.module == "wildedit":
            ticks.extend(_wildedit_ticks(key, step, rename_map))
        elif step.module == "alignctd":
            ticks.extend(_alignctd_ticks(key, step, stacked, rename_map))
        else:
            ticks.append(
                _no_ref_tick(
                    key, step.module, variables=_step_channels(step, rename_map)
                )
            )
    return ticks


def _all_channels(chain: ProcessingChain) -> set[str]:
    """Every data-channel name mentioned across the chain's var/action/adv fields."""
    channels: set[str] = set()
    for step in chain.steps:
        for _ab, chans, _tc in _filter_groups(step.params):
            channels.update(chans)
        channels.update(step.params.get("vars", "").split())
        channels.update(ch for ch, _kind, _width in _wfilter_actions(step.params))
        channels.update(name for name, _seconds in _adv_items(step.params))
    return channels


def _oxygen_aligned(chain: ProcessingChain) -> bool:
    """Return True when an ``alignctd`` step advances an oxygen channel."""
    for step in chain.steps:
        if step.module != "alignctd":
            continue
        if any(_channel_kind(name) == "oxygen" for name, _ in _adv_items(step.params)):
            return True
    return False


def _smoothed_tc_kinds(chain: ProcessingChain) -> set[str]:
    """Which of {temperature, conductivity} were low-pass SMOOTHED (median excluded)."""
    kinds: set[str] = set()
    for step in chain.steps:
        if step.module == "filter":
            channels = [
                ch for _ab, chans, _tc in _filter_groups(step.params) for ch in chans
            ]
        elif step.module == "wfilter":
            channels = [
                ch
                for ch, window, _width in _wfilter_actions(step.params)
                if window.lower() in _WFILTER_SMOOTHERS
            ]
        else:
            continue
        kinds.update(
            k
            for k in map(_channel_kind, channels)
            if k in ("temperature", "conductivity")
        )
    return kinds


def conformance_advisories(header_text: str) -> list[str]:
    """Where a cast's processing deviates from a documented reference, as hedged prose.

    A sibling of :func:`provenance_advisories` (which reports *structural facts*); this
    reports *comparisons to a recommendation*. Two sources, one list: every parameter tick
    that :data:`CONFORMANCE_DIFFER`s becomes a sentence, plus three structural checks —
    oxygen present but not aligned (SBE p.86), a temperature/conductivity channel low-pass
    smoothed when SBE smooths pressure only (p.100), and Bin Average without a preceding
    Loop Edit. Every string cites its source and hedges: a deviation is a value to judge,
    never asserted "wrong", because each reference is configuration-dependent. Empty header,
    or an instrument outside the SBE 9 family (see :func:`conformance_supported`) → ``[]``.
    """
    if not header_text or not conformance_supported(header_text):
        return []
    chain = parse_processing_chain(header_text)
    advisories: list[str] = []

    for tick in conformance_ticks(header_text):
        # A stacked Align CTD advance is not a deviation from a published value; it is
        # explained once, among the provenance advisories.
        if tick.state == CONFORMANCE_DIFFER and tick.label != "alignctd":
            advisories.append(
                f"{tick.label}: {tick.detail} differs from {tick.reference} "
                f"({tick.source}) — a deviation from a documented typical value; confirm "
                "against this cast's configuration."
            )

    modules = [step.module for step in chain.steps]
    if any(_channel_kind(ch) == "oxygen" for ch in _all_channels(chain)) and not (
        _oxygen_aligned(chain)
    ):
        advisories.append(
            "An oxygen channel is present but no Align CTD step advances it; SBE recommends "
            "aligning SBE 43 oxygen by +2 to +5 s (p.86)."
        )
    smoothed = _smoothed_tc_kinds(chain)
    if smoothed:
        advisories.append(
            f"The {' and '.join(sorted(smoothed))} channel(s) were low-pass smoothed; SBE "
            "recommends low-pass filtering pressure only (p.100). (A median wfilter is spike "
            "removal, not smoothing, and is not counted here.)"
        )
    if "binavg" in modules and "loopedit" not in modules:
        advisories.append(
            "Bin Average was run without a preceding Loop Edit; SBE's published order runs "
            "Loop Edit before Bin Average."
        )
    return advisories


def _step_channels(
    step: ProcessingStep, rename_map: dict[str, str] | None = None
) -> str:
    """Return the variable(s) a scalar step modified, for the "Variables" column, or ''.

    Filter, Wild Edit, cell thermal mass and the deck advance carry their modified variable
    on their own tick; this covers the rest: a window filter names its per-channel actions,
    an alignment its advances, Derive its derived-variable count, and datcnv/binavg touch
    every channel (converted to physical units, or binned).
    """
    m = step.module
    if m == "wfilter":
        return ", ".join(
            _canonical_var(ch, rename_map) for ch, _, _ in _wfilter_actions(step.params)
        )
    if m == "alignctd":
        return ", ".join(
            _canonical_var(name, rename_map) for name, _ in _adv_items(step.params)
        )
    if m == "Derive":
        for value in step.params.values():
            match = re.search(r"derive_vars\s*=\s*(\d+)", value)
            if match:
                return f"{match.group(1)} variables derived"
        return ""
    if m == "datcnv":
        return "all channels: raw→physical"
    if m == "binavg":
        return "all channels: binned"
    return ""


def _correction_flat(rec: Correction) -> str:
    """Flatten a :class:`Correction` to its one-line ``correction_<key>`` attribute value."""
    head = f"{rec.producer} {rec.version}".strip()
    return f"{head}: {rec.parameters}" if rec.parameters else head


def parse_sample_interval(header_text: str) -> tuple[str | None, float | None]:
    """Return the CNV ``# interval`` line as ``(kind, value)``, or ``(None, None)``.

    ``kind`` is the word Sea-Bird writes, lower-cased: ``"seconds"`` for scan-rate or
    time-averaged data (``seconds: 0.0416667`` at 24 Hz, ``seconds: 1`` after a 1 s average),
    ``"decibars"`` for pressure-binned data.  A ``.hex`` header has no such line.

    Parameters
    ----------
    header_text : str
        The verbatim CNV header.

    Returns
    -------
    tuple of (str or None, float or None)
        The interval's kind and its value in that kind's unit.
    """
    match = _RE_INTERVAL.search(header_text or "")
    if match is None:
        return None, None
    return match.group(1).casefold(), float(match.group(2))


#: Sea-Bird ``alignctd`` channel-name prefixes -> the ctdcast variable base they shift.
_ALIGN_CHANNEL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^c(\d)(?:s/m|ms/cm|us/cm)$", re.IGNORECASE), "conductivity"),
    (re.compile(r"^(?:sbeox|sbox)(\d)", re.IGNORECASE), "oxygen"),
    (re.compile(r"^t(\d)(?:90|68)", re.IGNORECASE), "temperature"),
)


def applied_sbe_corrections(header_text: str) -> dict[str, object]:
    """Return what Sea-Bird already did to the data that ctdcast's stage 3 might also do.

    Parameters
    ----------
    header_text : str
        The verbatim CNV or ``.hex`` header.

    Returns
    -------
    dict
        ``"modules"``: the set of SBE Data Processing modules in the chain, lower-cased
        (``{"datcnv", "celltm", "binavg", …}``); ``"aligned"``: ``{variable: seconds}`` for each
        channel an ``alignctd`` step advanced, named ``conductivity_1``, ``oxygen_2``,
        ``temperature_1`` …; ``"align_unparsed"``: ``alignctd`` channels ctdcast could not name
        (a caller should treat these as "every channel may be aligned"); ``"deck_advance"``: the
        deck unit's hardware advances (``{"primary conductivity": 0.073, …}``), which are in the
        raw data and are not a software alignment.
    """
    chain = parse_processing_chain(header_text or "")
    modules = {step.module.casefold() for step in chain.steps}
    aligned: dict[str, float] = {}
    unparsed: list[str] = []
    for step in chain.steps:
        if step.module.casefold() != "alignctd":
            continue
        items = _adv_items(step.params)
        if not items:
            # alignctd ran but its advances were not recorded: any channel may be aligned.
            unparsed.append("(no adv recorded)")
            continue
        for name, seconds in items:
            item = f"{name} {seconds}".strip()
            for pattern, base in _ALIGN_CHANNEL_PATTERNS:
                if (m := pattern.match(name)) is not None:
                    try:
                        aligned[f"{base}_{int(m.group(1)) + 1}"] = float(seconds)
                    except ValueError:
                        unparsed.append(item)
                    break
            else:
                unparsed.append(item)
    return {
        "modules": modules,
        "aligned": aligned,
        "align_unparsed": unparsed,
        "deck_advance": dict(parse_star_block(header_text or "").deck_unit.advance),
    }


def build_correction_ledger(header_text: str) -> dict[str, str | float]:  # noqa: C901  # complexity 12; to split
    """Build the stage-1 correction ledger from an SBE header.

    Records what was done to the cast before ctdcast read it, so a later stage does not
    re-apply a correction already made. Two verbatim blocks (``sbe_acquisition``,
    ``sbe_processing``) are the ground truth; the structured attributes are convenience
    summaries over them: the module order, the deck-unit alignment, one
    ``correction_<module>`` per step in the chain (a repeat suffixed ``_2``, ``_3``…),
    and the time coordinate's source and offset. Every module gets a summary — deciding
    which "count" as corrections would require predicting them. An attribute is written
    only when the header supports it; an absent ``correction_<name>`` means "not
    recorded", never "not done". Returns an empty mapping for an empty or missing header
    (e.g. a LADCP file), so the caller can update attributes unconditionally.
    """
    if not header_text:
        return {}
    acq = parse_star_block(header_text)
    start = parse_start_time(header_text)
    chain = parse_processing_chain(header_text)

    ledger: dict[str, str | float] = {}
    if acq.verbatim:
        ledger["sbe_acquisition"] = acq.verbatim
    if chain.verbatim:
        ledger["sbe_processing"] = chain.verbatim

    order: list[str] = []
    # Record the deck unit unconditionally -- "present and set to zero" differs from
    # "no deck unit" -- but add the align(deck) order token only when it actually
    # advanced something, so a zero-set unit does not read as an alignment.
    if acq.deck_unit.advance and any(
        sec != 0.0 for sec in acq.deck_unit.advance.values()
    ):
        order.append("align(deck)")
    order.extend(step.module for step in chain.steps)
    if order:
        ledger["sbe_processing_order"] = " ".join(order)

    # One correction_<key> per record; a module that runs more than once is suffixed
    # (correction_celltm, correction_celltm_2) so a repeat's parameters are never lost.
    for rec in _correction_records(acq, chain):
        ledger[f"correction_{rec.key}"] = _correction_flat(rec)

    if start.source:
        # SBE's own phrasing ("System UTC, first data scan."), which round-trips against
        # the verbatim header; the resolved clock/anchor drive the guards, not this text.
        ledger["time_coordinate_source"] = start.source
    if acq.clocks.offset_seconds is not None:
        ledger["time_clock_offset_seconds"] = acq.clocks.offset_seconds
    kind, value = parse_sample_interval(header_text)
    if kind is not None and value is not None:
        ledger["sample_interval_kind"] = kind
        if kind == "seconds":
            ledger["sample_interval_seconds"] = value
        elif kind == "decibars":
            ledger["sample_interval_dbar"] = value

    return ledger
