from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from cad3d_ir import DirectoryResourceWriter, validate_package
from cad3d_ir.importers import ImportOptions
from cad3d_ir.mesh import read_glb, validate_glb_bytes

from cad3d_ir_sldprt import SldprtImporter
from cad3d_ir_sldprt.assembly import (
    assembly_name,
    display_records,
    instance_records,
    mfc_strings,
    multiply,
    parse_component_tree,
    transform_from_tokens,
)
from tests.synthetic import (
    QUAD,
    TRIANGLE,
    assembly_document,
    display_record_assembly_document,
    face_tessellation_assembly_document,
    mfc_string,
    record_block,
)

# 90 度 Z 回転 + 平行移動 (0.01, 0.02, 0.003) m、行ベクトル規約の 16 トークン
ROTATED = "0 1 0 0 -1 0 0 0 0 0 1 0 0.01 0.02 0.003 1"
SHIFTED = "1 0 0 0 0 1 0 0 0 0 1 0 0.1 0 0 1"
# 90 度 Z 回転 + (0, 0.05, 0) m: 子の (0.002, 0, 0) は (0, 0.052, 0) に写る
LIFTED = "0 1 0 0 -1 0 0 0 0 0 1 0 0 0.05 0 1"
BOLT_OFFSET = "1 0 0 0 0 1 0 0 0 0 1 0 0.002 0 0 1"
BOLT_OFFSET_2 = "1 0 0 0 0 1 0 0 0 0 1 0 0.004 0 0 1"


def _json_chunk(payload: bytes) -> dict:
    length = struct.unpack_from("<I", payload, 12)[0]
    return json.loads(payload[20 : 20 + length].decode("utf-8"))


def test_transform_tokens_become_a_column_vector_matrix_in_millimetres() -> None:
    matrix = transform_from_tokens(ROTATED.split())
    assert matrix is not None
    assert matrix[0] == (0.0, -1.0, 0.0, 10.0)
    assert matrix[1] == (1.0, 0.0, 0.0, 20.0)
    assert matrix[2] == (0.0, 0.0, 1.0, 3.0)
    assert matrix[3] == (0.0, 0.0, 0.0, 1.0)
    assert transform_from_tokens(["1"] * 15) is None
    assert transform_from_tokens(["x"] * 16) is None
    assert transform_from_tokens(None) is None


def test_instance_records_follow_the_stream_strings() -> None:
    data = (
        b"\x00\x01"
        + b"uoTempAssemblySHDData_c"
        + mfc_string("Top")
        + b"junk"
        + mfc_string("Plate-1@Top")
        + bytes(8)
        + mfc_string("Bolt-2@Sub-1@Top")
        + mfc_string("Other-3@Elsewhere")
        + mfc_string("no instance")
    )
    assert [text for _, text in mfc_strings(data)][:2] == ["Top", "Plate-1@Top"]
    assert assembly_name(data) == "Top"
    records = instance_records(data, "Top")
    assert [(r.name, r.number, r.nested) for r in records] == [
        ("Plate", 1, False),
        ("Bolt", 2, True),
    ]
    assert records[0].offset < records[1].offset


def test_display_records_read_paths_placements_and_documents() -> None:
    def block(tokens: str, name: str, kind: str = "SLDPRT") -> bytes:
        return record_block(
            tokens, configuration="Default", name=name, file=f"C:\\Work\\{name}.{kind}"
        )

    scaled = b"\x00" + struct.pack("<4d", 0.0, 0.0, 0.0, 2.0)
    skewed = b"\x01" + struct.pack(
        "<13d", 1.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0
    )
    data = (
        b"uoTempAssemblySHDData_c"
        # No name string after the header: the first string is the first record.
        + mfc_string("Plate-1@Top")
        + block(ROTATED, "Plate")
        + mfc_string("Sub-1@Top")
        + block(LIFTED, "Sub", "SLDASM")
        + mfc_string("Sub-1@Top/Bolt-2@Sub")
        + block(SHIFTED, "Bolt")
        + mfc_string("Other-3@Elsewhere")
        + mfc_string("Scaled-1@Top")
        + scaled
        + mfc_string("Skewed-1@Top")
        + skewed
        + mfc_string("Marker-9@Top")
        + b"\x07"
    )
    name, records = display_records(data)
    assert name == "Top" and assembly_name(data) == "Top"
    by_path = {record.path: record for record in records}
    assert list(by_path) == [
        "Plate-1@Top",
        "Sub-1@Top",
        "Sub-1@Top/Bolt-2@Sub",
        "Scaled-1@Top",
        "Skewed-1@Top",
        "Marker-9@Top",
    ]

    plate = by_path["Plate-1@Top"]
    assert plate.chain == (("Plate", 1),) and not plate.nested and plate.label is None
    assert plate.matrix == transform_from_tokens(ROTATED.split())
    assert plate.definition == ("c:\\work\\plate.sldprt", "Default")
    assert plate.kind == "part"

    sub = by_path["Sub-1@Top"]
    assert sub.kind == "assembly" and sub.definition == (
        "c:\\work\\sub.sldasm",
        "Default",
    )

    bolt = by_path["Sub-1@Top/Bolt-2@Sub"]
    assert (bolt.name, bolt.number, bolt.nested) == ("Bolt", 2, True)
    assert bolt.chain == (("Sub", 1), ("Bolt", 2)) and bolt.label == "Sub-1/Bolt-2"
    # No rotation is stored for a pure translation; the matrix is still complete.
    assert bolt.matrix == transform_from_tokens(SHIFTED.split())

    # A scale other than one, a matrix that is not a rotation and an unknown
    # flag are not read as placements; a record without a file names no document.
    assert by_path["Scaled-1@Top"].matrix is None
    assert by_path["Skewed-1@Top"].matrix is None
    marker = by_path["Marker-9@Top"]
    assert marker.matrix is None and marker.definition is None and marker.kind is None


def _import_assembly(path: Path, output: Path):
    return SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True, include_brep=False),
        resources=DirectoryResourceWriter(output),
    )


def _visualization_payload(package, output: Path) -> bytes:
    [visualization] = package.visualizations
    resource = next(r for r in package.resources if r.id == visualization.resource_id)
    return (output / resource.uri).read_bytes()


def test_display_list_records_place_nested_and_repeated_components(
    tmp_path: Path,
) -> None:
    bolts = [
        {"name": "Bolt", "number": 1, "transform": BOLT_OFFSET, "points": TRIANGLE},
        {"name": "Bolt", "number": 2, "transform": BOLT_OFFSET_2, "points": None},
    ]
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        display_record_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD},
                # The same part again: a record, a placement, no tables.
                {"name": "Plate", "number": 2, "transform": SHIFTED, "points": None},
                {"name": "Sub", "number": 1, "transform": LIFTED, "children": bolts},
                # The sub-assembly again: none of its records has tables.
                {
                    "name": "Sub",
                    "number": 2,
                    "transform": SHIFTED,
                    "children": [{**bolt, "points": None} for bolt in bolts],
                },
                {"name": "Lid", "number": 1, "hidden": True, "points": QUAD},
                {"name": "Spare", "number": 1, "suppressed": True, "points": None},
                {"name": "Pattern", "number": 3, "marker": True},
            ]
        )
    )
    output = tmp_path / "out"
    result = _import_assembly(path, output)
    package = result.package
    validate_package(package, resource_root=output)

    assert package.metadata["assembly_name"] == "Frame"
    assert package.metadata["placement_source"] == "display_lists"
    occurrences = {o.name: o for o in package.occurrences}
    assert set(occurrences) == {
        "Plate-1",
        "Plate-2",
        "Sub-1/Bolt-1",
        "Sub-1/Bolt-2",
        "Sub-2/Bolt-1",
        "Sub-2/Bolt-2",
        "Lid-1",
    }
    assert occurrences["Lid-1"].visible is False

    def translation(name: str) -> tuple[float, ...]:
        return tuple(round(row[3], 6) for row in occurrences[name].transform.matrix[:3])

    assert translation("Plate-2") == (100.0, 0.0, 0.0)
    # Sub-1 turns its children a quarter turn about Z and lifts them 50 mm in Y.
    assert translation("Sub-1/Bolt-1") == (0.0, 52.0, 0.0)
    assert translation("Sub-1/Bolt-2") == (0.0, 54.0, 0.0)
    assert occurrences["Sub-1/Bolt-1"].transform.matrix[1][0] == 1.0
    assert translation("Sub-2/Bolt-1") == (102.0, 0.0, 0.0)
    assert translation("Sub-2/Bolt-2") == (104.0, 0.0, 0.0)

    payload = _visualization_payload(package, output)
    report = validate_glb_bytes(payload)
    assert report.valid, report.errors
    document = _json_chunk(payload)
    nodes = {n["name"]: n for n in document["nodes"]}
    assert set(nodes) == {"Frame", *occurrences} - {"Lid-1"}
    # One mesh per part document: every repeat points at its first instance's.
    assert len(document["meshes"]) == 2
    assert nodes["Plate-2"]["mesh"] == nodes["Plate-1"]["mesh"]
    assert (
        nodes["Sub-1/Bolt-2"]["mesh"]
        == nodes["Sub-2/Bolt-1"]["mesh"]
        == nodes["Sub-2/Bolt-2"]["mesh"]
        == nodes["Sub-1/Bolt-1"]["mesh"]
    )
    assert "(unplaced)" not in " ".join(nodes)
    scene = read_glb(payload)
    assert scene.placed_triangle_count == 2 * 2 + 4 * 1

    # The bounds are those of the placed assembly, not of the tables as stored.
    [visualization] = package.visualizations
    assert visualization.bounds is not None
    assert visualization.bounds.min == pytest.approx((-2.0, 0.0, 0.0), abs=1e-4)
    assert visualization.bounds.max == pytest.approx((106.0, 56.0, 0.0), abs=1e-4)

    assert package.metadata["placed_instances"] == 7
    assert package.metadata["nested_placed_instances"] == 4
    assert package.metadata["repeated_instances"] == 4
    statistics = result.statistics
    assert statistics["occurrences"] == 7
    assert statistics["hidden_instances"] == 1
    assert statistics["suppressed_instances"] == 1
    assert statistics["unplaced_parts"] == 0
    assert statistics["components_without_display"] == 0
    codes = {item.code for item in result.diagnostics}
    assert "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS" in codes
    assert "SLDASM_COMPONENTS_SKIPPED" in codes
    assert not codes & {
        "SLDASM_PLACEMENT_UNRESOLVED",
        "SLDASM_COMPONENTS_WITHOUT_DISPLAY",
        "SLDPRT_ASSEMBLY_PLACEMENT_UNVERIFIED",
    }
    placed = next(
        item
        for item in result.diagnostics
        if item.code == "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS"
    )
    assert placed.details == {
        "instances": 7,
        "components": 6,  # the six top-level components of the root assembly
        "nested": 4,
        "repeated": 4,
        "source": "display_lists",
    }


def test_display_list_record_without_readable_placement_uses_the_tree(
    tmp_path: Path,
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        display_record_assembly_document(
            [
                {
                    "name": "Plate",
                    "number": 1,
                    "transform": ROTATED,
                    "points": QUAD,
                    "readable": False,
                },
                {
                    "name": "Sub",
                    "number": 1,
                    "transform": LIFTED,
                    "children": [
                        {
                            "name": "Bolt",
                            "number": 1,
                            "transform": BOLT_OFFSET,
                            "points": TRIANGLE,
                            "readable": False,
                        }
                    ],
                },
            ],
            name_after_header=True,
        )
    )
    output = tmp_path / "out"
    result = _import_assembly(path, output)
    occurrences = {o.name: o for o in result.package.occurrences}
    assert set(occurrences) == {"Plate-1", "Sub-1/Bolt-1"}
    assert occurrences["Plate-1"].transform.matrix == transform_from_tokens(
        ROTATED.split()
    )
    bolt = occurrences["Sub-1/Bolt-1"].transform.matrix
    assert tuple(round(row[3], 6) for row in bolt[:3]) == (0.0, 52.0, 0.0)
    assert result.statistics["unplaced_parts"] == 0
    assert result.statistics["nested_placed_instances"] == 1


def test_repeats_share_tables_only_within_one_configuration(tmp_path: Path) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        display_record_assembly_document(
            [
                {"name": "Pin", "number": 1, "configuration": "Long", "points": QUAD},
                {
                    "name": "Pin",
                    "number": 2,
                    "configuration": "Short",
                    "transform": SHIFTED,
                    "points": TRIANGLE,
                },
                {
                    "name": "Pin",
                    "number": 3,
                    "configuration": "Long",
                    "transform": ROTATED,
                    "points": None,
                },
                # No instance of this part was saved with tables.
                {"name": "Ghost", "number": 1, "points": None},
            ]
        )
    )
    output = tmp_path / "out"
    result = _import_assembly(path, output)
    document = _json_chunk(_visualization_payload(result.package, output))
    nodes = {n["name"]: n for n in document["nodes"]}
    assert set(nodes) == {"Frame", "Pin-1", "Pin-2", "Pin-3"}
    assert nodes["Pin-3"]["mesh"] == nodes["Pin-1"]["mesh"] != nodes["Pin-2"]["mesh"]
    assert result.statistics["repeated_instances"] == 1

    assert result.statistics["components_without_display"] == 1
    missing = next(
        item
        for item in result.diagnostics
        if item.code == "SLDASM_COMPONENTS_WITHOUT_DISPLAY"
    )
    assert missing.severity == "warning" and missing.details == {"count": 1}
    assert "Ghost-1" not in {o.name for o in result.package.occurrences}


def test_assembly_instances_are_placed_with_their_transforms(tmp_path: Path) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD},
                {"name": "Pin", "number": 1, "transform": ROTATED, "points": TRIANGLE},
                {"name": "Lid", "number": 1, "hidden": True, "points": QUAD},
                {"name": "Spare", "number": 2, "suppressed": True, "points": None},
            ]
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True, include_brep=False),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)

    assert package.metadata["assembly_name"] == "Frame"
    assert package.metadata["placed_instances"] == 3
    products = {p.name: p for p in package.product_definitions}
    assert products["Frame"].kind == "assembly"
    assert {"Plate", "Pin", "Lid"} <= set(products) and "Spare" not in products
    occurrences = {o.name: o for o in package.occurrences}
    assert set(occurrences) == {"Plate-1", "Pin-1", "Lid-1"}
    assert occurrences["Pin-1"].transform.matrix[0][3] == 10.0
    assert occurrences["Pin-1"].transform.matrix[1][0] == 1.0
    assert occurrences["Lid-1"].visible is False
    [root_configuration] = [
        c for c in package.configurations if c.product_id == products["Frame"].id
    ]
    assert set(root_configuration.occurrence_ids) == {o.id for o in package.occurrences}
    assert root_configuration.body_ids == []  # 根に残る表は無い
    body_names = {b.name for b in package.bodies}
    assert body_names == {"Plate-1 body", "Pin-1 body"}

    [visualization] = package.visualizations
    assert visualization.statistics["nodes"] == 3  # 根 + Plate + Pin(Lid は非表示)
    assert visualization.statistics["triangles"] == 3
    resource = next(r for r in package.resources if r.id == visualization.resource_id)
    payload = (output / resource.uri).read_bytes()
    report = validate_glb_bytes(payload)
    assert report.valid, report.errors
    document = _json_chunk(payload)
    nodes = {n["name"]: n for n in document["nodes"]}
    assert "Pin-1" in nodes and "matrix" in nodes["Pin-1"]
    pin = nodes["Pin-1"]["matrix"]
    assert pin[0:3] == [0.0, 1.0, 0.0] and pin[12:15] == [10.0, 20.0, 3.0]
    assert "matrix" not in nodes["Plate-1"]
    assert nodes["Pin-1"]["extras"]["id"] == occurrences["Pin-1"].id
    primitives = document["meshes"][1]["primitives"]
    assert primitives[0]["extras"]["ranges"] == [[2, 0, 3]]  # pick id は表の通し番号

    codes = {item.code for item in result.diagnostics}
    assert "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS" in codes
    assert "SLDASM_COMPONENTS_SKIPPED" in codes
    assert "SLDPRT_ASSEMBLY_PLACEMENT_UNVERIFIED" not in codes
    assert "SLDASM_PLACEMENT_UNRESOLVED" not in codes
    assert result.statistics["occurrences"] == 3 and result.statistics["parts"] == 3
    assert result.statistics["hidden_instances"] == 1
    assert result.statistics["unplaced_parts"] == 0


def test_component_tree_index_and_matrix_composition() -> None:
    xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<swSolidWorks xmlns="http://www.solidworks.com/sw2003/schema">'
        b'<swModelList><swModel id="8" swName="Sub">'
        b'<swReference swName="Bolt" swReferenceNumber="1" swModelRef="11" '
        b'swTransform="' + BOLT_OFFSET.encode() + b'" swHidden="YES"/>'
        b'<swReference swName="Bolt" swReferenceNumber="x"/>'
        b"</swModel></swModelList></swSolidWorks>"
    )
    tree = parse_component_tree(xml)
    assert set(tree.references) == {("8", "Bolt", 1)}
    bolt = tree.references[("8", "Bolt", 1)]
    assert (bolt.model_ref, bolt.hidden, bolt.suppressed) == ("11", True, False)
    # 参照を持つ唯一の模型が根になる
    assert [leaf.label for leaf in tree.leaves] == ["Bolt-1"]
    assert parse_component_tree(b"<broken").references == {}

    lifted = transform_from_tokens(LIFTED.split())
    offset = transform_from_tokens(bolt.tokens)
    assert lifted is not None and offset is not None
    composed = multiply(lifted, offset)
    # 子の原点 (0.002, 0, 0) m → 親で 90 度回して (0, 0.05, 0) m 持ち上げる
    assert (composed[0][3], composed[1][3], composed[2][3]) == pytest.approx(
        (0.0, 52.0, 0.0)
    )
    assert composed[0][1] == -1.0 and composed[1][0] == 1.0


def test_face_tessellation_assembly_places_repeats_and_nested_parts(
    tmp_path: Path,
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD},
                {"name": "Pin", "number": 1, "transform": ROTATED, "points": TRIANGLE},
                {
                    "name": "Pin",
                    "number": 2,
                    "transform": SHIFTED,
                    "repeat_of": ("Pin", 1),
                },
                {"name": "Lid", "number": 1, "hidden": True, "points": None},
            ],
            subassemblies=[
                {
                    "name": "Sub",
                    "number": 1,
                    "transform": LIFTED,
                    "children": [
                        {
                            "name": "Bolt",
                            "number": 1,
                            "transform": BOLT_OFFSET,
                            "points": QUAD,
                        },
                        {
                            "name": "Bolt",
                            "number": 2,
                            "transform": BOLT_OFFSET_2,
                            "repeat_of": ("Bolt", 1),
                        },
                    ],
                }
            ],
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True, include_brep=False),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)

    assert package.metadata["assembly_name"] == "Frame"
    assert package.metadata["placement_source"] == "face_tessellations"
    assert package.metadata["placed_instances"] == 5
    assert package.metadata["nested_placed_instances"] == 2
    products = {p.name: p for p in package.product_definitions}
    assert products["Frame"].kind == "assembly"
    assert {"Plate", "Pin", "Bolt"} <= set(products) and "Lid" not in products
    occurrences = {o.name: o for o in package.occurrences}
    assert set(occurrences) == {
        "Plate-1",
        "Pin-1",
        "Pin-2",
        "Sub-1/Bolt-1",
        "Sub-1/Bolt-2",
    }
    assert occurrences["Pin-1"].transform.matrix[0][3] == 10.0
    assert occurrences["Pin-2"].transform.matrix[0][3] == pytest.approx(100.0)
    bolt = occurrences["Sub-1/Bolt-1"].transform.matrix
    assert (bolt[0][3], bolt[1][3], bolt[2][3]) == pytest.approx((0.0, 52.0, 0.0))
    assert bolt[0][1] == -1.0 and bolt[1][0] == 1.0
    bolt2 = occurrences["Sub-1/Bolt-2"].transform.matrix
    assert (bolt2[0][3], bolt2[1][3], bolt2[2][3]) == pytest.approx((0.0, 54.0, 0.0))
    [root_configuration] = [
        c for c in package.configurations if c.product_id == products["Frame"].id
    ]
    assert root_configuration.body_ids == []  # 根に残る表は無い

    [visualization] = package.visualizations
    assert visualization.statistics["nodes"] == 6  # 根 + 5
    assert visualization.statistics["meshes"] == 3  # Plate, Pin, Bolt(繰り返しは共有)
    resource = next(r for r in package.resources if r.id == visualization.resource_id)
    payload = (output / resource.uri).read_bytes()
    assert validate_glb_bytes(payload).valid
    document = _json_chunk(payload)
    nodes = {n["name"]: n for n in document["nodes"]}
    assert nodes["Pin-1"]["mesh"] == nodes["Pin-2"]["mesh"]
    assert nodes["Sub-1/Bolt-1"]["mesh"] == nodes["Sub-1/Bolt-2"]["mesh"]
    assert nodes["Pin-2"]["matrix"][12:15] == pytest.approx([100.0, 0.0, 0.0])
    assert nodes["Sub-1/Bolt-2"]["matrix"][12:15] == pytest.approx([0.0, 54.0, 0.0])

    codes = {item.code for item in result.diagnostics}
    assert "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS" in codes
    assert "SLDASM_PLACEMENT_UNRESOLVED" not in codes
    assert "SLDPRT_ASSEMBLY_PLACEMENT_UNVERIFIED" not in codes
    assert "SLDPRT_DISPLAY_FACE_TESSELLATIONS_DIRECTORY" not in codes
    assert "SLDPRT_DISPLAY_STREAM_UNREADABLE" not in codes
    placed = next(
        d
        for d in result.diagnostics
        if d.code == "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS"
    )
    assert placed.details["nested"] == 2
    assert placed.details["source"] == "face_tessellations"
    assert result.statistics["occurrences"] == 5
    assert result.statistics["nested_placed_instances"] == 2
    assert result.statistics["unplaced_parts"] == 0


def test_face_tessellation_renamed_components_are_placed_by_tree_order(
    tmp_path: Path,
) -> None:
    # 表示データの名前(旧)と部品木の名前(新)が食い違う: 順序で照合する
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD, "tree_name": "P-100"},
                {
                    "name": "Pin",
                    "number": 1,
                    "transform": ROTATED,
                    "points": TRIANGLE,
                    "tree_name": "P-200",
                },
            ],
            subassemblies=[
                {
                    "name": "Sub",
                    "number": 1,
                    "transform": LIFTED,
                    "tree_name": "S-300",
                    "children": [
                        {
                            "name": "Bolt",
                            "number": 1,
                            "transform": BOLT_OFFSET,
                            "points": QUAD,
                            "tree_name": "P-400",
                        }
                    ],
                }
            ],
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)
    occurrences = {o.name: o for o in package.occurrences}
    assert set(occurrences) == {"Plate-1", "Pin-1", "Sub-1/Bolt-1"}
    assert occurrences["Pin-1"].transform.matrix[0][3] == 10.0
    bolt = occurrences["Sub-1/Bolt-1"].transform.matrix
    assert (bolt[0][3], bolt[1][3], bolt[2][3]) == pytest.approx((0.0, 52.0, 0.0))
    by_order = next(
        d for d in result.diagnostics if d.code == "SLDASM_PLACEMENT_BY_TREE_ORDER"
    )
    assert by_order.details == {"instances": 3}
    assert "SLDASM_PLACEMENT_UNRESOLVED" not in {d.code for d in result.diagnostics}
    assert result.statistics["unplaced_parts"] == 0

    # 件数が合わなければ順序では置かない(部品木に 1 件多い)
    path.write_bytes(
        face_tessellation_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD, "tree_name": "P-100"},
                {"name": "Pin", "number": 1, "points": None, "tree_only": True},
            ]
        )
    )
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True),
        resources=DirectoryResourceWriter(tmp_path / "out2"),
    )
    codes = {d.code for d in result.diagnostics}
    assert "SLDASM_PLACEMENT_BY_TREE_ORDER" not in codes
    assert "SLDASM_PLACEMENT_UNRESOLVED" in codes
    assert result.statistics["unplaced_parts"] == 1


def test_face_tessellation_nested_part_without_tree_entry_stays_unplaced(
    tmp_path: Path,
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            [{"name": "Plate", "number": 1, "points": QUAD}],
            subassemblies=[
                {
                    "name": "Sub",
                    "number": 1,
                    "transform": LIFTED,
                    "children": [
                        {
                            "name": "Bolt",
                            "number": 1,
                            "points": TRIANGLE,
                            "omit_reference": True,
                        }
                    ],
                }
            ],
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)
    assert {o.name for o in package.occurrences} == {"Plate-1"}
    unresolved = next(
        d for d in result.diagnostics if d.code == "SLDASM_PLACEMENT_UNRESOLVED"
    )
    assert unresolved.details == {
        "tables": 1,
        "nested_records": 1,
        "unassigned_tables": 0,
        "source": "face_tessellations",
    }
    document = _json_chunk(
        (
            output / next(r.uri for r in package.resources if r.uri.endswith(".glb"))
        ).read_bytes()
    )
    assert {n["name"] for n in document["nodes"]} == {
        "Frame",
        "Frame (unplaced)",
        "Plate-1",
    }
    assert result.statistics["unplaced_parts"] == 1


def test_tables_without_a_record_stay_at_the_root(tmp_path: Path) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        assembly_document(
            [{"name": "Pin", "number": 1, "transform": ROTATED, "points": TRIANGLE}],
            leading_points=QUAD,
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)
    root = package.product_definitions[0]
    [root_configuration] = [
        c for c in package.configurations if c.product_id == root.id
    ]
    assert len(root_configuration.body_ids) == 1
    assert len(package.occurrences) == 1
    unresolved = next(
        d for d in result.diagnostics if d.code == "SLDASM_PLACEMENT_UNRESOLVED"
    )
    assert unresolved.details == {
        "tables": 1,
        "nested_records": 0,
        "unassigned_tables": 1,
        "source": "display_lists",
    }
    document = _json_chunk(
        (
            output / next(r.uri for r in package.resources if r.uri.endswith(".glb"))
        ).read_bytes()
    )
    assert {n["name"] for n in document["nodes"]} == {
        "Frame",
        "Frame (unplaced)",
        "Pin-1",
    }
    assert result.statistics["unplaced_parts"] == 1
