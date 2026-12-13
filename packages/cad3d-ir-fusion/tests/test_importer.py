from __future__ import annotations

import json
import struct
import zipfile
from pathlib import Path

import pytest
from cad3d_ir import DirectoryResourceWriter, validate_package
from cad3d_ir.importers import Importer, ImportOptions
from cad3d_ir.mesh import validate_glb_bytes

from cad3d_ir_fusion import (
    FusionImporter,
    FusionReadError,
    UnsupportedIRVersionError,
    classify,
    instances,
    is_zip_archive,
    map_source,
    placements,
    read_source,
)
from cad3d_ir_fusion.importer import (
    _face_appearance_key,
    display_hex,
    linear_colour,
)

from .conftest import (
    converted,
    faces_of_box,
    instance,
    needs_kit,
    rejected,
    stand_in_source,
    translate,
    use,
)

OPTIONS = ImportOptions(
    include_visualization_mesh=True, include_brep=False, strict=False
)
PEG_VOLUME = 282.743338823
# Display colours of the tray fixture: plate, peg material, peg top, third peg.
PLATE_HEX, STEEL_HEX, CAP_HEX, PAINT_HEX = "#336699", "#808080", "#ff0000", "#bf8020"


def _materials(gltf: dict) -> dict[int, str]:
    """Display colour of each glTF material."""
    return {
        index: display_hex(tuple(item["pbrMetallicRoughness"]["baseColorFactor"]))
        for index, item in enumerate(gltf["materials"])
    }


def _mesh_colours(gltf: dict, mesh: int) -> list[str]:
    """Display colours of the triangle primitives of a mesh, in stored order."""
    colours = _materials(gltf)
    return [
        colours[item["material"]]
        for item in gltf["meshes"][mesh]["primitives"]
        if item.get("mode", 4) == 4
    ]


def _json_chunk(payload: bytes) -> dict:
    length = struct.unpack_from("<I", payload, 12)[0]
    return json.loads(payload[20 : 20 + length].decode("utf-8"))


def _codes(result) -> set[str]:
    return {item.code for item in result.diagnostics}


def _map(source, output: Path, options: ImportOptions = OPTIONS):
    return map_source(
        source, options=options, resources=DirectoryResourceWriter(output)
    )


def _visualization_payload(result, output: Path) -> bytes:
    (visualization,) = result.package.visualizations
    resource = next(
        r for r in result.package.resources if r.id == visualization.resource_id
    )
    return (output / resource.uri).read_bytes()


def _shift(occurrence) -> list[float]:
    return [row[3] for row in occurrence.transform.matrix[:3]]


def _extent(visualization) -> list[float]:
    bounds = visualization.bounds
    return [high - low for low, high in zip(bounds.min, bounds.max, strict=True)]


def _tree(result):
    """Root configuration, its occurrences in order, and lookups by ID."""
    package = result.package
    configurations = {item.id: item for item in package.configurations}
    occurrences = {item.id: item for item in package.occurrences}
    root = configurations[package.roots[0].configuration_id]
    return root, [occurrences[item] for item in root.occurrence_ids], configurations


def test_importer_implements_core_protocol() -> None:
    assert isinstance(FusionImporter(), Importer)
    assert FusionImporter().format_name == "f3d"
    assert FusionImporter().suffixes == {".f3d", ".f3z"}


def test_probe_uses_the_zip_header_and_the_suffix(
    tray_path: Path, frame_path: Path, tmp_path: Path
) -> None:
    importer = FusionImporter()
    assert importer.probe(tray_path) == pytest.approx(0.9)
    assert importer.probe(frame_path) == pytest.approx(0.9)
    renamed = tmp_path / "model.zip"
    renamed.write_bytes(tray_path.read_bytes())
    assert importer.probe(renamed) == pytest.approx(0.1)
    other = tmp_path / "notes.f3d"
    other.write_text("ISO-10303-21;\nHEADER;\n", encoding="ascii")
    assert importer.probe(other) == 0.0
    assert importer.probe(tmp_path / "missing.f3d") == 0.0
    assert is_zip_archive(tray_path.read_bytes()[:4])
    assert not is_zip_archive(b"ISO-10303-21;")


@needs_kit
def test_tray_becomes_products_with_placed_occurrences(
    tray_path: Path, tmp_path: Path
) -> None:
    output = tmp_path / "package"
    result = FusionImporter().import_file(
        tray_path, options=OPTIONS, resources=DirectoryResourceWriter(output)
    )
    validate_package(result.package, resource_root=output)
    assert _codes(result) == {
        "FUSION_UNIT_CM",
        "FUSION_EXACT_BREP",
        "FUSION_APPEARANCE_COLOURS",
        "FUSION_HIDDEN",
    }
    notice = next(
        item for item in result.diagnostics if item.code == "FUSION_APPEARANCE_COLOURS"
    )
    assert "3 of 3 placed bodies and 1 single face carry a colour" in notice.message
    statistics = result.statistics
    assert statistics["coloured_placements"] == 3
    assert statistics["coloured_faces"] == statistics["bodies_with_face_colours"] == 1
    assert statistics["source_format"] == "f3d"
    assert statistics["design_status"] == "complete"
    assert statistics["documents"] == 1 and statistics["components"] == 2
    assert statistics["instances"] == 3
    assert statistics["hidden_occurrences"] == statistics["hidden_bodies"] == 1
    assert statistics["bodies"] == statistics["bodies_converted"] == 2
    assert statistics["bodies_open_shell"] == statistics["bodies_missing"] == 0
    assert statistics["body_placements"] == 3
    assert statistics["faces"] == 9 and statistics["triangles"] > 12
    assert statistics["unresolved_links"] == 0

    package = result.package
    assert package.name == "Tray"
    (document,) = package.source_documents
    assert document.format == "f3d" and document.properties["units"] == "mm"
    assert document.properties["source_units"] == "cm"
    products = {item.name: item for item in package.product_definitions}
    assert {name: item.kind for name, item in products.items()} == {
        "Tray": "hybrid",
        "Peg": "part",
    }
    assert package.roots[0].product_id == products["Tray"].id
    root, children, configurations = _tree(result)
    assert [(item.name, item.visible) for item in children] == [
        ("Peg:1", None),
        ("Peg:2", False),
        ("Peg:3", None),
    ]
    assert all(item.product_id == products["Peg"].id for item in children)
    # Millimetres: the selected table row, the stored placements.
    assert _shift(children[0]) == pytest.approx([5.0, 5.0, 2.0])
    assert _shift(children[1]) == pytest.approx([20.0, 15.0, 2.0])
    assert _shift(children[2]) == pytest.approx([35.0, 25.0, 2.0])
    assert children[0].source.metadata["placement"] == "operation_table"
    # The shown pegs share one configuration; the hidden one holds nothing.
    assert children[0].configuration_id == children[2].configuration_id
    hidden = configurations[children[1].configuration_id]
    assert hidden.name == "Hidden" and not hidden.body_ids
    bodies = {item.id: item for item in package.bodies}
    assert sorted(item.name for item in bodies.values()) == ["Peg", "Plate"]
    (plate_id,) = root.body_ids
    (peg_id,) = configurations[children[0].configuration_id].body_ids
    assert bodies[plate_id].properties["volume_mm3"] == pytest.approx(2400.0)
    assert bodies[peg_id].properties["volume_mm3"] == pytest.approx(PEG_VOLUME)
    assert products["Peg"].default_configuration_id == children[0].configuration_id

    (visualization,) = package.visualizations
    assert _extent(visualization) == pytest.approx([40.0, 30.0, 12.0], abs=1e-6)
    payload = _visualization_payload(result, output)
    assert validate_glb_bytes(payload).valid
    gltf = _json_chunk(payload)
    nodes = gltf["nodes"]
    placed = {
        node["extras"]["id"]: node for node in nodes if "id" in node.get("extras", {})
    }
    # One node per shown occurrence, holding the node of its body.
    assert children[1].id not in placed
    for occurrence in (children[0], children[2]):
        (child,) = placed[occurrence.id]["children"]
        assert nodes[child]["extras"]["body"] == peg_id and "mesh" in nodes[child]
    assert placed[plate_id]["name"] == "Plate" and "mesh" in placed[plate_id]
    assert "cad3d_ir_fusion" in json.dumps(gltf)
    # Colours: the plate has its own appearance. The peg shows its material,
    # with another appearance on its top face. The third peg has an appearance
    # applied to its occurrence, so it has a mesh of its own.
    peg_meshes = [
        nodes[placed[occurrence.id]["children"][0]]["mesh"]
        for occurrence in (children[0], children[2])
    ]
    assert len({placed[plate_id]["mesh"], *peg_meshes}) == 3
    assert statistics["unique_meshes"] == 3
    assert _mesh_colours(gltf, placed[plate_id]["mesh"]) == [PLATE_HEX]
    assert sorted(_mesh_colours(gltf, peg_meshes[0])) == sorted([STEEL_HEX, CAP_HEX])
    assert sorted(_mesh_colours(gltf, peg_meshes[1])) == sorted([PAINT_HEX, CAP_HEX])
    assert bodies[peg_id].properties["coloured_faces"] == 1
    assert bodies[peg_id].properties["material"] == "Steel"
    assert "coloured_faces" not in bodies[plate_id].properties

    preview = next(
        item
        for item in package.resources
        if item.id == package.metadata["preview_resource_id"]
    )
    assert preview.properties["role"] == "preview-image"
    assert (output / preview.uri).read_bytes().startswith(b"\x89PNG")


@needs_kit
def test_frame_expands_the_linked_design_in_place(
    frame_path: Path, tmp_path: Path
) -> None:
    output = tmp_path / "package"
    result = FusionImporter().import_file(
        frame_path,
        options=ImportOptions(
            include_visualization_mesh=True, include_brep=True, strict=False
        ),
        resources=DirectoryResourceWriter(output),
    )
    validate_package(result.package, resource_root=output)
    statistics = result.statistics
    assert statistics["source_format"] == "f3z" and statistics["documents"] == 2
    assert statistics["components"] == 4 and statistics["instances"] == 6
    assert statistics["hidden_occurrences"] == statistics["hidden_bodies"] == 2
    assert statistics["bodies"] == statistics["bodies_converted"] == 4
    assert statistics["body_placements"] == 6
    package = result.package
    assert [(item.format, item.name) for item in package.source_documents] == [
        ("f3z", "frame.f3z"),
        ("f3d", "root.f3d"),
        ("f3d", "part.f3d"),
    ]
    assert sorted(item.name for item in package.product_definitions) == [
        "Frame",
        "Peg",
        "Peg",
        "Tray",
    ]
    root, children, configurations = _tree(result)
    link = children[3]
    products = {item.id: item for item in package.product_definitions}
    assert products[link.product_id].name == "Tray" and link.name is None
    assert _shift(link) == pytest.approx([0.0, 0.0, 50.0])
    inner = configurations[link.configuration_id]
    occurrences = {item.id: item for item in package.occurrences}
    assert [occurrences[item].name for item in inner.occurrence_ids] == [
        "Peg:1",
        "Peg:2",
        "Peg:3",
    ]
    # A body belongs to its design: the two plates are two bodies.
    assert len(package.bodies) == 4 and len(package.representations) == 4
    assert all(item.representation_ids for item in package.bodies)
    assert root.body_ids != inner.body_ids
    (visualization,) = package.visualizations
    assert _extent(visualization) == pytest.approx([40.0, 30.0, 62.0], abs=1e-6)
    assert visualization.statistics["bodies"] == 4

    # The root design on its own names a linked design the file does not hold.
    alone = tmp_path / "root.f3d"
    with zipfile.ZipFile(frame_path) as archive:
        alone.write_bytes(archive.read("root.f3d"))
    partial = _map(read_source(alone), tmp_path / "alone")
    assert {"FUSION_DESIGN_PARTIAL", "FUSION_LINK_UNRESOLVED"} <= _codes(partial)
    assert partial.statistics["unresolved_links"] == 1
    assert partial.statistics["design_status"] == "partial"
    assert partial.statistics["instances"] == 3


@needs_kit
def test_read_source_feeds_classification_and_placements(tray_path: Path) -> None:
    source = read_source(tray_path)
    assert source.kind == "f3d" and source.status == "complete"
    assert source.read_error is None and not source.kernel_missing
    assert source.issues == [] and source.thumbnail is not None
    assert (source.thumbnail.width, source.thumbnail.height) == (1, 1)
    plate, peg = classify(source).bodies
    assert (plate.label, plate.status, plate.exact) == ("Plate", "converted", True)
    assert plate.bounds == ((0.0, 0.0, 0.0), (40.0, 30.0, 2.0))
    assert peg.volume_mm3 == pytest.approx(PEG_VOLUME) and peg.face_count == 3
    tree = instances(source)
    assert [(node.name, node.shown, node.hidden_here) for node in tree] == [
        ("", True, False),
        ("Peg:1", True, False),
        ("Peg:2", False, True),
        ("Peg:3", True, False),
    ]
    assert tree[0].hidden_bodies == 1
    assert [
        (item.label, [row[3] for row in item.matrix[:3]]) for item in placements(source)
    ] == [
        ("Plate", [0.0, 0.0, 0.0]),
        ("Peg", pytest.approx([5.0, 5.0, 2.0])),
        ("Peg", pytest.approx([35.0, 25.0, 2.0])),
    ]
    unconverted = read_source(tray_path, convert=False)
    assert [body.code for body in classify(unconverted).bodies] == [
        "fusion.not_converted",
        "fusion.not_converted",
    ]
    assert placements(unconverted) == []


@needs_kit
def test_unreadable_sources(tmp_path: Path, tray_path: Path) -> None:
    text = tmp_path / "text.f3d"
    text.write_text("not a ZIP archive", encoding="ascii")
    with pytest.raises(FusionReadError, match="ZIP"):
        read_source(text)
    with pytest.raises(FusionReadError, match="not a file"):
        read_source(tmp_path / "missing.f3d")
    # A ZIP archive that holds no Fusion design.
    plain = tmp_path / "plain.f3d"
    with zipfile.ZipFile(plain, "w") as archive:
        archive.writestr("notes.txt", "nothing to read")
    source = read_source(plain)
    assert source.read_error is not None and source.assembly is None
    result = _map(source, tmp_path / "plain")
    assert _codes(result) == {"FUSION_READ_FAILED"}
    assert result.statistics["read_failed"] is True
    assert result.package.bodies == [] and result.package.visualizations == []
    with pytest.raises(FusionReadError, match="unreadable archive"):
        _map(
            source,
            tmp_path / "strict",
            ImportOptions(include_visualization_mesh=True, strict=True),
        )
    damaged = tmp_path / "damaged.f3d"
    damaged.write_bytes(tray_path.read_bytes()[:2048])
    assert read_source(damaged).read_error is not None


@needs_kit
def test_reader_limits_are_reported(tray_path: Path, tmp_path: Path) -> None:
    import buildf3d

    source = read_source(tray_path, limits=buildf3d.Limits(max_entries=1))
    assert source.read_error is not None and source.read_error.limit
    assert _codes(_map(source, tmp_path / "limit")) == {"FUSION_LIMIT"}


def test_unsupported_ir_version_is_refused(tray_path: Path, tmp_path: Path) -> None:
    with pytest.raises(UnsupportedIRVersionError):
        FusionImporter().import_file(
            tray_path,
            options=ImportOptions(ir_version="0.0.1"),
            resources=DirectoryResourceWriter(tmp_path / "out"),
        )


def test_bodies_are_sorted_by_outcome(tmp_path: Path) -> None:
    fit = {"type": "intcurve-curve", "subtype": "exactcur", "fit_tolerance_mm": 0.002}
    source = stand_in_source(
        tmp_path,
        instances=(instance(3, component_name="Bracket"),),
        uses=tuple(use(0, number) for number in range(1, 7)),
        bodies=(
            converted(0, 1, name="Shell"),
            converted(1, 2, approximations=(fit,)),
            rejected(2, 3, "unsupported", "geometry.surface_unsupported", "face $29"),
            rejected(3, 4, "failed", "geometry.pcurve_connection", "loop $7"),
            converted(4, 5, status="sheet", shape=faces_of_box(), volume_mm3=None),
            rejected(5, 6, "missing", "fusion.body_unmapped", "no ASM body"),
        ),
        components={3: ((), (1, 2, 3, 4, 5, 6))},
    )
    result = _map(
        source,
        tmp_path / "out",
        ImportOptions(include_visualization_mesh=True, include_brep=True, strict=False),
    )
    validate_package(result.package, resource_root=tmp_path / "out")
    assert _codes(result) == {
        "FUSION_UNIT_CM",
        "FUSION_EXACT_BREP",
        "FUSION_APPEARANCE_NOT_READ",
        "FUSION_APPROXIMATED_GEOMETRY",
        "FUSION_BODY_UNSUPPORTED",
        "FUSION_BODY_FAILED",
        "FUSION_BODY_SHEET",
        "FUSION_BODY_MISSING",
    }
    statistics = result.statistics
    assert statistics["bodies"] == 6 and statistics["bodies_converted"] == 2
    assert statistics["bodies_shown"] == 3
    assert statistics["bodies_sheet"] == statistics["bodies_open_shell"] == 1
    assert statistics["bodies_unsupported"] == 1
    assert statistics["bodies_failed"] == statistics["bodies_missing"] == 1
    assert statistics["unsupported_reasons"] == {
        "geometry.surface_unsupported": 1,
        "geometry.pcurve_connection": 1,
    }
    assert statistics["approximated_curves"] == 1
    assert statistics["largest_fit_tolerance_mm"] == pytest.approx(0.002)
    assert [item.name for item in result.package.bodies] == [
        "Shell",
        "Body_2",
        "Body_5",
    ]
    (product,) = result.package.product_definitions
    assert product.kind == "part" and product.name == "Bracket"
    (configuration,) = result.package.configurations
    assert len(configuration.body_ids) == 3
    shell, fitted, sheet = result.package.representations
    assert (shell.fidelity, fitted.fidelity) == ("exact", "approximate")
    assert sheet.derivation.metadata["status"] == "sheet"
    details = {item.code: item.details for item in result.diagnostics}
    assert details["FUSION_BODY_FAILED"]["reasons"] == {"geometry.pcurve_connection": 1}
    assert details["FUSION_BODY_MISSING"]["reasons"] == {"fusion.body_unmapped": 1}


def test_states_without_bodies_each_have_one_error(tmp_path: Path) -> None:
    root = (instance(3, component_name="(Unsaved)"),)
    thread = rejected(0, 1, "unsupported", "geometry.surface_unsupported", "face $29")
    none = stand_in_source(
        tmp_path, instances=root, uses=(use(0, 1),), bodies=(thread,), thumbnail=True
    )
    result = _map(none, tmp_path / "none")
    assert _codes(result) == {
        "FUSION_BODY_UNSUPPORTED",
        "FUSION_NO_GEOMETRY",
        "FUSION_PREVIEW_ONLY",
    }
    # A design that was never saved is named after its file.
    assert result.package.name == "stand-in"
    assert result.package.metadata["preview_resource_id"]
    with pytest.raises(FusionReadError, match="no displayable body"):
        _map(none, tmp_path / "strict", ImportOptions(strict=True))

    pending = rejected(0, 1, "missing", "fusion.not_converted", "not converted")
    kernel = stand_in_source(
        tmp_path,
        instances=root,
        uses=(use(0, 1),),
        bodies=(pending,),
        kernel_missing=True,
    )
    assert _codes(_map(kernel, tmp_path / "kernel")) == {"FUSION_KERNEL_MISSING"}
    with pytest.raises(FusionReadError, match="missing geometry kernel"):
        _map(kernel, tmp_path / "kernel-strict", ImportOptions(strict=True))

    note = ("unsupported", "design.root_missing", "no occurrence record is the root")
    rootless = stand_in_source(tmp_path, status="unsupported", issues=(note,))
    result = _map(rootless, tmp_path / "rootless")
    assert _codes(result) == {"FUSION_DESIGN_UNSUPPORTED"}
    assert "no occurrence record is the root" in result.diagnostics[0].message
    (product,) = result.package.product_definitions
    assert product.kind == "unknown" and result.package.occurrences == []
    with pytest.raises(FusionReadError, match="unreadable component tree"):
        _map(rootless, tmp_path / "rootless-strict", ImportOptions(strict=True))

    hidden = stand_in_source(
        tmp_path,
        instances=root,
        uses=(use(0, 1, visible=False),),
        components={3: ((), (1,))},
    )
    result = _map(hidden, tmp_path / "hidden")
    assert _codes(result) == {"FUSION_HIDDEN", "FUSION_NO_GEOMETRY"}
    assert result.statistics["hidden_bodies"] == 1 and result.statistics["bodies"] == 0


def test_instances_posed_differently_get_their_own_configuration(
    tmp_path: Path,
) -> None:
    # An arm is placed three times. A path pose moves the link of the second.
    def arm(parent_index: int, occurrence: int, y: float, link_x: float, pose: bool):
        return (
            instance(
                5,
                parent=0,
                occurrence_id=occurrence,
                name=f"Arm:{occurrence}",
                component_name="Arm",
                transform=translate(0.0, y),
            ),
            instance(
                7,
                parent=parent_index,
                occurrence_id=12,
                name="Link:1",
                component_name="Link",
                transform=translate(link_x, y),
                placement="path_pose" if pose else "occurrence",
            ),
        )

    source = stand_in_source(
        tmp_path,
        instances=(
            instance(3, component_name="Robot"),
            *arm(1, 1, 0.0, 1.0, False),
            *arm(3, 2, 10.0, 4.0, True),
            *arm(5, 3, 20.0, 1.0, False),
        ),
        uses=(use(2, 1), use(4, 1), use(6, 1)),
        bodies=(converted(0, 1, name="Link"),),
        components={3: ((1, 2, 3), ()), 5: ((12,), ()), 7: ((), (1,))},
    )
    result = _map(source, tmp_path / "out")
    validate_package(result.package, resource_root=tmp_path / "out")
    root, arms, configurations = _tree(result)
    assert [item.name for item in arms] == ["Arm:1", "Arm:2", "Arm:3"]
    assert arms[0].configuration_id == arms[2].configuration_id
    assert arms[1].configuration_id != arms[0].configuration_id
    occurrences = {item.id: item for item in result.package.occurrences}
    links = [
        occurrences[configurations[item.configuration_id].occurrence_ids[0]]
        for item in arms
    ]
    assert [_shift(item)[0] for item in links] == pytest.approx([10.0, 40.0, 10.0])
    assert links[0].id == links[2].id != links[1].id
    assert links[1].source.metadata["placement"] == "path_pose"
    assert result.statistics["configurations"] == 4
    assert result.statistics["occurrences"] == 5
    assert {item.name: item.kind for item in result.package.product_definitions} == {
        "Robot": "assembly",
        "Arm": "assembly",
        "Link": "part",
    }
    (visualization,) = result.package.visualizations
    # Links at x = 10, 40 and 10 mm, 10 mm wide, on rows 100 mm apart.
    assert _extent(visualization) == pytest.approx([40.0, 220.0, 30.0], abs=1e-6)
    nodes = _json_chunk(_visualization_payload(result, tmp_path / "out"))["nodes"]
    placed = [node for node in nodes if node.get("extras", {}).get("id") in occurrences]
    assert len(placed) == 6 and sum("mesh" in node for node in nodes) == 3


def test_partial_designs_and_missing_links_are_warnings(tmp_path: Path) -> None:
    source = stand_in_source(
        tmp_path,
        instances=(instance(3, component_name="Frame"),),
        uses=(use(0, 1),),
        bodies=(converted(0, 1),),
        status="partial",
        issues=(("unsupported", "assembly.link_unresolved", "a linked occurrence"),),
        design_issues=(("unsupported", "design.record_form", "1 occurrence record"),),
    )
    result = _map(source, tmp_path / "out")
    assert {"FUSION_DESIGN_PARTIAL", "FUSION_LINK_UNRESOLVED"} <= _codes(result)
    partial = next(d for d in result.diagnostics if d.code == "FUSION_DESIGN_PARTIAL")
    assert partial.severity == "warning"
    assert partial.details["issues"] == {
        "assembly.link_unresolved": 1,
        "design.record_form": 1,
    }
    assert result.statistics["design_issues"] == partial.details["issues"]
    assert result.statistics["bodies_converted"] == 1


def test_colours_are_display_values_stored_linear() -> None:
    assert linear_colour(None) is None
    assert linear_colour((0.5, "x", 0.5, 1.0)) is None
    assert linear_colour((0.5, float("nan"), 0.5, 1.0)) is None
    assert linear_colour((0.2, 0.4, 0.6, 1.0)) == pytest.approx(
        (0.0331048, 0.1328683, 0.3185468, 1.0), abs=1e-6
    )
    # Values outside the range are clamped, and the round trip is exact per byte.
    assert linear_colour((-1.0, 2.0, 0.0, 3.0)) == (0.0, 1.0, 0.0, 1.0)
    for value in (0, 1, 10, 11, 128, 254, 255):
        colour = linear_colour((value / 255, value / 255, value / 255, 1.0))
        assert display_hex(colour) == "#" + f"{value:02x}" * 3


def test_face_appearance_key_follows_the_attribute_chain() -> None:
    from types import SimpleNamespace

    def ref(index: int):
        return SimpleNamespace(index=index, is_null=index < 0)

    def attribute(following: int, name: str, value: object):
        values = (ref(following), ref(-1), ref(0), name, 1, value)
        return SimpleNamespace(type_name="ATTRIB_CUSTOM-attrib", values=values)

    key = "0BADC0DE-0000-4000-8000-00000000F001"
    entities = [
        SimpleNamespace(raw=SimpleNamespace(attributes=ref(1))),
        attribute(2, "Another_attrib_def", "x"),
        attribute(-1, "NEUTRON_Material_attrib_def", key),
        SimpleNamespace(raw=SimpleNamespace(attributes=ref(-1))),
        SimpleNamespace(raw=SimpleNamespace(attributes=ref(5))),
        # An attribute that names itself as the next one.
        attribute(5, "Another_attrib_def", "x"),
    ]
    model = SimpleNamespace(entities=entities)
    assert _face_appearance_key(model, 0) == key.lower()
    assert _face_appearance_key(model, 3) is None
    assert _face_appearance_key(model, 4) is None
    assert _face_appearance_key(model, 99) is None


def test_placements_of_one_body_can_differ_in_colour(tmp_path: Path) -> None:
    red, green = (1.0, 0.0, 0.0, 1.0), (0.0, 1.0, 0.0, 1.0)
    blue = linear_colour((0.0, 0.0, 1.0, 1.0))
    # Faces 1 and 2 carry a key; only one of the keys has a colour.
    body = converted(
        0, 30, name="Block", face_palette={"a": blue}, face_keys={1: "a", 2: "b"}
    )
    source = stand_in_source(
        tmp_path,
        instances=(
            instance(3),
            instance(5, parent=0, occurrence_id=10, name="Block:1"),
            instance(5, parent=0, occurrence_id=11, name="Block:2"),
            instance(5, parent=0, occurrence_id=12, name="Block:3"),
            instance(5, parent=0, occurrence_id=13, name="Block:4"),
        ),
        uses=(
            use(1, 30, color=red),
            use(2, 30, color=green),
            use(3, 30, color=red),
            use(4, 30),
        ),
        bodies=(body,),
    )
    assert body.face_colours == {1: blue}
    assert [
        display_hex(item.colour) if item.colour else None for item in placements(source)
    ] == [
        "#ff0000",
        "#00ff00",
        "#ff0000",
        None,
    ]
    result = _map(source, tmp_path / "package")
    assert "FUSION_APPEARANCE_COLOURS" in _codes(result)
    statistics = result.statistics
    assert statistics["body_placements"] == 4
    assert statistics["coloured_placements"] == 3 and statistics["coloured_faces"] == 1
    # One mesh per colour of the body: red (used twice), green and the default.
    assert statistics["unique_meshes"] == 3
    gltf = _json_chunk(_visualization_payload(result, tmp_path / "package"))
    meshes = [node["mesh"] for node in gltf["nodes"] if "mesh" in node]
    assert meshes[0] == meshes[2] and len(set(meshes)) == 3
    default = display_hex((0.72, 0.74, 0.78, 1.0))
    assert [sorted(_mesh_colours(gltf, mesh)) for mesh in meshes] == [
        ["#0000ff", "#ff0000"],
        ["#0000ff", "#00ff00"],
        ["#0000ff", "#ff0000"],
        sorted(["#0000ff", default]),
    ]
