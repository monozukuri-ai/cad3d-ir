from __future__ import annotations

import re
from pathlib import Path

import pytest

from cad3d_ir_acis import AcisExportError, export_step, read_source

from .conftest import needs_kit, step_colours


def _product_names(text: str) -> list[str]:
    return re.findall(r"PRODUCT\('([^']*)'", text)


def _shape(path: Path):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == IFSelect_RetDone
    reader.TransferRoots()
    return reader.OneShape()


def _count(shape, kind) -> int:
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return found.Extent()


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, properties)
    return float(properties.Mass())


@needs_kit
def test_solids_are_written_with_their_names_and_colours(
    plate_path: Path, tmp_path: Path
) -> None:
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID

    target = tmp_path / "plate.step"
    result = export_step(plate_path, target)
    assert (result.bodies, result.surface_bodies, result.skipped) == (2, 0, ())
    assert (result.coloured_bodies, result.coloured_faces) == (1, 1)
    assert result.kind == "sat" and result.schema == "AP214" and result.unit == "mm"
    assert result.byte_length == target.stat().st_size > 0
    assert _product_names(target.read_text(encoding="utf-8")) == [
        "plate",
        "Plate",
        "Body_2",
    ]
    shape = _shape(target)
    assert _count(shape, TopAbs_SOLID) == 2
    assert _count(shape, TopAbs_FACE) == 12
    assert _volume(shape) == pytest.approx(14000.0)
    # The colour of the body is on its solid and the red on its one face.
    assert step_colours(target) == [
        ("SOLID", "#336699", ["#ff0000"]),
        ("SOLID", None, []),
    ]

    with pytest.raises(AcisExportError, match="already exists"):
        export_step(plate_path, target)


@needs_kit
def test_bodies_without_a_volume_are_written_as_faces(
    sheets_path: Path, broken_path: Path, tmp_path: Path
) -> None:
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID

    target = tmp_path / "sheets.step"
    result = export_step(sheets_path, target, name="Sheets")
    assert (result.bodies, result.surface_bodies) == (0, 2)
    assert result.skipped == (("Body_3", "the body holds no face"),)
    assert result.coloured_bodies == 2
    shape = _shape(target)
    assert _count(shape, TopAbs_SOLID) == 0
    assert _count(shape, TopAbs_FACE) == 6
    assert _product_names(target.read_text(encoding="utf-8"))[0] == "Sheets"
    # Without a solid the colour of a body is on each of its faces.
    assert step_colours(target) == [
        ("SHELL", None, ["#ff0000"]),
        ("COMPOUND", None, ["#0080ff"] * 5),
    ]

    # Without the surfaces nothing of this model is left to write.
    with pytest.raises(AcisExportError, match="no body"):
        export_step(sheets_path, tmp_path / "solids.step", surfaces=False)

    target = tmp_path / "broken.step"
    result = export_step(read_source(broken_path), target)
    assert (result.bodies, result.surface_bodies) == (0, 1)
    assert _count(_shape(target), TopAbs_FACE) == 5


@needs_kit
def test_a_model_in_another_unit_is_written_in_millimetres(
    metres_path: Path, tmp_path: Path
) -> None:
    target = tmp_path / "metres.step"
    result = export_step(metres_path, target, schema="AP242")
    assert result.bodies == 1
    text = target.read_text(encoding="utf-8")
    assert "ベース" in _product_names(text) or "\\X2\\" in text
    assert _volume(_shape(target)) == pytest.approx(12000.0)


@needs_kit
def test_a_model_that_was_not_read_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "cut.sat"
    path.write_bytes(
        b"700 0 1 0 \n@4 Test @8 ACIS 7.0 @4 date \n1 1e-06 1e-10 \nbody $-1 -1 $-1"
    )
    with pytest.raises(AcisExportError, match="could not read"):
        export_step(path, tmp_path / "cut.step")
