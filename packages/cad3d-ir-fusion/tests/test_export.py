from __future__ import annotations

import re
from pathlib import Path

import pytest
from cad3d_ir import DirectoryResourceWriter
from cad3d_ir.importers import ImportOptions

from cad3d_ir_fusion import FusionExportError, export_step, read_source

from .conftest import converted, instance, needs_kit, rejected, stand_in_source, use

TRAY_VOLUME = 2400.0 + 2 * 282.743338823


def _product_names(text: str) -> list[str]:
    return re.findall(r"PRODUCT\('([^']*)'", text)


def _read_back(path: Path, output: Path):
    from cad3d_ir_step import StepImporter

    return StepImporter(body_mesh_resources=False).import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True, include_brep=False),
        resources=DirectoryResourceWriter(output),
    )


def _step_volume(path: Path) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == IFSelect_RetDone
    reader.TransferRoots()
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(reader.OneShape(), properties)
    return float(properties.Mass())


def _step_colours(path: Path) -> list[tuple[list[str | None], list[str]]]:
    """Per placed component: the display colour of each solid, and the colours
    of its coloured faces.

    A solid has the colour given to it, else the one of its shape. A colour on
    the component (one instance of a shared shape) is not looked at: the
    export does not rely on it.
    """
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.XCAFApp import XCAFApp_Application
    from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool

    document = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    XCAFApp_Application.GetApplication_s().NewDocument(
        TCollection_ExtendedString("MDTV-XCAF"), document
    )
    reader = STEPCAFControl_Reader()
    reader.SetColorMode(True)
    assert reader.ReadFile(str(path)) == IFSelect_RetDone
    reader.Transfer(document)
    shapes = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    colours = XCAFDoc_DocumentTool.ColorTool_s(document.Main())

    def colour(label) -> str | None:
        for kind in (XCAFDoc_ColorSurf, XCAFDoc_ColorGen):
            found = Quantity_Color()
            if colours.GetColor_s(label, kind, found):
                values = found.Values(Quantity_TOC_sRGB)
                return "#{:02x}{:02x}{:02x}".format(*(round(v * 255) for v in values))
        return None

    free = TDF_LabelSequence()
    shapes.GetFreeShapes(free)
    components = TDF_LabelSequence()
    shapes.GetComponents_s(free.Value(1), components, False)
    out = []
    for position in range(1, components.Length() + 1):
        referred = TDF_Label()
        assert shapes.GetReferredShape_s(components.Value(position), referred)
        assert shapes.IsSimpleShape_s(referred)
        parts = TDF_LabelSequence()
        shapes.GetSubShapes_s(referred, parts)
        given = [
            (shapes.GetShape_s(parts.Value(i)), colour(parts.Value(i)))
            for i in range(1, parts.Length() + 1)
        ]
        solids = []
        explorer = TopExp_Explorer(shapes.GetShape_s(referred), TopAbs_SOLID)
        while explorer.More():
            own = [c for shape, c in given if shape.IsSame(explorer.Current())]
            solids.append(own[0] if own else colour(referred))
            explorer.Next()
        faces = sorted(
            c
            for shape, c in given
            if shape.ShapeType() == TopAbs_FACE and c is not None
        )
        out.append((solids, faces))
    return out


@needs_kit
def test_export_step_places_named_bodies_that_read_back(
    tray_path: Path, tmp_path: Path
) -> None:
    target = tmp_path / "tray.step"
    result = export_step(tray_path, target, schema="AP214")
    assert result.path == target and result.byte_length == target.stat().st_size
    assert result.kind == "f3d" and result.bodies == 2 and result.placed == 3
    assert result.approximated_bodies == 0 and result.skipped == ()
    text = target.read_text(encoding="utf-8", errors="replace")
    assert "AUTOMOTIVE_DESIGN" in text
    # The peg whose occurrence has an appearance is a shape of its own.
    assert _product_names(text) == ["tray", "Plate", "Peg", "Peg"]
    assert _step_volume(target) == pytest.approx(TRAY_VOLUME, rel=1e-6)
    imported = _read_back(target, tmp_path / "back")
    (visualization,) = imported.package.visualizations
    assert visualization.statistics["triangles"] > 0
    assert visualization.bounds is not None
    extent = [
        high - low
        for low, high in zip(
            visualization.bounds.min, visualization.bounds.max, strict=True
        )
    ]
    # The hidden peg is not written; the shown ones stand on the plate.
    assert extent == pytest.approx([40.0, 30.0, 12.0], abs=1e-6)
    # Colours: the plate, the peg in the colour of its material with its
    # painted top face, and the peg whose occurrence has an appearance.
    assert result.coloured_placements == 3 and result.coloured_faces == 2
    assert _step_colours(target) == [
        (["#336699"], []),
        (["#808080"], ["#ff0000"]),
        (["#bf8020"], ["#ff0000"]),
    ]
    with pytest.raises(FusionExportError, match="exists"):
        export_step(tray_path, target)


@needs_kit
def test_export_step_takes_a_read_source_and_another_schema(
    frame_path: Path, tmp_path: Path
) -> None:
    source = read_source(frame_path)
    result = export_step(source, tmp_path / "frame.step", schema="AP242", name="枠")
    assert result.schema == "AP242" and result.unit == "mm"
    assert result.kind == "f3z" and result.bodies == 4 and result.placed == 6
    assert _step_volume(result.path) == pytest.approx(2 * TRAY_VOLUME, rel=1e-6)
    with pytest.raises(ValueError):
        export_step(frame_path, tmp_path / "bad.step", schema="AP999")  # type: ignore[arg-type]


def test_export_step_lists_the_bodies_it_leaves_out(tmp_path: Path) -> None:
    source = stand_in_source(
        tmp_path,
        instances=(instance(3, component_name="Part"),),
        uses=(use(0, 1), use(0, 2), use(0, 3)),
        bodies=(
            converted(0, 1),
            rejected(1, 2, "unsupported", "geometry.surface_unsupported", "face $29"),
            converted(2, 3, name="Lid", approximations=({"type": "intcurve-curve"},)),
        ),
    )
    result = export_step(source, tmp_path / "part.step", name="part")
    assert result.bodies == 2 and result.placed == 2
    assert result.approximated_bodies == 1
    assert result.skipped == (("Body_2", "face $29"),)
    text = result.path.read_text(encoding="utf-8", errors="replace")
    assert _product_names(text) == ["part", "Body_1", "Lid"]
    assert _step_volume(result.path) == pytest.approx(12000.0, rel=1e-6)


def test_export_step_colours_every_solid_of_each_placement(tmp_path: Path) -> None:
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS_Compound

    from cad3d_ir_fusion.importer import linear_colour

    # A body of two solids, as a design can hold in one body.
    pads = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(pads)
    builder.Add(pads, BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 10, 10, 10).Shape())
    builder.Add(pads, BRepPrimAPI_MakeBox(gp_Pnt(20, 0, 0), 5, 5, 5).Shape())
    red, green = (1.0, 0.0, 0.0, 1.0), (0.0, 0.5, 0.0, 1.0)
    blue = linear_colour((0.0, 0.0, 1.0, 1.0))
    source = stand_in_source(
        tmp_path,
        instances=(
            instance(3),
            instance(5, parent=0, occurrence_id=10, name="Pads:1"),
            instance(5, parent=0, occurrence_id=11, name="Pads:2"),
            instance(5, parent=0, occurrence_id=12, name="Pads:3"),
            instance(6, parent=0, occurrence_id=13, name="Block:1"),
            instance(6, parent=0, occurrence_id=14, name="Block:2"),
        ),
        uses=(
            use(1, 30, color=red),
            use(2, 30, color=green),
            use(3, 30, color=red),
            use(4, 31),
            use(5, 31, color=green),
        ),
        bodies=(
            converted(
                0,
                30,
                name="Pads",
                shape=pads,
                face_palette={"a": blue},
                face_keys={1: "a"},
            ),
            converted(1, 31, name="Block"),
        ),
    )
    result = export_step(source, tmp_path / "pads.step", name="pads")
    assert result.placed == 5 and result.coloured_placements == 4
    # One shape per body and colour: the pads in red and in green (each with
    # its blue face), the block without a colour and in green.
    assert result.coloured_faces == 2
    text = result.path.read_text(encoding="utf-8", errors="replace")
    assert _product_names(text) == ["pads", "Pads", "Pads", "Block", "Block"]
    assert _step_colours(result.path) == [
        (["#ff0000", "#ff0000"], ["#0000ff"]),
        (["#008000", "#008000"], ["#0000ff"]),
        (["#ff0000", "#ff0000"], ["#0000ff"]),
        ([None], []),
        (["#008000"], []),
    ]
    assert _step_volume(result.path) == pytest.approx(3 * 1125.0 + 2 * 6000.0, rel=1e-6)


@needs_kit
def test_export_step_refuses_designs_without_shapes(tmp_path: Path) -> None:
    import zipfile

    plain = tmp_path / "plain.f3d"
    with zipfile.ZipFile(plain, "w") as archive:
        archive.writestr("notes.txt", "nothing to read")
    with pytest.raises(FusionExportError, match="could not read"):
        export_step(plain, tmp_path / "plain.step")
    root = (instance(3, component_name="Part"),)
    kernel = stand_in_source(tmp_path, instances=root, kernel_missing=True)
    with pytest.raises(FusionExportError, match="kernel is not installed"):
        export_step(kernel, tmp_path / "kernel.step")
    none = stand_in_source(
        tmp_path,
        instances=root,
        uses=(use(0, 1),),
        bodies=(rejected(0, 1, "failed", "geometry.face_invalid", "face $1"),),
    )
    with pytest.raises(FusionExportError, match="no body"):
        export_step(none, tmp_path / "none.step")
