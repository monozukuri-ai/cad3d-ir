"""Author the Fusion fixtures of this directory.

The archives are assembled from the documented layouts with the fixture
builders that buildf3d ships with its tests (``tests/python`` of a source
checkout or sdist), and hold ASM bodies written by cq-acis's analytic
authoring. No file produced by Fusion is used.

    python make_fixtures.py /path/to/buildf3d

Needs ``cq-acis[cadquery]``.
"""

from __future__ import annotations

import sys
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


def blobs() -> dict[str, bytes]:
    """A 40 x 30 x 2 mm plate and a peg of radius 3 mm and height 10 mm."""
    import cadquery as cq
    from cq_acis.authoring import from_cadquery

    plate = cq.Workplane("XY").box(40, 30, 2, centered=False).val()
    peg = cq.Workplane("XY").circle(3).extrude(10).val()
    return {
        PLATE_BLOB: from_cadquery(plate).to_sab(history=True),
        PEG_BLOB: from_cadquery(peg).to_sab(),
    }


def tray(d: Any, *, name: str = "Tray", link: bool = False) -> Any:
    """A plate with three pegs: one posed by its table, one hidden, one stored.

    Lengths are centimetres, as in a Fusion design. With ``link`` the root also
    places the root component of a linked design 5 cm above the plate.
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
    for entity, label, visible in [
        (PLATE, "Plate", True),
        (TOOL, "Tool", False),
        (PEG_BODY, "Peg", None),
    ]:
        s.add(d.BODY, entity, d.body(entity, label, visible=visible))
        s.add(d.SCENE, d.SCENE_OF[entity], b"\x00" * 4)
    s.add(d.VISIBILITY, d.N_PLATE, d.visibility_node(PLATE))
    s.add(d.VISIBILITY, d.N_TOOL, d.visibility_node(TOOL))
    s.add(d.CONTEXT, d.CONTEXT_ID, b"\x00" * 4)
    s.add(d.HIDDEN_PATH, d.R_HIDE, d.hidden_path([PEG_2, PEG], [PEG_2]))
    rows = [d.translate(0.5, 0.5, 0.2), stored]
    s.add(d.OPERATION_TABLE, d.R_TABLE, d.operation_table([PEG_1], rows, 0, PEG))
    s.add(d.OTHER_TYPE, d.R_OTHER, b"not decoded")
    return s


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    sys.path.insert(0, str(Path(argv[1]) / "tests"))
    from python import design_fixtures as d  # type: ignore[import-not-found]
    from python.manifest_fixtures import LINKED, document  # type: ignore[import-not-found]
    from python.package_fixtures import package  # type: ignore[import-not-found]

    geometry = [
        (f"Root[Active]/Breps.BlobParts/{name}", data) for name, data in blobs().items()
    ]

    def streams(stream: Any) -> dict[str, Any]:
        meta, bulk = stream.build()
        return {"meta": meta, "bulk": bulk, "extra": geometry, "preview": PNG}

    written = {
        "tray.f3d": document(**streams(tray(d))),
        "frame.f3z": package(
            documents={
                "root.f3d": streams(tray(d, name="Frame", link=True)),
                "part.f3d": {**streams(tray(d)), "design_guid": LINKED},
            }
        ),
    }
    for name, data in written.items():
        (HERE / name).write_bytes(data)
        print(f"{name}: {len(data)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
