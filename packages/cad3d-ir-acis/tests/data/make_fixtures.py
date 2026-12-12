"""Write the test models of cad3d-ir-acis.

    python make_fixtures.py            # the text models
    python make_fixtures.py --binary   # block.smb too (needs cq-acis[cadquery])

Every model is written by this script: polyhedra with planar faces in the
record layout of save format 700, with the attributes a writer attaches for
names and colours. No file of a CAD system is copied.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

HERE = Path(__file__).parent
Vector = tuple[float, float, float]


def number(value: float) -> str:
    text = f"{value:.15g}"
    return "0" if text in {"-0", "0"} else text


def sub(a: Vector, b: Vector) -> Vector:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def cross(a: Vector, b: Vector) -> Vector:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def unit(a: Vector) -> Vector:
    length = math.sqrt(sum(item * item for item in a))
    return (a[0] / length, a[1] / length, a[2] / length)


def vector(a: Vector) -> str:
    return " ".join(number(item) for item in a)


class Model:
    """The records of one text model; a reference is the index of a record."""

    def __init__(self) -> None:
        self.records: list[str | None] = []
        self.bodies = 0

    def reserve(self) -> int:
        self.records.append(None)
        return len(self.records) - 1

    def put(self, index: int, text: str) -> None:
        self.records[index] = text

    def add(self, text: str) -> int:
        index = self.reserve()
        self.put(index, text)
        return index

    def attributes(self, owner: int, items: list[tuple[str, str]]) -> int:
        """Chain attribute records to an owner; return the first (or -1)."""
        indices = [self.reserve() for _ in items]
        for place, (kind, values) in enumerate(items):
            following = indices[place + 1] if place + 1 < len(indices) else -1
            previous = indices[place - 1] if place else -1
            self.put(
                indices[place],
                f"{kind} $-1 -1 ${following} ${previous} ${owner} {values}",
            )
        return indices[0] if indices else -1

    def text(self, *, save_format: int = 700, units: float = 1.0) -> str:
        product = "cad3d-ir-acis tests"
        modeler = "ACIS 7.0"
        date = "Thu Jan 01 00:00:00 2026"
        lines = [
            f"{save_format} 0 {self.bodies} 0 ",
            f"@{len(product)} {product} @{len(modeler)} {modeler} @{len(date)} {date} ",
            f"{number(units)} 9.9999999999999995e-007 1e-010 ",
        ]
        for record in self.records:
            assert record is not None
            lines.append(f"{record} #")
        lines.append("End-of-ACIS-data ")
        return "\n".join(lines) + "\n"


def rgb(red: float, green: float, blue: float) -> tuple[str, str]:
    return ("rgb_color-st-attrib", f"{number(red)} {number(green)} {number(blue)}")


def colour_number(value: int) -> tuple[str, str]:
    return ("color-adesk-attrib", str(value))


def true_colour(red: int, green: int, blue: int) -> tuple[str, str]:
    value = (0xC2 << 24) | (red << 16) | (green << 8) | blue
    return ("truecolor-adesk-attrib", str(value - (1 << 32)))


def plain_name(name: str) -> tuple[str, str]:
    size = len(name.encode("utf-8"))
    return ("name_attrib-gen-attrib", f"keep keep_kept ignore copy @{size} {name}")


def keyed_name(key: str, name: str) -> tuple[str, str]:
    size = len(name.encode("utf-8"))
    return (
        "string_attrib-name_attrib-gen-attrib",
        f"keep keep_kept ignore copy @{len(key)} {key} @{size} {name}",
    )


def polyhedron(
    model: Model,
    points: list[Vector],
    cycles: list[list[int]],
    *,
    double_sided: bool = False,
    body_attributes: list[tuple[str, str]] | None = None,
    face_attributes: dict[int, list[tuple[str, str]]] | None = None,
    unknown_surface: int | None = None,
    translation: Vector | None = None,
) -> int:
    """Add a body whose faces are the planar polygons ``cycles``.

    A cycle lists point indices counter-clockwise seen from outside. An edge
    that only one cycle uses stays without a partner (an open shell); the
    coedges of an edge that more than two cycles use are partners in a ring.
    """
    model.bodies += 1
    body, lump, shell = model.reserve(), model.reserve(), model.reserve()
    transform = -1
    if translation is not None:
        transform = model.add(
            "transform $-1 -1 1 0 0 0 1 0 0 0 1 "
            f"{vector(translation)} 1 no_rotate no_reflect no_shear"
        )
    faces = [model.reserve() for _ in cycles]
    loops = [model.reserve() for _ in cycles]
    surfaces = [model.reserve() for _ in cycles]
    coedges = [[model.reserve() for _ in cycle] for cycle in cycles]
    edge_of: dict[tuple[int, int], int] = {}
    uses: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for face, cycle in enumerate(cycles):
        for place, start in enumerate(cycle):
            end = cycle[(place + 1) % len(cycle)]
            key = (min(start, end), max(start, end))
            if key not in edge_of:
                edge_of[key] = model.reserve()
            uses.setdefault(key, []).append((face, place))
    curves = {key: model.reserve() for key in edge_of}
    vertices = [model.reserve() for _ in points]
    point_records = [model.reserve() for _ in points]

    body_first = model.attributes(body, body_attributes or [])
    model.put(body, f"body ${body_first} -1 $-1 ${lump} $-1 ${transform}")
    model.put(lump, f"lump $-1 -1 $-1 $-1 ${shell} ${body}")
    first_face = faces[0] if faces else -1
    model.put(shell, f"shell $-1 -1 $-1 $-1 $-1 ${first_face} $-1 ${lump}")
    sides = "double out" if double_sided else "single"
    for face, cycle in enumerate(cycles):
        following = faces[face + 1] if face + 1 < len(faces) else -1
        first = model.attributes(faces[face], (face_attributes or {}).get(face, []))
        model.put(
            faces[face],
            f"face ${first} -1 $-1 ${following} ${loops[face]} ${shell} $-1 "
            f"${surfaces[face]} forward {sides}",
        )
        model.put(
            loops[face], f"loop $-1 -1 $-1 $-1 ${coedges[face][0]} ${faces[face]}"
        )
        corners = [points[index] for index in cycle]
        centre = tuple(
            sum(c[axis] for c in corners) / len(corners) for axis in range(3)
        )
        normal = unit(cross(sub(corners[1], corners[0]), sub(corners[2], corners[1])))
        along = unit(sub(corners[1], corners[0]))
        if face == unknown_surface:
            model.put(surfaces[face], "mystery-surface $-1 -1 $-1 0")
        else:
            model.put(
                surfaces[face],
                f"plane-surface $-1 -1 $-1 {vector(centre)} {vector(normal)} "
                f"{vector(along)} forward_v I I I I",
            )
        for place, start in enumerate(cycle):
            end = cycle[(place + 1) % len(cycle)]
            key = (min(start, end), max(start, end))
            ring = uses[key]
            other = ring[(ring.index((face, place)) + 1) % len(ring)]
            partner = coedges[other[0]][other[1]] if len(ring) > 1 else -1
            sense = "forward" if start < end else "reversed"
            model.put(
                coedges[face][place],
                f"coedge $-1 -1 $-1 ${coedges[face][(place + 1) % len(cycle)]} "
                f"${coedges[face][place - 1]} ${partner} ${edge_of[key]} {sense} "
                f"${loops[face]} $-1",
            )
    edge_at: dict[int, int] = {}
    for key, edge in edge_of.items():
        start, end = key
        length = math.dist(points[start], points[end])
        face, place = uses[key][0]
        model.put(
            edge,
            f"edge $-1 -1 $-1 ${vertices[start]} 0 ${vertices[end]} {number(length)} "
            f"${coedges[face][place]} ${curves[key]} forward @7 unknown",
        )
        model.put(
            curves[key],
            f"straight-curve $-1 -1 $-1 {vector(points[start])} "
            f"{vector(unit(sub(points[end], points[start])))} I I",
        )
        edge_at.setdefault(start, edge)
        edge_at.setdefault(end, edge)
    for index, position in enumerate(points):
        model.put(
            vertices[index],
            f"vertex $-1 -1 $-1 ${edge_at[index]} ${point_records[index]}",
        )
        model.put(point_records[index], f"point $-1 -1 $-1 {vector(position)}")
    return body


BOX_CYCLES = [
    [0, 2, 3, 1],  # -Z
    [4, 5, 7, 6],  # +Z
    [0, 1, 5, 4],  # -Y
    [2, 6, 7, 3],  # +Y
    [0, 4, 6, 2],  # -X
    [1, 3, 7, 5],  # +X
]
TOP = 1


def box_points(origin: Vector, size: Vector) -> list[Vector]:
    return [
        (
            origin[0] + (index & 1) * size[0],
            origin[1] + ((index >> 1) & 1) * size[1],
            origin[2] + ((index >> 2) & 1) * size[2],
        )
        for index in range(8)
    ]


def box(model: Model, origin: Vector, size: Vector, **keywords) -> int:
    return polyhedron(model, box_points(origin, size), BOX_CYCLES, **keywords)


def empty_body(model: Model) -> int:
    """A body whose shell holds no face."""
    model.bodies += 1
    body, lump, shell = model.reserve(), model.reserve(), model.reserve()
    model.put(body, f"body $-1 -1 $-1 ${lump} $-1 $-1")
    model.put(lump, f"lump $-1 -1 $-1 $-1 ${shell} ${body}")
    model.put(shell, f"shell $-1 -1 $-1 $-1 $-1 $-1 $-1 ${lump}")
    return body


def plate() -> str:
    """Two solids: a named, coloured plate with one red face, and a plain post.

    The post is stored at the origin with a transform that moves it onto the
    plate.
    """
    model = Model()
    box(
        model,
        (0.0, 0.0, 0.0),
        (40.0, 30.0, 10.0),
        body_attributes=[plain_name("Plate"), rgb(0.2, 0.4, 0.6)],
        # The channels 1 and 0 are written as integers, as writers do.
        face_attributes={TOP: [("rgb_color-st-attrib", "1 0 0")]},
    )
    box(model, (0.0, 0.0, 0.0), (10.0, 10.0, 20.0), translation=(15.0, 10.0, 10.0))
    return model.text()


def sheets() -> str:
    """A square of one double-sided face, a box without its top, and a wire body."""
    model = Model()
    square = [(0.0, 0.0, 0.0), (20.0, 0.0, 0.0), (20.0, 20.0, 0.0), (0.0, 20.0, 0.0)]
    polyhedron(
        model,
        square,
        [[0, 1, 2, 3]],
        double_sided=True,
        body_attributes=[colour_number(1)],
    )
    cycles = [cycle for index, cycle in enumerate(BOX_CYCLES) if index != TOP]
    polyhedron(
        model,
        box_points((30.0, 0.0, 0.0), (10.0, 10.0, 10.0)),
        cycles,
        body_attributes=[true_colour(0, 128, 255)],
    )
    empty_body(model)
    return model.text()


def metres() -> str:
    """A 0.04 x 0.03 x 0.01 box of a model in metres, named under a key."""
    model = Model()
    box(
        model,
        (0.0, 0.0, 0.0),
        (0.04, 0.03, 0.01),
        body_attributes=[keyed_name("ATTRIB_XACIS_NAME", "ベース")],
    )
    return model.text(units=1000.0)


def unitless() -> str:
    """A box in a model whose header states no unit, in a save format not verified."""
    model = Model()
    box(model, (0.0, 0.0, 0.0), (5.0, 6.0, 7.0))
    return model.text(save_format=800, units=-1.0)


def broken() -> str:
    """A box with one face on a surface the converter does not know."""
    model = Model()
    box(model, (0.0, 0.0, 0.0), (10.0, 10.0, 10.0), unknown_surface=TOP)
    return model.text()


def touching() -> str:
    """Two 10 mm cubes in one shell that share one edge (four faces meet there)."""
    model = Model()
    first = box_points((0.0, 0.0, 0.0), (10.0, 10.0, 10.0))
    second = box_points((10.0, 10.0, 0.0), (10.0, 10.0, 10.0))
    # The cubes share the edge from (10, 10, 0) to (10, 10, 10): points 3 and 7
    # of the first cube are points 0 and 4 of the second.
    shared = {0: 3, 4: 7}
    points = list(first)
    place: dict[int, int] = {}
    for index, point in enumerate(second):
        if index in shared:
            place[index] = shared[index]
        else:
            place[index] = len(points)
            points.append(point)
    cycles = BOX_CYCLES + [[place[index] for index in cycle] for cycle in BOX_CYCLES]
    polyhedron(model, points, cycles)
    return model.text()


def wire() -> str:
    """A model whose only body holds no face."""
    model = Model()
    empty_body(model)
    return model.text()


def block_smb() -> bytes:
    """A 12 x 8 x 5 box as ShapeManager binary, written by cq-acis."""
    import cadquery as cq
    from cq_acis import from_cadquery

    return from_cadquery(cq.Workplane("XY").box(12.0, 8.0, 5.0).val()).to_sab()


def main() -> int:
    texts = {
        "plate.sat": plate(),
        "sheets.sat": sheets(),
        "metres.sat": metres(),
        "unitless.sat": unitless(),
        "broken.sat": broken(),
        "touching.sat": touching(),
        "wire.sat": wire(),
    }
    for name, text in texts.items():
        (HERE / name).write_bytes(text.encode("utf-8"))
        print(name, len(text))
    if "--binary" in sys.argv[1:]:
        data = block_smb()
        (HERE / "block.smb").write_bytes(data)
        print("block.smb", len(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
