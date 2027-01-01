from __future__ import annotations

import struct
from pathlib import Path

import pytest

from cad3d_ir_sldprt import (
    SketchArc,
    SketchLine,
    SldprtReadError,
    read_sketches,
    scan_sketch_records,
)
from tests.synthetic import modern_frame, synthetic_document

MARKER = bytes.fromhex("ffff1f0003")
OLD_MARKER = bytes.fromhex("ffff070001")
LINE_DECLARED = b"\xff\xff\x01\x00\x0c\x00sgLineHandle"
ARC_DECLARED = b"\xff\xff\x01\x00\x0b\x00sgArcHandle"
LINE_TAG = bytes.fromhex("4d81")
ARC_TAG = bytes.fromhex("dd80")
DRAWN = 0x04
NOT_DRAWN = 0x05
CONSTRUCTION = 0x0C


def head(*, state: int = DRAWN, table: int = 1, reference: int = -1) -> bytes:
    """The 64 bytes every sketch entity record starts with."""
    data = b"".join(
        (
            MARKER,
            struct.pack("<ii", -1, reference),
            struct.pack("<f", -1.0),
            struct.pack("<IH", 0, 0),
            bytes.fromhex("04000200"),
            struct.pack("<HH", 1, table),
            struct.pack("<f", -1.0),
            struct.pack("<HH", 0, state),
            bytes(9),
            struct.pack("<d", 1.0),
            bytes(8),
        )
    )
    assert len(data) == 64
    return data


def handle(tag: bytes, position: int) -> bytes:
    return tag + struct.pack("<H", position) + b"\xff\xff\xff\xff" + bytes(4)


def point(x: float, y: float, *handles: bytes, state: int = DRAWN) -> bytes:
    """A point in millimetres (stored in metres) and the curves that end there."""
    return b"".join(
        (
            head(state=state, table=0),
            struct.pack("<Hdd", 0x1E, x / 1000.0, y / 1000.0),
            struct.pack("<HH", 0, len(handles)),
            *handles,
            struct.pack("<H", 0),
            b"\xfe\xff\xff\xff",
            bytes(46),
        )
    )


def line(start: int, end: int, *, state: int = DRAWN, flags: int = 0) -> bytes:
    data = head(state=state) + struct.pack("<HHId", start, end, 1, -1.0)
    data += struct.pack("<HH", 0, flags)
    assert len(data) == 84
    return data


def arc(
    start: int, end: int, center: int, *, clockwise: bool = False, state: int = DRAWN
) -> bytes:
    data = head(state=state) + struct.pack("<HHId", start, end, 1, -1.0)
    data += struct.pack("<iH", -1 if clockwise else 1, center)
    data += b"\xfe\xff\xff\xff" * 4 + struct.pack("<H", 0)
    assert len(data) == 104
    return data


def spline(start: int, end: int) -> bytes:
    """A curve of another kind: a kind number where a line holds zero."""
    return (
        head()
        + struct.pack("<HHId", start, end, 1, -1.0)
        + struct.pack("<I", 2)
        + bytes(60)
    )


def tied_entity() -> bytes:
    """An entity tied to other geometry: class tags where the state is."""
    data = bytearray(head() + bytes(120))
    data[35:39] = bytes.fromhex("df80e180")
    return bytes(data)


def first_record() -> bytes:
    return head() + struct.pack("<H", 0x1F) + bytes(40)


def stream(*records: bytes) -> bytes:
    """Records as they lie in a feature stream, each after its serial number."""
    data = bytes(48)
    for serial, record in enumerate(records, start=1):
        data += struct.pack("<II", 0, serial) + record
    return data + bytes(64)


def rectangle_points(first: int = 0) -> list[bytes]:
    """Four corners; each names the two sides that meet there (by position)."""
    corners = [(0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)]
    sides = [(3, 0), (0, 1), (1, 2), (2, 3)]
    points = []
    for number, ((x, y), (a, b)) in enumerate(zip(corners, sides, strict=True)):
        tag = LINE_DECLARED if number == 0 else LINE_TAG
        points.append(point(x, y, handle(tag, first + a), handle(LINE_TAG, first + b)))
    return points


def rectangle_lines() -> list[bytes]:
    return [line(0, 1), line(1, 2), line(2, 3), line(3, 0)]


RECTANGLE = [
    SketchLine((0.0, 0.0), (40.0, 0.0)),
    SketchLine((40.0, 0.0), (40.0, 20.0)),
    SketchLine((40.0, 20.0), (0.0, 20.0)),
    SketchLine((0.0, 20.0), (0.0, 0.0)),
]


def test_lines_arcs_and_circles_are_read_in_millimetres() -> None:
    data = stream(
        first_record(),
        *rectangle_points(),
        point(10.0, 10.0),  # 4: centre of the circle
        point(15.0, 10.0, handle(ARC_DECLARED, 0)),  # 5: on the circle
        point(30.0, 5.0, handle(ARC_TAG, 1)),  # 6: start of the arc
        point(25.0, 10.0, handle(ARC_TAG, 1)),  # 7: end of the arc
        point(25.0, 5.0),  # 8: centre of the arc
        point(30.0, 15.0, handle(ARC_TAG, 2)),  # 9
        point(25.0, 10.0, handle(ARC_TAG, 2)),  # 10
        point(25.0, 15.0),  # 11
        *rectangle_lines(),
        arc(5, 5, 4),
        arc(6, 7, 8),
        arc(9, 10, 11, clockwise=True),
    )

    scan = scan_sketch_records(data)

    assert scan.rejected == 0 and scan.reasons == {}
    (sketch,) = scan.sketches
    assert list(sketch.lines) == RECTANGLE
    assert list(sketch.arcs) == [
        SketchArc((10.0, 10.0), 5.0, (15.0, 10.0), (15.0, 10.0), circle=True),
        SketchArc((25.0, 5.0), 5.0, (30.0, 5.0), (25.0, 10.0)),
        SketchArc((25.0, 15.0), 5.0, (30.0, 15.0), (25.0, 10.0), clockwise=True),
    ]
    assert sketch.unread_curves == 0
    assert scan.curve_count == 7


def test_each_sketch_has_its_own_tables() -> None:
    data = stream(
        first_record(),
        *rectangle_points(),
        *rectangle_lines(),
        point(1.0, 1.0, handle(LINE_TAG, 0)),
        point(2.0, 3.0, handle(LINE_TAG, 0)),
        line(0, 1),
    )

    scan = scan_sketch_records(data)

    assert [list(sketch.lines) for sketch in scan.sketches] == [
        RECTANGLE,
        [SketchLine((1.0, 1.0), (2.0, 3.0))],
    ]


def test_a_point_table_read_out_of_step_is_not_returned() -> None:
    # The first corner is missing: every line would join the wrong points.
    points = rectangle_points()
    data = stream(first_record(), *points[1:], point(9.0, 9.0), *rectangle_lines())

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"handles": 1}


def test_handles_that_count_from_another_start_reject_the_sketch() -> None:
    # The points name curves at positions 1 to 3, but the first line read is
    # at position 0 and nothing lies before it: a record was missed.
    data = stream(
        first_record(),
        point(0.0, 0.0, handle(LINE_DECLARED, 1)),
        point(10.0, 0.0, handle(LINE_TAG, 1), handle(LINE_TAG, 2)),
        point(10.0, 5.0, handle(LINE_TAG, 2), handle(LINE_TAG, 3)),
        point(0.0, 5.0, handle(LINE_TAG, 3)),
        line(0, 1),
        line(1, 2),
        line(2, 3),
    )

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"handles": 1}


def test_a_line_that_ends_past_the_point_table_is_not_returned() -> None:
    data = stream(first_record(), *rectangle_points(), *rectangle_lines(), line(1, 7))

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"point-position": 1}


def test_an_arc_whose_ends_are_not_at_one_radius_is_not_returned() -> None:
    data = stream(
        first_record(),
        point(30.0, 5.0, handle(ARC_DECLARED, 0)),
        point(25.0, 10.0, handle(ARC_TAG, 0)),
        point(24.0, 5.0),  # not the centre: 6 from the start, 5.1 from the end
        arc(0, 1, 2),
    )

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"arc-radius": 1}


def test_a_record_of_another_generation_inside_the_tables_rejects_the_sketch() -> None:
    points = rectangle_points()
    data = stream(
        first_record(),
        *points[:2],
        OLD_MARKER + bytes(60),
        *points[2:],
        *rectangle_lines(),
    )

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"other-generation": 1}


def test_a_record_of_another_generation_after_the_tables_is_ignored() -> None:
    data = stream(
        first_record(), *rectangle_points(), *rectangle_lines(), OLD_MARKER + bytes(60)
    )

    assert [list(sketch.lines) for sketch in scan_sketch_records(data).sketches] == [
        RECTANGLE
    ]


def test_a_curve_that_is_not_drawn_keeps_its_place_in_the_table() -> None:
    # The handles count the hidden line: the sides are at positions 1 to 4.
    data = stream(
        first_record(),
        *rectangle_points(first=1),
        line(0, 2, state=NOT_DRAWN),
        *rectangle_lines(),
    )

    (sketch,) = scan_sketch_records(data).sketches

    assert list(sketch.lines) == RECTANGLE


def test_an_entity_in_another_layout_before_the_lines_may_open_their_table() -> None:
    data = stream(
        first_record(),
        *rectangle_points(first=1),
        tied_entity(),
        *rectangle_lines(),
    )

    (sketch,) = scan_sketch_records(data).sketches

    assert list(sketch.lines) == RECTANGLE


def test_an_entity_in_another_layout_between_the_lines_is_counted_as_not_read() -> None:
    corners = [(0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)]
    names = [(4, 0), (0, 1), (1, 3), (3, 4)]  # positions 0, 1, [2 not read], 3, 4
    points = [
        point(
            x, y, handle(LINE_DECLARED if n == 0 else LINE_TAG, a), handle(LINE_TAG, b)
        )
        for n, ((x, y), (a, b)) in enumerate(zip(corners, names, strict=True))
    ]
    data = stream(
        first_record(),
        *points,
        line(0, 1),
        line(1, 2),
        tied_entity(),
        line(2, 3),
        line(3, 0),
    )

    (sketch,) = scan_sketch_records(data).sketches

    assert list(sketch.lines) == RECTANGLE
    assert sketch.unread_curves == 1


def test_construction_lines_between_points_of_other_curves_are_kept() -> None:
    data = stream(
        first_record(),
        *rectangle_points(),
        *rectangle_lines(),
        line(0, 2, state=CONSTRUCTION),
        line(1, 3, state=CONSTRUCTION, flags=2),
    )

    (sketch,) = scan_sketch_records(data).sketches

    assert list(sketch.lines) == [
        *RECTANGLE,
        SketchLine((0.0, 0.0), (40.0, 20.0), construction=True),
        SketchLine((40.0, 0.0), (0.0, 20.0), construction=True),
    ]


def test_a_drawn_line_that_no_point_names_rejects_the_sketch() -> None:
    data = stream(first_record(), *rectangle_points(), *rectangle_lines(), line(0, 2))

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"handles": 1}


def test_a_sketch_without_handles_is_not_returned() -> None:
    data = stream(first_record(), point(0.0, 0.0), point(5.0, 0.0), line(0, 1))

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"handles": 1}


def test_construction_lines_alone_do_not_confirm_the_tables() -> None:
    data = stream(
        first_record(),
        point(0.0, 0.0),
        point(5.0, 0.0),
        line(0, 1, state=CONSTRUCTION),
    )

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"unconfirmed": 1}


def test_a_construction_line_named_by_its_points_is_read() -> None:
    data = stream(
        first_record(),
        point(0.0, 0.0, handle(LINE_DECLARED, 0)),
        point(5.0, 0.0, handle(LINE_TAG, 0)),
        line(0, 1, state=CONSTRUCTION),
    )

    (sketch,) = scan_sketch_records(data).sketches

    assert list(sketch.lines) == [SketchLine((0.0, 0.0), (5.0, 0.0), construction=True)]


def test_a_curve_of_another_kind_is_not_read_as_a_line() -> None:
    data = stream(first_record(), *rectangle_points(), *rectangle_lines(), spline(0, 2))

    (sketch,) = scan_sketch_records(data).sketches

    assert list(sketch.lines) == RECTANGLE
    assert sketch.unread_curves == 1


def test_a_sketch_with_only_curves_of_other_kinds_is_counted() -> None:
    data = stream(first_record(), point(0.0, 0.0), point(5.0, 0.0), spline(0, 1))

    scan = scan_sketch_records(data)

    assert scan.sketches == () and scan.rejected == 0
    assert scan.unread == 1


def test_handles_are_looked_for_next_to_the_coordinates_only() -> None:
    # What follows the last point of a table is other data; bytes there that
    # happen to look like a handle do not confirm a curve.
    far = bytes(600) + handle(LINE_TAG, 0)
    data = stream(
        first_record(),
        point(0.0, 0.0) + far,
        point(5.0, 0.0) + far,
        line(0, 1),
    )

    scan = scan_sketch_records(data)

    assert scan.sketches == ()
    assert scan.reasons == {"handles": 1}


def test_a_stream_with_too_many_records_is_not_scanned(monkeypatch) -> None:
    from cad3d_ir_sldprt import sketches

    data = stream(
        first_record(),
        point(0.0, 0.0, handle(LINE_DECLARED, 0)),
        point(5.0, 0.0, handle(LINE_TAG, 0)),
        line(0, 1),
        *rectangle_points(),
        *rectangle_lines(),
    )
    assert len(scan_sketch_records(data).sketches) == 2
    # Nothing is returned, not even the sketch that lies within the limit.
    monkeypatch.setattr(sketches, "_MAX_RECORDS", 4)

    scan = scan_sketch_records(data)

    assert scan.sketches == () and scan.rejected == 0


def test_a_stream_without_sketch_records_has_no_sketches() -> None:
    scan = scan_sketch_records(bytes(4096))

    assert scan.sketches == () and scan.rejected == 0 and scan.unread == 0


def part(tmp_path: Path, *frames: tuple[str, bytes]) -> Path:
    path = tmp_path / "part.SLDPRT"
    path.write_bytes(
        synthetic_document(display=False)
        + b"".join(modern_frame(name, payload) for name, payload in frames)
    )
    return path


def test_the_sketches_of_a_part_file_come_from_its_first_configuration(
    tmp_path: Path,
) -> None:
    other = stream(
        first_record(),
        point(1.0, 1.0, handle(LINE_DECLARED, 0)),
        point(2.0, 3.0, handle(LINE_TAG, 0)),
        line(0, 1),
    )
    path = part(
        tmp_path,
        ("Contents/Config-1-ResolvedFeatures", other),
        (
            "Contents/Config-0-ResolvedFeatures",
            stream(first_record(), *rectangle_points(), *rectangle_lines()),
        ),
    )

    scan = read_sketches(path)

    assert [list(sketch.lines) for sketch in scan.sketches] == [RECTANGLE]
    assert scan.configurations == 2


def test_pictures_pasted_into_sketches_are_counted(tmp_path: Path) -> None:
    path = part(
        tmp_path,
        (
            "Contents/Config-0-ResolvedFeatures",
            stream(first_record(), *rectangle_points(), *rectangle_lines()),
        ),
        ("Contents/SketchBitmap0", bytes(64)),
        ("Contents/SketchBitmap12", bytes(64)),
    )

    scan = read_sketches(path)

    assert len(scan.sketches) == 1 and scan.pictures == 2


def test_a_part_without_a_feature_stream_has_no_sketches(tmp_path: Path) -> None:
    scan = read_sketches(part(tmp_path))

    assert scan.sketches == () and scan.configurations == 0


def test_a_feature_stream_over_the_limit_is_not_scanned(tmp_path: Path) -> None:
    data = stream(first_record(), *rectangle_points(), *rectangle_lines())
    path = part(tmp_path, ("Contents/Config-0-ResolvedFeatures", data))

    scan = read_sketches(path, max_bytes=len(data) - 1)

    assert scan.sketches == () and scan.configurations == 1


def test_a_path_that_is_not_a_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(SldprtReadError):
        read_sketches(tmp_path / "missing.SLDPRT")
