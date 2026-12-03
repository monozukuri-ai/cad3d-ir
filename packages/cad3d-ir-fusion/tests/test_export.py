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
    assert _product_names(text) == ["tray", "Plate", "Peg"]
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
