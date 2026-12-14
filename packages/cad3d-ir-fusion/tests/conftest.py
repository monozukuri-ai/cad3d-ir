from __future__ import annotations

import shutil
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cad3d_ir_fusion import BodyRecord, FusionSource, PreviewImage

DATA = Path(__file__).parent / "data"

needs_kit = pytest.mark.skipif(
    find_spec("buildf3d") is None or find_spec("cq_acis") is None,
    reason="buildf3d and cq-acis are not installed (they need Python 3.11 or later)",
)

# A 1 x 1 PNG.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000b49444154789c6360000200000500017a5eab3f0000000049454e44ae426082"
)
DOC = "design"
IDENTITY = [
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
]


def _copy(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    shutil.copyfile(DATA / name, path)
    return path


@pytest.fixture
def tray_path(tmp_path: Path) -> Path:
    """A plate with three pegs, one of them hidden (see ``data/README.md``)."""
    return _copy(tmp_path, "tray.f3d")


@pytest.fixture
def stand_path(tmp_path: Path) -> Path:
    """The tray as a design that is modelled Y up."""
    return _copy(tmp_path, "stand.f3d")


@pytest.fixture
def frame_path(tmp_path: Path) -> Path:
    """A design that places the tray as a linked design."""
    return _copy(tmp_path, "frame.f3z")


def box_shape(dx: float = 10.0, dy: float = 20.0, dz: float = 30.0) -> Any:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

    return BRepPrimAPI_MakeBox(dx, dy, dz).Shape()


def faces_of_box(count: int = 6) -> Any:
    """The first ``count`` faces of the box, as a body shown by its faces has them."""
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Compound

    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    explorer = TopExp_Explorer(box_shape(), TopAbs_FACE)
    for _ in range(count):
        builder.Add(compound, explorer.Current())
        explorer.Next()
    return compound


def translate(x: float, y: float = 0.0, z: float = 0.0) -> list[float]:
    """A row-major placement in centimetres, as buildf3d returns it."""
    return [1.0, 0.0, 0.0, x, 0.0, 1.0, 0.0, y, 0.0, 0.0, 1.0, z, 0.0, 0.0, 0.0, 1.0]


def instance(
    component_id: int,
    *,
    parent: int | None = None,
    occurrence_id: int | None = None,
    name: str = "",
    component_name: str | None = None,
    transform: list[float] | None = None,
    placement: str = "occurrence",
    visible: bool = True,
    document_id: str = DOC,
) -> Any:
    """A stand-in for a ``buildf3d.InstanceInfo``."""
    return SimpleNamespace(
        parent=parent,
        document_id=document_id,
        component_id=component_id,
        component_name=component_name,
        occurrence_document_id=None if parent is None else document_id,
        occurrence_id=occurrence_id,
        name=name,
        transform=IDENTITY if transform is None else transform,
        placement="root" if parent is None else placement,
        visible=visible,
    )


def use(
    instance_index: int,
    body_id: int,
    *,
    visible: bool = True,
    color: tuple[float, float, float, float] | None = None,
) -> Any:
    """A stand-in for a ``buildf3d.BodyUseInfo``; ``color`` is display sRGB."""
    return SimpleNamespace(
        instance=instance_index,
        document_id=DOC,
        body_id=body_id,
        visible=visible,
        color=color,
    )


def converted(index: int, body_id: int, **values: Any) -> BodyRecord:
    """A 10 x 20 x 30 mm box as a converted body."""
    record = BodyRecord(
        index=index,
        document_id=DOC,
        body_id=body_id,
        name=values.pop("name", None),
        blob_member="Root/Breps.BlobParts/BREP.x.smbh",
        blob_key=index,
        shape=box_shape(),
        status="converted",
        face_count=6,
        volume_mm3=6000.0,
        area_mm2=2200.0,
        bounds=((0.0, 0.0, 0.0), (10.0, 20.0, 30.0)),
    )
    for key, value in values.items():
        setattr(record, key, value)
    return record


def rejected(
    index: int, body_id: int, status: str, code: str, reason: str
) -> BodyRecord:
    """A body that has no shape."""
    return BodyRecord(
        index=index,
        document_id=DOC,
        body_id=body_id,
        name=None,
        blob_member=None if status == "missing" else "Root/Breps.BlobParts/BREP.x.smb",
        blob_key=None if status == "missing" else index,
        status=status,
        code=code,
        reason=reason,
    )


def stand_in_source(
    tmp_path: Path,
    *,
    instances: tuple[Any, ...] = (),
    uses: tuple[Any, ...] = (),
    bodies: tuple[BodyRecord, ...] = (),
    components: dict[int, tuple[tuple[int, ...], tuple[int, ...]]] | None = None,
    status: str = "complete",
    issues: tuple[tuple[str, str, str], ...] = (),
    design_issues: tuple[tuple[str, str, str], ...] = (),
    kernel_missing: bool = False,
    thumbnail: bool = False,
    kind: str = "f3d",
    directions: tuple[Any, Any] | None = None,
) -> FusionSource:
    """A :class:`FusionSource` over stand-in buildf3d objects.

    ``components`` maps a component to its occurrence and body IDs; by default
    every placed component is a part with one body. ``directions`` are the up
    and front directions of the design; without them the design has none, as
    one read by buildf3d before 0.5.
    """
    path = tmp_path / f"stand-in.{kind}"
    path.write_bytes(b"stand-in")

    def note(item: tuple[str, str, str]) -> Any:
        return SimpleNamespace(severity=item[0], code=item[1], message=item[2])

    listed = components or {item.component_id: ((), (1,)) for item in instances}
    design = SimpleNamespace(
        status=status,
        issues=[note(item) for item in design_issues],
        components=[
            SimpleNamespace(
                id=key, occurrence_ids=list(value[0]), body_ids=list(value[1])
            )
            for key, value in listed.items()
        ],
        bodies=[],
    )
    if directions is not None:
        design.up_direction, design.front_direction = directions
    assembly = SimpleNamespace(
        status=status,
        issues=[note(item) for item in issues],
        documents=[SimpleNamespace(id=DOC, design=design)],
        instances=list(instances),
        body_uses=list(uses),
    )
    return FusionSource(
        path=path,
        digest="0123456789abcdef" * 4,
        byte_length=8,
        archive=SimpleNamespace(kind=kind),
        assembly=assembly,
        read_error=None,
        bodies={(item.document_id, item.body_id): item for item in bodies},
        kernel_missing=kernel_missing,
        thumbnail=PreviewImage("image/png", "png", PNG, 1, 1) if thumbnail else None,
        read_seconds=0.0,
        convert_seconds=0.0,
    )
