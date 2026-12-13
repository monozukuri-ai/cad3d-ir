"""Bodies that do not close into a solid are shown by their faces.

The tray design holds a plate and a peg (a cylinder with two planar ends, the
top one painted). The peg is altered as it is read: its faces are made
two-sided, a face is taken off its shell, or a face loses its loop.
"""

from __future__ import annotations

import dataclasses
import json
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cad3d_ir import DirectoryResourceWriter, validate_package
from cad3d_ir.importers import ImportOptions
from cad3d_ir.mesh import validate_glb_bytes

from cad3d_ir_fusion import (
    FusionImporter,
    classify,
    export_step,
    map_source,
    placements,
    read_source,
)
from cad3d_ir_fusion import importer as importer_module
from cad3d_ir_fusion.importer import display_hex

from .conftest import (
    converted,
    faces_of_box,
    instance,
    needs_kit,
    rejected,
    stand_in_source,
    use,
)

OPTIONS = ImportOptions(
    include_visualization_mesh=True, include_brep=True, strict=False
)
PEG = "BREP.peg.smb"
PLATE_VOLUME = 2400.0
SIDE_AREA, END_AREA = 188.495559215, 28.274333882
CAP_HEX = "#ff0000"

Change = Callable[[Any], Any]


def _surface(model: Any, face: Any) -> str:
    return type(model.resolve(face.surface)).__name__


def two_sided(model: Any) -> Any:
    """Every face is stored as two-sided, as a surface body has them."""
    import cq_acis

    return dataclasses.replace(
        model,
        entities=tuple(
            dataclasses.replace(entity, double_sided=True)
            if isinstance(entity, cq_acis.FaceEntity)
            else entity
            for entity in model.entities
        ),
    )


def without(kind: str) -> Change:
    """The first face on a surface of ``kind`` is taken off its shell."""

    def change(model: Any) -> Any:
        import cq_acis

        entries = list(model.entities)
        drop = next(
            entity
            for entity in entries
            if isinstance(entity, cq_acis.FaceEntity)
            and _surface(model, entity).startswith(kind)
        )
        for position, entity in enumerate(entries):
            if (
                isinstance(entity, cq_acis.FaceEntity)
                and not entity.next_face.is_null
                and entity.next_face.index == drop.index
            ):
                entries[position] = dataclasses.replace(
                    entity, next_face=drop.next_face
                )
            if (
                isinstance(entity, cq_acis.ShellEntity)
                and entity.face.index == drop.index
            ):
                entries[position] = dataclasses.replace(entity, face=drop.next_face)
        return dataclasses.replace(model, entities=tuple(entries))

    return change


def broken(*kinds: str, count: int = 1) -> Change:
    """The first ``count`` faces on a surface of ``kinds`` lose their loop."""

    def change(model: Any) -> Any:
        import cq_acis

        entries = list(model.entities)
        left = count
        for position, entity in enumerate(entries):
            if (
                left
                and isinstance(entity, cq_acis.FaceEntity)
                and _surface(model, entity).startswith(kinds)
            ):
                entries[position] = dataclasses.replace(entity, loop=cq_acis.NULL_REF)
                left -= 1
        return dataclasses.replace(model, entities=tuple(entries))

    return change


@pytest.fixture
def alter(monkeypatch: pytest.MonkeyPatch) -> Callable[[Change], None]:
    """Alter the ASM model of the peg as the adapter reads it."""

    import cq_acis

    real = cq_acis.parse_sab_model

    def install(change: Change) -> None:
        # A later call replaces the alteration; it does not add to it.
        def parse(data: bytes, *args: Any, **kwargs: Any) -> Any:
            model = real(data, *args, **kwargs)
            member = str(kwargs.get("source_id", ""))
            return change(model) if member.endswith(PEG) else model

        monkeypatch.setattr(cq_acis, "parse_sab_model", parse)

    return install


def _peg(source: Any) -> Any:
    (found,) = [
        body for body in source.bodies.values() if str(body.blob_member).endswith(PEG)
    ]
    return found


def _map(source: Any, output: Path):
    return map_source(
        source, options=OPTIONS, resources=DirectoryResourceWriter(output)
    )


def _details(result: Any) -> dict[str, dict]:
    return {item.code: item.details or {} for item in result.diagnostics}


def _gltf(result: Any, output: Path) -> dict:
    (visualization,) = result.package.visualizations
    resource = next(
        item
        for item in result.package.resources
        if item.id == visualization.resource_id
    )
    payload = (output / resource.uri).read_bytes()
    validate_glb_bytes(payload)
    length = struct.unpack_from("<I", payload, 12)[0]
    return json.loads(payload[20 : 20 + length].decode("utf-8"))


@needs_kit
@pytest.mark.parametrize(
    ("change", "status", "code", "faces", "missing", "area"),
    [
        (two_sided, "sheet", None, 3, 0, SIDE_AREA + 2 * END_AREA),
        (without("Plane"), "sheet", "geometry.shell_open", 2, 0, SIDE_AREA + END_AREA),
        (without("Cone"), "sheet", "geometry.sewing_no_shell", 2, 0, 2 * END_AREA),
        (
            broken("Plane"),
            "faces",
            "geometry.conversion_failed",
            2,
            1,
            SIDE_AREA + END_AREA,
        ),
        (
            broken("Plane", count=2),
            "faces",
            "geometry.conversion_failed",
            1,
            2,
            SIDE_AREA,
        ),
    ],
    ids=["two-sided", "open", "ends-only", "one-face-lost", "two-faces-lost"],
)
def test_a_body_that_does_not_close_keeps_the_faces_that_can_be_built(
    tray_path: Path,
    alter: Callable[[Change], None],
    change: Change,
    status: str,
    code: str | None,
    faces: int,
    missing: int,
    area: float,
) -> None:
    alter(change)
    source = read_source(tray_path)
    peg = _peg(source)
    assert (peg.status, peg.code) == (status, code)
    assert peg.shape is not None and not peg.solid
    assert peg.volume_mm3 is None
    assert (peg.face_count, peg.missing_faces) == (faces, missing)
    assert peg.stored_faces == faces + missing
    assert sum(peg.missing_reasons.values()) == missing
    assert peg.area_mm2 == pytest.approx(area, rel=1e-6)
    assert peg in classify(source).converted
    # The plate is a solid as before, and the peg is still placed twice.
    plate = next(body for body in source.bodies.values() if body is not peg)
    assert plate.solid and plate.volume_mm3 == pytest.approx(PLATE_VOLUME)
    assert sum(item.body is peg for item in placements(source)) == 2


@needs_kit
def test_a_body_without_a_face_is_left_out(
    tray_path: Path, alter: Callable[[Change], None], tmp_path: Path
) -> None:
    alter(broken("Plane", "Cone", count=3))
    source = read_source(tray_path)
    peg = _peg(source)
    assert (peg.status, peg.shape) == ("failed", None)
    assert peg.code == peg.solid_code == "geometry.conversion_failed"
    result = _map(source, tmp_path / "out")
    details = _details(result)
    assert details["FUSION_BODY_FAILED"]["bodies"] == 1
    assert "FUSION_BODY_FACES_ONLY" not in details
    assert result.statistics["bodies_shown"] == 1
    assert result.statistics["bodies_failed"] == 1


@needs_kit
def test_faces_only_bodies_are_mapped_and_counted(
    tray_path: Path, alter: Callable[[Change], None], tmp_path: Path
) -> None:
    alter(broken("Plane"))
    source = read_source(tray_path)
    output = tmp_path / "out"
    result = _map(source, output)
    validate_package(result.package, resource_root=output)
    details = _details(result)
    assert "FUSION_BODY_FAILED" not in details and "FUSION_BODY_SHEET" not in details
    faces_only = details["FUSION_BODY_FACES_ONLY"]
    assert (faces_only["bodies"], faces_only["faces"]) == (1, 2)
    assert faces_only["missing_faces"] == 1
    assert faces_only["reasons"] == {"geometry.conversion_failed": 1}
    assert details["FUSION_FACES_MISSING"]["faces"] == 1
    assert details["FUSION_FACES_MISSING"]["bodies"] == 1
    assert details["FUSION_EXACT_BREP"]["bodies_converted"] == 1
    assert details["FUSION_EXACT_BREP"]["bodies_shown"] == 2
    statistics = result.statistics
    assert statistics["bodies"] == statistics["bodies_shown"] == 2
    assert statistics["bodies_converted"] == statistics["bodies_faces_only"] == 1
    assert statistics["bodies_sheet"] == statistics["bodies_open_shell"] == 0
    assert statistics["bodies_failed"] == statistics["bodies_skipped"] == 0
    assert statistics["missing_faces"] == 1
    assert statistics["faces_only_reasons"] == {"geometry.conversion_failed": 1}
    assert statistics["faces"] == 6 + 2
    by_status = {item.properties["status"]: item for item in result.package.bodies}
    assert set(by_status) == {"converted", "faces"}
    shown = by_status["faces"].properties
    assert (shown["faces"], shown["stored_faces"], shown["missing_faces"]) == (2, 3, 1)
    assert shown["volume_mm3"] is None
    representation = next(
        item
        for item in result.package.representations
        if item.id in by_status["faces"].representation_ids
    )
    assert representation.derivation.metadata["missing_faces"] == 1
    gltf = _gltf(result, output)
    placed = [
        node
        for node in gltf["nodes"]
        if (node.get("extras") or {}).get("body") == by_status["faces"].id
    ]
    assert len(placed) == 2 and all("mesh" in node for node in placed)


@needs_kit
def test_surface_bodies_are_shown_and_keep_the_colours_of_their_faces(
    tray_path: Path, alter: Callable[[Change], None], tmp_path: Path
) -> None:
    alter(two_sided)
    source = read_source(tray_path)
    output = tmp_path / "out"
    result = _map(source, output)
    validate_package(result.package, resource_root=output)
    details = _details(result)
    sheet = details["FUSION_BODY_SHEET"]
    assert (sheet["bodies"], sheet["faces"]) == (1, 3)
    assert "FUSION_BODY_FACES_ONLY" not in details
    assert "FUSION_FACES_MISSING" not in details
    assert (
        next(
            item for item in result.diagnostics if item.code == "FUSION_BODY_SHEET"
        ).action
        == "preserved"
    )
    statistics = result.statistics
    assert statistics["bodies_sheet"] == statistics["bodies_open_shell"] == 1
    assert statistics["bodies_shown"] == 2 and statistics["missing_faces"] == 0
    # The painted end of the peg keeps its appearance on the face.
    assert _peg(source).face_keys == {3: "0badc0de-0000-4000-8000-00000000f001"}
    colours = {
        display_hex(tuple(item["pbrMetallicRoughness"]["baseColorFactor"]))
        for item in _gltf(result, output)["materials"]
    }
    assert CAP_HEX in colours


@needs_kit
def test_export_step_writes_faces_only_bodies_as_faces(
    tray_path: Path, alter: Callable[[Change], None], tmp_path: Path
) -> None:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    def read_back(path: Path) -> tuple[int, int, float, float]:
        reader = STEPControl_Reader()
        assert reader.ReadFile(str(path)) == IFSelect_RetDone
        reader.TransferRoots()
        shape = reader.OneShape()
        # The volume is that of the solids: faces alone enclose none.
        solids, volume = 0, 0.0
        explorer = TopExp_Explorer(shape, TopAbs_SOLID)
        while explorer.More():
            properties = GProp_GProps()
            BRepGProp.VolumeProperties_s(explorer.Current(), properties)
            solids, volume = solids + 1, volume + float(properties.Mass())
            explorer.Next()
        faces = 0
        explorer = TopExp_Explorer(shape, TopAbs_FACE)
        while explorer.More():
            faces += 1
            explorer.Next()
        area = GProp_GProps()
        BRepGProp.SurfaceProperties_s(shape, area)
        return solids, faces, volume, float(area.Mass())

    alter(without("Plane"))
    source = read_source(tray_path)
    with_faces = export_step(source, tmp_path / "faces.step")
    assert (with_faces.bodies, with_faces.surface_bodies) == (1, 1)
    assert with_faces.placed == 3 and with_faces.skipped == ()
    # The colour of each peg lies on its faces. The two pegs differ in colour,
    # so each is a shape of its own, and the painted end is counted on both.
    assert with_faces.coloured_placements == 3 and with_faces.coloured_faces == 2
    solids, faces, volume, area = read_back(tmp_path / "faces.step")
    assert (solids, faces) == (1, 6 + 2 * 2)
    assert volume == pytest.approx(PLATE_VOLUME, rel=1e-6)
    # The 40 x 30 x 2 mm plate, and the side and one end of each of the two pegs.
    assert area == pytest.approx(2680.0 + 2 * (SIDE_AREA + END_AREA), rel=1e-6)

    solids_only = export_step(source, tmp_path / "solids.step", surfaces=False)
    assert (solids_only.bodies, solids_only.surface_bodies) == (1, 0)
    assert solids_only.placed == 1
    ((name, reason),) = solids_only.skipped
    assert name == _peg(source).label and "not closed" in reason
    assert read_back(tmp_path / "solids.step")[:2] == (1, 6)


@needs_kit
def test_faces_are_not_started_after_the_time_allowed(
    tray_path: Path, alter: Callable[[Change], None], tmp_path: Path
) -> None:
    alter(without("Plane"))
    source = read_source(tray_path, faces_seconds=1e-9)
    peg = _peg(source)
    assert (peg.status, peg.code, peg.shape) == ("skipped", "fusion.time_limit", None)
    assert peg.solid_code == "geometry.shell_open"
    assert "not started within the time allowed" in peg.reason
    result = _map(source, tmp_path / "out")
    details = _details(result)
    skipped = details["FUSION_BODY_SKIPPED"]
    assert (skipped["bodies"], skipped["stored_faces"]) == (1, 2)
    assert skipped["reasons"] == {"geometry.shell_open": 1}
    assert "FUSION_BODY_FAILED" not in details and "FUSION_BODY_SHEET" not in details
    statistics = result.statistics
    assert statistics["bodies_skipped"] == 1 and statistics["bodies_shown"] == 1
    assert statistics["bodies_failed"] == statistics["bodies_sheet"] == 0
    # A surface body of the design is not part of that second pass.
    alter(two_sided)
    assert _peg(read_source(tray_path, faces_seconds=1e-9)).status == "sheet"
    # With time to spare the faces are built.
    alter(without("Plane"))
    assert _peg(read_source(tray_path, faces_seconds=3600.0)).status == "sheet"
    imported = FusionImporter(faces_seconds=1e-9).import_file(
        tray_path,
        options=OPTIONS,
        resources=DirectoryResourceWriter(tmp_path / "imported"),
    )
    assert imported.statistics["bodies_skipped"] == 1


@needs_kit
def test_faces_are_not_started_when_they_are_not_expected_to_end_in_time(
    tray_path: Path, alter: Callable[[Change], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    alter(broken("Plane"))
    # The plate has six faces: enough to judge by, and a face is taken to
    # cost far more than the hour allows.
    monkeypatch.setattr(importer_module, "_ESTIMATE_MIN_FACES", 6)
    monkeypatch.setattr(importer_module, "_ESTIMATE_MARGIN", 1e12)
    peg = _peg(read_source(tray_path, faces_seconds=3600.0))
    assert (peg.status, peg.code) == ("skipped", "fusion.time_limit")
    assert "not expected to end within the time allowed" in peg.reason
    monkeypatch.setattr(importer_module, "_ESTIMATE_MARGIN", 2.0)
    assert _peg(read_source(tray_path, faces_seconds=3600.0)).status == "faces"


@needs_kit
def test_the_command_names_the_bodies_shown_as_faces(
    tray_path: Path, alter: Callable[[Change], None], tmp_path: Path, capsys
) -> None:
    from cad3d_ir_fusion.cli import main

    alter(without("Plane"))
    step = tmp_path / "tray.step"
    assert main([str(tray_path), str(tmp_path / "package"), "--step", str(step)]) == 0
    captured = capsys.readouterr().out
    assert "1 of 2 bodies converted, 1 more shown as faces" in captured
    assert "3 placed bodies (1 written as faces), 0 skipped" in captured


@pytest.mark.parametrize("value", [0.0, -1.0, float("inf"), float("nan")])
def test_the_time_allowed_must_be_positive_and_finite(
    tray_path: Path, value: float
) -> None:
    with pytest.raises(ValueError, match="faces_seconds"):
        read_source(tray_path, faces_seconds=value)


def test_bodies_shown_by_faces_are_counted_apart_from_solids(tmp_path: Path) -> None:
    sheet = converted(1, 2, status="sheet", shape=faces_of_box(6), volume_mm3=None)
    partial = converted(
        2,
        3,
        status="faces",
        shape=faces_of_box(4),
        volume_mm3=None,
        face_count=4,
        stored_faces=6,
        missing_faces=2,
        missing_reasons={"geometry.face_invalid": 1, "geometry.pcurve_mismatch": 1},
        code="geometry.face_invalid",
        solid_code="geometry.face_invalid",
        reason="face $7: face is invalid",
    )
    late = rejected(3, 4, "skipped", "fusion.time_limit", "not started")
    late.solid_code, late.stored_faces = "geometry.shell_open", 40
    source = stand_in_source(
        tmp_path,
        instances=(instance(3, component_name="Bracket"),),
        uses=tuple(use(0, number) for number in range(1, 5)),
        bodies=(converted(0, 1), sheet, partial, late),
        components={3: ((), (1, 2, 3, 4))},
    )
    result = _map(source, tmp_path / "out")
    validate_package(result.package, resource_root=tmp_path / "out")
    details = _details(result)
    assert details["FUSION_BODY_SHEET"] == {"bodies": 1, "faces": 6, "indices": [1]}
    assert details["FUSION_BODY_FACES_ONLY"] == {
        "bodies": 1,
        "faces": 4,
        "missing_faces": 2,
        "reasons": {"geometry.face_invalid": 1},
        "indices": [2],
    }
    assert details["FUSION_FACES_MISSING"] == {
        "faces": 2,
        "bodies": 1,
        "reasons": {"geometry.face_invalid": 1, "geometry.pcurve_mismatch": 1},
        "indices": [2],
    }
    assert details["FUSION_BODY_SKIPPED"] == {
        "bodies": 1,
        "stored_faces": 40,
        "reasons": {"geometry.shell_open": 1},
        "indices": [3],
    }
    statistics = result.statistics
    assert (statistics["bodies"], statistics["bodies_shown"]) == (4, 3)
    assert statistics["bodies_converted"] == statistics["bodies_sheet"] == 1
    assert statistics["bodies_faces_only"] == statistics["bodies_skipped"] == 1
    assert statistics["bodies_failed"] == statistics["bodies_unsupported"] == 0
    assert statistics["missing_faces"] == 2
    assert len(result.package.bodies) == 3
    written = export_step(source, tmp_path / "all.step")
    assert (written.bodies, written.surface_bodies, written.placed) == (1, 2, 3)
    assert [name for name, _ in written.skipped] == [late.label]
