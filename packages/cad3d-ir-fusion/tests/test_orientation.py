"""Which way is up in a design, and how the visualization shows it."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from cad3d_ir import DirectoryResourceWriter, validate_package
from cad3d_ir.importers import ImportOptions
from cad3d_ir.mesh import read_glb, validate_glb_bytes

from cad3d_ir_fusion import FusionImporter, export_step, map_source, read_source

from .conftest import converted, instance, needs_kit, stand_in_source, use

OPTIONS = ImportOptions(
    include_visualization_mesh=True, include_brep=False, strict=False
)
SCALE_ONLY = [0.001, 0, 0, 0, 0, 0.001, 0, 0, 0, 0, 0.001, 0, 0, 0, 0, 1]
# Row 2 of the root of a Z-up model: the model's Y becomes -Z of glTF.
TURNED = [0.001, 0, 0, 0, 0, 0, -0.001, 0, 0, 0.001, 0, 0, 0, 0, 0, 1]


def _import(path: Path, output: Path):
    result = FusionImporter().import_file(
        path, options=OPTIONS, resources=DirectoryResourceWriter(output)
    )
    validate_package(result.package, resource_root=output)
    (visualization,) = result.package.visualizations
    resource = next(
        r for r in result.package.resources if r.id == visualization.resource_id
    )
    payload = (output / resource.uri).read_bytes()
    assert validate_glb_bytes(payload).valid
    return result, visualization, payload


def _root(payload: bytes) -> dict:
    length = struct.unpack_from("<I", payload, 12)[0]
    gltf = json.loads(payload[20 : 20 + length].decode("utf-8"))
    return gltf["nodes"][gltf["scenes"][gltf.get("scene", 0)]["nodes"][0]]


@needs_kit
def test_a_design_modelled_y_up_is_not_turned(
    stand_path: Path, tray_path: Path, tmp_path: Path
) -> None:
    source = read_source(stand_path)
    assert source.up_direction == (0.0, 1.0, 0.0)
    assert source.front_direction == (0.0, 0.0, -1.0)
    assert source.up_axis == "y"
    stand, stand_view, stand_glb = _import(stand_path, tmp_path / "stand")
    tray, tray_view, tray_glb = _import(tray_path, tmp_path / "tray")
    assert stand.statistics["up_axis"] == "y"
    assert stand.statistics["up_direction"] == [0.0, 1.0, 0.0]
    assert stand.statistics["front_direction"] == [0.0, 0.0, -1.0]
    # A design without the record of its named views counts as Z up.
    assert tray.statistics["up_axis"] == "z"
    assert tray.statistics["up_direction"] is None
    assert tray.statistics["front_direction"] is None
    assert read_source(tray_path).up_axis == "z"
    # The root of the Y-up design scales it only; that of the tray turns it.
    assert _root(stand_glb)["extras"]["cad3d_ir"]["source_up_axis"] == "y"
    assert _root(stand_glb)["matrix"] == pytest.approx(SCALE_ONLY)
    assert _root(tray_glb)["extras"]["cad3d_ir"]["source_up_axis"] == "z"
    assert _root(tray_glb)["matrix"] == pytest.approx(TURNED)
    # Everything else is the tray: the codes, the counts, and the coordinates
    # in the package and below the root of the GLB.
    assert {item.code for item in stand.diagnostics} == {
        item.code for item in tray.diagnostics
    }
    for key in ("bodies_shown", "bodies_converted", "instances", "triangles"):
        assert stand.statistics[key] == tray.statistics[key], key
    assert stand_view.bounds == tray_view.bounds
    scene_stand, scene_tray = read_glb(stand_glb), read_glb(tray_glb)
    assert (scene_stand.up_axis, scene_tray.up_axis) == ("y", "z")
    assert scene_stand.bounds() == scene_tray.bounds()
    assert scene_stand.placed_triangle_count == scene_tray.placed_triangle_count


@needs_kit
def test_the_step_file_of_a_y_up_design_keeps_its_coordinates(
    stand_path: Path, tray_path: Path, tmp_path: Path
) -> None:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    def box(path: Path) -> tuple[float, ...]:
        reader = STEPControl_Reader()
        assert reader.ReadFile(str(path)) == IFSelect_RetDone
        reader.TransferRoots()
        bounds = Bnd_Box()
        BRepBndLib.AddOptimal_s(reader.OneShape(), bounds, False, False)
        return bounds.Get()

    stand = export_step(stand_path, tmp_path / "stand.step")
    tray = export_step(tray_path, tmp_path / "tray.step")
    assert stand.bodies == tray.bodies > 0
    assert box(tmp_path / "stand.step") == pytest.approx(box(tmp_path / "tray.step"))


def _stand_in(tmp_path: Path, directions):
    return stand_in_source(
        tmp_path,
        instances=(instance(3, component_name="Bracket"),),
        uses=(use(0, 1),),
        bodies=(converted(0, 1, name="Shell"),),
        directions=directions,
    )


@pytest.mark.parametrize(
    ("directions", "axis"),
    [
        (((0.0, 1.0, 0.0), (0.0, 0.0, -1.0)), "y"),
        (((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)), "z"),
        # A view cube that was set by hand: reported, and treated as Z up.
        (((0.0, 1.0, 0.0), (1.0, 0.0, 0.0)), "z"),
        (((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)), "z"),
        ((None, None), "z"),
        # A design as buildf3d before 0.5 reads it.
        (None, "z"),
    ],
)
def test_the_up_axis_follows_the_directions_of_the_design(
    tmp_path: Path, directions, axis: str
) -> None:
    source = _stand_in(tmp_path, directions)
    up, front = directions or (None, None)
    assert (source.up_direction, source.front_direction) == (up, front)
    assert source.up_axis == axis
    output = tmp_path / "package"
    result = map_source(
        source, options=OPTIONS, resources=DirectoryResourceWriter(output)
    )
    assert result.statistics["up_axis"] == axis
    assert result.statistics["up_direction"] == (None if up is None else list(up))
    assert result.statistics["front_direction"] == (
        None if front is None else list(front)
    )
    (visualization,) = result.package.visualizations
    resource = next(
        r for r in result.package.resources if r.id == visualization.resource_id
    )
    root = _root((output / resource.uri).read_bytes())
    assert root["extras"]["cad3d_ir"]["source_up_axis"] == axis


def test_the_directions_are_those_of_the_root_design(tmp_path: Path) -> None:
    from types import SimpleNamespace

    source = _stand_in(tmp_path, ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)))
    linked = SimpleNamespace(
        id="linked",
        design=SimpleNamespace(
            up_direction=(0.0, 1.0, 0.0), front_direction=(0.0, 0.0, -1.0)
        ),
    )
    source.assembly.documents.insert(0, linked)
    source.assembly.root_document_id = source.assembly.documents[1].id
    assert source.up_axis == "z"
    source.assembly.root_document_id = "linked"
    assert source.up_axis == "y"
    source.assembly.root_document_id = "absent"
    assert source.up_direction is None and source.up_axis == "z"
    # Without a known root, several designs do not say which one decides.
    source.assembly.root_document_id = None
    assert source.up_direction is None and source.up_axis == "z"
