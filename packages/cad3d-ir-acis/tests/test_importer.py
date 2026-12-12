from __future__ import annotations

from pathlib import Path

import pytest
from cad3d_ir import DirectoryResourceWriter, validate_package
from cad3d_ir.importers import Importer, ImportOptions
from cad3d_ir.mesh import validate_glb_bytes

from cad3d_ir_acis import (
    AcisImporter,
    AcisLimits,
    AcisReadError,
    UnsupportedIRVersionError,
    classify,
    display_hex,
    map_source,
    read_source,
    sniff,
)
from cad3d_ir_acis import importer as adapter
from cad3d_ir_acis.importer import (
    _clean_name,
    index_colour,
    rgb_colour,
    split_solids,
    true_colour,
    unit_name,
)

from .conftest import glb_json, needs_kit

OPTIONS = ImportOptions(
    include_visualization_mesh=True, include_brep=False, strict=False
)
HEADER = b"700 0 1 0 \n@4 Test @8 ACIS 7.0 @4 date \n1 1e-06 1e-10 \n"


def _import(path: Path, tmp_path: Path, **keywords):
    output = tmp_path / "package"
    result = AcisImporter(**keywords).import_file(
        path, options=OPTIONS, resources=DirectoryResourceWriter(output)
    )
    validate_package(result.package, resource_root=output)
    return result, output


def _codes(result) -> dict[str, str]:
    return {item.code: item.severity for item in result.diagnostics}


def _glb(result, output: Path) -> bytes:
    visualization = result.package.visualizations[0]
    resource = next(
        item
        for item in result.package.resources
        if item.id == visualization.resource_id
    )
    return (output / resource.uri).read_bytes()


def _material_hex(gltf: dict) -> set[str]:
    return {
        display_hex(tuple(item["pbrMetallicRoughness"]["baseColorFactor"]))
        for item in gltf["materials"]
    }


# -- the form of a file -----------------------------------------------------------


def test_the_form_is_read_from_the_content() -> None:
    assert sniff(HEADER) == "sat"
    assert sniff(b"\xef\xbb\xbf" + HEADER) == "sat"
    assert sniff(b"\r\n" + HEADER.replace(b"\n", b"\r\n")) == "sat"
    assert sniff(HEADER.replace(b"700", b"22700", 1)) == "smt"
    assert sniff(b"ACIS BinaryFile" + b"\x00" * 32) == "sab"
    assert sniff(b"ASM BinaryFile4" + b"\x00" * 32) == "smb"
    # Formats below 200 store the first line only.
    assert sniff(b"106 0 1 0\nbody $-1 $1 $-1 $-1 #\n") == "sat"


@pytest.mark.parametrize(
    "head",
    [
        b"",
        b"G04 Layer: BottomSolderMaskLayer*\n%FSLAX25Y25*%\n",  # a Gerber .smb
        b"ISO-10303-21;\nHEADER;\n",
        b"99 0 1 0\n",  # below the first save format
        b"10000 0 1 0\n@4 Test @8 ACIS 7.0 @4 date\n",  # between the two bands
        b"700 0 1\n@4 Test @8 ACIS 7.0 @4 date\n",  # three numbers
        b"700 0 1 0\nsolid of something\n",  # no counted string behind the line
        b"700 0 1 0\n",  # nothing behind the line
    ],
)
def test_other_content_is_not_taken_for_a_model(head: bytes) -> None:
    assert sniff(head) is None


def test_probe_weighs_the_content_and_the_suffix(tmp_path: Path) -> None:
    importer = AcisImporter()
    assert isinstance(importer, Importer)
    assert importer.accepted_suffixes == {".sat", ".sab", ".smt", ".smb"}
    text = tmp_path / "part.SAT"
    text.write_bytes(HEADER)
    renamed = tmp_path / "part.txt"
    renamed.write_bytes(HEADER)
    binary = tmp_path / "part.bin"
    binary.write_bytes(b"ASM BinaryFile8" + b"\x00" * 32)
    gerber = tmp_path / "board.smb"
    gerber.write_bytes(b"G04 mask*\n%FSLAX25Y25*%\n")
    assert importer.probe(text) == 0.95
    assert importer.probe(renamed) == 0.2
    assert importer.probe(binary) == 0.9
    assert importer.probe(gerber) == 0.0
    assert importer.probe(tmp_path / "missing.sat") == 0.0


@needs_kit
def test_a_file_that_starts_no_model_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "board.smb"
    path.write_bytes(b"G04 mask*\n%FSLAX25Y25*%\n")
    with pytest.raises(AcisReadError, match="not an ACIS model"):
        read_source(path)
    with pytest.raises(AcisReadError, match="not a file"):
        read_source(tmp_path / "missing.sat")


def test_another_ir_version_is_refused(plate_path: Path, tmp_path: Path) -> None:
    with pytest.raises(UnsupportedIRVersionError):
        AcisImporter().import_file(
            plate_path,
            options=ImportOptions(ir_version="0.0.1"),
            resources=DirectoryResourceWriter(tmp_path / "package"),
        )


# -- solids, names and colours --------------------------------------------------


@needs_kit
def test_solids_keep_their_names_colours_and_places(
    plate_path: Path, tmp_path: Path
) -> None:
    result, output = _import(plate_path, tmp_path)
    statistics = result.statistics
    assert statistics["kind"] == "sat"
    assert statistics["save_format"] == 700
    assert statistics["units_mm"] == 1.0
    assert statistics["bodies"] == statistics["bodies_converted"] == 2
    assert statistics["bodies_shown"] == 2
    assert statistics["named_bodies"] == 1
    assert statistics["coloured_bodies"] == 1
    assert statistics["coloured_faces"] == 1
    assert statistics["faces"] == 12
    assert _codes(result) == {"ACIS_EXACT_BREP": "info", "ACIS_COLOURS": "info"}

    package = result.package
    assert [product.kind for product in package.product_definitions] == ["part"]
    assert package.occurrences == []
    plate, post = package.bodies
    assert (plate.name, post.name) == ("Plate", "Body_2")
    assert plate.properties["status"] == "converted"
    assert plate.properties["volume_mm3"] == pytest.approx(12000.0)
    assert plate.properties["colour"] == "#336699"
    assert plate.properties["coloured_faces"] == 1
    assert post.properties["volume_mm3"] == pytest.approx(2000.0)
    assert post.properties["colour"] is None
    assert package.configurations[0].body_ids == [plate.id, post.id]

    # The transform of the post's body moved it onto the plate.
    bounds = package.visualizations[0].bounds
    assert bounds.min == pytest.approx((0.0, 0.0, 0.0))
    assert bounds.max == pytest.approx((40.0, 30.0, 30.0))

    payload = _glb(result, output)
    assert validate_glb_bytes(payload).valid
    gltf = glb_json(payload)
    assert {"#336699", "#ff0000"} <= _material_hex(gltf)
    named = [node for node in gltf["nodes"] if "mesh" in node]
    assert [node["name"] for node in named] == ["Plate", "Body_2"]
    assert named[0]["extras"]["body"] == plate.id


@needs_kit
def test_the_colour_of_a_face_wins_over_the_colour_of_its_body(
    plate_path: Path,
) -> None:
    source = read_source(plate_path)
    plate, post = source.bodies
    assert display_hex(plate.colour) == "#336699"
    assert [display_hex(item) for item in plate.face_colours.values()] == ["#ff0000"]
    assert post.colour is None and post.face_colours == {}
    assert post.bounds[0] == pytest.approx((15.0, 10.0, 10.0))
    assert post.bounds[1] == pytest.approx((25.0, 20.0, 30.0))
    assert classify(source).solids == [plate, post]


@needs_kit
def test_lengths_are_converted_from_the_unit_of_the_header(
    metres_path: Path, block_path: Path, tmp_path: Path
) -> None:
    result, _ = _import(metres_path, tmp_path / "metres")
    assert result.statistics["units_mm"] == 1000.0
    assert _codes(result)["ACIS_UNIT_SCALED"] == "info"
    scaled = next(d for d in result.diagnostics if d.code == "ACIS_UNIT_SCALED")
    assert scaled.details == {"units_mm": 1000.0, "unit": "m"}
    body = result.package.bodies[0]
    # The name is stored as UTF-8 under the key of a named attribute.
    assert body.name == "ベース"
    assert body.properties["volume_mm3"] == pytest.approx(12000.0)
    assert result.package.visualizations[0].bounds.max == pytest.approx(
        (40.0, 30.0, 10.0)
    )

    result, _ = _import(block_path, tmp_path / "block")
    assert result.statistics["kind"] == "smb"
    assert result.statistics["save_format"] == 23200
    assert result.statistics["units_mm"] == 10.0
    assert result.package.bodies[0].properties["volume_mm3"] == pytest.approx(480.0)
    assert result.package.source_documents[0].properties["kind"] == "smb"


@needs_kit
def test_a_header_without_a_unit_and_an_unverified_format_are_reported(
    unitless_path: Path, tmp_path: Path
) -> None:
    result, _ = _import(unitless_path, tmp_path)
    codes = _codes(result)
    assert codes["ACIS_UNIT_UNSET"] == "warning"
    assert codes["ACIS_VERSION_UNVERIFIED"] == "warning"
    assert "ACIS_UNIT_SCALED" not in codes
    statistics = result.statistics
    assert statistics["units_mm"] is None and statistics["unit_unset"] is True
    assert statistics["version_unverified"] is True
    assert statistics["save_format"] == 800
    # Lengths are read as millimetres.
    assert result.package.bodies[0].properties["volume_mm3"] == pytest.approx(210.0)
    assert result.package.metadata["version_unverified"] is True


# -- bodies that are not solids ---------------------------------------------------


@needs_kit
def test_sheets_are_shown_by_their_faces_and_wires_are_left_out(
    sheets_path: Path, tmp_path: Path
) -> None:
    result, output = _import(sheets_path, tmp_path)
    statistics = result.statistics
    assert statistics["bodies"] == 3
    assert statistics["bodies_shown"] == statistics["bodies_sheet"] == 2
    assert statistics["bodies_converted"] == 0
    assert statistics["bodies_wire"] == 1
    assert statistics["bodies_faces_only"] == statistics["missing_faces"] == 0
    codes = _codes(result)
    assert codes["ACIS_BODY_SHEET"] == "info"
    assert codes["ACIS_BODY_WIRE"] == "info"
    assert "ACIS_NO_GEOMETRY" not in codes and "ACIS_BODY_FACES_ONLY" not in codes

    square, tray = result.package.bodies
    assert square.properties["status"] == tray.properties["status"] == "sheet"
    assert (square.properties["faces"], tray.properties["faces"]) == (1, 5)
    assert square.properties["volume_mm3"] is None
    assert square.properties["area_mm2"] == pytest.approx(400.0)
    # Colour number 1 and a true colour.
    assert square.properties["colour"] == "#ff0000"
    assert tray.properties["colour"] == "#0080ff"
    gltf = glb_json(_glb(result, output))
    assert {"#ff0000", "#0080ff"} <= _material_hex(gltf)

    source = read_source(sheets_path)
    assert [body.status for body in source.bodies] == ["sheet", "sheet", "wire"]
    # The square is told by its double-sided face; the tray by its open shell.
    assert source.bodies[0].code is None
    assert source.bodies[1].code == "geometry.shell_open"
    assert source.bodies[2].shape is None


@needs_kit
def test_a_body_that_does_not_close_is_shown_by_the_faces_that_were_built(
    broken_path: Path, tmp_path: Path
) -> None:
    result, _ = _import(broken_path, tmp_path)
    statistics = result.statistics
    assert statistics["bodies_faces_only"] == 1
    assert statistics["bodies_converted"] == 0
    assert statistics["missing_faces"] == 1
    assert statistics["faces_only_reasons"] == {"geometry.surface_unsupported": 1}
    assert _codes(result)["ACIS_BODY_FACES_ONLY"] == "warning"
    item = next(d for d in result.diagnostics if d.code == "ACIS_BODY_FACES_ONLY")
    assert item.details["missing_faces"] == 1
    # The face that could not be built is reported on its own, as left out.
    missing = next(d for d in result.diagnostics if d.code == "ACIS_FACES_MISSING")
    assert (missing.severity, missing.action) == ("warning", "skipped")
    assert missing.message.startswith("1 faces of 1 bodies could not be built")
    assert missing.details["faces"] == missing.details["bodies"] == 1
    assert missing.details["reasons"] == {"geometry.surface_unsupported": 1}
    assert missing.details["indices"] == [1]
    body = result.package.bodies[0]
    assert body.properties["status"] == "faces"
    assert (body.properties["faces"], body.properties["stored_faces"]) == (5, 6)


@needs_kit
def test_faces_missing_from_a_sheet_are_reported_too(
    sheets_path: Path, tmp_path: Path
) -> None:
    source = read_source(sheets_path)
    tray = source.bodies[1]
    assert tray.status == "sheet" and tray.missing_faces == 0
    tray.missing_faces = 2
    tray.missing_reasons = {
        "geometry.surface_unsupported": 1,
        "geometry.face_invalid": 1,
    }
    result = map_source(
        source, options=OPTIONS, resources=DirectoryResourceWriter(tmp_path / "out")
    )
    assert result.statistics["bodies_faces_only"] == 0
    assert result.statistics["missing_faces"] == 2
    assert "ACIS_BODY_FACES_ONLY" not in _codes(result)
    missing = next(d for d in result.diagnostics if d.code == "ACIS_FACES_MISSING")
    assert missing.details == {
        "faces": 2,
        "bodies": 1,
        "reasons": {"geometry.surface_unsupported": 1, "geometry.face_invalid": 1},
        "indices": [tray.index],
    }


@needs_kit
def test_bodies_that_cannot_be_tessellated_are_counted(
    plate_path: Path, tmp_path: Path
) -> None:
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    source = read_source(plate_path)
    empty = TopoDS_Compound()
    BRep_Builder().MakeCompound(empty)
    source.bodies[1].shape = empty
    result = map_source(
        source, options=OPTIONS, resources=DirectoryResourceWriter(tmp_path / "out")
    )
    failed = next(d for d in result.diagnostics if d.code == "ACIS_MESH_FAILED")
    assert failed.details["count"] == 1
    assert list(failed.details["bodies"].values()) == ["empty tessellation"]


@needs_kit
def test_parts_that_touch_along_an_edge_are_counted(
    touching_path: Path, plate_path: Path
) -> None:
    touching = read_source(touching_path, convert=False)
    (body,) = touching.model.bodies()
    assert split_solids(touching.model, body) == 2
    plate = read_source(plate_path, convert=False)
    assert [split_solids(plate.model, item) for item in plate.model.bodies()] == [
        None,
        None,
    ]


@needs_kit
def test_parts_that_touch_along_an_edge_give_one_solid_each_or_their_faces(
    touching_path: Path, tmp_path: Path
) -> None:
    result, _ = _import(touching_path, tmp_path)
    (record,) = read_source(touching_path).bodies
    statistics = result.statistics
    assert record.face_count == 12
    if record.status == "converted":
        # One solid per cube: the faces at the shared edge were paired within
        # each cube.
        assert len(record.shape.Solids()) == 2
        assert record.volume_mm3 == pytest.approx(2000.0)
        assert statistics["bodies_converted"] == 1
    else:
        # The cubes came out merged, so the solid is not trusted.
        assert record.status == "faces"
        assert record.code == "geometry.non_manifold_split"
        assert record.missing_faces == 0
        assert statistics["bodies_faces_only"] == 1
        assert statistics["faces_only_reasons"] == {"geometry.non_manifold_split": 1}
        assert _codes(result)["ACIS_BODY_FACES_ONLY"] == "warning"


@needs_kit
def test_a_conversion_with_another_number_of_solids_is_shown_by_its_faces(
    plate_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adapter, "split_solids", lambda model, body: 3)
    bodies = read_source(plate_path).bodies
    assert [body.status for body in bodies] == ["faces", "faces"]
    assert {body.code for body in bodies} == {"geometry.non_manifold_split"}
    assert [body.missing_faces for body in bodies] == [0, 0]
    result, _ = _import(plate_path, tmp_path)
    assert result.statistics["bodies_converted"] == 0
    assert result.statistics["faces_only_reasons"] == {"geometry.non_manifold_split": 2}


@needs_kit
def test_a_model_without_a_shape_reports_it_and_fails_when_strict(
    wire_path: Path, tmp_path: Path
) -> None:
    result, _ = _import(wire_path, tmp_path)
    assert _codes(result) == {"ACIS_BODY_WIRE": "info", "ACIS_NO_GEOMETRY": "error"}
    assert result.package.bodies == [] and result.package.visualizations == []
    with pytest.raises(AcisReadError, match="no displayable body"):
        AcisImporter().import_file(
            wire_path,
            options=ImportOptions(include_visualization_mesh=True),
            resources=DirectoryResourceWriter(tmp_path / "strict"),
        )


@needs_kit
def test_brep_resources_are_written_when_asked(
    plate_path: Path, tmp_path: Path
) -> None:
    output = tmp_path / "package"
    result = map_source(
        read_source(plate_path),
        options=ImportOptions(
            include_visualization_mesh=False, include_brep=True, strict=False
        ),
        resources=DirectoryResourceWriter(output),
    )
    validate_package(result.package, resource_root=output)
    assert result.package.visualizations == []
    assert [item.fidelity for item in result.package.representations] == ["exact"] * 2
    assert all(body.representation_ids for body in result.package.bodies)
    assert sorted(path.suffix for path in (output / "geometry").iterdir()) == [
        ".brep",
        ".brep",
    ]


# -- limits and failures ----------------------------------------------------------


@needs_kit
def test_bodies_not_started_within_the_time_are_skipped(
    plate_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter(range(1000))
    monkeypatch.setattr(adapter.time, "perf_counter", lambda: float(next(clock)))
    # The clock advances one second per reading: the first body starts within
    # the time allowed and the second does not.
    source = read_source(plate_path, limits=AcisLimits(seconds=2.5))
    assert [body.status for body in source.bodies] == ["converted", "skipped"]
    assert source.bodies[1].code == "acis.time_limit"
    result = map_source(
        source, options=OPTIONS, resources=DirectoryResourceWriter(tmp_path / "p")
    )
    assert result.statistics["bodies_skipped"] == 1
    assert result.statistics["bodies_converted"] == 1
    assert _codes(result)["ACIS_TIME_LIMIT"] == "warning"
    assert [body.name for body in result.package.bodies] == ["Plate"]


_CONVERT_BODY = adapter._convert_body


def _fixed_costs(monkeypatch: pytest.MonkeyPatch, costs: dict[int, float]) -> None:
    """Make each body take the given seconds on a clock that only they move."""
    now = [0.0]

    def timed(kit, converter, model, record, body) -> None:
        _CONVERT_BODY(kit, converter, model, record, body)
        record.seconds = costs[record.index]
        now[0] += record.seconds

    monkeypatch.setattr(adapter.time, "perf_counter", lambda: now[0])
    monkeypatch.setattr(adapter, "_convert_body", timed)


@needs_kit
def test_a_body_that_cannot_end_within_the_time_is_not_started(
    plate_path: Path, sheets_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The models of the tests are small: let a few faces count as evidence.
    monkeypatch.setattr(adapter, "_ESTIMATE_MIN_FACES", 1)
    # Two bodies of six faces each. The first takes 100 of the 150 seconds, so
    # the second cannot be expected to end in the 50 that are left.
    _fixed_costs(monkeypatch, {1: 100.0, 2: 100.0})
    source = read_source(plate_path, limits=AcisLimits(seconds=150.0))
    assert [body.status for body in source.bodies] == ["converted", "skipped"]
    assert source.bodies[1].code == "acis.time_limit"
    assert source.bodies[1].reason == "not expected to end within the time allowed"
    assert source.bodies[1].name is None and source.bodies[1].shape is None
    # With time to spare it is converted.
    _fixed_costs(monkeypatch, {1: 10.0, 2: 10.0})
    source = read_source(plate_path, limits=AcisLimits(seconds=150.0))
    assert [body.status for body in source.bodies] == ["converted", "converted"]
    # A face of the next body is taken to cost twice what the faces so far
    # have: after 40 seconds there is room for 80 more, after 60 not for 120.
    _fixed_costs(monkeypatch, {1: 40.0, 2: 40.0})
    source = read_source(plate_path, limits=AcisLimits(seconds=150.0))
    assert [body.status for body in source.bodies] == ["converted", "converted"]
    _fixed_costs(monkeypatch, {1: 60.0, 2: 60.0})
    source = read_source(plate_path, limits=AcisLimits(seconds=150.0))
    assert [body.status for body in source.bodies] == ["converted", "skipped"]
    # A face has taken 30 seconds: the body of five faces is left out and the
    # body after it, which holds no face, is still read.
    _fixed_costs(monkeypatch, {1: 30.0, 2: 1.0, 3: 1.0})
    source = read_source(sheets_path, limits=AcisLimits(seconds=150.0))
    assert [body.status for body in source.bodies] == ["sheet", "skipped", "wire"]
    # The cost of a few faces is no evidence: the six faces of the first body
    # do not keep the second from being started.
    monkeypatch.setattr(adapter, "_ESTIMATE_MIN_FACES", 100)
    _fixed_costs(monkeypatch, {1: 100.0, 2: 100.0})
    source = read_source(plate_path, limits=AcisLimits(seconds=150.0))
    assert [body.status for body in source.bodies] == ["converted", "converted"]
    monkeypatch.setattr(adapter, "_ESTIMATE_MIN_FACES", 1)
    # Without a limit nothing is left out.
    _fixed_costs(monkeypatch, {1: 30.0, 2: 1000.0, 3: 1.0})
    source = read_source(sheets_path)
    assert [body.status for body in source.bodies] == ["sheet", "sheet", "wire"]


def test_limits_are_checked() -> None:
    with pytest.raises(ValueError):
        AcisLimits(seconds=0.0)
    with pytest.raises(ValueError):
        AcisLimits(max_bytes=0)
    assert AcisLimits().seconds is None


@needs_kit
def test_a_file_above_the_byte_limit_is_not_parsed(
    plate_path: Path, tmp_path: Path
) -> None:
    result, _ = _import(plate_path, tmp_path, limits=AcisLimits(max_bytes=100))
    assert _codes(result) == {"ACIS_LIMIT": "error"}
    assert result.statistics["read_failed"] is True
    assert result.statistics["bodies"] == 0


@needs_kit
def test_a_model_cq_acis_cannot_read_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "cut.sat"
    path.write_bytes(HEADER + b"body $-1 -1 $-1 $1 $-1 $-1 #\nlump $-1 -1 $-1")
    result, _ = _import(path, tmp_path)
    assert _codes(result) == {"ACIS_READ_FAILED": "error"}
    assert result.package.bodies == []
    empty = tmp_path / "empty.sat"
    empty.write_bytes(HEADER + b"End-of-ACIS-data \n")
    result, _ = _import(empty, tmp_path / "empty")
    assert _codes(result) == {"ACIS_NO_BODY": "error"}


@needs_kit
def test_a_missing_kernel_is_reported(
    plate_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cq_acis

    def no_kernel(*args, **keywords):
        raise cq_acis.CadQueryDependencyError("OCP is not installed")

    monkeypatch.setattr(cq_acis, "CadQueryConverter", no_kernel)
    result, _ = _import(plate_path, tmp_path)
    assert _codes(result) == {"ACIS_KERNEL_MISSING": "error"}
    assert result.statistics["kernel_missing"] is True
    assert result.statistics["bodies"] == 2


# -- the attributes -----------------------------------------------------------------


def test_the_channels_of_an_rgb_attribute_by_save_format() -> None:
    flags = [2, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1, 1, 1]
    red = "#ff0000"
    assert display_hex(rgb_colour([1, 0, 0], 700)) == red
    assert display_hex(rgb_colour([1.0, 0.0, 0.0], 1400)) == red
    # ACIS 16 and later: flags, then the channels.
    assert display_hex(rgb_colour([*flags, 1, 0, 0], 2200)) == red
    assert display_hex(rgb_colour([*flags, 0.2, 0.4, 0.6], 2800)) == "#336699"
    # ShapeManager 22500 and later: the channels, then an integer.
    assert display_hex(rgb_colour([1.0, 0.0, 0.0, 1], 22700)) == red
    assert display_hex(rgb_colour([0.2, 0.4, 0.6], 22300)) == "#336699"
    assert rgb_colour([1.0, 0.0], 700) is None
    assert rgb_colour([1.5, 0.0, 0.0], 700) is None
    assert rgb_colour(["red", 0.0, 0.0], 700) is None
    assert rgb_colour([True, 0.0, 0.0], 700) is None


def test_colour_numbers_and_true_colours() -> None:
    assert display_hex(index_colour(1)) == "#ff0000"
    assert display_hex(index_colour(5)) == "#0000ff"
    assert display_hex(index_colour(30)) == "#ff7f00"
    assert display_hex(index_colour(254)) == "#bebebe"
    # By block, the foreground colour and by layer name no colour.
    assert index_colour(0) is None
    assert index_colour(7) is None
    assert index_colour(256) is None
    assert index_colour("1") is None
    assert display_hex(true_colour((0xC2 << 24 | 0x0080FF) - (1 << 32))) == "#0080ff"
    assert display_hex(true_colour(0xC3 << 24 | 3)) == "#00ff00"
    assert true_colour(0xC0 << 24) is None


def test_names_are_cleaned() -> None:
    assert _clean_name("  Plate \t A ") == "Plate A"
    assert _clean_name("??????") is None
    assert _clean_name("") is None
    assert _clean_name(None) is None
    # One character per byte: UTF-8 first, then the Japanese code page.
    assert _clean_name("ベース".encode().decode("latin-1")) == "ベース"
    assert _clean_name("部品".encode("cp932").decode("latin-1")) == "部品"
    assert len(_clean_name("x" * 500)) == 120


def test_common_units_are_named() -> None:
    assert unit_name(1000.0) == "m"
    assert unit_name(25.4) == "inch"
    assert unit_name(12.5) is None
    assert unit_name(None) is None
