"""Sketch lines, arcs and circles of a SOLIDWORKS part, read from its feature stream.

A part that holds no body (a layout, a profile to cut, a traced picture) has
nothing to show as a solid, but its sketches are still in the file.  This
module reads the 2D sketch curves that it can read with certainty and says how
many it left out; it never guesses.

Where the curves are
--------------------
``Contents/Config-<n>-ResolvedFeatures`` holds the feature tree as a serialized
object stream.  A sketch stores its entities as records that all begin with the
same 64 bytes (offsets from the record's marker)::

    -8  u32, u32        the second is the entity's serial number in its table
     0  ff ff 1f 00 03  marker
     5  i32 -1
     9  i32 -1          (a reference instead, in entities tied to something
                        else; those are stored in another layout)
    13  f32 -1.0
    17  u32
    23  4 bytes
    29  u16
    31  f32 -1.0
    35  u16 0
    37  u16 state       bit 0x01: not a curve of the sketch as drawn (skipped),
                        bit 0x08: construction geometry
    48  f64 1.0
    56  0 x 8
    64  payload

A sketch is a table of points followed by a table per curve kind:

* point: ``u16 0x1e``, ``f64 x``, ``f64 y`` (metres, in the sketch plane), then
  the handles of the curves that end at the point.  A handle is a class tag
  (``sgLineHandle`` or ``sgArcHandle``), the ``u16`` position of the curve in
  the table of its kind, ``ff ff ff ff`` and ``00 00 00 00``.
* line: ``u16 start``, ``u16 end`` (positions in the point table), ``u32``,
  ``f64 -1.0``, ``u16 0``, ``u16`` (a small number); 84 bytes in all.
* arc and circle: the same start, followed by ``i32 direction`` (1 is
  counterclockwise from start to end, -1 clockwise), ``u16 centre`` and
  ``fe ff ff ff`` four times.  A circle has the same start and end.

Entities that carry a reference to other geometry are stored in another layout;
they still take a place in their table, and are counted as not read.

What is checked before a sketch is returned
-------------------------------------------
A sketch is returned only if every curve in it passes all of these; otherwise
the whole sketch is counted in ``SketchScan.rejected``:

* each point position exists and holds coordinates,
* the start and the end of an arc are at the same distance from its centre,
* no record of another generation lies inside the tables,
* the handles stored with the points name the curve that ends there: the two
  end points of a curve share a handle whose position is the curve's own
  position in its table.  Construction geometry drawn between the points of
  other curves (the diagonals of a centre rectangle) is not named by its
  points; it is kept when another curve of the sketch confirms the tables.

Not read: sketch entities written by releases before SOLIDWORKS 2015 (other
markers), ellipses, splines, text, 3D sketches, and the plane a sketch lies on.

The marker bytes of sketch entity records were first identified by the
cadmpeg project's SLDPRT codec (Apache-2.0); the record layout, the tables and
the checks above are this module's own reading.
"""

from __future__ import annotations

import itertools
import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sldkit

from cad3d_ir_sldprt.errors import SldprtReadError

__all__ = [
    "Sketch",
    "SketchArc",
    "SketchLine",
    "SketchScan",
    "read_sketches",
    "scan_sketch_records",
]

_MARKER = b"\xff\xff\x1f\x00\x03"
# Sketch entity records of earlier generations (SOLIDWORKS 2014 and before).
_OLD_MARKERS = (b"\xff\xff\x07\x00\x01", b"\xff\xff\x1f\x00\x01")
_ANY_MARKER = re.compile(
    b"|".join(re.escape(marker) for marker in (_MARKER, *_OLD_MARKERS)), re.S
)
_MINUS_ONE_I32 = b"\xff\xff\xff\xff"
_MINUS_ONE_F32 = struct.pack("<f", -1.0)
_ONE_F64 = struct.pack("<d", 1.0)
_MINUS_ONE_F64 = struct.pack("<d", -1.0)
_ARC_TAIL = b"\xfe\xff\xff\xff" * 4

_STATE_NOT_DRAWN = 0x01
_STATE_CONSTRUCTION = 0x08
_KNOWN_STATE_BITS = 0x01 | 0x04 | 0x08 | 0x40 | 0x80

_POINT = 0x1E
_FIRST = 0x1F

#: A handle stored with a point: class tag, position in the curve table, -1, 0.
#: The class tag is the number the stream gave the class (with the high bit
#: set; streams with more than 32766 objects use the long form), or, the first
#: time the class appears, its declaration.
_HANDLE = re.compile(
    rb"(?:"
    rb"(?P<tag>[\x00-\xff][\x80-\xff])"
    rb"|(?P<long>\xff\x7f[\x00-\xff]{3}[\x80-\xff])"
    rb"|\xff\xff[\x00-\xff]{2}(?:\x0c\x00(?P<line>sgLineHandle)|\x0b\x00(?P<arc>sgArcHandle))"
    rb")"
    rb"(?P<position>[\x00-\xff]{2})\xff\xff\xff\xff\x00\x00\x00\x00",
    re.S,
)

#: Handles follow a point's coordinates directly; what lies further on in the
#: record is not searched for them.
_HANDLE_WINDOW = 512
#: A stream with more sketch records than this is not scanned.
_MAX_RECORDS = 2_000_000
#: Coordinates beyond this (metres) are not a sketch of a part.
_MAX_COORDINATE_M = 1.0e4
_RADIUS_TOLERANCE = 1.0e-6

_STREAM = re.compile(r"^Contents/Config-(\d{1,6})-ResolvedFeatures$")
_PICTURE = re.compile(r"^Contents/SketchBitmap\d{1,9}$")
#: A feature stream larger than this is not scanned.
DEFAULT_MAX_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class SketchLine:
    """A straight sketch segment, in millimetres in the sketch plane."""

    start: tuple[float, float]
    end: tuple[float, float]
    construction: bool = False


@dataclass(frozen=True, slots=True)
class SketchArc:
    """A sketch arc or circle, in millimetres in the sketch plane.

    The arc runs from ``start`` to ``end`` counterclockwise, or clockwise when
    ``clockwise`` is set.  A circle has the same ``start`` and ``end``.
    """

    center: tuple[float, float]
    radius: float
    start: tuple[float, float]
    end: tuple[float, float]
    clockwise: bool = False
    construction: bool = False
    circle: bool = False


@dataclass(frozen=True, slots=True)
class Sketch:
    """The curves of one sketch that were read and checked."""

    lines: tuple[SketchLine, ...]
    arcs: tuple[SketchArc, ...]
    #: Curves of the sketch that are stored in a layout this module does not
    #: read (ellipses, splines, text, curves tied to other geometry).
    unread_curves: int = 0

    @property
    def curve_count(self) -> int:
        return len(self.lines) + len(self.arcs)


@dataclass(frozen=True, slots=True)
class SketchScan:
    """What ``read_sketches`` found in a part."""

    #: Sketches with at least one curve, every curve checked.
    sketches: tuple[Sketch, ...] = ()
    #: Sketches that hold curves but did not pass the checks (not returned).
    rejected: int = 0
    #: Sketches whose curves are all in layouts this module does not read.
    unread: int = 0
    #: Why sketches were rejected: reason -> number of sketches.  The reasons
    #: are ``point-position``, ``handles``, ``unconfirmed``, ``arc-radius`` and
    #: ``other-generation`` (see the module's description of the checks).
    reasons: dict[str, int] = field(default_factory=dict)
    #: Configurations that store a feature stream.  The sketches are those of
    #: the first; another configuration may give the sketch other dimensions.
    configurations: int = 0
    #: Pictures pasted into sketches (``Contents/SketchBitmap<n>``).  They are
    #: not read.
    pictures: int = 0

    @property
    def curve_count(self) -> int:
        return sum(sketch.curve_count for sketch in self.sketches)


@dataclass(slots=True)
class _Point:
    xy: tuple[float, float] | None
    handles: tuple[tuple[str, int], ...] = ()


@dataclass(slots=True)
class _Curve:
    kind: str  # "line" | "arc"
    start: int
    end: int
    center: int
    clockwise: bool
    state: int
    position: int  # in the table of its kind, from the first record of that kind


@dataclass(slots=True)
class _Open:
    points: list[_Point] = field(default_factory=list)
    curves: list[_Curve] = field(default_factory=list)
    in_curves: bool = False
    #: Records in another layout met after the last point that holds coordinates
    #: and before the first curve: they may close the point table or open the
    #: curve table.
    boundary: int = 0
    #: The same, between the last line and the first arc.
    arc_boundary: int = 0
    line_positions: int = 0
    arc_positions: int = 0
    unread: int = 0
    pending_foreign: int = 0
    foreign: int = 0


def _handles(body: bytes) -> tuple[tuple[str, int], ...]:
    found = []
    for match in _HANDLE.finditer(body, 82, 82 + _HANDLE_WINDOW):
        if match.group("line"):
            tag = "line"
        elif match.group("arc"):
            tag = "arc"
        else:
            tag = (match.group("tag") or match.group("long")).hex()
        found.append((tag, struct.unpack("<H", match.group("position"))[0]))
    return tuple(found)


def _entity_at(data: bytes, at: int) -> bool:
    """Whether a sketch entity record of the generation read here starts at ``at``."""
    return (
        at >= 8
        and data.startswith(_MARKER, at)
        and data[at + 5 : at + 9] == _MINUS_ONE_I32
        and data[at + 13 : at + 17] == _MINUS_ONE_F32
    )


def _regular(body: bytes) -> bool:
    # An entity that is tied to something else (a picture's frame, for one)
    # holds a reference where the plain ones hold -1; its layout is not read.
    if len(body) < 80 or body[9:13] != _MINUS_ONE_I32:
        return False
    low, state = struct.unpack_from("<HH", body, 35)
    (table,) = struct.unpack_from("<H", body, 29)
    return (
        low == 0
        and not state & ~_KNOWN_STATE_BITS
        and body[31:35] == _MINUS_ONE_F32
        and body[48:56] == _ONE_F64
        and table in (0, 1)
    )


def _line_tail(body: bytes) -> bool:
    """Whether a curve record ends the way a line does.

    After the end points a line holds ``u16 0`` and a small ``u16``, and stops
    there (84 bytes).  The last line of the table is followed by zeros before
    the next table.  Other curve kinds hold a kind number where the line holds
    zero, and their own data after it.
    """
    zero, flags = struct.unpack_from("<HH", body, 80)
    if zero != 0 or flags > 7:
        return False
    return len(body) == 84 or body[84:90] == b"\x00" * 6


def _collect(data: bytes) -> list[_Open]:
    """Split the stream into sketches: a point table and the curves after it."""
    found = itertools.islice(_ANY_MARKER.finditer(data), _MAX_RECORDS + 1)
    hits = [match.start() for match in found]
    if len(hits) > _MAX_RECORDS:
        return []
    sketches: list[_Open] = []
    current: _Open | None = None

    def touch(sketch: _Open) -> None:
        # Foreign records met before this one lie inside the tables.
        sketch.foreign += sketch.pending_foreign
        sketch.pending_foreign = 0

    for index, at in enumerate(hits):
        if not _entity_at(data, at):
            if current is not None:
                current.pending_foreign += 1
            continue
        # The eight bytes before a marker belong to the record it opens.
        end = max(hits[index + 1] - 8, at) if index + 1 < len(hits) else len(data)
        body = data[at:end]
        regular = _regular(body)
        payload = struct.unpack_from("<H", body, 64)[0] if len(body) >= 66 else None

        if regular and payload == _FIRST:
            current = _Open()
            sketches.append(current)
            continue
        if regular and payload == _POINT and len(body) >= 82:
            if current is None or current.in_curves:
                current = _Open()
                sketches.append(current)
            touch(current)
            x, y = struct.unpack_from("<dd", body, 66)
            finite = (
                math.isfinite(x)
                and math.isfinite(y)
                and abs(x) < _MAX_COORDINATE_M
                and abs(y) < _MAX_COORDINATE_M
            )
            current.points.append(
                _Point((x * 1000.0, y * 1000.0) if finite else None, _handles(body))
            )
            current.boundary = 0
            continue
        if current is None:
            continue
        touch(current)

        curve = None
        other_kind = False
        if regular and len(body) >= 84:
            start, end_index, one = struct.unpack_from("<HHI", body, 64)
            if one in (0, 1) and body[72:80] == _MINUS_ONE_F64:
                (state,) = struct.unpack_from("<H", body, 37)
                if len(body) >= 102 and body[86:102] == _ARC_TAIL:
                    direction, center = struct.unpack_from("<iH", body, 80)
                    if direction in (1, -1):
                        curve = _Curve(
                            "arc", start, end_index, center, direction < 0, state, 0
                        )
                elif _line_tail(body):
                    curve = _Curve("line", start, end_index, -1, False, state, 0)
                # A curve between two points that is neither: an ellipse, a
                # spline, text.  It lies in a table of its own kind.
                other_kind = curve is None

        if other_kind:
            current.in_curves = True
            current.unread += 1
            continue
        if curve is None:
            # A record in another layout: a place in the point table, or, once
            # the curves have begun, a curve that is not read.
            if not current.in_curves:
                current.points.append(_Point(None))
                current.boundary += 1
            else:
                current.unread += 1
                if current.arc_positions:
                    current.arc_positions += 1
                else:
                    # Between the lines and the arcs: it may belong to either.
                    current.line_positions += 1
                    current.arc_boundary += 1
            continue

        current.in_curves = True
        if curve.kind == "line":
            curve.position = current.line_positions
            current.line_positions += 1
            current.arc_boundary = 0
        else:
            curve.position = current.arc_positions
            current.arc_positions += 1
        current.curves.append(curve)
    return sketches


def _shared_handles(sketch: _Open, curve: _Curve) -> set[tuple[str, int]]:
    """Handles that both end points of the curve carry: (class tag, position).

    The first handle of a class in the stream is written with the class's
    declaration instead of its number, so a declared tag matches any number.
    """
    other = "arc" if curve.kind == "line" else "line"
    first = [h for h in sketch.points[curve.start].handles if h[0] != other]
    second = [h for h in sketch.points[curve.end].handles if h[0] != other]
    shared: set[tuple[str, int]] = set()
    for tag_a, position_a in first:
        for tag_b, position_b in second:
            if position_a != position_b:
                continue
            if tag_a == tag_b or tag_a == curve.kind or tag_b == curve.kind:
                shared.add((tag_b if tag_a == curve.kind else tag_a, position_a))
    return shared


def _confirm(sketch: _Open, kind: str, slack: int) -> tuple[bool, set[str], str | None]:
    """Whether the handles stored with the points name the curves of ``kind``.

    A handle's position counts from the start of the curve table; the positions
    counted here start at the first curve this module reads, so the two may
    differ by the records in another layout that come before it (at most
    ``slack``), and by the same amount for every curve.

    Returns whether at least one curve was confirmed, the class tags the
    handles used, and the reason the tables are not confirmed (None if they
    are).
    """
    offsets: set[int] | None = None
    tags: set[str] = set()
    for curve in sketch.curves:
        if curve.kind != kind or curve.state & _STATE_NOT_DRAWN:
            continue
        found: dict[int, set[str]] = {}
        for tag, position in _shared_handles(sketch, curve):
            offset = position - curve.position
            if 0 <= offset <= slack:
                found.setdefault(offset, set()).add(tag)
        if not found:
            if curve.state & _STATE_CONSTRUCTION:
                # Construction geometry between points of other curves (the
                # diagonals of a centre rectangle) is not named by the points.
                continue
            return False, tags, "handles"
        offsets = set(found) if offsets is None else offsets & set(found)
        if not offsets:
            return False, tags, "handles"
        for offset in offsets:
            tags |= {tag for tag in found[offset] if tag != kind}
    return offsets is not None, tags, None


def _check(sketch: _Open) -> tuple[Sketch | None, str | None]:
    drawn = [curve for curve in sketch.curves if not curve.state & _STATE_NOT_DRAWN]
    if not drawn:
        return None, None
    if sketch.foreign:
        return None, "other-generation"
    count = len(sketch.points)
    for curve in drawn:
        places = [curve.start, curve.end] + (
            [curve.center] if curve.kind == "arc" else []
        )
        if any(place >= count or sketch.points[place].xy is None for place in places):
            return None, "point-position"

    has_lines = any(curve.kind == "line" for curve in sketch.curves)
    lines_confirmed, line_tags, reason = _confirm(sketch, "line", sketch.boundary)
    if reason:
        return None, reason
    arc_slack = sketch.arc_boundary + (0 if has_lines else sketch.boundary)
    arcs_confirmed, arc_tags, reason = _confirm(sketch, "arc", arc_slack)
    if reason:
        return None, reason
    if not lines_confirmed and not arcs_confirmed:
        # No curve of the sketch is named by a handle: nothing confirms that
        # the point table was read in step.
        return None, "unconfirmed"
    if len(line_tags) > 1 or len(arc_tags) > 1 or line_tags & arc_tags:
        return None, "handles"

    lines: list[SketchLine] = []
    arcs: list[SketchArc] = []
    for curve in drawn:
        start = sketch.points[curve.start].xy
        end = sketch.points[curve.end].xy
        construction = bool(curve.state & _STATE_CONSTRUCTION)
        assert start is not None and end is not None
        if curve.kind == "line":
            if start != end:
                lines.append(SketchLine(start, end, construction))
            continue
        center = sketch.points[curve.center].xy
        assert center is not None
        radius = math.dist(start, center)
        other = math.dist(end, center)
        if radius <= 0.0 or abs(radius - other) > _RADIUS_TOLERANCE * max(
            radius, other
        ):
            return None, "arc-radius"
        arcs.append(
            SketchArc(
                center,
                radius,
                start,
                end,
                clockwise=curve.clockwise,
                construction=construction,
                circle=curve.start == curve.end,
            )
        )
    if not lines and not arcs:
        return None, None
    return Sketch(tuple(lines), tuple(arcs), sketch.unread), None


def scan_sketch_records(data: bytes) -> SketchScan:
    """Read the sketches of a decompressed ``ResolvedFeatures`` stream."""
    accepted: list[Sketch] = []
    reasons: dict[str, int] = {}
    unread = 0
    for sketch in _collect(data):
        if not sketch.curves and not sketch.unread:
            continue
        checked, reason = _check(sketch)
        if checked is not None:
            accepted.append(checked)
        elif reason is not None:
            reasons[reason] = reasons.get(reason, 0) + 1
        elif sketch.unread:
            unread += 1
    return SketchScan(
        sketches=tuple(accepted),
        rejected=sum(reasons.values()),
        unread=unread,
        reasons=reasons,
    )


def _feature_streams(
    path: Path, limit_profile: str, max_bytes: int
) -> tuple[bytes | None, int, int]:
    """The feature stream of the first configuration, the number of
    configurations that store one, and the number of sketch pictures."""
    try:
        inventory = sldkit.inspect_file(path, profile=limit_profile).inventory
    except sldkit.SldkitError as exc:
        raise SldprtReadError(f"sldkit could not read {path}: {exc}") from exc
    if inventory is None:
        return None, 0, 0
    found: dict[int, Any] = {}
    pictures = 0
    for entry in inventory.entries:
        if not entry.stored_size:
            continue
        name = "/".join(part for part in (entry.path or "").split("/") if part)
        match = _STREAM.match(name)
        if match is not None:
            found.setdefault(int(match.group(1)), entry)
        elif _PICTURE.match(name):
            pictures += 1
    if not found:
        return None, 0, pictures
    try:
        extracted = sldkit.extract_file(
            path, found[min(found)].id, profile=limit_profile
        )
    except sldkit.SldkitError:
        return None, len(found), pictures
    data = bytes(extracted.data or b"")
    if not data or len(data) > max_bytes:
        return None, len(found), pictures
    return data, len(found), pictures


def read_sketches(
    path: str | Path,
    *,
    limit_profile: str = "service",
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> SketchScan:
    """Read the sketches of the SOLIDWORKS part at ``path``.

    The scan is empty for a source without a feature stream that this module
    reads: a part saved before SOLIDWORKS 2015, an assembly, a drawing, a file
    that is not a SOLIDWORKS document, a feature stream larger than
    ``max_bytes``.  A path that is not a file, and a source sldkit fails on,
    raise ``SldprtReadError``.  ``limit_profile`` is sldkit's limit profile.
    """
    source_path = Path(path)
    if not source_path.is_file():
        raise SldprtReadError(f"SOLIDWORKS source is not a file: {source_path}")
    data, configurations, pictures = _feature_streams(
        source_path, limit_profile, max_bytes
    )
    if not data:
        return SketchScan(configurations=configurations, pictures=pictures)
    scan = scan_sketch_records(data)
    return SketchScan(
        sketches=scan.sketches,
        rejected=scan.rejected,
        unread=scan.unread,
        reasons=scan.reasons,
        configurations=configurations,
        pictures=pictures,
    )
