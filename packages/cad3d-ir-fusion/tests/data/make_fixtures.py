"""Author the Fusion fixtures of this directory.

The archives are assembled from the documented layouts with the fixture
builders that buildf3d ships with its tests (``tests/python`` of a source
checkout or sdist), and hold ASM bodies written by cq-acis's analytic
authoring. No file produced by Fusion is used.

    python make_fixtures.py /path/to/buildf3d

Needs ``cq-acis[cadquery]``.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent

# A 1 x 1 PNG.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000b49444154789c6360000200000500017a5eab3f0000000049454e44ae426082"
)
PLATE_BLOB = "BREP.plate.smbh"
PEG_BLOB = "BREP.peg.smb"

# Record IDs of the tray design.
ROOT, ROOT_LIST, PEG, PEG_LIST = 3, 4, 5, 6
ROOT_OCC, PEG_1, PEG_2, PEG_3, LINK = 9, 10, 11, 12, 14
ROOT_BODIES, PEG_BODIES = 21, 22
PLATE, TOOL, PEG_BODY = 31, 32, 33
PLATE_MAP, PEG_MAP = 40, 42

# Appearances of the tray design. Colours are display sRGB, as a design
# stores them: beside the use, or in the material library of the document.
PLATE_PAINT, PLATE_COLOUR = "PLATE-PAINT", (0.2, 0.4, 0.6, 1.0)
CAP_PAINT, CAP_COLOUR = "CAP-PAINT", (1.0, 0.0, 0.0, 1.0)
CAP_KEY = "0badc0de-0000-4000-8000-00000000f001"
STEEL, STEEL_LOOK, STEEL_COLOUR = "STEEL", "STEEL-LOOK", (0.5, 0.5, 0.5, 1.0)
PEG_PAINT, PEG_COLOUR = "PEG-PAINT", (0.75, 0.5, 0.125, 1.0)
_END = b"\x0e\x03End\x0e\x02of\x0e\x03ASM\r\x04data"

# Canvases of the board design: the lists of the two components, the canvases
# and their image records.
ROOT_CANVASES, PEG_CANVASES = 100, 101
TOP, BOTTOM, LOST, LABEL = 110, 111, 112, 113
TOP_IMAGE, BOTTOM_IMAGE, LOST_IMAGE, LABEL_IMAGE = 120, 121, 122, 123
TOP_FILE, BOTTOM_FILE = "Image.top.png", "Image.bottom.png"
LOST_FILE, LABEL_FILE = "Image.lost.png", "Image.label.png"


def png(rows: list[list[tuple[int, ...]]]) -> bytes:
    """A PNG of 8-bit RGB or RGBA pixels, top row first."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    channels = len(rows[0][0])
    header = struct.pack(
        ">IIBBBBB", len(rows[0]), len(rows), 8, 6 if channels == 4 else 2, 0, 0, 0
    )
    raw = b"".join(b"\x00" + bytes(v for pixel in row for v in pixel) for row in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def images() -> dict[str, bytes]:
    """The image files of the board design; no two pixels of one are alike.

    The top image is clear in its upper right pixel. The archive holds no
    file for the canvas named Lost.
    """
    red, green, blue = (255, 0, 0), (0, 255, 0), (0, 0, 255)
    return {
        TOP_FILE: png(
            [
                [(*red, 255), (*green, 255), (*blue, 255), (0, 0, 0, 0)],
                [
                    (255, 255, 255, 255),
                    (0, 0, 0, 255),
                    (255, 255, 0, 255),
                    (0, 255, 255, 255),
                ],
            ]
        ),
        BOTTOM_FILE: png([[red, green], [blue, (255, 255, 255)]]),
        LABEL_FILE: png(
            [[(*red, 255), (*blue, 255)], [(*green, 255), (255, 255, 0, 255)]]
        ),
    }


def artwork(d: Any, s: Any) -> None:
    """Canvases on the tray: artwork on both sides of the plate, a label on the peg.

    The top canvas has unit corners and axes of the size of the plate, and
    lies on the top face itself. The bottom canvas has unit axes, the first
    one reversed so that the image reads from below, corners in centimetres,
    and lies 0.01 mm under the plate. The label is half transparent.
    """
    s.versions[d.CANVAS] = 12
    s.add(d.OTHER_TYPE, d.TIMELINE, b"timeline")
    listed = d.canvas_list(ROOT_CANVASES, [TOP, BOTTOM, LOST], ROOT)
    s.add(d.CANVAS_LIST, ROOT_CANVASES, listed)
    s.add(d.CANVAS_LIST, PEG_CANVASES, d.canvas_list(PEG_CANVASES, [LABEL], PEG))
    for entity, name in [
        (TOP_IMAGE, TOP_FILE),
        (BOTTOM_IMAGE, BOTTOM_FILE),
        (LOST_IMAGE, LOST_FILE),
        (LABEL_IMAGE, LABEL_FILE),
    ]:
        s.add(d.CANVAS_IMAGE, entity, d.canvas_image(name))
    top = d.canvas(
        TOP,
        "Board Top",
        TOP_IMAGE,
        ROOT_CANVASES,
        origin=(2.0, 1.5, 0.2),
        u_axis=(4.0, 0.0, 0.0),
        v_axis=(0.0, 3.0, 0.0),
    )
    s.add(d.CANVAS, TOP, top)
    bottom = d.canvas(
        BOTTOM,
        "Board Bottom",
        BOTTOM_IMAGE,
        ROOT_CANVASES,
        origin=(2.0, 1.5, -0.001),
        u_axis=(-1.0, 0.0, 0.0),
        corners=((-2.0, -1.5), (2.0, -1.5), (-2.0, 1.5), (2.0, 1.5)),
        on_body=PLATE,
    )
    s.add(d.CANVAS, BOTTOM, bottom)
    lost = d.canvas(LOST, "Lost", LOST_IMAGE, ROOT_CANVASES, origin=(9.0, 9.0, 9.0))
    s.add(d.CANVAS, LOST, lost)
    label = d.canvas(
        LABEL,
        "Label",
        LABEL_IMAGE,
        PEG_CANVASES,
        origin=(0.0, 0.0, 1.0),
        u_axis=(0.4, 0.0, 0.0),
        v_axis=(0.0, 0.4, 0.0),
        opacity=0.5,
    )
    s.add(d.CANVAS, LABEL, label)


def painted_cap(data: bytes, key: str) -> bytes:
    """The ASM body with an appearance key on its highest planar face.

    A face names its appearance in a ``NEUTRON_Material_attrib_def``
    attribute. The attribute record is appended to the entities and the face
    record is pointed at it.
    """
    import cq_acis as a

    model = a.parse_sab_model(data, source_id="fixture")
    entities = model.entities
    planes = {e.index: e for e in entities if isinstance(e, a.PlaneSurfaceEntity)}
    face = max(
        (
            e
            for e in entities
            if isinstance(e, a.FaceEntity) and e.surface.index in planes
        ),
        key=lambda item: planes[item.surface.index].origin.z,
    )
    start = face.raw.source.start_offset
    head = b"\r\x04face\x0c"
    if not data.endswith(_END) or data[start : start + 11] != head + b"\xff" * 4:
        raise ValueError("unexpected layout of the authored ASM body")

    def pointer(value: int) -> bytes:
        return b"\x0c" + struct.pack("<i", value)

    def number(value: int) -> bytes:
        return b"\x04" + struct.pack("<i", value)

    def string(value: str) -> bytes:
        return b"\x07" + bytes([len(value)]) + value.encode("ascii")

    attribute = b"".join(
        [
            b"\x0e\x0dATTRIB_CUSTOM\x0d\x06attrib",
            pointer(-1) + number(-1),
            pointer(-1) + pointer(-1) + pointer(face.index),
            string("NEUTRON_Material_attrib_def") + number(1) + string(key),
            b"\x11",
        ]
    )
    index = struct.pack("<i", len(entities))
    patched = (
        data[: start + 7] + index + data[start + 11 : -len(_END)] + attribute + _END
    )
    check = a.parse_sab_model(patched, source_id="fixture").entities
    added = check[check[face.index].raw.attributes.index]
    if added.type_name != "ATTRIB_CUSTOM-attrib" or added.values[-1] != key:
        raise ValueError("the appearance attribute did not read back")
    return patched


def blobs() -> dict[str, bytes]:
    """A 40 x 30 x 2 mm plate and a peg of radius 3 mm and height 10 mm."""
    import cadquery as cq
    from cq_acis.authoring import from_cadquery

    plate = cq.Workplane("XY").box(40, 30, 2, centered=False).val()
    peg = cq.Workplane("XY").circle(3).extrude(10).val()
    return {
        PLATE_BLOB: from_cadquery(plate).to_sab(history=True),
        PEG_BLOB: painted_cap(from_cadquery(peg).to_sab(), CAP_KEY),
    }


def tray(
    d: Any,
    *,
    name: str = "Tray",
    link: bool = False,
    pictured: bool = False,
    upright: bool = False,
) -> Any:
    """A plate with three pegs: one posed by its table, one hidden, one stored.

    Lengths are centimetres, as in a Fusion design. With ``link`` the root also
    places the root component of a linked design 5 cm above the plate. With
    ``pictured`` the plate and the peg carry canvases; see :func:`artwork`.
    With ``upright`` the design says that it is modelled Y up.

    The plate has an appearance of its own. The peg shows its material, with
    another appearance on its top face, and the third peg has an appearance
    applied to its occurrence.
    """
    s = d.Stream()
    children = [PEG_1, PEG_2, PEG_3] + ([LINK] if link else [])
    payload, nested = d.component(ROOT, name, ROOT_LIST, base=(ROOT_BODIES,))
    s.add(d.COMPONENT, ROOT, payload, nested=nested)
    payload, nested = d.component(PEG, "Peg", PEG_LIST, base=(PEG_BODIES,))
    s.add(d.COMPONENT, PEG, payload, nested=nested)
    s.add(d.OCCURRENCE_LIST, ROOT_LIST, d.occurrence_list(children, ROOT))
    s.add(d.OCCURRENCE_LIST, PEG_LIST, d.occurrence_list([], PEG))
    s.add(
        d.OCCURRENCE, ROOT_OCC, d.occurrence(ROOT, None, "", None), name="rootInstance"
    )
    stored = d.translate(9.0, 9.0, 9.0)
    s.add(d.OCCURRENCE, PEG_1, d.occurrence(PEG, stored, "Peg:1", ROOT_LIST))
    s.add(
        d.OCCURRENCE,
        PEG_2,
        d.occurrence(PEG, d.translate(2.0, 1.5, 0.2), "Peg:2", ROOT_LIST),
    )
    s.add(
        d.OCCURRENCE,
        PEG_3,
        d.occurrence(PEG, d.translate(3.5, 2.5, 0.2), "Peg:3", ROOT_LIST),
    )
    if link:
        target = d.legacy_ref(ROOT)
        placed = d.occurrence(
            ROOT, d.translate(0.0, 0.0, 5.0), "", ROOT_LIST, role="role", target=target
        )
        s.add(d.OCCURRENCE, LINK, placed)
    s.add(d.CONTAINER, ROOT_BODIES, d.container([PLATE, TOOL], PLATE_MAP, ROOT))
    s.add(d.CONTAINER, PEG_BODIES, d.container([PEG_BODY], PEG_MAP, PEG))
    s.add(
        d.HISTORY_MAP,
        PLATE_MAP,
        d.body_map([(0, PLATE), (1, TOOL)], ROOT_BODIES, PLATE_BLOB),
    )
    s.add(
        d.SNAPSHOT_MAP,
        PEG_MAP,
        d.body_map([(0, PEG_BODY)], PEG_BODIES, PEG_BLOB, snapshot=True),
    )
    s.add(d.ASSET_MANAGER, d.MANAGER, b"\x00" * 4, name="ProteinAssetManager")
    steel = d.material(STEEL, "Steel")
    look = d.use(
        STEEL_LOOK, library=d.MATERIAL_LIBRARY, name="Steel_physmat_aspects:Prism-1"
    )
    cap = [(CAP_KEY, d.use(CAP_PAINT, color=CAP_COLOUR))]
    for entity, label, visible, paint in [
        (PLATE, "Plate", True, {"appearance": d.use(PLATE_PAINT, color=PLATE_COLOUR)}),
        (TOOL, "Tool", False, {}),
        (PEG_BODY, "Peg", None, {"appearance": look, "faces": cap}),
    ]:
        record = d.body(entity, label, visible=visible, made_of=steel, **paint)
        s.add(d.BODY, entity, record)
        s.add(d.SCENE, d.SCENE_OF[entity], b"\x00" * 4)
    applied = d.path_appearance([PEG_3, PEG], d.use(PEG_PAINT), [PEG_3])
    s.add(d.PATH_APPEARANCE, d.R_PAINT, applied)
    s.add(d.VISIBILITY, d.N_PLATE, d.visibility_node(PLATE))
    s.add(d.VISIBILITY, d.N_TOOL, d.visibility_node(TOOL))
    s.add(d.CONTEXT, d.CONTEXT_ID, b"\x00" * 4)
    s.add(d.HIDDEN_PATH, d.R_HIDE, d.hidden_path([PEG_2, PEG], [PEG_2]))
    rows = [d.translate(0.5, 0.5, 0.2), stored]
    s.add(d.OPERATION_TABLE, d.R_TABLE, d.operation_table([PEG_1], rows, 0, PEG))
    s.add(d.OTHER_TYPE, d.R_OTHER, b"not decoded")
    if pictured:
        artwork(d, s)
    if upright:
        s.versions[d.VIEW_SETTINGS] = 18
        s.add(d.OTHER_TYPE, d.SETTINGS_OWNER, b"owner")
        settings = d.view_settings(*d.Y_UP)
        s.add(d.VIEW_SETTINGS, d.SETTINGS, settings, name="AssetSettings")
    return s


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    sys.path.insert(0, str(Path(argv[1]) / "tests"))
    from python import design_fixtures as d  # type: ignore[import-not-found]
    from python.manifest_fixtures import (  # type: ignore[import-not-found]
        LINKED,
        document,
    )
    from python.package_fixtures import package  # type: ignore[import-not-found]

    geometry = [
        (f"Root[Active]/Breps.BlobParts/{name}", data) for name, data in blobs().items()
    ]
    # Colours that the uses leave to the material library of the document.
    materials = d.library({STEEL_LOOK: STEEL_COLOUR, PEG_PAINT: PEG_COLOUR})
    geometry.append((d.LIBRARY_MEMBER, materials))

    pictures = [
        (f"Root[Active]/Images.BlobParts/{name}", data)
        for name, data in images().items()
    ]

    def streams(stream: Any, *, extra: list[Any] = geometry) -> dict[str, Any]:
        meta, bulk = stream.build()
        return {"meta": meta, "bulk": bulk, "extra": extra, "preview": PNG}

    board = streams(tray(d, name="Board", pictured=True), extra=geometry + pictures)
    written = {
        "tray.f3d": document(**streams(tray(d))),
        "frame.f3z": package(
            documents={
                "root.f3d": streams(tray(d, name="Frame", link=True)),
                "part.f3d": {**streams(tray(d)), "design_guid": LINKED},
            }
        ),
        # The tray with canvases, alone and as the linked design of a package.
        "board.f3d": document(**board),
        "rack.f3z": package(
            documents={
                "root.f3d": streams(tray(d, name="Rack", link=True)),
                "part.f3d": {**board, "design_guid": LINKED},
            }
        ),
        # The tray as a design that is modelled Y up.
        "stand.f3d": document(**streams(tray(d, name="Stand", upright=True))),
    }
    for name, data in written.items():
        (HERE / name).write_bytes(data)
        print(f"{name}: {len(data)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
